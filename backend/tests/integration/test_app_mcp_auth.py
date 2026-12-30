"""The whole app (`create_app` and its lifespan) with MCP and login together (Day 22).

Real Postgres and Redis; only the issuer's keys are faked, and the LLM points at a closed
port. Checks that `/api` and `/mcp` share one login check, one set of rate limits and one
daily question cap, and that both refuse when Redis is down.
"""

import os
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any

import httpx2
import pytest
from fastapi import FastAPI
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import CallToolResult, TextContent
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import app.main as main
from app.config import Settings
from app.db.models import AgentRun, AuditLog
from tests.auth import ISSUER, FakeJwks, bearer, token

BASE = "http://localhost"
CLOSED = "http://127.0.0.1:9"  # nothing listens here: the LLM and embedder fail at once
JSON = {"Accept": "application/json, text/event-stream"}

Serve = Callable[..., AbstractAsyncContextManager[FastAPI]]


@pytest.fixture
async def redis_url() -> AsyncIterator[str]:
    url = os.environ.get("TEST_REDIS_URL")
    if not url:
        pytest.skip("TEST_REDIS_URL not set")
    client: Redis = Redis.from_url(url)
    await client.flushdb()
    try:
        yield url
    finally:
        await client.flushdb()
        await client.aclose()


@pytest.fixture
def serve(db_url: str, redis_url: str, monkeypatch: pytest.MonkeyPatch) -> Serve:
    """Builds the real app and runs its lifespan; the MCP session manager starts inside it."""
    jwks = FakeJwks()
    monkeypatch.setattr(main, "http_jwks", lambda *_: jwks)

    @asynccontextmanager
    async def open_app(**overrides: Any) -> AsyncIterator[FastAPI]:
        values: dict[str, Any] = {
            "database_url": db_url,
            "redis_url": redis_url,
            "public_base_url": BASE,
            "oidc_issuer": ISSUER,
            "llm_url": CLOSED,
            "embedding_url": CLOSED,
            "freshness_check": False,
        }
        settings = Settings(_env_file=None, **(values | overrides))
        app = main.create_app(settings)
        async with app.router.lifespan_context(app):
            yield app

    return open_app


def http(app: FastAPI, headers: dict[str, str] | None = None) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url=BASE, headers=headers or {}
    )


def error_text(result: CallToolResult) -> str:
    assert result.is_error
    block = result.content[0]
    assert isinstance(block, TextContent)
    return block.text


@asynccontextmanager
async def mcp(app: FastAPI, tok: str) -> AsyncIterator[Client]:
    async with (
        http(app, bearer(tok)) as h,
        Client(streamable_http_client(f"{BASE}/mcp", http_client=h)) as client,
    ):
        yield client


async def test_one_token_for_api_and_mcp(serve: Serve) -> None:
    async with serve() as app, http(app) as h:
        assert (await h.get("/health")).status_code == 200
        meta = await h.get("/.well-known/oauth-protected-resource/mcp")
        assert meta.status_code == 200 and meta.json()["authorization_servers"] == [ISSUER]

        api = await h.get("/api/life-events")
        assert api.status_code == 401 and api.headers["www-authenticate"].startswith("Bearer")
        assert api.headers["content-type"] == "application/problem+json"
        tools = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        no_token = await h.post("/mcp", json=tools, headers=JSON)
        assert no_token.status_code == 401
        assert "resource_metadata=" in no_token.headers["www-authenticate"]

        tok = token("alice")
        assert (await h.get("/api/life-events", headers=bearer(tok))).status_code == 200
        async with mcp(app, tok) as client:
            r = await client.call_tool("get_checklist", {"event": "new_job"})
        assert not r.is_error

        expired = token("alice", exp=1)
        assert (await h.get("/api/life-events", headers=bearer(expired))).status_code == 401
        late = await h.post("/mcp", json=tools, headers={**JSON, **bearer(expired)})
        assert late.status_code == 401


async def test_rate_limit_is_shared_by_api_and_mcp(serve: Serve) -> None:
    tok = token("rate-user")
    async with serve(rate_limit_per_minute=3) as app, http(app, bearer(tok)) as h:
        assert (await h.get("/api/life-events")).status_code == 200
        assert (await h.get("/api/life-events")).status_code == 200
        async with mcp(app, tok) as client:
            ok = await client.call_tool("get_checklist", {"event": "new_job"})
            over = await client.call_tool("get_checklist", {"event": "new_job"})
        refused = await h.get("/api/life-events")
    assert not ok.is_error
    assert "[rate_limited]" in error_text(over)
    assert refused.status_code == 429 and int(refused.headers["retry-after"]) >= 1
    # Another user has their own bucket.
    async with serve(rate_limit_per_minute=3) as app, http(app, bearer(token("bob"))) as h:
        assert (await h.get("/api/life-events")).status_code == 200


async def test_daily_question_cap_is_shared(serve: Serve, session: AsyncSession) -> None:
    """The first question (over MCP) uses the cap even though the LLM is down; the next one,
    over /api, is refused before any work."""
    tok = token("daily-user")
    async with serve(daily_question_limit=1) as app:
        async with mcp(app, tok) as client:
            first = await client.call_tool(
                "plan_my_situation", {"situation": "Leaving Japan on 2027-04-10."}
            )
        async with http(app, bearer(tok)) as h:
            second = await h.post("/api/plan", json={"situation": "Leaving Japan."})
            other = await h.post(
                "/api/plan",
                json={"situation": "Leaving Japan."},
                headers=bearer(token("someone-else", scope="read")),
            )
    assert "[unavailable]" in error_text(first)
    assert second.status_code == 429
    assert second.json()["title"] == "Daily question limit reached"
    assert other.status_code == 403  # scope is checked before the cap

    runs = await session.execute(select(AgentRun).where(AgentRun.user_id == "daily-user"))
    run = runs.scalar_one()
    assert run.client == "mcp" and run.status == "failed"
    audit = await session.execute(select(AuditLog).where(AuditLog.user_id == "daily-user"))
    assert [(a.tool, a.status) for a in audit.scalars()] == [("plan_my_situation", "unavailable")]


async def test_redis_down_refuses_api_and_mcp(serve: Serve) -> None:
    tok = token("alice")
    async with serve(redis_url="redis://127.0.0.1:1/0") as app, http(app, bearer(tok)) as h:
        api = await h.get("/api/life-events")
        async with mcp(app, tok) as client:
            tool = await client.call_tool("get_checklist", {"event": "new_job"})
        ready = await h.get("/ready")
    assert api.status_code == 503
    assert "[busy]" in error_text(tool)
    assert ready.status_code == 503


async def test_wrong_audience_is_refused_everywhere(serve: Serve) -> None:
    tok = token("alice", aud="some-other-api")
    async with serve() as app, http(app, bearer(tok)) as h:
        api = await h.get("/api/life-events")
        tools = await h.post(
            "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=JSON
        )
    assert api.status_code == 401 and tools.status_code == 401
    assert 'error="invalid_token"' in tools.headers["www-authenticate"]

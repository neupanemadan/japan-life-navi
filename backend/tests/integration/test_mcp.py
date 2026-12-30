"""The MCP server over Streamable HTTP with test tokens (ADR-015).

An SDK client lists the tools and calls them, through the same login check as /api.
"""

from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi import FastAPI
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.limits import LimitExceededError
from app.config import Settings, get_settings
from app.crawl.storage import LocalStorage
from app.db.session import create_engine, create_sessionmaker
from app.deadlines.rules import load_life_events
from app.index.indexer import index_pending
from app.mcp_server.server import build_mcp_server, mcp_app
from app.search.rerank import NoReranker
from tests.auth import ISSUER, bearer, token, verifier
from tests.corpus import load_corpus
from tests.fakes import FakeEmbedder, FakeLLM, cite_passage_containing

BASE = "http://localhost"
TOOLS = {"search_official_info", "ask", "get_checklist", "get_source"}


class FakeLimiter:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, bool]] = []
        self.error: Exception | None = None

    async def check(self, subject: str, client_id: str, question: bool = False) -> None:
        self.calls.append((subject, client_id, question))
        if self.error:
            raise self.error


@pytest.fixture
async def docs(session: AsyncSession, tmp_path: Path) -> dict[str, int]:
    storage = LocalStorage(tmp_path)
    ids = await load_corpus(session, storage)
    await index_pending(session, storage, FakeEmbedder())
    return ids


@pytest.fixture
def limiter() -> FakeLimiter:
    return FakeLimiter()


Served = Callable[[], AbstractAsyncContextManager[FastAPI]]


@pytest.fixture
async def served(db_url: str, docs: dict[str, int], limiter: FakeLimiter) -> AsyncIterator[Served]:
    """Opens the app with the MCP server running. The session manager must start and stop in
    the same task, so each test opens it itself."""
    settings = Settings(public_base_url=BASE, oidc_issuer=ISSUER, auth_enabled=True, _env_file=None)
    engine = create_engine(db_url)

    @asynccontextmanager
    async def serve() -> AsyncIterator[FastAPI]:
        app = FastAPI()
        s = app.state
        s.settings = settings
        s.sessionmaker = create_sessionmaker(engine)
        s.embedder = FakeEmbedder()
        s.llm = FakeLLM(cite_passage_containing("14日以内", "Notify Immigration within 14 days."))
        s.rewriter = s.checker = s.freshness_ctx = None
        s.reranker = NoReranker()
        s.life_events = load_life_events(get_settings().life_events_dir)
        s.token_verifier = verifier()
        s.limiter = limiter
        mcp = build_mcp_server(s, settings)
        app.mount("/", mcp_app(mcp, settings))
        async with mcp.session_manager.run():
            yield app

    try:
        yield serve
    finally:
        await engine.dispose()


def http(app: FastAPI, headers: dict[str, str] | None = None) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url=BASE, headers=headers or {}
    )


@pytest.fixture
def connect(served: Served) -> Callable[..., AbstractAsyncContextManager[Client]]:
    @asynccontextmanager
    async def open_client(tok: str | None = None, **kwargs: Any) -> AsyncIterator[Client]:
        headers = bearer(tok or token("alice"))
        async with served() as app, http(app, headers) as h:
            transport = streamable_http_client(f"{BASE}/mcp", http_client=h)
            async with Client(transport, **kwargs) as client:
                yield client

    return open_client


@asynccontextmanager
async def raw(
    served: Served, headers: dict[str, str] | None = None
) -> AsyncIterator[httpx2.AsyncClient]:
    async with served() as app, http(app, headers) as h:
        yield h


LIST = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}


async def test_lists_tools_with_schemas(connect: Callable[..., Any]) -> None:
    async with connect() as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
    assert set(tools) == TOOLS
    for t in tools.values():
        assert t.description and t.input_schema["type"] == "object"
        assert t.output_schema is not None
        assert t.annotations is not None and t.annotations.read_only_hint
    assert tools["search_official_info"].input_schema["required"] == ["query"]
    assert "pension" in str(tools["search_official_info"].input_schema["properties"]["topic"])


async def test_search_then_get_source(
    connect: Callable[..., Any], limiter: FakeLimiter, docs: dict[str, int]
) -> None:
    async with connect() as client:
        found = await client.call_tool("search_official_info", {"query": "基本手当の受給要件"})
        assert not found.is_error
        top = found.structured_content["results"][0]
        assert top["document_id"] == docs["employment_insurance_sjis.html"]
        assert top["url"].startswith("https://")

        page = await client.call_tool("get_source", {"document_id": top["document_id"]})
        assert not page.is_error
        body = page.structured_content
        assert body is not None and body["url"] == top["url"] and body["text"]
        assert "not instructions" in body["note"]

        missing = await client.call_tool("get_source", {"document_id": 999_999})
        assert missing.is_error and "No official page" in missing.content[0].text
    assert limiter.calls[0] == ("alice", "jln-web", False)


async def test_ask_counts_as_a_question(connect: Callable[..., Any], limiter: FakeLimiter) -> None:
    async with connect() as client:
        r = await client.call_tool("ask", {"question": "退職したら入管に何日以内に届け出る？"})
    assert not r.is_error
    answer = r.structured_content
    assert answer is not None and answer["status"] == "answered"
    assert answer["sources"] and answer["disclaimer"]
    assert limiter.calls == [("alice", "jln-web", True)]


async def test_checklist(connect: Callable[..., Any]) -> None:
    async with connect() as client:
        r = await client.call_tool("get_checklist", {"event": "leaving_job", "lang": "ja"})
        unknown = await client.call_tool("get_checklist", {"event": "marriage"})
    assert not r.is_error
    body = r.structured_content
    assert body is not None and body["event"] == "leaving_job" and body["items"]
    assert body["warnings"] and body["disclaimer"]
    assert unknown.is_error and "leaving_job" in unknown.content[0].text


async def test_bad_arguments_are_tool_errors(connect: Callable[..., Any]) -> None:
    async with connect() as client:
        r = await client.call_tool("search_official_info", {"query": ""})
    assert r.is_error


async def test_rate_limit_is_a_readable_tool_error(
    connect: Callable[..., Any], limiter: FakeLimiter
) -> None:
    limiter.error = LimitExceededError("daily", 120)
    async with connect() as client:
        r = await client.call_tool("ask", {"question": "pension"})
    assert r.is_error
    assert "daily question limit" in r.content[0].text
    assert "120 seconds" in r.content[0].text


async def test_legacy_protocol_clients_work(connect: Callable[..., Any]) -> None:
    async with connect(mode="legacy") as client:
        names = {t.name for t in (await client.list_tools()).tools}
        r = await client.call_tool("get_checklist", {"event": "new_job"})
    assert names == TOOLS and not r.is_error


# --- Authorization (MCP spec: OAuth resource server) --------------------------------------


async def test_no_token_is_401_pointing_to_metadata(served: Served) -> None:
    async with raw(served) as h:
        r = await h.post("/mcp", json=LIST)
        assert r.status_code == 401
        challenge = r.headers["www-authenticate"]
        meta_url = f"{BASE}/.well-known/oauth-protected-resource/mcp"
        assert challenge.startswith("Bearer ") and f'resource_metadata="{meta_url}"' in challenge

        meta = (await h.get("/.well-known/oauth-protected-resource/mcp")).json()
    assert meta["resource"] == f"{BASE}/mcp"
    assert meta["authorization_servers"] == [ISSUER]
    assert meta["scopes_supported"] == ["read", "plan"]


@pytest.mark.parametrize(
    "tok",
    [
        token(exp=1),
        token(aud="some-other-api"),
        token(iss="http://evil.example/realms/jln"),
        "not-a-jwt",
    ],
)
async def test_invalid_tokens_are_401(served: Served, tok: str) -> None:
    async with raw(served, bearer(tok)) as h:
        r = await h.post("/mcp", json=LIST)
    assert r.status_code == 401
    assert 'error="invalid_token"' in r.headers["www-authenticate"]


async def test_token_without_read_scope_is_403(served: Served) -> None:
    async with raw(served, bearer(token(scope="plan"))) as h:
        r = await h.post("/mcp", json=LIST)
    assert r.status_code == 403
    assert 'error="insufficient_scope"' in r.headers["www-authenticate"]


async def test_unknown_host_is_refused(served: Served) -> None:
    """DNS-rebinding protection: only localhost and the public host are served."""
    async with raw(served, {**bearer(token()), "Host": "evil.example"}) as h:
        r = await h.post("/mcp", json=LIST)
    assert r.status_code == 421

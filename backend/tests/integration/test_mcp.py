"""The MCP server over Streamable HTTP with test tokens (ADR-015).

An SDK client lists the tools and calls them, through the same login check as /api; the
planner tools run the real graph with a fake LLM, and every call lands in the audit log.
"""

import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi import FastAPI
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.checkpoint import open_checkpointer_pool
from app.agent.extract import ExtractedFacts
from app.agent.graph import AgentDeps, build_graph
from app.auth.limits import LimitExceededError
from app.config import Settings, get_settings
from app.crawl.storage import LocalStorage
from app.db.models import AgentRun, AuditLog
from app.db.session import create_engine, create_sessionmaker
from app.deadlines.rules import load_life_events
from app.index.indexer import index_pending
from app.mcp_server.server import build_mcp_server, mcp_app
from app.search.rerank import NoReranker
from tests.auth import ISSUER, bearer, token, verifier
from tests.corpus import load_corpus
from tests.fakes import FakeEmbedder, FakeLLM, cite_passage_containing

BASE = "http://localhost"
READ_TOOLS = {"search_official_info", "ask", "get_checklist", "get_source"}
PLAN_TOOLS = {"plan_my_situation", "answer_plan_question"}
TOOLS = READ_TOOLS | PLAN_TOOLS
TRIP = ExtractedFacts(situations=["temporary_departure"], departure_date="2027-04-10")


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
        planner_llm = FakeLLM(lambda *_: TRIP)
        async with open_checkpointer_pool(db_url) as saver:
            s.planner = build_graph(AgentDeps(llm=planner_llm, events=s.life_events), saver)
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
        assert t.annotations is not None
        assert t.annotations.read_only_hint is (t.name in READ_TOOLS)
    assert tools["search_official_info"].input_schema["required"] == ["query"]
    assert "pension" in str(tools["search_official_info"].input_schema["properties"]["topic"])
    assert tools["plan_my_situation"].input_schema["required"] == ["situation"]
    assert tools["answer_plan_question"].input_schema["required"] == ["run_id", "answer"]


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
        assert missing.is_error and "[not_found] No official page" in missing.content[0].text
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
    assert "[daily_limit] The daily question limit" in r.content[0].text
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


# --- Planner tools, prompt and audit log (Day 21) -----------------------------------------


async def last_audit_id(session: AsyncSession) -> int:
    ids = (await session.execute(select(AuditLog.id).order_by(AuditLog.id.desc()))).scalars()
    return ids.first() or 0


async def audit_rows(session: AsyncSession, after: int) -> list[AuditLog]:
    """Rows written by this test: the test database is shared, not wiped per test."""
    session.expire_all()
    query = select(AuditLog).where(AuditLog.id > after).order_by(AuditLog.id)
    return list((await session.execute(query)).scalars())


async def test_plan_question_then_answer_end_to_end(
    connect: Callable[..., Any], limiter: FakeLimiter, session: AsyncSession
) -> None:
    before = await last_audit_id(session)
    situation = "Leaving Japan on 2027-04-10 for a trip."
    async with connect() as client:
        first = await client.call_tool("plan_my_situation", {"situation": situation})
        assert not first.is_error
        asked = first.structured_content
        assert asked is not None and asked["status"] == "needs_clarification"
        assert asked["question"]["field"] == "return_date" and asked["plan"] is None
        assert "answer_plan_question" in asked["next"]

        done = await client.call_tool(
            "answer_plan_question", {"run_id": asked["run_id"], "answer": "2027-05-20"}
        )
        assert not done.is_error
        ready = done.structured_content
        assert ready is not None and ready["status"] == "ready"
        assert ready["run_id"] == asked["run_id"]
        step = ready["plan"]["steps"][0]
        assert step["id"] == "special_reentry_declaration" and step["due_date"] == "2027-04-10"
        assert ready["plan"]["disclaimer"] and "source" in ready["next"]

    # Starting a plan counts as a question; answering does not.
    assert limiter.calls == [("alice", "jln-web", True), ("alice", "jln-web", False)]
    run = await session.get(AgentRun, uuid.UUID(asked["run_id"]))
    assert run is not None and run.client == "mcp" and run.user_id == "alice"
    assert run.status == "ready" and len(run.steps) == 2

    rows = await audit_rows(session, before)
    assert [(r.tool, r.status) for r in rows] == [
        ("plan_my_situation", "ok"),
        ("answer_plan_question", "ok"),
    ]
    for r in rows:
        assert r.user_id == "alice" and r.client_id == "jln-web"
        assert r.latency_ms is not None and len(r.args_hash or "") == 64


async def test_plan_tool_errors_have_codes(
    connect: Callable[..., Any], session: AsyncSession
) -> None:
    before = await last_audit_id(session)
    async with connect() as client:
        unknown = await client.call_tool(
            "answer_plan_question", {"run_id": str(uuid.uuid4()), "answer": "2027-05-20"}
        )
        first = await client.call_tool(
            "plan_my_situation", {"situation": "Leaving Japan on 2027-04-10."}
        )
        args = {"run_id": first.structured_content["run_id"], "answer": "2027-05-20"}
        done = await client.call_tool("answer_plan_question", args)
        again = await client.call_tool("answer_plan_question", args)
    assert unknown.is_error and "[not_found]" in unknown.content[0].text
    assert done.structured_content["status"] == "ready"
    assert again.is_error and "[not_waiting]" in again.content[0].text
    assert "plan_my_situation" in again.content[0].text
    statuses = [(r.tool, r.status) for r in await audit_rows(session, before)]
    assert statuses == [
        ("answer_plan_question", "not_found"),
        ("plan_my_situation", "ok"),
        ("answer_plan_question", "ok"),
        ("answer_plan_question", "not_waiting"),
    ]


async def test_someone_elses_run_is_unknown(connect: Callable[..., Any], served: Served) -> None:
    async with connect() as client:
        first = await client.call_tool(
            "plan_my_situation", {"situation": "Leaving Japan on 2027-04-10."}
        )
    run_id = first.structured_content["run_id"]
    async with connect(token("mallory")) as client:
        r = await client.call_tool("answer_plan_question", {"run_id": run_id, "answer": "x"})
    assert r.is_error and "[not_found]" in r.content[0].text


async def test_plan_needs_the_plan_scope(
    connect: Callable[..., Any], session: AsyncSession
) -> None:
    before = await last_audit_id(session)
    async with connect(token(scope="read")) as client:
        r = await client.call_tool("plan_my_situation", {"situation": "Leaving my job."})
    assert r.is_error and "[forbidden]" in r.content[0].text and "'plan'" in r.content[0].text
    rows = await audit_rows(session, before)
    assert [(x.tool, x.status) for x in rows] == [("plan_my_situation", "forbidden")]


async def test_audit_log_never_stores_arguments(
    connect: Callable[..., Any], session: AsyncSession
) -> None:
    before = await last_audit_id(session)
    async with connect() as client:
        await client.call_tool("search_official_info", {"query": "厚生年金 脱退一時金"})
        await client.call_tool("get_checklist", {"event": "marriage"})
    rows = await audit_rows(session, before)
    assert [(r.tool, r.status) for r in rows] == [
        ("search_official_info", "ok"),
        ("get_checklist", "not_found"),
    ]
    for r in rows:
        assert "年金" not in str(r.args_hash) and "marriage" not in str(r.args_hash)


async def test_plan_job_change_prompt(connect: Callable[..., Any]) -> None:
    async with connect() as client:
        prompts = {p.name: p for p in (await client.list_prompts()).prompts}
        got = await client.get_prompt(
            "plan_job_change", {"last_day": "2027-01-31", "new_job_start": "2027-03-01"}
        )
        blank = await client.get_prompt("plan_job_change", {})
    assert prompts["plan_job_change"].title == "Plan my move between jobs"
    text = got.messages[0].content.text
    assert "2027-01-31" in text and "2027-03-01" in text
    assert "plan_my_situation" in text and "answer_plan_question" in text
    assert "describe my dates" in blank.messages[0].content.text


async def test_clients_on_older_protocol_versions_can_initialize(served: Served) -> None:
    """Claude speaks the 2025-06-18 / 2025-11-25 authorization specs; the server must accept
    those protocol versions."""
    headers = {**bearer(token()), "Accept": "application/json, text/event-stream"}
    for version in ["2025-06-18", "2025-11-25"]:
        init = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": version,
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "1"},
            },
        }
        async with raw(served, headers) as h:
            r = await h.post("/mcp", json=init)
        assert r.status_code == 200, r.text
        assert r.json()["result"]["protocolVersion"] == version

"""`/api/plan`: start, answer, run records and traces (ADR-013)."""

import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.checkpoint import open_checkpointer_pool
from app.agent.extract import ExtractedFacts
from app.agent.graph import AgentDeps, build_graph
from app.api.plan import router
from app.auth.deps import install_auth
from app.config import get_settings
from app.db.models import AgentRun
from app.db.session import create_engine, create_sessionmaker
from app.deadlines.rules import load_life_events
from tests.auth import authenticator, bearer, token
from tests.fakes import FakeLLM

TRIP = ExtractedFacts(situations=["temporary_departure"], departure_date="2027-04-10")


@pytest.fixture
async def llm() -> FakeLLM:
    return FakeLLM(lambda *_: TRIP)


@pytest.fixture
async def client(db_url: str, llm: FakeLLM) -> AsyncIterator[httpx.AsyncClient]:
    engine = create_engine(db_url)
    app = FastAPI()
    app.state.sessionmaker = create_sessionmaker(engine)
    install_auth(app, authenticator())
    app.include_router(router)
    events = load_life_events(get_settings().life_events_dir)
    try:
        async with open_checkpointer_pool(db_url) as saver:
            app.state.planner = build_graph(AgentDeps(llm=llm, events=events), saver)
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://test", headers=bearer(token("alice"))
            ) as c:
                yield c
    finally:
        await engine.dispose()


async def runs(session: AsyncSession, run_id: str) -> AgentRun:
    session.expire_all()
    row = (
        await session.execute(select(AgentRun).where(AgentRun.id == uuid.UUID(run_id)))
    ).scalar_one()
    return row


async def test_question_then_plan_with_run_record_and_trace(
    client: httpx.AsyncClient, session: AsyncSession
) -> None:
    first = await client.post("/api/plan", json={"situation": "Leaving Japan on 2027-04-10."})
    assert first.status_code == 200
    body = first.json()
    run_id = body["run_id"]
    assert body["status"] == "needs_clarification" and body["plan"] is None
    assert body["question"]["field"] == "return_date"
    assert body["facts"] == {"departure_date": "2027-04-10"}
    assert body["usage"]["llm_calls"] == 1 and body["usage"]["tokens"] == 110

    row = await runs(session, run_id)
    assert row.status == "needs_clarification" and row.user_id == "alice"
    assert row.client == "web" and row.input == "Leaving Japan on 2027-04-10."
    assert row.tokens == 110 and len(row.steps) == 1

    done = await client.post(f"/api/plan/{run_id}/answer", json={"answer": "2027-05-20"})
    assert done.status_code == 200
    plan = done.json()["plan"]
    assert done.json()["status"] == "ready"
    assert plan["steps"][0]["id"] == "special_reentry_declaration"
    assert plan["steps"][0]["due_date"] == "2027-04-10"

    row = await runs(session, run_id)
    assert row.status == "ready" and row.latency_ms is not None and len(row.steps) == 2

    got = (await client.get(f"/api/plan/{run_id}")).json()
    assert got["status"] == "ready" and got["plan"]["events"][0]["event"] == "temporary_departure"
    segments = got["trace"]
    assert [s["segment"] for s in segments] == ["plan.start", "plan.answer"]
    start_names = [s["name"] for s in segments[0]["spans"]]
    assert start_names[:3] == ["plan.start", "node.extract_facts", "tool.llm.extract_facts"]
    answer_names = {s["name"] for s in segments[1]["spans"]}
    assert {
        "node.clarify",
        "node.build_steps",
        "tool.calc_deadlines",
        "node.respond",
    } <= answer_names
    # No personal text in span attributes.
    for segment in segments:
        for s in segment["spans"]:
            assert "2027-05-20" not in str(s["attributes"])
            assert "Leaving Japan" not in str(s["attributes"])


async def test_errors(client: httpx.AsyncClient, llm: FakeLLM, session: AsyncSession) -> None:
    unknown = await client.post(f"/api/plan/{uuid.uuid4()}/answer", json={"answer": "x"})
    assert unknown.status_code == 404
    assert unknown.headers["content-type"] == "application/problem+json"
    assert (await client.get(f"/api/plan/{uuid.uuid4()}")).status_code == 404
    assert (await client.post("/api/plan", json={"situation": "  "})).status_code == 422

    run_id = (await client.post("/api/plan", json={"situation": "Trip 2027-04-10"})).json()[
        "run_id"
    ]
    await client.post(f"/api/plan/{run_id}/answer", json={"answer": "2027-05-20"})
    again = await client.post(f"/api/plan/{run_id}/answer", json={"answer": "2027-05-21"})
    assert again.status_code == 409

    llm.fail = True
    situation = f"Trip 2027-04-10 ({uuid.uuid4()})"  # finds this run in the shared database
    down = await client.post("/api/plan", json={"situation": situation})
    assert down.status_code == 503 and down.json()["title"] == "LLM unavailable"
    row = (await session.execute(select(AgentRun).where(AgentRun.input == situation))).scalar_one()
    assert row.status == "failed" and row.user_id == "alice"
    assert row.steps[0]["error"] == "llm_unavailable"
    view = (await client.get(f"/api/plan/{row.id}")).json()
    assert view["status"] == "failed" and view["plan"] is None
    assert view["trace"][0]["spans"][0]["status"] == "error"


async def test_runs_belong_to_their_user(client: httpx.AsyncClient) -> None:
    run_id = (await client.post("/api/plan", json={"situation": "Trip 2027-04-10"})).json()[
        "run_id"
    ]
    bob = bearer(token("bob"))
    # Someone else's run looks unknown, so run ids cannot be probed.
    assert (await client.get(f"/api/plan/{run_id}", headers=bob)).status_code == 404
    other = await client.post(f"/api/plan/{run_id}/answer", json={"answer": "x"}, headers=bob)
    assert other.status_code == 404
    assert (await client.get(f"/api/plan/{run_id}")).status_code == 200


async def test_plan_needs_the_plan_scope(client: httpx.AsyncClient) -> None:
    read_only = bearer(token("alice", "read"))
    r = await client.post("/api/plan", json={"situation": "Trip"}, headers=read_only)
    assert r.status_code == 403

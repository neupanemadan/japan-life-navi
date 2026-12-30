"""`/api/life-events` endpoints, on the real rule files (no database needed)."""

from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from app.api.life_events import router
from app.auth.deps import Authenticator, install_auth
from app.deadlines.rules import load_life_events

DATA = Path(__file__).resolve().parents[3] / "data" / "life_events"


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    app = FastAPI()
    app.state.life_events = load_life_events(DATA)
    install_auth(app, Authenticator.disabled())  # auth is tested in test_auth_api.py
    app.include_router(router)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def test_list_events(client: httpx.AsyncClient) -> None:
    body = (await client.get("/api/life-events")).json()
    assert [e["event"] for e in body] == ["leaving_job", "new_job", "temporary_departure"]
    assert all(e["steps"] >= e["verified_steps"] >= 0 for e in body)
    ja = (await client.get("/api/life-events", params={"lang": "ja"})).json()
    assert ja[0]["title"] == "退職したとき"


async def test_event_detail(client: httpx.AsyncClient) -> None:
    body = (await client.get("/api/life-events/leaving_job")).json()
    first = body["items"][0]
    assert first["id"] == "isa_notification_contract_end"
    assert first["rule"] == "within 14 days after your last working day"
    assert first["applies_to_visa"] == ["work"]
    assert any(i["rule"] is None for i in body["items"])


async def test_unknown_event_is_problem_json(client: httpx.AsyncClient) -> None:
    for resp in (
        await client.get("/api/life-events/nope"),
        await client.post("/api/life-events/nope/deadlines", json={}),
    ):
        assert resp.status_code == 404
        assert resp.headers["content-type"] == "application/problem+json"
        assert resp.json()["title"] == "Unknown life event"


async def test_deadlines(client: httpx.AsyncClient) -> None:
    resp = await client.post(
        "/api/life-events/leaving_job/deadlines",
        json={
            "facts": {"visa_category": "work", "last_working_day": "2027-03-31"},
            "today": "2027-04-01",
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["today"] == "2027-04-01"
    isa = next(s for s in body["steps"] if s["id"] == "isa_notification_contract_end")
    assert isa["status"] == "due" and isa["due_date"] == "2027-04-14"
    assert isa["days_left"] == 13 and isa["title"].startswith("Notify Immigration")
    assert body["steps"][-1]["status"] == "no_deadline"
    assert body["disclaimer"]
    if any(not s["verified"] for s in body["steps"]):
        assert any("not been checked" in w for w in body["warnings"])


async def test_deadlines_warn_about_missing_facts(client: httpx.AsyncClient) -> None:
    body = (
        await client.post("/api/life-events/temporary_departure/deadlines", json={"lang": "ja"})
    ).json()
    assert {s["status"] for s in body["steps"]} == {"missing_fact"}
    assert any("計算できない" in w for w in body["warnings"])
    assert body["title"] == "一時的に出国するとき"
    new_job = (await client.post("/api/life-events/new_job/deadlines", json={})).json()
    assert any("statuses of residence" in w for w in new_job["warnings"])


async def test_bad_facts_are_rejected(client: httpx.AsyncClient) -> None:
    resp = await client.post(
        "/api/life-events/leaving_job/deadlines",
        json={"facts": {"last_working_day": "not a date"}},
    )
    assert resp.status_code == 422

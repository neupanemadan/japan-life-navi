"""Scopes, roles, rate limits and errors at the HTTP level (ADR-014), with test tokens."""

from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from app.api.admin import router as admin_router
from app.api.life_events import router as life_events_router
from app.auth.deps import Authenticator, install_auth
from app.auth.limits import LimiterUnavailableError, LimitExceededError
from app.config import Settings
from app.deadlines.rules import load_life_events
from app.main import create_app
from tests.auth import FakeJwks, authenticator, bearer, token

DATA = Path(__file__).resolve().parents[3] / "data" / "life_events"


class FakeLimiter:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, bool]] = []
        self.error: Exception | None = None

    async def check(self, subject: str, client_id: str, question: bool = False) -> None:
        self.calls.append((subject, client_id, question))
        if self.error:
            raise self.error


@pytest.fixture
def jwks() -> FakeJwks:
    return FakeJwks()


@pytest.fixture
def limiter() -> FakeLimiter:
    return FakeLimiter()


@pytest.fixture
async def client(jwks: FakeJwks, limiter: FakeLimiter) -> AsyncIterator[httpx.AsyncClient]:
    app = FastAPI()
    app.state.life_events = load_life_events(DATA)
    install_auth(app, authenticator(jwks), limiter)  # type: ignore[arg-type]
    app.include_router(life_events_router)
    app.include_router(admin_router)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def test_no_token_is_401_with_challenge(client: httpx.AsyncClient) -> None:
    r = await client.get("/api/life-events")
    assert r.status_code == 401
    assert r.headers["content-type"] == "application/problem+json"
    assert r.headers["www-authenticate"] == 'Bearer realm="japan-life-navi"'
    assert r.json()["title"] == "Login required"


@pytest.mark.parametrize("header", ["Basic dXNlcjpwYXNz", "Bearer ", "Bearer not-a-jwt", "x"])
async def test_bad_header_or_token_is_401(client: httpx.AsyncClient, header: str) -> None:
    r = await client.get("/api/life-events", headers={"Authorization": header})
    assert r.status_code == 401


async def test_expired_token_names_the_error(client: httpx.AsyncClient) -> None:
    r = await client.get("/api/life-events", headers=bearer(token(exp=1)))
    assert r.status_code == 401
    assert 'error="invalid_token"' in r.headers["www-authenticate"]


async def test_read_scope_is_enough_for_life_events(
    client: httpx.AsyncClient, limiter: FakeLimiter
) -> None:
    r = await client.get("/api/life-events", headers=bearer(token("alice", "read")))
    assert r.status_code == 200
    assert limiter.calls == [("alice", "jln-web", False)]


async def test_missing_scope_is_403(client: httpx.AsyncClient) -> None:
    r = await client.get("/api/life-events", headers=bearer(token(scope="plan")))
    assert r.status_code == 403
    challenge = r.headers["www-authenticate"]
    assert 'error="insufficient_scope"' in challenge and 'scope="read"' in challenge


async def test_admin_needs_scope_and_role(client: httpx.AsyncClient) -> None:
    no_role = await client.get("/api/admin/changes", headers=bearer(token(scope="read admin")))
    assert no_role.status_code == 403
    no_scope = await client.get("/api/admin/changes", headers=bearer(token(roles=("admin",))))
    assert no_scope.status_code == 403


async def test_rate_limited_is_429_with_retry_after(
    client: httpx.AsyncClient, limiter: FakeLimiter
) -> None:
    limiter.error = LimitExceededError("user", 7)
    r = await client.get("/api/life-events", headers=bearer(token()))
    assert r.status_code == 429 and r.headers["retry-after"] == "7"
    limiter.error = LimitExceededError("daily", 3600)
    r = await client.get("/api/life-events", headers=bearer(token()))
    assert r.json()["title"] == "Daily question limit reached"


async def test_limiter_down_fails_closed(client: httpx.AsyncClient, limiter: FakeLimiter) -> None:
    limiter.error = LimiterUnavailableError("redis down")
    r = await client.get("/api/life-events", headers=bearer(token()))
    assert r.status_code == 503


async def test_keys_unavailable_is_503(client: httpx.AsyncClient, jwks: FakeJwks) -> None:
    jwks.down = True
    r = await client.get("/api/life-events", headers=bearer(token()))
    assert r.status_code == 503 and r.json()["title"] == "Login unavailable"


async def test_disabled_auth_is_a_dev_user() -> None:
    app = FastAPI()
    app.state.life_events = load_life_events(DATA)
    install_auth(app, Authenticator.disabled())
    app.include_router(life_events_router)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        assert (await c.get("/api/life-events")).status_code == 200


def test_prod_refuses_to_start_without_auth() -> None:
    with pytest.raises(RuntimeError, match="AUTH_ENABLED"):
        create_app(Settings(app_env="prod", auth_enabled=False, log_json=False))


def test_blank_env_values_mean_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("OIDC_ISSUER", "OIDC_AUDIENCE", "OIDC_JWKS_URL", "DAILY_QUESTION_LIMIT"):
        monkeypatch.setenv(name, "")
    s = Settings(_env_file=None)
    assert s.oidc_issuer == "http://localhost:8180/realms/jln"
    assert s.oidc_audience == "japan-life-navi-api"
    assert s.jwks_url == "http://localhost:8180/realms/jln/protocol/openid-connect/certs"
    assert s.daily_question_limit == 50

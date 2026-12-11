import asyncio
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.api.health import Check
from app.config import Settings
from app.main import create_app


async def _ok() -> None:
    return None


async def _fail() -> None:
    raise ConnectionError("down")


async def _hang() -> None:
    await asyncio.sleep(10)


@pytest.fixture
def client() -> Iterator[TestClient]:
    app = create_app(Settings(app_env="test", log_json=False, ready_check_timeout_seconds=0.1))
    with TestClient(app) as test_client:
        yield test_client


def _use_checks(client: TestClient, checks: dict[str, Check]) -> None:
    """Replace the real DB/Redis checks created at startup with fakes."""
    client.app.state.ready_checks = checks  # type: ignore[attr-defined]


def test_health_returns_ok(client: TestClient) -> None:
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_ready_when_all_checks_pass(client: TestClient) -> None:
    _use_checks(client, {"database": _ok, "redis": _ok})
    resp = client.get("/ready")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ready", "checks": {"database": "ok", "redis": "ok"}}


@pytest.mark.parametrize("failing", [_fail, _hang], ids=["error", "timeout"])
def test_not_ready_when_a_check_fails_or_times_out(client: TestClient, failing: Check) -> None:
    _use_checks(client, {"database": _ok, "redis": failing})
    resp = client.get("/ready")
    assert resp.status_code == 503
    assert resp.json() == {"status": "not_ready", "checks": {"database": "ok", "redis": "error"}}

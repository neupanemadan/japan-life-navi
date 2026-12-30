"""MCP server parts without a database: token adapter, host rules, auth switched off."""

from pathlib import Path
from types import SimpleNamespace

from mcp import Client

from app.config import Settings
from app.deadlines.rules import load_life_events
from app.mcp_server.auth import McpTokenVerifier
from app.mcp_server.server import build_mcp_server, resource_url, transport_security
from tests.auth import FakeJwks, token, verifier

DATA = Path(__file__).resolve().parents[3] / "data" / "life_events"


async def test_token_adapter_maps_claims() -> None:
    adapter = McpTokenVerifier(SimpleNamespace(token_verifier=verifier()))
    tok = token("maintainer", "read plan admin", ("admin",))
    at = await adapter.verify_token(tok)
    assert at is not None
    assert at.subject == "maintainer" and at.client_id == "jln-web"
    assert at.scopes == ["admin", "plan", "read"] and at.claims == {"roles": ["admin"]}
    assert at.expires_at is not None and at.token == tok


async def test_token_adapter_refuses_bad_tokens_and_missing_keys() -> None:
    assert (
        await McpTokenVerifier(SimpleNamespace(token_verifier=verifier())).verify_token(
            token(exp=1)
        )
        is None
    )
    down = FakeJwks()
    down.down = True
    adapter = McpTokenVerifier(SimpleNamespace(token_verifier=verifier(down)))
    assert await adapter.verify_token(token()) is None


def test_public_host_is_allowed() -> None:
    settings = Settings(public_base_url="https://abc.trycloudflare.com/", _env_file=None)
    assert resource_url(settings) == "https://abc.trycloudflare.com/mcp"
    sec = transport_security(settings)
    assert "abc.trycloudflare.com" in sec.allowed_hosts and "localhost:*" in sec.allowed_hosts
    assert "https://abc.trycloudflare.com" in sec.allowed_origins


async def test_without_auth_tools_run_as_the_dev_user() -> None:
    settings = Settings(auth_enabled=False, _env_file=None)
    state = SimpleNamespace(settings=settings, life_events=load_life_events(DATA), limiter=None)
    mcp = build_mcp_server(state, settings)
    async with Client(mcp, raise_exceptions=True) as client:
        names = {t.name for t in (await client.list_tools()).tools}
        r = await client.call_tool("get_checklist", {"event": "temporary_departure"})
    assert names == {
        "search_official_info",
        "ask",
        "get_checklist",
        "get_source",
        "plan_my_situation",
        "answer_plan_question",
    }
    assert not r.is_error and r.structured_content is not None
    assert r.structured_content["event"] == "temporary_departure"

"""Login for MCP: the SDK checks the bearer token with our verifier (ADR-014, ADR-015).

The SDK answers a missing or invalid token with 401 and
`WWW-Authenticate: Bearer resource_metadata=".../.well-known/oauth-protected-resource/mcp"`,
so MCP clients can find the authorization server. Each tool then checks its own scope and the
rate limits, and reports a refusal as a coded tool error the model can read.
"""

from typing import Any

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken

from app.auth.deps import DEV_PRINCIPAL
from app.auth.limits import LimiterUnavailableError, LimitExceededError, RateLimiter
from app.auth.tokens import InvalidTokenError, JwksUnavailableError, Principal, TokenVerifier
from app.mcp_server.audit import CodedToolError
from app.observability.logging import get_logger

log = get_logger(__name__)


class McpTokenVerifier:
    """Adapts our JWT verifier to the SDK's `TokenVerifier` protocol.

    The verifier is read from `state.token_verifier` on each call, because it is built at
    startup (it needs the HTTP client) while the MCP server is built with the app."""

    def __init__(self, state: Any) -> None:
        self._state = state

    async def verify_token(self, token: str) -> AccessToken | None:
        verifier: TokenVerifier = self._state.token_verifier
        try:
            p = await verifier.verify(token)
        except InvalidTokenError as exc:
            log.info("mcp_token_rejected", reason=str(exc))
            return None
        except JwksUnavailableError as exc:
            # The SDK has no 503 here; refusing the token is the safe answer.
            log.error("mcp_jwks_unavailable", error=str(exc))
            return None
        return AccessToken(
            token=token,
            client_id=p.client_id,
            scopes=sorted(p.scopes),
            expires_at=p.expires_at,
            subject=p.subject,
            claims={"roles": sorted(p.roles)},
        )


def current_principal(auth_enabled: bool) -> Principal:
    token = get_access_token()
    if token is None:
        if auth_enabled:  # cannot happen behind the SDK's auth middleware
            raise CodedToolError("forbidden", "Login required.")
        return DEV_PRINCIPAL
    roles = (token.claims or {}).get("roles") or []
    return Principal(
        subject=token.subject or "unknown",
        client_id=token.client_id,
        scopes=frozenset(token.scopes),
        roles=frozenset(str(r) for r in roles),
        expires_at=token.expires_at,
    )


async def authorize(state: Any, scope: str, question: bool = False) -> Principal:
    """The caller, if the token has `scope` and is within the limits; else a CodedToolError."""
    principal = current_principal(state.settings.auth_enabled)
    if scope not in principal.scopes:
        raise CodedToolError(
            "forbidden", f"This tool needs the {scope!r} scope. Sign in again and allow it."
        )
    limiter: RateLimiter | None = getattr(state, "limiter", None)
    if limiter is not None:
        try:
            await limiter.check(principal.subject, principal.client_id, question)
        except LimitExceededError as exc:
            wait = f"Try again in {exc.retry_after} seconds."
            if exc.kind == "daily":
                message = f"The daily question limit was reached. {wait}"
                raise CodedToolError("daily_limit", message) from exc
            raise CodedToolError("rate_limited", f"The rate limit was reached. {wait}") from exc
        except LimiterUnavailableError as exc:
            log.error("rate_limiter_unavailable", error=str(exc))
            raise CodedToolError("busy", "The service is busy. Please try again later.") from exc
    return principal

"""FastAPI dependencies: who is calling, with which scopes, within which limits (ADR-014).

    Principal = Annotated[Principal, Depends(RequireScope("read"))]

Errors are RFC 9457 problem+json with RFC 6750 `WWW-Authenticate` headers:
- 401 no token, or an invalid one (`error="invalid_token"`);
- 403 the token lacks the scope (`error="insufficient_scope"`, `scope="..."`);
- 429 a rate limit or the daily cap (`Retry-After`);
- 503 the issuer's keys or the rate limiter cannot be reached.
"""

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.auth.limits import LimiterUnavailableError, LimitExceededError, RateLimiter
from app.auth.tokens import InvalidTokenError, JwksUnavailableError, Principal, TokenVerifier
from app.observability.logging import get_logger

log = get_logger(__name__)

REALM = "japan-life-navi"
SCOPES = ("read", "plan", "admin")
DEV_PRINCIPAL = Principal("dev", "dev", frozenset(SCOPES), frozenset({"admin"}))
LIMIT_TITLES = {
    "user": "Too many requests",
    "client": "Too many requests from this app",
    "daily": "Daily question limit reached",
}


class ProblemError(Exception):
    def __init__(
        self, status: int, title: str, detail: str, headers: dict[str, str] | None = None
    ) -> None:
        super().__init__(detail)
        self.status, self.title, self.detail = status, title, detail
        self.headers = headers or {}


def _bearer(
    error: str | None = None, description: str | None = None, scope: str | None = None
) -> dict[str, str]:
    parts = [f'realm="{REALM}"']
    if error:
        parts.append(f'error="{error}"')
    if description:
        parts.append(f'error_description="{description}"')
    if scope:
        parts.append(f'scope="{scope}"')
    return {"WWW-Authenticate": "Bearer " + ", ".join(parts)}


class Authenticator:
    """Turns an Authorization header into a Principal. `verifier=None` means auth is off."""

    def __init__(self, verifier: TokenVerifier | None) -> None:
        self._verifier = verifier

    @classmethod
    def disabled(cls) -> "Authenticator":
        return cls(None)

    async def authenticate(self, authorization: str | None) -> Principal:
        if self._verifier is None:
            return DEV_PRINCIPAL
        scheme, _, token = (authorization or "").partition(" ")
        if scheme.lower() != "bearer" or not token.strip():
            raise ProblemError(401, "Login required", "Send a Bearer access token.", _bearer())
        try:
            return await self._verifier.verify(token.strip())
        except InvalidTokenError as exc:
            raise ProblemError(
                401, "Invalid token", str(exc), _bearer("invalid_token", str(exc))
            ) from exc
        except JwksUnavailableError as exc:
            log.error("auth_jwks_unavailable", error=str(exc))
            raise ProblemError(503, "Login unavailable", "Tokens cannot be checked now.") from exc


class RequireScope:
    """Dependency: a valid token with `scope`, within the rate limits.

    `question=True` also counts the request against the daily question cap."""

    def __init__(self, scope: str, question: bool = False) -> None:
        assert scope in SCOPES  # noqa: S101 - programming error, not input
        self.scope = scope
        self.question = question

    async def __call__(self, request: Request) -> Principal:
        auth: Authenticator = request.app.state.auth
        principal = await auth.authenticate(request.headers.get("authorization"))
        allowed = self.scope in principal.scopes
        if self.scope == "admin":
            allowed = allowed and "admin" in principal.roles
        if not allowed:
            raise ProblemError(
                403,
                "Insufficient scope",
                f"This needs the {self.scope!r} scope.",
                _bearer("insufficient_scope", scope=self.scope),
            )
        limiter: RateLimiter | None = getattr(request.app.state, "limiter", None)
        if limiter is not None:
            try:
                await limiter.check(principal.subject, principal.client_id, self.question)
            except LimitExceededError as exc:
                raise ProblemError(
                    429,
                    LIMIT_TITLES[exc.kind],
                    f"Try again in {exc.retry_after} seconds.",
                    {"Retry-After": str(exc.retry_after)},
                ) from exc
            except LimiterUnavailableError as exc:
                log.error("rate_limiter_unavailable", error=str(exc))
                raise ProblemError(503, "Service unavailable", "Please try again later.") from exc
        return principal


async def problem_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ProblemError)  # noqa: S101 - registered for this type only
    return JSONResponse(
        {"type": "about:blank", "title": exc.title, "status": exc.status, "detail": exc.detail},
        status_code=exc.status,
        headers=exc.headers,
        media_type="application/problem+json",
    )


def install_auth(app: FastAPI, auth: Authenticator, limiter: RateLimiter | None = None) -> None:
    app.state.auth = auth
    app.state.limiter = limiter
    app.add_exception_handler(ProblemError, problem_handler)

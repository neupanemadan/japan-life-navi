"""Tool errors with a code, and one `audit_log` row per MCP tool call (plan §12, ADR-015).

A tool error reaches the model as text, `[code] message`, so it can react to it (wait, sign
in again, ask the user). Unexpected exceptions never show their text: the SDK reports them
as a generic error and the details stay in the server log.

The audit row keeps who called which tool, the result code and the time taken. The
arguments are hashed (HMAC-SHA256 with `AUDIT_HASH_KEY` when set), never stored: they can
hold a person's situation and dates.
"""

import functools
import hashlib
import hmac
import json
import time
from collections.abc import Awaitable, Callable
from typing import Any, Literal, ParamSpec, TypeVar

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.mcpserver.exceptions import ToolError

from app.db.models import AuditLog
from app.observability.logging import get_logger

log = get_logger(__name__)

ErrorCode = Literal[
    "forbidden",  # the token lacks the tool's scope
    "rate_limited",  # per-user or per-client rate limit
    "daily_limit",  # daily question cap
    "busy",  # the rate limiter is unavailable
    "unavailable",  # the LLM is unavailable
    "not_found",  # unknown event, page or run
    "not_waiting",  # the run is not waiting for an answer
]
AuditStatus = ErrorCode | Literal["ok", "invalid", "error"]

P = ParamSpec("P")
R = TypeVar("R")


class CodedToolError(ToolError):
    """A tool error the model can act on: `[code] message`."""

    def __init__(self, code: ErrorCode, message: str) -> None:
        super().__init__(f"[{code}] {message}")
        self.code: ErrorCode = code


def args_hash(arguments: dict[str, Any], key: str = "") -> str:
    data = json.dumps(arguments, sort_keys=True, ensure_ascii=False, default=str).encode()
    if key:
        return hmac.new(key.encode(), data, hashlib.sha256).hexdigest()
    return hashlib.sha256(data).hexdigest()


async def record(
    state: Any, tool: str, arguments: dict[str, Any], status: AuditStatus, latency_ms: int
) -> None:
    """Write the audit row. A failure is logged and never breaks the tool call."""
    token = get_access_token()
    row = AuditLog(
        user_id=token.subject if token else None,
        client_id=token.client_id if token else None,
        tool=tool,
        args_hash=args_hash(arguments, state.settings.audit_hash_key),
        status=status,
        latency_ms=latency_ms,
    )
    try:
        async with state.sessionmaker() as session:
            session.add(row)
            await session.commit()
    except Exception as exc:  # the audit log must not take the tool down
        log.error("audit_write_failed", tool=tool, error=str(exc))


def audited(state: Any) -> Callable[[Callable[P, Awaitable[R]]], Callable[P, Awaitable[R]]]:
    """Decorator for a tool function: records one audit row per call.

    `functools.wraps` keeps the signature, so the SDK still builds the tool's schemas from
    the original function. The SDK calls tools with keyword arguments only."""

    def decorate(fn: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]:
        @functools.wraps(fn)
        async def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
            started = time.monotonic()
            status: AuditStatus = "ok"
            try:
                return await fn(*args, **kwargs)
            except CodedToolError as exc:
                status = exc.code
                raise
            except ToolError:
                status = "invalid"
                raise
            except Exception:
                status = "error"
                raise
            finally:
                ms = round((time.monotonic() - started) * 1000)
                await record(state, fn.__name__, dict(kwargs), status, ms)

        return wrapper

    return decorate

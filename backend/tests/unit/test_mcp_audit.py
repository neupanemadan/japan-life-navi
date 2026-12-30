"""Audit rows and coded tool errors for MCP calls (Day 21)."""

import hashlib
import inspect
from types import SimpleNamespace
from typing import Any

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from app.config import Settings
from app.mcp_server.audit import CodedToolError, args_hash, audited


class Recorder:
    """A sessionmaker stand-in that keeps the rows it was given."""

    def __init__(self, fail: bool = False) -> None:
        self.rows: list[Any] = []
        self.fail = fail

    def __call__(self) -> "Recorder":
        return self

    async def __aenter__(self) -> "Recorder":
        if self.fail:
            raise ConnectionError("database down")
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    def add(self, row: Any) -> None:
        self.rows.append(row)

    async def commit(self) -> None:
        return None


def state(key: str = "", fail: bool = False) -> SimpleNamespace:
    settings = Settings(audit_hash_key=key, _env_file=None)
    return SimpleNamespace(settings=settings, sessionmaker=Recorder(fail))


def test_hash_is_stable_and_keyed() -> None:
    a = args_hash({"situation": "Leaving on 2027-01-31", "lang": None})
    b = args_hash({"lang": None, "situation": "Leaving on 2027-01-31"})
    assert a == b and len(a) == 64
    plain = hashlib.sha256(b'{"lang": null, "situation": "Leaving on 2027-01-31"}').hexdigest()
    assert a == plain
    keyed = args_hash({"situation": "Leaving on 2027-01-31", "lang": None}, key="secret")
    assert keyed != a and len(keyed) == 64


def test_coded_error_reads_as_code_and_message() -> None:
    err = CodedToolError("rate_limited", "Try again in 5 seconds.")
    assert isinstance(err, ToolError)
    assert str(err) == "[rate_limited] Try again in 5 seconds." and err.code == "rate_limited"


async def test_decorator_keeps_the_signature_and_records_each_call() -> None:
    s = state(key="k")

    @audited(s)
    async def lookup(event: str, lang: str = "en") -> str:
        """Docs."""
        if event == "missing":
            raise CodedToolError("not_found", "No such event.")
        if event == "bad":
            raise ToolError("plain")
        if event == "crash":
            raise RuntimeError("secret detail")
        return event

    assert list(inspect.signature(lookup).parameters) == ["event", "lang"]
    assert lookup.__name__ == "lookup" and lookup.__doc__ == "Docs."

    assert await lookup(event="new_job") == "new_job"
    for event, exc in [("missing", CodedToolError), ("bad", ToolError), ("crash", RuntimeError)]:
        with pytest.raises(exc):
            await lookup(event=event)
    rows = s.sessionmaker.rows
    assert [r.status for r in rows] == ["ok", "not_found", "invalid", "error"]
    assert all(r.tool == "lookup" and r.user_id is None for r in rows)
    assert rows[0].args_hash == args_hash({"event": "new_job"}, key="k")
    assert "new_job" not in rows[0].args_hash


async def test_a_failed_audit_write_does_not_break_the_tool() -> None:
    @audited(state(fail=True))
    async def ping() -> str:
        return "pong"

    assert await ping() == "pong"

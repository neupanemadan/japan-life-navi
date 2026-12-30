"""Run traces from OpenTelemetry spans (ADR-013)."""

import pytest
from langgraph.errors import GraphInterrupt

from app.observability.tracing import run_trace, span


def test_spans_are_collected_with_parents_and_attributes() -> None:
    with span("outside"):
        pass  # not part of any run
    with run_trace("plan.start", run_id="r1") as trace:
        with span("node.a", step="x") as current:
            current.set_attribute("found", 2)
            with span("tool.b"):
                pass
        with span("node.c"):
            pass
    names = [s["name"] for s in trace.spans]
    assert names == ["plan.start", "node.a", "tool.b", "node.c"]
    by_name = {s["name"]: s for s in trace.spans}
    assert by_name["plan.start"]["parent"] is None
    assert by_name["plan.start"]["attributes"] == {"run_id": "r1"}
    assert by_name["node.a"]["parent"] == by_name["plan.start"]["id"]
    assert by_name["tool.b"]["parent"] == by_name["node.a"]["id"]
    assert by_name["node.a"]["attributes"] == {"step": "x", "found": 2}
    assert all(s["status"] == "ok" and s["duration_ms"] >= 0 for s in trace.spans)
    assert trace.spans[0]["start_ms"] == 0 and trace.seconds > 0


def test_errors_and_pauses() -> None:
    with pytest.raises(ValueError), run_trace("plan.start") as trace, span("node.x"):
        raise ValueError("boom")
    assert [s["status"] for s in trace.spans] == ["error", "error"]
    assert trace.spans[1]["attributes"] == {"error": "ValueError"}

    with pytest.raises(GraphInterrupt), run_trace("plan.start") as paused, span("node.clarify"):
        raise GraphInterrupt(())
    clarify = paused.spans[1]
    assert clarify["status"] == "ok" and clarify["attributes"] == {"paused": True}

"""Traces for planner runs: OpenTelemetry spans, collected per run (ADR-013).

Every graph node and tool call opens a span. `run_trace()` collects the spans of one run
segment (a start, or one answer) in memory and returns them as plain dicts, which are stored
in `agent_runs.steps` and shown by `GET /api/plan/{run_id}`. No tracing service is needed;
an OTLP exporter can be added to the same provider later (AWS, Day 28+).

Span attributes never hold the person's text: only names, counts, ids and timings.
"""

import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.sdk.trace import ReadableSpan, Span, SpanProcessor, TracerProvider
from opentelemetry.trace import Status, StatusCode
from opentelemetry.util.types import AttributeValue

SpanDict = dict[str, Any]


class RunCollector(SpanProcessor):
    """Keeps finished spans of the traces that are being collected, by trace id."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._traces: dict[int, list[ReadableSpan]] = {}

    def begin(self, trace_id: int) -> None:
        with self._lock:
            self._traces[trace_id] = []

    def finish(self, trace_id: int) -> list[ReadableSpan]:
        with self._lock:
            return self._traces.pop(trace_id, [])

    def on_start(self, span: Span, parent_context: Context | None = None) -> None:
        return None

    def on_end(self, span: ReadableSpan) -> None:
        if span.context is None:
            return
        with self._lock:
            spans = self._traces.get(span.context.trace_id)
            if spans is not None:
                spans.append(span)

    def shutdown(self) -> None:
        return None

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return True


COLLECTOR = RunCollector()
PROVIDER = TracerProvider()
PROVIDER.add_span_processor(COLLECTOR)
TRACER = PROVIDER.get_tracer("japan-life-navi.agent")


@dataclass
class RunTrace:
    name: str
    spans: list[SpanDict] = field(default_factory=list)
    seconds: float = 0.0


def _as_dict(span: ReadableSpan, origin: int, ids: dict[int, int]) -> SpanDict:
    start = span.start_time or origin
    end = span.end_time or start
    parent = span.parent.span_id if span.parent else None
    return {
        "id": ids[span.context.span_id] if span.context else 0,
        "parent": ids.get(parent) if parent else None,
        "name": span.name,
        "start_ms": round((start - origin) / 1e6, 1),
        "duration_ms": round((end - start) / 1e6, 1),
        "status": "error" if span.status.status_code == StatusCode.ERROR else "ok",
        "attributes": dict(span.attributes or {}),
    }


@contextmanager
def run_trace(name: str, **attributes: AttributeValue) -> Iterator[RunTrace]:
    """Collect every span opened inside the block; `RunTrace.spans` is filled on exit."""
    result = RunTrace(name)
    started = time.monotonic()
    root = TRACER.start_span(name, attributes=attributes)
    trace_id = root.get_span_context().trace_id
    COLLECTOR.begin(trace_id)
    try:
        with trace.use_span(
            root, end_on_exit=False, record_exception=False, set_status_on_exception=False
        ):
            yield result
    except Exception as exc:
        root.set_status(Status(StatusCode.ERROR, type(exc).__name__))
        root.set_attribute("error", type(exc).__name__)
        raise
    finally:
        root.end()
        spans = sorted(COLLECTOR.finish(trace_id), key=lambda s: s.start_time or 0)
        origin = (spans[0].start_time or 0) if spans else 0
        ids = {s.context.span_id: i + 1 for i, s in enumerate(spans) if s.context}
        result.spans = [_as_dict(s, origin, ids) for s in spans]
        result.seconds = time.monotonic() - started


@contextmanager
def span(name: str, **attributes: AttributeValue) -> Iterator[trace.Span]:
    """A child span. Exceptions are marked as errors, except LangGraph's interrupt."""
    with TRACER.start_as_current_span(
        name, attributes=attributes, record_exception=False, set_status_on_exception=False
    ) as current:
        try:
            yield current
        except Exception as exc:
            if type(exc).__name__ != "GraphInterrupt":
                current.set_status(Status(StatusCode.ERROR, type(exc).__name__))
                current.set_attribute("error", type(exc).__name__)
            else:
                current.set_attribute("paused", True)
            raise

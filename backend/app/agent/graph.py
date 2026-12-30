"""The planner graph (docs/PROJECT_PLAN.md §10; ADR-011, ADR-012).

    START -> extract_facts -> clarify (repeat while a critical fact is missing)
          -> select_events -> build_steps -> enrich -> verify -> respond -> END

Only `extract_facts` calls the LLM. Everything after it is code: events from the facts,
steps from reviewed rules, dates from the calculator, sources from the index, verification
by fixed checks, and the timeline text.

A run is a LangGraph thread (`run_id`). `clarify` pauses the run with `interrupt()`; the
checkpointer saves it, so `resume_run()` works later, from another process.

Limits per run: tool calls, agent time (not time spent waiting for answers) and LLM cost.
When a limit is reached, the remaining optional work (searching for sources) is skipped
with a warning; the plan is always finished.
"""

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Literal, Protocol

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command, interrupt
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.clarify import Question, question_for, read_answer
from app.agent.enrich import apply_freshness, cited_documents, related_sources, rule_sources
from app.agent.extract import extract_facts
from app.agent.plan import Plan, PlanEvent, PlanStep, build_plan, plan_step, verify_step
from app.agent.state import (
    SituationState,
    implied_situations,
    missing_facts,
    next_question_field,
)
from app.config import Settings
from app.crawl.freshness import ensure_fresh
from app.deadlines.calculator import calculate, today_tokyo
from app.deadlines.rules import LifeEvent
from app.index.embeddings import Embedder, EmbeddingError
from app.llm.client import LLM
from app.observability.logging import get_logger
from app.observability.tracing import span
from app.search.rewrite import Lang, detect_lang

log = get_logger(__name__)

Graph = CompiledStateGraph[SituationState, None, SituationState, SituationState]
Update = dict[str, Any]

FRESHNESS_SECONDS = 5.0  # at most this long for re-checking cited pages

WARNINGS: dict[str, dict[str, str]] = {
    "missing": {
        "en": "Some dates or details are still missing, so some steps may have no due date.",
        "ja": "必要な日付や情報が不足しているため、期限を計算できない手続きがあります。",
    },
    "dropped": {
        "en": "Some details could not be confirmed from your message and were asked again "
        "or left out.",
        "ja": "メッセージから確認できなかった情報は、改めて質問するか除外しました。",
    },
    "no_events": {
        "en": "We could not tell which procedures apply, so there is no plan yet.",
        "ja": "どの手続きが必要か判断できなかったため、計画を作成できませんでした。",
    },
    "no_search": {
        "en": "Official pages could not be searched, so steps show only their rule's source.",
        "ja": "公式ページを検索できなかったため、規則の情報源のみ表示しています。",
    },
    "tools": {
        "en": "The tool-call limit was reached; some steps were not searched for sources.",
        "ja": "ツール呼び出しの上限に達したため、一部の手続きは情報源を検索していません。",
    },
    "time": {
        "en": "The time limit was reached; some steps were not searched for sources.",
        "ja": "時間の上限に達したため、一部の手続きは情報源を検索していません。",
    },
    "cost": {
        "en": "The cost limit was reached; some steps were not searched for sources.",
        "ja": "費用の上限に達したため、一部の手続きは情報源を検索していません。",
    },
    "freshness": {
        "en": "Official pages could not be re-checked just now; their last check is shown.",
        "ja": "公式ページを今すぐ再確認できなかったため、前回の確認日時を表示しています。",
    },
}


def warn(state: SituationState, key: str, extra: list[str] | None = None) -> list[str]:
    """`state.warnings` (plus `extra`) with the warning `key` added once."""
    current = list(state.warnings if extra is None else extra)
    text = WARNINGS[key][state.lang]
    return current if text in current else [*current, text]


@dataclass(frozen=True)
class Limits:
    max_tool_calls: int = 12
    max_seconds: float = 60.0
    max_cost_usd: float = 0.05
    cost_per_1k_tokens: float = 0.0

    @classmethod
    def from_settings(cls, settings: Settings) -> "Limits":
        return cls(
            max_tool_calls=settings.agent_max_tool_calls,
            max_seconds=settings.agent_max_seconds,
            max_cost_usd=settings.agent_max_cost_usd,
            cost_per_1k_tokens=settings.llm_cost_per_1k_tokens,
        )


@dataclass(frozen=True)
class AgentDeps:
    llm: LLM
    events: dict[str, LifeEvent]
    sessionmaker: async_sessionmaker[AsyncSession] | None = None  # None: no source search
    embedder: Embedder | None = None
    freshness_ctx: dict[str, Any] | None = None  # None: no live re-check of cited pages
    limits: Limits = field(default_factory=Limits)


class RunNotFoundError(LookupError):
    pass


class RunNotWaitingError(RuntimeError):
    """The run is not waiting for an answer."""


class RunResult(BaseModel):
    run_id: str
    status: Literal["needs_clarification", "ready"]
    question: Question | None = None
    plan: Plan | None = None
    state: SituationState


class Node(Protocol):
    """A graph node; the parameter must be called `state` for LangGraph's type hints."""

    def __call__(self, state: SituationState) -> Awaitable[Update]: ...


def timed(name: str, node: Callable[[SituationState, float], Awaitable[Update]]) -> Node:
    """Traces the node as a span and adds its run time to `state.seconds`."""

    async def run(state: SituationState) -> Update:
        started = time.monotonic()
        with span(f"node.{name}"):
            update = await node(state, started)
        update["seconds"] = state.seconds + time.monotonic() - started
        return update

    return run


def build_graph(deps: AgentDeps, checkpointer: BaseCheckpointSaver[Any]) -> Graph:
    limits = deps.limits

    def elapsed(state: SituationState, started: float) -> float:
        return state.seconds + time.monotonic() - started

    async def extract_node(state: SituationState, started: float) -> Update:
        with span("tool.llm.extract_facts", model=deps.llm.model) as current:
            result = await extract_facts(deps.llm, state.input_text, state.today)
            tokens = result.usage.prompt_tokens + result.usage.output_tokens
            current.set_attribute("tokens", tokens)
            current.set_attribute("situations", len(result.situations))
            current.set_attribute("dropped", len(result.dropped))
        warnings = warn(state, "dropped") if result.dropped else list(state.warnings)
        return {
            "facts": result.facts,
            "situations": result.situations,
            "missing": missing_facts(result.situations, result.facts),
            "llm_calls": state.llm_calls + 1,
            "tokens": state.tokens + tokens,
            "cost_usd": state.cost_usd + tokens / 1000 * limits.cost_per_1k_tokens,
            "warnings": warnings,
        }

    def clarify_node(state: SituationState) -> Update:
        name = next_question_field(state)
        if name is None:  # routed here only when there is something to ask
            return {}
        tries = state.asked.count(name)
        question = question_for(name, state.lang, retry=tries > 0)
        with span("node.clarify", field=name, retry=tries > 0) as current:
            # Pauses the run here. On resume the node runs again from the top and
            # interrupt() returns the answer.
            answer = interrupt(question.model_dump())
            reading = read_answer(name, str(answer), state.today)
            current.set_attribute("understood", reading.value is not None)
            current.set_attribute("dont_know", reading.dont_know)
        unanswered = list(state.unanswered)
        facts, situations = state.facts, list(state.situations)
        if reading.value is not None:
            if name == "situations":
                situations = list(reading.value)  # type: ignore[arg-type]
            else:
                facts = facts.model_copy(update={name: reading.value})
        elif reading.dont_know or tries + 1 >= 2:
            unanswered.append(name)
        return {
            "facts": facts,
            "situations": situations,
            "asked": [*state.asked, name],
            "unanswered": unanswered,
            "missing": missing_facts(situations, facts),
        }

    async def select_events_node(state: SituationState, started: float) -> Update:
        wanted = implied_situations(state.situations, state.facts)
        ordered = [e for e in wanted if e in deps.events]
        warnings = list(state.warnings)
        if state.missing:
            warnings = warn(state, "missing", warnings)
        if not ordered:
            warnings = warn(state, "no_events", warnings)
        return {"events": ordered, "warnings": warnings}

    async def build_steps_node(state: SituationState, started: float) -> Update:
        steps: list[PlanStep] = []
        tool_calls = state.tool_calls
        for name in state.events:
            with span("tool.get_checklist", event=name) as current:
                event = deps.events[name]
                current.set_attribute("steps", len(event.steps))
            with span("tool.calc_deadlines", event=name) as current:
                dues = calculate(event, state.facts, state.today, state.lang)
                current.set_attribute("dated", sum(d.due_date is not None for d in dues))
            tool_calls += 2
            by_id = {s.id: s for s in event.steps}
            steps.extend(plan_step(event, by_id[d.id], d, state.lang) for d in dues)
        return {"steps": steps, "tool_calls": tool_calls}

    async def enrich_node(state: SituationState, started: float) -> Update:
        steps = list(state.steps)
        warnings = list(state.warnings)
        tool_calls = state.tool_calls
        if deps.sessionmaker is None or deps.embedder is None:
            return {"warnings": warn(state, "no_search", warnings)}
        async with deps.sessionmaker() as session:
            with span("lookup.rule_sources") as current:
                found = await rule_sources(session, (s.url for st in steps for s in st.sources))
                current.set_attribute("found", len(found))
            steps = [
                st.model_copy(update={"sources": [found.get(s.url, s) for s in st.sources]})
                for st in steps
            ]
            # Dated steps first: they matter most if the limits cut the search short.
            order = sorted(
                range(len(steps)), key=lambda i: (steps[i].due_date is None, steps[i].due_date)
            )
            reserve = 1 if deps.freshness_ctx is not None else 0  # keep one call for re-check
            for i in order:
                stop = None
                if tool_calls + 1 + reserve > limits.max_tool_calls:
                    stop = "tools"
                elif elapsed(state, started) >= limits.max_seconds - FRESHNESS_SECONDS:
                    stop = "time"
                elif state.cost_usd >= limits.max_cost_usd:
                    stop = "cost"
                if stop:
                    warnings = warn(state, stop, warnings)
                    with span("limit", kind=stop, step=steps[i].id):
                        pass
                    break
                tool_calls += 1  # tool: search_official_info
                try:
                    with span("tool.search_official_info", step=steps[i].id) as current:
                        related = await related_sources(session, deps.embedder, steps[i])
                        current.set_attribute("related", len(related))
                except EmbeddingError:
                    log.warning("agent_search_failed", step=steps[i].id)
                    warnings = warn(state, "no_search", warnings)
                    break
                steps[i] = steps[i].model_copy(update={"sources": steps[i].sources + related})
        ids = cited_documents(steps)
        if deps.freshness_ctx is not None and ids:
            tool_calls += 1  # tool: ensure_fresh
            remaining = limits.max_seconds - elapsed(state, started)
            try:
                with span("tool.ensure_fresh", documents=len(ids)) as current:
                    results = await asyncio.wait_for(
                        ensure_fresh(deps.freshness_ctx, ids),
                        timeout=max(1.0, min(FRESHNESS_SECONDS, remaining)),
                    )
                    current.set_attribute("changed", sum(r.changed for r in results.values()))
                steps = apply_freshness(steps, results)
            except Exception:  # a failed re-check must not stop the plan
                log.warning("agent_freshness_failed", exc_info=True)
                warnings = warn(state, "freshness", warnings)
        return {"steps": steps, "tool_calls": tool_calls, "warnings": warnings}

    async def verify_node(state: SituationState, started: float) -> Update:
        return {"steps": [verify_step(s) for s in state.steps]}

    async def respond_node(state: SituationState, started: float) -> Update:
        events = [PlanEvent(event=e, title=deps.events[e].title(state.lang)) for e in state.events]
        plan = build_plan(state.lang, state.today, events, state.steps, state.warnings)
        log.info(
            "agent_plan",
            events=state.events,
            steps=len(plan.steps),
            verified=plan.verified_steps,
            llm_calls=state.llm_calls,
            tool_calls=state.tool_calls,
            questions=len(state.asked),
            seconds=round(state.seconds + time.monotonic() - started, 2),
        )
        return {"output": plan}

    def route(state: SituationState) -> Literal["clarify", "select_events"]:
        return "clarify" if next_question_field(state) is not None else "select_events"

    graph = StateGraph(SituationState)
    graph.add_node("extract_facts", timed("extract_facts", extract_node))
    graph.add_node("clarify", clarify_node)
    graph.add_node("select_events", timed("select_events", select_events_node))
    graph.add_node("build_steps", timed("build_steps", build_steps_node))
    graph.add_node("enrich", timed("enrich", enrich_node))
    graph.add_node("verify", timed("verify", verify_node))
    graph.add_node("respond", timed("respond", respond_node))
    graph.add_edge(START, "extract_facts")
    graph.add_conditional_edges("extract_facts", route, ["clarify", "select_events"])
    graph.add_conditional_edges("clarify", route, ["clarify", "select_events"])
    graph.add_edge("select_events", "build_steps")
    graph.add_edge("build_steps", "enrich")
    graph.add_edge("enrich", "verify")
    graph.add_edge("verify", "respond")
    graph.add_edge("respond", END)
    return graph.compile(checkpointer=checkpointer)


def _config(run_id: str) -> Any:
    return {"configurable": {"thread_id": run_id}}


async def current_run(graph: Graph, run_id: str) -> RunResult:
    snapshot = await graph.aget_state(_config(run_id))
    if not snapshot.values:
        raise RunNotFoundError(run_id)
    state = SituationState.model_validate(snapshot.values)
    if snapshot.interrupts:
        question = Question.model_validate(snapshot.interrupts[0].value)
        return RunResult(
            run_id=run_id, status="needs_clarification", question=question, state=state
        )
    return RunResult(run_id=run_id, status="ready", plan=state.output, state=state)


async def start_run(
    graph: Graph,
    run_id: str,
    text: str,
    today: date | None = None,
    lang: Lang | None = None,
) -> RunResult:
    """Start a run; `lang` defaults to the situation's language. Raises LLMError if the LLM
    fails while reading the situation."""
    state = SituationState(
        input_text=text, lang=lang or detect_lang(text), today=today or today_tokyo()
    )
    await graph.ainvoke(state, _config(run_id))
    return await current_run(graph, run_id)


async def resume_run(graph: Graph, run_id: str, answer: str) -> RunResult:
    """Answer the run's question and continue."""
    current = await current_run(graph, run_id)
    if current.status != "needs_clarification":
        raise RunNotWaitingError(run_id)
    await graph.ainvoke(Command(resume=answer), _config(run_id))
    return await current_run(graph, run_id)

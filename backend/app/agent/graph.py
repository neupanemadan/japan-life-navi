"""The planner graph, part 1: extract facts, then ask for what is missing (ADR-011).

    START -> extract_facts -> clarify (repeat while a critical fact is missing) -> END

Day 17 replaces END with select_events -> build_steps -> enrich -> verify -> respond.

A run is a LangGraph thread (`run_id`). `clarify` pauses the run with `interrupt()`; the
checkpointer saves it, so `resume()` works later, from another process.
"""

from datetime import date
from typing import Any, Literal

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command, interrupt
from pydantic import BaseModel

from app.agent.clarify import Question, question_for, read_answer
from app.agent.extract import extract_facts
from app.agent.state import SituationState, missing_facts, next_question_field
from app.deadlines.calculator import today_tokyo
from app.llm.client import LLM
from app.search.rewrite import detect_lang

Graph = CompiledStateGraph[SituationState, None, SituationState, SituationState]

WARN_MISSING: dict[str, str] = {
    "en": "Some dates or details are still missing, so some steps may have no due date.",
    "ja": "必要な日付や情報が不足しているため、期限を計算できない手続きがあります。",
}
WARN_DROPPED: dict[str, str] = {
    "en": "Some details could not be confirmed from your message and were asked again or left out.",
    "ja": "メッセージから確認できなかった情報は、改めて質問するか除外しました。",
}


class RunNotFoundError(LookupError):
    pass


class RunNotWaitingError(RuntimeError):
    """The run is not waiting for an answer."""


class RunResult(BaseModel):
    run_id: str
    status: Literal["needs_clarification", "ready"]
    question: Question | None = None
    state: SituationState


def build_graph(llm: LLM, checkpointer: BaseCheckpointSaver[Any]) -> Graph:
    async def extract_node(state: SituationState) -> dict[str, Any]:
        result = await extract_facts(llm, state.input_text, state.today)
        warnings = list(state.warnings)
        if result.dropped:
            warnings.append(WARN_DROPPED[state.lang])
        return {
            "facts": result.facts,
            "situations": result.situations,
            "missing": missing_facts(result.situations, result.facts),
            "llm_calls": state.llm_calls + 1,
            "tokens": state.tokens + result.usage.prompt_tokens + result.usage.output_tokens,
            "warnings": warnings,
        }

    def clarify_node(state: SituationState) -> dict[str, Any]:
        field = next_question_field(state)
        if field is None:  # routed here only when there is something to ask
            return {}
        tries = state.asked.count(field)
        question = question_for(field, state.lang, retry=tries > 0)
        # Pauses the run here. On resume the node runs again from the top and
        # interrupt() returns the answer.
        answer = interrupt(question.model_dump())
        reading = read_answer(field, str(answer), state.today)
        asked = [*state.asked, field]
        unanswered = list(state.unanswered)
        facts, situations = state.facts, list(state.situations)
        if reading.value is not None:
            if field == "situations":
                situations = list(reading.value)  # type: ignore[arg-type]
            else:
                facts = facts.model_copy(update={field: reading.value})
        elif reading.dont_know or tries + 1 >= 2:
            unanswered.append(field)
        missing = missing_facts(situations, facts)
        update: dict[str, Any] = {
            "facts": facts,
            "situations": situations,
            "asked": asked,
            "unanswered": unanswered,
            "missing": missing,
        }
        return update

    def finish_node(state: SituationState) -> dict[str, Any]:
        if state.missing and WARN_MISSING[state.lang] not in state.warnings:
            return {"warnings": [*state.warnings, WARN_MISSING[state.lang]]}
        return {}

    def route(state: SituationState) -> Literal["clarify", "finish"]:
        return "clarify" if next_question_field(state) is not None else "finish"

    graph = StateGraph(SituationState)
    graph.add_node("extract_facts", extract_node)
    graph.add_node("clarify", clarify_node)
    graph.add_node("finish", finish_node)
    graph.add_edge(START, "extract_facts")
    graph.add_conditional_edges("extract_facts", route, ["clarify", "finish"])
    graph.add_conditional_edges("clarify", route, ["clarify", "finish"])
    graph.add_edge("finish", END)
    return graph.compile(checkpointer=checkpointer)


def _config(run_id: str) -> Any:
    return {"configurable": {"thread_id": run_id}}


async def _result(graph: Graph, run_id: str) -> RunResult:
    snapshot = await graph.aget_state(_config(run_id))
    if not snapshot.values:
        raise RunNotFoundError(run_id)
    state = SituationState.model_validate(snapshot.values)
    if snapshot.interrupts:
        question = Question.model_validate(snapshot.interrupts[0].value)
        return RunResult(
            run_id=run_id, status="needs_clarification", question=question, state=state
        )
    return RunResult(run_id=run_id, status="ready", state=state)


async def start_run(graph: Graph, run_id: str, text: str, today: date | None = None) -> RunResult:
    """Start a run. Raises LLMError if the LLM fails while reading the situation."""
    state = SituationState(input_text=text, lang=detect_lang(text), today=today or today_tokyo())
    await graph.ainvoke(state, _config(run_id))
    return await _result(graph, run_id)


async def resume_run(graph: Graph, run_id: str, answer: str) -> RunResult:
    """Answer the run's question and continue."""
    current = await _result(graph, run_id)
    if current.status != "needs_clarification":
        raise RunNotWaitingError(run_id)
    await graph.ainvoke(Command(resume=answer), _config(run_id))
    return await _result(graph, run_id)

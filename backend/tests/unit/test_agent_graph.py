"""The planner graph with a fake LLM and an in-memory checkpointer (ADR-011)."""

import logging
from datetime import date

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from app.agent.checkpoint import ALLOWED_TYPES, psycopg_url, serializer
from app.agent.extract import ExtractedFacts
from app.agent.graph import (
    WARNINGS,
    AgentDeps,
    Graph,
    Limits,
    RunNotFoundError,
    RunNotWaitingError,
    build_graph,
    resume_run,
    start_run,
)
from app.agent.state import MAX_QUESTIONS
from app.config import get_settings
from app.deadlines.rules import load_life_events
from app.llm.client import LLMError
from tests.fakes import FakeLLM

TODAY = date(2027, 3, 1)


EVENTS = load_life_events(get_settings().life_events_dir)


def graph_for(extracted: ExtractedFacts, limits: Limits | None = None) -> tuple[Graph, FakeLLM]:
    llm = FakeLLM(lambda system, user, schema: extracted)
    deps = AgentDeps(llm=llm, events=EVENTS, limits=limits or Limits())
    return build_graph(deps, InMemorySaver(serde=serializer())), llm


async def test_missing_return_date_is_asked_then_resumed(caplog: pytest.LogCaptureFixture) -> None:
    """Day 16 Done when: missing return date -> clarification question -> resume works."""
    caplog.set_level(logging.WARNING)
    graph, llm = graph_for(
        ExtractedFacts(situations=["temporary_departure"], departure_date="2027-04-10")
    )
    text = "I leave Japan on 2027-04-10 to visit my family."
    first = await start_run(graph, "run-1", text, today=TODAY)
    assert first.status == "needs_clarification"
    assert first.question is not None and first.question.field == "return_date"
    assert first.question.text == "On what date do you plan to come back to Japan?"
    assert first.state.facts.departure_date == date(2027, 4, 10)
    assert first.state.llm_calls == 1 and first.state.tokens == 110

    done = await resume_run(graph, "run-1", "I'll be back on 20 May 2027")
    assert done.status == "ready" and done.question is None
    assert done.state.facts.return_date == date(2027, 5, 20)
    assert done.state.missing == [] and done.state.asked == ["return_date"]
    assert WARNINGS["missing"]["en"] not in done.state.warnings
    assert done.plan is not None and done.plan.events[0].event == "temporary_departure"
    assert len(llm.calls) == 1  # answers are read in code, not by the LLM
    assert "unregistered type" not in caplog.text  # state types are on the allowlist


async def test_nothing_missing_needs_no_question() -> None:
    graph, _ = graph_for(
        ExtractedFacts(situations=["new_job"], visa_category="work", new_job_start="2027-04-01")
    )
    result = await start_run(graph, "r", "Work visa, new job from 2027-04-01.", today=TODAY)
    assert result.status == "ready" and result.state.asked == []


async def test_asks_situation_then_facts_in_japanese() -> None:
    graph, _ = graph_for(ExtractedFacts())
    first = await start_run(graph, "r", "手続きについて教えてください。", today=TODAY)
    assert first.state.lang == "ja"
    assert first.question is not None and first.question.field == "situations"
    assert first.question.text.startswith("次のどれに")
    second = await resume_run(graph, "r", "1")
    assert second.state.situations == ["leaving_job"]
    assert second.question is not None and second.question.field == "visa_category"
    third = await resume_run(graph, "r", "技術・人文知識・国際業務")
    assert third.question is not None and third.question.field == "last_working_day"
    done = await resume_run(graph, "r", "2027年3月31日")
    assert done.status == "ready"
    assert done.state.facts.visa_category == "work"
    assert done.state.facts.last_working_day == date(2027, 3, 31)


async def test_unreadable_answer_is_asked_again_then_left_with_a_warning() -> None:
    graph, _ = graph_for(ExtractedFacts(situations=["new_job"], visa_category="work"))
    first = await start_run(graph, "r", "Work visa, starting a new job soon.", today=TODAY)
    assert first.question is not None and not first.question.retry
    second = await resume_run(graph, "r", "after the holidays")
    assert second.question is not None and second.question.field == "new_job_start"
    assert second.question.retry and "2027-05-01" in second.question.text
    done = await resume_run(graph, "r", "not sure, sometime later")
    assert done.status == "ready"
    assert done.state.unanswered == ["new_job_start"]
    assert done.state.missing == ["new_job_start"]
    assert any("still missing" in w for w in done.state.warnings)


async def test_dont_know_moves_on_and_questions_are_capped() -> None:
    graph, _ = graph_for(
        ExtractedFacts(situations=["leaving_job", "new_job", "temporary_departure"])
    )
    text = "I quit my job, start a new job later, and travel abroad in between."
    result = await start_run(graph, "r", text, today=TODAY)
    asked = 0
    while result.status == "needs_clarification":
        asked += 1
        result = await resume_run(graph, "r", "don't know")
    assert asked == MAX_QUESTIONS
    assert len(result.state.unanswered) == MAX_QUESTIONS
    assert result.state.missing  # five facts were needed, four asked


async def test_invented_date_is_dropped_and_asked() -> None:
    graph, _ = graph_for(
        ExtractedFacts(
            situations=["temporary_departure"],
            departure_date="2027-04-10",
            return_date="2027-05-10",  # the person never wrote it
        )
    )
    result = await start_run(graph, "r", "Leaving Japan 2027-04-10 for a month.", today=TODAY)
    assert result.question is not None and result.question.field == "return_date"
    assert any("could not be confirmed" in w for w in result.state.warnings)


async def test_run_errors() -> None:
    graph, llm = graph_for(
        ExtractedFacts(situations=["new_job"], visa_category="work", new_job_start="2027-04-01")
    )
    with pytest.raises(RunNotFoundError):
        await resume_run(graph, "missing", "x")
    await start_run(graph, "done", "Work visa, new job 2027-04-01", today=TODAY)
    with pytest.raises(RunNotWaitingError):
        await resume_run(graph, "done", "x")
    llm.fail = True
    with pytest.raises(LLMError):
        await start_run(graph, "broken", "anything", today=TODAY)


def test_checkpoint_helpers() -> None:
    assert psycopg_url("postgresql+asyncpg://u:p@h:5432/d") == "postgresql://u:p@h:5432/d"
    assert ("app.agent.state", "SituationFacts") in ALLOWED_TYPES

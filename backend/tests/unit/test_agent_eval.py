"""Agent evaluation scoring and the sample scenarios (ADR-013)."""

from datetime import date
from pathlib import Path

from app.agent.extract import ExtractedFacts
from app.agent.graph import AgentDeps
from app.config import get_settings
from app.deadlines.rules import load_life_events
from app.evaluation.agent import (
    Scenario,
    agent_markdown,
    evaluate_agent,
    read_scenarios,
    write_agent_results,
)
from tests.fakes import FakeLLM

SAMPLE = Path(__file__).resolve().parents[3] / "eval" / "scenarios.sample.jsonl"
EVENTS = load_life_events(get_settings().life_events_dir)


def scenario(**kw: object) -> Scenario:
    base: dict[str, object] = {
        "id": "t",
        "situation": "I'm leaving Japan on 2027-02-15 for a trip.",
        "today": "2027-01-20",
        "answers": {"return_date": "2027-03-01"},
        "expected": {
            "questions": ["return_date"],
            "events": ["temporary_departure"],
            "dates": {"special_reentry_declaration": "2027-02-15"},
            "absent": ["isa_notification_contract_end"],
        },
    }
    return Scenario.model_validate({**base, **kw})


def deps(extracted: ExtractedFacts) -> AgentDeps:
    return AgentDeps(llm=FakeLLM(lambda *_: extracted), events=EVENTS)


def test_sample_scenarios_are_valid() -> None:
    scenarios = read_scenarios(SAMPLE)
    assert [s.id for s in scenarios] == [f"s{i:02d}" for i in range(1, 11)]
    assert all(set(s.expected.events) <= set(EVENTS) for s in scenarios)


async def test_a_correct_run_scores_full_marks(tmp_path: Path) -> None:
    good = deps(ExtractedFacts(situations=["temporary_departure"], departure_date="2027-02-15"))
    summary = await evaluate_agent(good, None, [scenario()])
    r = summary.results[0]
    assert r.task_success and r.completed and r.clarification_correct and r.events_correct
    assert r.asked == ["return_date"] and r.step_recall == 1.0 and r.deadline_exact == 1.0
    assert r.citation_valid is None and r.llm_calls == 1 and r.tool_calls == 2
    assert summary.task_success == 1.0 and summary.deadline_exact == 1.0
    md, js = write_agent_results(tmp_path, "agent-test", summary, {"corpus": "none"})
    assert "| Task success | 100% |" in md.read_text() and js.exists()


async def test_wrong_runs_are_scored_down() -> None:
    # The model misses the departure date: one extra question, answered "don't know".
    bad = deps(ExtractedFacts(situations=["temporary_departure"]))
    summary = await evaluate_agent(bad, None, [scenario()])
    r = summary.results[0]
    assert not r.task_success and not r.clarification_correct
    assert r.asked == ["departure_date", "return_date"]
    assert r.deadline_exact == 0.0 and r.wrong_dates == {"special_reentry_declaration": None}
    text = agent_markdown(summary, {})
    assert "questions differ" in text and "special_reentry_declaration: got None" in text

    wrong_event = deps(
        ExtractedFacts(
            situations=["leaving_job"], visa_category="work", last_working_day="2027-02-15"
        )
    )
    result = (await evaluate_agent(wrong_event, None, [scenario()])).results[0]
    assert not result.events_correct and result.step_recall < 1.0
    assert "not expected: isa_notification_contract_end" in result.missing_steps


async def test_llm_failure_is_recorded() -> None:
    broken = deps(ExtractedFacts())
    broken.llm.fail = True  # type: ignore[attr-defined]
    summary = await evaluate_agent(broken, None, [scenario()])
    r = summary.results[0]
    assert not r.completed and r.error is not None and r.error.startswith("LLM")
    assert summary.completed == 0.0 and summary.deadline_exact == 0.0


def test_scenario_dates_parse() -> None:
    assert scenario().expected.dates == {"special_reentry_declaration": date(2027, 2, 15)}

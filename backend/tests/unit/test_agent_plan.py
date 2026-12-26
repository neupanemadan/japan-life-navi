"""Plan building, verification and rendering; planner nodes without search (ADR-012)."""

from datetime import UTC, date, datetime, timedelta

from langgraph.checkpoint.memory import InMemorySaver

from app.agent.checkpoint import serializer
from app.agent.enrich import apply_freshness, cited_documents, stored_status
from app.agent.extract import ExtractedFacts
from app.agent.graph import WARNINGS, AgentDeps, build_graph, start_run
from app.agent.plan import (
    REASONS,
    PlanEvent,
    PlanSource,
    PlanStep,
    build_plan,
    render,
    timeline_order,
    verify_step,
)
from app.config import get_settings
from app.crawl.freshness import Freshness
from app.deadlines.rules import load_life_events
from tests.fakes import FakeLLM

TODAY = date(2027, 1, 20)
EVENTS = load_life_events(get_settings().life_events_dir)
RULE = PlanSource(url="https://www.isa.go.jp/a.html", kind="rule", document_id=1)


def step(**kw: object) -> PlanStep:
    base: dict[str, object] = {
        "event": "leaving_job",
        "id": "s",
        "title": "Step",
        "title_ja": "手続き",
        "date_status": "due",
        "due_date": date(2027, 2, 14),
        "rule_reviewed": True,
        "sources": [RULE],
    }
    return PlanStep.model_validate({**base, **kw})


def test_verified_needs_review_source_date_and_unchanged_page() -> None:
    assert verify_step(step()).status == "verified"
    checks = {
        "rule_not_reviewed": step(rule_reviewed=False),
        "no_official_source": step(sources=[]),
        "date_missing": step(date_status="missing_fact", due_date=None),
        "source_changed": step(sources=[RULE.model_copy(update={"changed": True})]),
        "condition_unknown": step(condition_unknown=True),
    }
    for reason, s in checks.items():
        checked = verify_step(s)
        assert checked.status == "unverified" and reason in checked.reasons, reason
    related_changed = step(
        sources=[RULE, PlanSource(url="https://x.go.jp", kind="related", changed=True)]
    )
    assert verify_step(related_changed).status == "verified"
    assert verify_step(step(date_status="no_deadline", due_date=None)).status == "verified"


def test_timeline_order_and_plan_warning() -> None:
    late, early, none = (
        step(id="late", due_date=date(2027, 3, 1)),
        step(id="early"),
        step(id="none", due_date=None, date_status="no_deadline"),
    )
    assert [s.id for s in timeline_order([none, late, early])] == ["early", "late", "none"]
    steps = [verify_step(early), verify_step(step(id="b", rule_reviewed=False))]
    plan = build_plan("ja", TODAY, [PlanEvent(event="leaving_job", title="退職")], steps, ["w"])
    assert plan.verified_steps == 1
    assert plan.warnings == ["w", "2件中1件の手続きは未確認です。担当窓口で確認してください。"]
    assert plan.disclaimer.startswith("公式情報")
    text = render(plan)
    assert "✓ 2027-02-14  Step" in text and REASONS["ja"]["rule_not_reviewed"] in text
    assert text.splitlines()[0] == "退職"


def test_render_english_sources_and_missing_dates() -> None:
    source = RULE.model_copy(update={"title": "所属機関", "page_updated_at": date(2025, 4, 1)})
    s = verify_step(
        step(
            sources=[source],
            date_status="missing_fact",
            due_date=None,
            rule="within 14 days",
            office="Immigration",
        )
    )
    text = render(build_plan("en", TODAY, [], [s], []))
    assert "? date unknown  Step" in text
    assert "[rule] 所属機関 (2025-04-01, not_crawled)" in text
    assert "within 14 days" in text and "Immigration" in text
    assert text.splitlines()[0] == "Plan"


def test_stored_status_and_freshness_results() -> None:
    now = datetime(2027, 1, 20, 12, tzinfo=UTC)
    assert stored_status(None, now) == "unverified"
    assert stored_status(now - timedelta(hours=1), now) == "fresh"
    assert stored_status(now - timedelta(days=2), now) == "unverified"
    related = PlanSource(url="https://x.go.jp", kind="related", document_id=2)
    steps = [step(sources=[RULE, related]), step(id="t", sources=[RULE])]
    assert cited_documents(steps) == [1, 2]
    fresh = {1: Freshness(1, "refreshed", now, changed=True)}
    out = apply_freshness(steps, fresh)
    assert out[0].sources[0].status == "refreshed" and out[0].sources[0].changed
    assert out[0].sources[0].last_checked_at == now
    assert out[0].sources[1].status == "not_crawled"  # no result for document 2


async def test_plan_without_search_uses_rules_and_dates() -> None:
    """§1.4 example without an index: dated steps from the rules, all unverified drafts."""
    llm = FakeLLM(
        lambda *_: ExtractedFacts(
            situations=["leaving_job", "new_job"],
            visa_category="work",
            last_working_day="2027-01-31",
            new_job_start="2027-03-01",
        )
    )
    graph = build_graph(AgentDeps(llm=llm, events=EVENTS), InMemorySaver(serde=serializer()))
    text = "Work visa. I leave my company on 31 Jan 2027 and start a new job on 1 Mar 2027."
    result = await start_run(graph, "r", text, today=TODAY)
    plan = result.plan
    assert result.status == "ready" and plan is not None
    assert [e.event for e in plan.events] == ["leaving_job", "new_job"]
    dates = {s.id: s.due_date for s in plan.steps}
    assert dates["isa_notification_contract_end"] == date(2027, 2, 14)
    assert dates["isa_notification_new_contract"] == date(2027, 3, 15)
    assert plan.steps[0].id == "isa_notification_contract_end"
    assert plan.verified_steps == 0  # the draft rules are not reviewed yet (#30)
    assert all("rule_not_reviewed" in s.reasons for s in plan.steps)
    assert WARNINGS["no_search"]["en"] in plan.warnings
    assert result.state.llm_calls == 1 and result.state.tool_calls == 4
    assert result.state.seconds > 0


async def test_events_from_facts_and_no_events() -> None:
    llm = FakeLLM(lambda *_: ExtractedFacts(departure_date="2027-02-10"))
    graph = build_graph(AgentDeps(llm=llm, events=EVENTS), InMemorySaver(serde=serializer()))
    first = await start_run(graph, "a", "Flying out 2027-02-10.", today=TODAY)
    # No situation named: asked which applies first.
    assert first.question is not None and first.question.field == "situations"

    none = FakeLLM(lambda *_: ExtractedFacts())
    graph = build_graph(AgentDeps(llm=none, events=EVENTS), InMemorySaver(serde=serializer()))
    from app.agent.graph import resume_run

    await start_run(graph, "b", "hello", today=TODAY)
    done = await resume_run(graph, "b", "don't know")
    assert done.plan is not None and done.plan.steps == [] and done.plan.events == []
    assert WARNINGS["no_events"]["en"] in done.plan.warnings


async def test_departure_fact_adds_the_event() -> None:
    llm = FakeLLM(
        lambda *_: ExtractedFacts(
            situations=["leaving_job"],
            visa_category="work",
            last_working_day="2027-01-31",
            departure_date="2027-02-10",
        )
    )
    graph = build_graph(AgentDeps(llm=llm, events=EVENTS), InMemorySaver(serde=serializer()))
    text = "Work visa, last day 2027-01-31, flying out 2027-02-10."
    result = await start_run(graph, "c", text, today=TODAY)
    # temporary_departure is added from the departure date, so the return date is asked.
    assert result.state.events == [] and result.question is not None
    assert result.question.field == "return_date"

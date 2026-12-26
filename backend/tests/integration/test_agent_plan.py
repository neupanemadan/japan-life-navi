"""Day 17 Done when: the §1.4 example yields a verified, dated, cited plan (ADR-012).

Runs on the sample corpus with reviewed test rules that point at sample pages. The real
draft rules stay unverified until Madan reviews them (#30).
"""

from datetime import date
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.checkpoint import serializer
from app.agent.extract import ExtractedFacts
from app.agent.graph import WARNINGS, AgentDeps, Limits, build_graph, resume_run, start_run
from app.crawl.storage import LocalStorage
from app.deadlines.rules import load_life_events
from app.index.indexer import index_pending
from tests.corpus import BASE, load_corpus
from tests.fakes import FakeEmbedder, FakeLLM

TODAY = date(2027, 1, 20)
EXAMPLE = (
    "I leave my company on 31 Jan 2027, go to Nepal for 2 months, and start a new job on 1 Mar."
)
RULES = {
    "leaving_job": f"""
event: leaving_job
title_en: Leaving a job
title_ja: 退職したとき
steps:
  - id: isa_notification_contract_end
    title_en: Notify Immigration that your contract ended
    title_ja: 所属機関に関する届出（契約の終了）
    applies_if: {{visa_category: [work]}}
    deadline: {{from: last_working_day, plus_days: 14}}
    source_url: {BASE}immigration_notification.html
    verified: true
  - id: national_pension_switch
    title_en: Switch to the National Pension
    title_ja: 国民年金への切替
    deadline: {{from: last_working_day, plus_days: 14}}
    source_url: {BASE}pension_kanji_dates.html
    verified: true
""",
    "new_job": f"""
event: new_job
title_en: Starting a new job
title_ja: 新しい仕事を始めたとき
steps:
  - id: isa_notification_new_contract
    title_en: Notify Immigration of the new contract
    title_ja: 所属機関に関する届出（新たな契約の締結）
    applies_if: {{visa_category: [work]}}
    deadline: {{from: new_job_start, plus_days: 14}}
    source_url: {BASE}immigration_notification.html
    verified: true
""",
    "temporary_departure": f"""
event: temporary_departure
title_en: Leaving Japan for a while
title_ja: 一時的に出国するとき
steps:
  - id: special_reentry_declaration
    title_en: Declare a special re-entry when you leave
    title_ja: みなし再入国許可
    deadline: {{from: departure_date}}
    source_url: {BASE}renewal.pdf
    verified: true
""",
}


@pytest.fixture
async def index(session: AsyncSession, tmp_path: Path) -> AsyncSession:
    storage = LocalStorage(tmp_path / "raw")
    await load_corpus(session, storage)
    await index_pending(session, storage, FakeEmbedder())
    return session


@pytest.fixture
def rules(tmp_path: Path) -> Path:
    folder = tmp_path / "rules"
    folder.mkdir()
    for name, text in RULES.items():
        (folder / f"{name}.yaml").write_text(text, encoding="utf-8")
    return folder


def llm() -> FakeLLM:
    # What the model reads from the example: dates it can quote, no departure or return date.
    return FakeLLM(
        lambda *_: ExtractedFacts(
            situations=["leaving_job", "temporary_departure", "new_job"],
            last_working_day="2027-01-31",
            new_job_start="2027-03-01",
        )
    )


def deps(index: AsyncSession, rules: Path, **kw: object) -> AgentDeps:
    bind = index.bind
    return AgentDeps(
        llm=llm(),
        events=load_life_events(rules),
        sessionmaker=async_sessionmaker(bind, expire_on_commit=False),
        embedder=FakeEmbedder(),
        **kw,  # type: ignore[arg-type]
    )


async def run_example(graph_deps: AgentDeps) -> object:
    graph = build_graph(graph_deps, InMemorySaver(serde=serializer()))
    result = await start_run(graph, "example", EXAMPLE, today=TODAY)
    answers = {
        "visa_category": "Engineer/Specialist in Humanities/International Services",
        "departure_date": "2027-02-05",
        "return_date": "2027-04-05",
    }
    while result.status == "needs_clarification":
        assert result.question is not None
        result = await resume_run(graph, "example", answers[result.question.field])
    return result


async def test_example_yields_verified_dated_cited_plan(index: AsyncSession, rules: Path) -> None:
    result = await run_example(deps(index, rules))
    assert result.state.asked == ["visa_category", "departure_date", "return_date"]  # type: ignore[attr-defined]
    plan = result.plan  # type: ignore[attr-defined]
    assert plan is not None
    assert [e.event for e in plan.events] == ["leaving_job", "new_job", "temporary_departure"]
    by_id = {s.id: s for s in plan.steps}
    assert [s.id for s in plan.steps] == [
        "special_reentry_declaration",  # 5 Feb, at departure
        "isa_notification_contract_end",  # 14 Feb
        "national_pension_switch",  # 14 Feb
        "isa_notification_new_contract",  # 15 Mar
    ]
    assert by_id["isa_notification_contract_end"].due_date == date(2027, 2, 14)
    assert by_id["isa_notification_new_contract"].due_date == date(2027, 3, 15)
    assert by_id["special_reentry_declaration"].due_date == date(2027, 2, 5)

    assert plan.verified_steps == 4
    for s in plan.steps:
        assert s.status == "verified" and s.reasons == []
        rule = s.sources[0]
        assert rule.kind == "rule" and rule.document_id is not None and rule.title
    isa = by_id["isa_notification_contract_end"].sources[0]
    assert isa.title == "所属（契約）機関に関する届出"
    assert isa.page_updated_at == date(2025, 4, 1)
    pension = by_id["national_pension_switch"]
    assert all(s.agency == "ISA" for s in pension.sources)
    assert all(s.kind == "related" and s.chunk_id for s in pension.sources[1:])
    assert result.state.tool_calls <= 12  # type: ignore[attr-defined]
    assert result.state.llm_calls == 1  # type: ignore[attr-defined]


async def test_tool_limit_skips_search_with_a_warning(index: AsyncSession, rules: Path) -> None:
    result = await run_example(deps(index, rules, limits=Limits(max_tool_calls=7)))
    plan = result.plan  # type: ignore[attr-defined]
    assert result.state.tool_calls == 7  # type: ignore[attr-defined]
    assert WARNINGS["tools"]["en"] in plan.warnings
    assert plan.verified_steps == 4  # rule sources do not need search


async def test_time_and_cost_limits(index: AsyncSession, rules: Path) -> None:
    timed_out = await run_example(deps(index, rules, limits=Limits(max_seconds=1.0)))
    assert WARNINGS["time"]["en"] in timed_out.plan.warnings  # type: ignore[attr-defined]
    costly = await run_example(
        deps(index, rules, limits=Limits(max_cost_usd=0.0001, cost_per_1k_tokens=1.0))
    )
    assert WARNINGS["cost"]["en"] in costly.plan.warnings  # type: ignore[attr-defined]
    assert costly.state.cost_usd > 0.1  # type: ignore[attr-defined]


async def test_failed_recheck_keeps_the_plan(index: AsyncSession, rules: Path) -> None:
    result = await run_example(deps(index, rules, freshness_ctx={}))  # unusable context
    plan = result.plan  # type: ignore[attr-defined]
    assert WARNINGS["freshness"]["en"] in plan.warnings
    assert len(plan.steps) == 4

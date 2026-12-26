"""The agent evaluation on the sample corpus, with citations checked (ADR-013)."""

from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.extract import ExtractedFacts
from app.agent.graph import AgentDeps
from app.crawl.storage import LocalStorage
from app.evaluation.agent import Scenario, evaluate_agent
from app.index.indexer import index_pending
from tests.corpus import load_corpus
from tests.fakes import FakeEmbedder, FakeLLM
from tests.integration.test_agent_plan import RULES

SCENARIO = Scenario.model_validate(
    {
        "id": "e1",
        "situation": "Work visa. I leave my company on 2027-01-31.",
        "today": "2027-01-20",
        "expected": {
            "events": ["leaving_job"],
            "dates": {
                "isa_notification_contract_end": "2027-02-14",
                "national_pension_switch": "2027-02-14",
            },
        },
    }
)


async def test_eval_scores_citations(session: AsyncSession, tmp_path: Path) -> None:
    storage = LocalStorage(tmp_path / "raw")
    await load_corpus(session, storage)
    await index_pending(session, storage, FakeEmbedder())
    rules = tmp_path / "rules"
    rules.mkdir()
    (rules / "leaving_job.yaml").write_text(RULES["leaving_job"], encoding="utf-8")
    from app.deadlines.rules import load_life_events

    deps = AgentDeps(
        llm=FakeLLM(
            lambda *_: ExtractedFacts(
                situations=["leaving_job"], visa_category="work", last_working_day="2027-01-31"
            )
        ),
        events=load_life_events(rules),
        sessionmaker=async_sessionmaker(session.bind, expire_on_commit=False),
        embedder=FakeEmbedder(),
    )
    summary = await evaluate_agent(deps, session, [SCENARIO])
    r = summary.results[0]
    assert r.task_success and r.citation_valid == 1.0
    assert r.verified_steps == 2 and r.tool_calls > 2

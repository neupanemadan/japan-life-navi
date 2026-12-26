"""A paused run survives a restart: Postgres checkpointer (ADR-011)."""

import uuid
from datetime import date

from app.agent.checkpoint import open_checkpointer
from app.agent.extract import ExtractedFacts
from app.agent.graph import AgentDeps, build_graph, resume_run, start_run
from app.config import get_settings
from app.deadlines.rules import load_life_events
from tests.fakes import FakeLLM

TODAY = date(2027, 3, 1)


async def test_resume_after_restart(db_url: str) -> None:
    llm = FakeLLM(
        lambda system, user, schema: ExtractedFacts(
            situations=["temporary_departure"], departure_date="2027-04-10"
        )
    )
    deps = AgentDeps(llm=llm, events=load_life_events(get_settings().life_events_dir))
    run_id = str(uuid.uuid4())

    # First "process": start the run; it pauses at the return-date question.
    async with open_checkpointer(db_url) as saver:
        first = await start_run(
            build_graph(deps, saver), run_id, "Leaving Japan on 2027-04-10.", today=TODAY
        )
    assert first.status == "needs_clarification"
    assert first.question is not None and first.question.field == "return_date"

    # Second "process": new connection and graph, same run id.
    async with open_checkpointer(db_url) as saver:
        done = await resume_run(build_graph(deps, saver), run_id, "2027-05-20")
    assert done.status == "ready"
    assert done.state.facts.departure_date == date(2027, 4, 10)
    assert done.state.facts.return_date == date(2027, 5, 20)
    assert len(llm.calls) == 1
    assert done.plan is not None
    assert done.plan.steps[0].id == "special_reentry_declaration"

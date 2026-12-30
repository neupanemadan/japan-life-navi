"""Start and continue planner runs, for both `/api/plan` and the MCP planner tools.

Each call runs one segment of the graph inside a trace and records it in `agent_runs`
(ADR-013). Failures are reported as exceptions; the caller turns them into an HTTP problem
or an MCP tool error.
"""

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.graph import (
    Graph,
    RunNotFoundError,
    RunNotWaitingError,
    RunResult,
    resume_run,
    start_run,
)
from app.agent.runs import create_run, get_run, record_segment
from app.db.models import AgentRun
from app.llm.client import LLMError
from app.observability.logging import get_logger
from app.observability.tracing import RunTrace, run_trace
from app.search.rewrite import Lang

log = get_logger(__name__)


class PlannerUnavailableError(Exception):
    """The LLM failed while reading the situation or an answer."""


class UnknownRunError(Exception):
    """No such run, or it belongs to someone else."""


class NotWaitingError(Exception):
    """The run is not waiting for an answer."""

    def __init__(self, run_id: uuid.UUID, status: str) -> None:
        super().__init__(f"Run {run_id} is {status}.")
        self.status = status


async def own_run(session: AsyncSession, run_id: uuid.UUID, user_id: str) -> AgentRun | None:
    """The run, if it belongs to `user_id`. Someone else's run is reported as unknown,
    so run ids cannot be probed."""
    run = await get_run(session, run_id)
    if run is None or run.user_id != user_id:
        return None
    return run


async def begin_plan(
    planner: Graph,
    session: AsyncSession,
    situation: str,
    user_id: str,
    client: str = "web",
    lang: Lang | None = None,
) -> RunResult:
    run_id = uuid.uuid4()
    run = await create_run(session, run_id, situation, user_id=user_id, client=client)
    trace = RunTrace("plan.start")
    try:
        with run_trace("plan.start", run_id=str(run_id)) as trace:
            result = await start_run(planner, str(run_id), situation, lang=lang)
    except LLMError as exc:
        log.warning("plan_llm_unavailable", run_id=str(run_id), error=str(exc))
        await record_segment(session, run, "failed", trace, error="llm_unavailable")
        raise PlannerUnavailableError from exc
    await record_segment(session, run, result.status, trace, result.state)
    return result


async def continue_plan(
    planner: Graph, session: AsyncSession, run_id: uuid.UUID, answer: str, user_id: str
) -> RunResult:
    run = await own_run(session, run_id, user_id)
    if run is None:
        raise UnknownRunError(run_id)
    if run.status != "needs_clarification":
        raise NotWaitingError(run_id, run.status)
    trace = RunTrace("plan.answer")
    try:
        with run_trace("plan.answer", run_id=str(run_id)) as trace:
            result = await resume_run(planner, str(run_id), answer)
    except (RunNotFoundError, RunNotWaitingError) as exc:
        raise NotWaitingError(run_id, "not resumable") from exc
    except LLMError as exc:
        log.warning("plan_llm_unavailable", run_id=str(run_id), error=str(exc))
        await record_segment(session, run, "failed", trace, error="llm_unavailable")
        raise PlannerUnavailableError from exc
    await record_segment(session, run, result.status, trace, result.state)
    return result

"""Situation planner over HTTP (docs/PROJECT_PLAN.md §11; ADR-011 to ADR-013).

- `POST /api/plan`: start a plan from a situation. Returns the plan, or a question.
- `POST /api/plan/{run_id}/answer`: answer the question and continue.
- `GET /api/plan/{run_id}`: the run's status, plan and trace.

Login and the `plan` scope come on Day 19; until then runs belong to "anonymous".
"""

import uuid
from collections.abc import AsyncIterator
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, StringConstraints
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.clarify import Question
from app.agent.graph import (
    Graph,
    RunNotFoundError,
    RunNotWaitingError,
    RunResult,
    current_run,
    resume_run,
    start_run,
)
from app.agent.plan import Plan
from app.agent.runs import create_run, get_run, record_segment
from app.agent.state import SituationState
from app.api.ask import problem
from app.auth.deps import RequireScope
from app.auth.tokens import Principal
from app.db.models import AgentRun
from app.llm.client import LLMError
from app.observability.logging import get_logger
from app.observability.tracing import RunTrace, SpanDict, run_trace

log = get_logger(__name__)
router = APIRouter(prefix="/api", tags=["plan"])

Situation = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
Answer = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class PlanRequest(BaseModel):
    situation: Situation


class AnswerRequest(BaseModel):
    answer: Answer


class Usage(BaseModel):
    llm_calls: int
    tool_calls: int
    tokens: int
    cost_usd: float
    seconds: float


class PlanResponse(BaseModel):
    run_id: uuid.UUID
    status: str  # needs_clarification | ready
    question: Question | None = None
    plan: Plan | None = None
    facts: dict[str, Any]
    warnings: list[str]
    usage: Usage


class Segment(BaseModel):
    segment: str
    at: datetime
    seconds: float
    status: str
    spans: list[SpanDict]
    error: str | None = None


class RunResponse(BaseModel):
    run_id: uuid.UUID
    status: str
    created_at: datetime
    tokens: int
    cost_usd: Decimal
    latency_ms: int | None
    question: Question | None = None
    plan: Plan | None = None
    trace: list[Segment]


def get_planner(request: Request) -> Graph:
    graph: Graph = request.app.state.planner
    return graph


async def get_run_session(request: Request) -> AsyncIterator[AsyncSession]:
    sessionmaker: async_sessionmaker[AsyncSession] = request.app.state.sessionmaker
    async with sessionmaker() as session:
        yield session


Planner = Annotated[Graph, Depends(get_planner)]
Session = Annotated[AsyncSession, Depends(get_run_session)]
# Starting a run is a question (daily cap); answering and reading it are not.
Starter = Annotated[Principal, Depends(RequireScope("plan", question=True))]
User = Annotated[Principal, Depends(RequireScope("plan"))]


async def own_run(session: AsyncSession, run_id: uuid.UUID, user: Principal) -> AgentRun | None:
    """The run, if it belongs to `user`. Someone else's run is reported as unknown (404),
    so run ids cannot be probed."""
    run = await get_run(session, run_id)
    if run is None or run.user_id != user.subject:
        return None
    return run


ERRORS: dict[int | str, dict[str, Any]] = {
    404: {"description": "Unknown run"},
    409: {"description": "The run is not waiting for an answer"},
    503: {"description": "LLM unavailable"},
}


def response(result: RunResult) -> PlanResponse:
    state: SituationState = result.state
    return PlanResponse(
        run_id=uuid.UUID(result.run_id),
        status=result.status,
        question=result.question,
        plan=result.plan,
        facts=state.facts.model_dump(mode="json", exclude_none=True),
        warnings=state.warnings,
        usage=Usage(
            llm_calls=state.llm_calls,
            tool_calls=state.tool_calls,
            tokens=state.tokens,
            cost_usd=state.cost_usd,
            seconds=round(state.seconds, 3),
        ),
    )


def llm_down() -> JSONResponse:
    return problem(503, "LLM unavailable", "The planner cannot read the situation right now.")


@router.post("/plan", response_model=PlanResponse, responses=ERRORS)
async def plan(
    body: PlanRequest, planner: Planner, session: Session, user: Starter
) -> PlanResponse | JSONResponse:
    run_id = uuid.uuid4()
    run = await create_run(session, run_id, body.situation, user_id=user.subject)
    trace = RunTrace("plan.start")
    try:
        with run_trace("plan.start", run_id=str(run_id)) as trace:
            result = await start_run(planner, str(run_id), body.situation)
    except LLMError as exc:
        log.warning("plan_llm_unavailable", run_id=str(run_id), error=str(exc))
        await record_segment(session, run, "failed", trace, error="llm_unavailable")
        return llm_down()
    await record_segment(session, run, result.status, trace, result.state)
    return response(result)


@router.post("/plan/{run_id}/answer", response_model=PlanResponse, responses=ERRORS)
async def answer(
    run_id: uuid.UUID, body: AnswerRequest, planner: Planner, session: Session, user: User
) -> PlanResponse | JSONResponse:
    run = await own_run(session, run_id, user)
    if run is None:
        return problem(404, "Unknown run", f"No plan run {run_id}.")
    if run.status != "needs_clarification":
        return problem(409, "Not waiting for an answer", f"Run {run_id} is {run.status}.")
    trace = RunTrace("plan.answer")
    try:
        with run_trace("plan.answer", run_id=str(run_id)) as trace:
            result = await resume_run(planner, str(run_id), body.answer)
    except (RunNotFoundError, RunNotWaitingError):
        return problem(409, "Not waiting for an answer", f"Run {run_id} cannot be resumed.")
    except LLMError:
        await record_segment(session, run, "failed", trace, error="llm_unavailable")
        return llm_down()
    await record_segment(session, run, result.status, trace, result.state)
    return response(result)


@router.get("/plan/{run_id}", response_model=RunResponse, responses={404: ERRORS[404]})
async def get_plan(
    run_id: uuid.UUID, planner: Planner, session: Session, user: User
) -> RunResponse | JSONResponse:
    run = await own_run(session, run_id, user)
    if run is None:
        return problem(404, "Unknown run", f"No plan run {run_id}.")
    question = plan_out = None
    try:
        current = await current_run(planner, str(run_id))
        question, plan_out = current.question, current.plan
    except RunNotFoundError:
        pass  # failed before the first checkpoint
    return RunResponse(
        run_id=run.id,
        status=run.status,
        created_at=run.created_at,
        tokens=run.tokens,
        cost_usd=run.cost_usd,
        latency_ms=run.latency_ms,
        question=question,
        plan=plan_out,
        trace=[Segment.model_validate(s) for s in run.steps or []],
    )

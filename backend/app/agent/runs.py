"""Run records in `agent_runs` (docs/PROJECT_PLAN.md §5, ADR-013).

One row per planner run. Each segment (the start, then each answer) appends its trace to
`steps`, and the totals are updated: status, tokens, cost, agent time.
"""

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.state import SituationState
from app.db.models import AgentRun
from app.observability.tracing import RunTrace

RunStatus = Literal["running", "needs_clarification", "ready", "failed"]
ANONYMOUS = "anonymous"  # runs started without a user, e.g. from the CLI
# `client`: "web" for /api/plan, "mcp" for the MCP planner tools, "cli" for the CLI.


async def create_run(
    session: AsyncSession,
    run_id: uuid.UUID,
    text: str,
    user_id: str = ANONYMOUS,
    client: str = "web",
) -> AgentRun:
    run = AgentRun(id=run_id, user_id=user_id, client=client, input=text, status="running")
    session.add(run)
    await session.commit()
    return run


async def get_run(session: AsyncSession, run_id: uuid.UUID) -> AgentRun | None:
    return await session.get(AgentRun, run_id)


async def record_segment(
    session: AsyncSession,
    run: AgentRun,
    status: RunStatus,
    trace: RunTrace,
    state: SituationState | None = None,
    error: str | None = None,
) -> None:
    segment: dict[str, Any] = {
        "segment": trace.name,
        "at": datetime.now(UTC).isoformat(),
        "seconds": round(trace.seconds, 3),
        "status": status,
        "spans": trace.spans,
    }
    if error:
        segment["error"] = error
    run.steps = [*(run.steps or []), segment]
    run.status = status
    if state is not None:
        run.tokens = state.tokens
        run.cost_usd = Decimal(str(round(state.cost_usd, 6)))
        run.latency_ms = round(state.seconds * 1000)
    await session.commit()

"""Liveness (`/health`) and readiness (`/ready`) endpoints."""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Literal

from fastapi import APIRouter, Request, Response, status
from pydantic import BaseModel
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.observability.logging import get_logger

router = APIRouter(tags=["health"])
log = get_logger(__name__)

CheckStatus = Literal["ok", "error"]
Check = Callable[[], Awaitable[None]]


class HealthResponse(BaseModel):
    status: Literal["ok"] = "ok"


class ReadyResponse(BaseModel):
    status: Literal["ready", "not_ready"]
    checks: dict[str, CheckStatus]


def database_check(engine: AsyncEngine) -> Check:
    async def check() -> None:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))

    return check


def redis_check(client: "Redis") -> Check:
    async def check() -> None:
        await client.ping()

    return check


async def _run(name: str, check: Check, limit_seconds: float) -> CheckStatus:
    try:
        async with asyncio.timeout(limit_seconds):
            await check()
    except Exception as exc:
        log.warning("ready_check_failed", check=name, error=type(exc).__name__)
        return "error"
    return "ok"


@router.get("/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    return HealthResponse()


@router.get(
    "/ready",
    response_model=ReadyResponse,
    responses={status.HTTP_503_SERVICE_UNAVAILABLE: {"model": ReadyResponse}},
)
async def ready(request: Request, response: Response) -> ReadyResponse:
    checks: dict[str, Check] = request.app.state.ready_checks
    timeout: float = request.app.state.settings.ready_check_timeout_seconds
    names = list(checks)
    results = await asyncio.gather(*(_run(n, checks[n], timeout) for n in names))
    outcome = dict(zip(names, results, strict=True))
    if all(r == "ok" for r in results):
        return ReadyResponse(status="ready", checks=outcome)
    response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return ReadyResponse(status="not_ready", checks=outcome)

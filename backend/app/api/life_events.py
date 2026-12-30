"""Life events and their deadlines (docs/PROJECT_PLAN.md §9, §11; ADR-010).

- `GET /api/life-events`: the events and how many of their steps are verified.
- `GET /api/life-events/{event}`: the steps with their deadline rules and sources.
- `POST /api/life-events/{event}/deadlines`: due dates worked out from the user's facts.

Dates come from the calculator, never from the LLM. Login and scopes are added on Day 19.
"""

from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.answer.cited import DISCLAIMER
from app.api.ask import problem
from app.auth.deps import RequireScope
from app.deadlines.calculator import DueStep, Facts, calculate, today_tokyo
from app.deadlines.rules import LifeEvent, Step

router = APIRouter(
    prefix="/api", tags=["life-events"], dependencies=[Depends(RequireScope("read"))]
)

Lang = Literal["en", "ja"]

UNVERIFIED_WARNING: dict[Lang, str] = {
    "en": "Some steps have not been checked against the official source yet. "
    "Confirm every date with the responsible office.",
    "ja": "公式情報との照合が済んでいない手続きがあります。日付は必ず担当窓口で確認してください。",
}
MISSING_FACT_WARNING: dict[Lang, str] = {
    "en": "Some dates could not be worked out because a date in your situation is missing.",
    "ja": "必要な日付が分からないため、期限を計算できない手続きがあります。",
}
CONDITION_WARNING: dict[Lang, str] = {
    "en": "Some steps apply only to certain statuses of residence; yours is not known.",
    "ja": "在留資格によって必要かどうかが変わる手続きがあります（在留資格が不明です）。",
}


def get_life_events(request: Request) -> dict[str, LifeEvent]:
    events: dict[str, LifeEvent] = request.app.state.life_events
    return events


Events = Annotated[dict[str, LifeEvent], Depends(get_life_events)]
LangQuery = Annotated[Lang, Query()]


class EventSummary(BaseModel):
    event: str
    title: str
    summary: str | None
    steps: int
    verified_steps: int


class StepOut(BaseModel):
    id: str
    title: str
    office: str | None
    note: str | None
    rule: str | None  # the deadline rule in words; None when there is no fixed date
    applies_to_visa: list[str] | None
    source_url: str | None
    verified: bool


class EventDetail(EventSummary):
    items: list[StepOut]


def detail(event: LifeEvent, lang: Lang) -> EventDetail:
    return EventDetail(
        **summary(event, lang).model_dump(), items=[step_out(s, lang) for s in event.steps]
    )


class DeadlinesRequest(BaseModel):
    facts: Facts = Field(default_factory=Facts)
    lang: Lang = "en"
    today: date | None = None  # for testing and planning ahead; default: today in Japan


class DueStepOut(StepOut, DueStep):
    pass


class DeadlinesResponse(BaseModel):
    event: str
    title: str
    today: date
    steps: list[DueStepOut]
    warnings: list[str]
    disclaimer: str


def summary(event: LifeEvent, lang: Lang) -> EventSummary:
    return EventSummary(
        event=event.event,
        title=event.title(lang),
        summary=event.summary(lang),
        steps=len(event.steps),
        verified_steps=event.verified_steps,
    )


def step_out(step: Step, lang: Lang) -> StepOut:
    condition = step.applies_if.visa_category if step.applies_if else None
    return StepOut(
        id=step.id,
        title=step.title(lang),
        office=step.office(lang),
        note=step.note(lang),
        rule=step.deadline.describe(lang) if step.deadline else None,
        applies_to_visa=list(condition) if condition else None,
        source_url=step.source_url,
        verified=step.verified,
    )


def not_found(name: str) -> JSONResponse:
    return problem(404, "Unknown life event", f"No life event named {name!r}.")


@router.get("/life-events", response_model=list[EventSummary])
async def list_events(events: Events, lang: LangQuery = "en") -> list[EventSummary]:
    return [summary(e, lang) for e in events.values()]


@router.get(
    "/life-events/{name}",
    response_model=EventDetail,
    responses={404: {"description": "Unknown life event"}},
)
async def get_event(
    name: str, events: Events, lang: LangQuery = "en"
) -> EventDetail | JSONResponse:
    event = events.get(name)
    if event is None:
        return not_found(name)
    return detail(event, lang)


@router.post(
    "/life-events/{name}/deadlines",
    response_model=DeadlinesResponse,
    responses={404: {"description": "Unknown life event"}},
)
async def deadlines(
    name: str, body: DeadlinesRequest, events: Events
) -> DeadlinesResponse | JSONResponse:
    event = events.get(name)
    if event is None:
        return not_found(name)
    lang = body.lang
    today = body.today or today_tokyo()
    by_id = {s.id: s for s in event.steps}
    steps = [
        DueStepOut(**{**step_out(by_id[d.id], lang).model_dump(), **d.model_dump()})
        for d in calculate(event, body.facts, today, lang)
    ]
    warnings: list[str] = []
    if any(not s.verified for s in steps):
        warnings.append(UNVERIFIED_WARNING[lang])
    if any(s.status == "missing_fact" for s in steps):
        warnings.append(MISSING_FACT_WARNING[lang])
    if any(s.condition_unknown for s in steps):
        warnings.append(CONDITION_WARNING[lang])
    return DeadlinesResponse(
        event=event.event,
        title=event.title(lang),
        today=today,
        steps=steps,
        warnings=warnings,
        disclaimer=DISCLAIMER[lang],
    )

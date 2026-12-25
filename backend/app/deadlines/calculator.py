"""Deadline calculator: pure functions, dates in Asia/Tokyo (docs/PROJECT_PLAN.md §9, ADR-010).

The LLM never calculates a date. It may extract facts (Day 16); this module turns facts and
reviewed rules into due dates.

Day-count rules (Civil Code arts. 140-143, see ADR-010):
- The day of the fact itself is not counted: 14 days after 1 April is 15 April.
- Months land on the same day number; if that month is shorter, on its last day
  (31 January + 1 month = 28 or 29 February).
- Dates are not moved for weekends or holidays unless the rule has `shift: next_business_day`.
"""

from datetime import date, datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

import jpholiday
from pydantic import BaseModel

from app.deadlines.rules import Deadline, Fact, LifeEvent, Step, VisaCategory

TOKYO = ZoneInfo("Asia/Tokyo")

Status = Literal["due", "no_deadline", "missing_fact", "not_applicable"]


class Facts(BaseModel):
    """What we know about the user's situation. Unknown values stay None."""

    visa_category: VisaCategory | None = None
    last_working_day: date | None = None
    new_job_start: date | None = None
    departure_date: date | None = None
    return_date: date | None = None
    residence_card_expiry: date | None = None

    def get(self, fact: Fact) -> date | None:
        value: date | None = getattr(self, fact)
        return value


class DueStep(BaseModel):
    """One step of a life event, with its due date worked out from the facts."""

    id: str
    status: Status
    due_date: date | None = None
    days_left: int | None = None  # negative when overdue
    overdue: bool = False
    rule: str | None = None  # the deadline rule in words
    trigger: Fact | None = None
    missing_fact: Fact | None = None
    capped_by: Fact | None = None  # the not_after fact, when it set the date
    shifted: bool = False  # moved to the next open day
    condition_unknown: bool = False  # applies only to some visas and the visa is not known


def today_tokyo(now: datetime | None = None) -> date:
    """Today's date in Japan."""
    return (now or datetime.now(TOKYO)).astimezone(TOKYO).date()


def add_months(start: date, months: int) -> date:
    """Same day number `months` later; the last day of the month if that month is shorter."""
    index = start.month - 1 + months
    year, month = start.year + index // 12, index % 12 + 1
    next_month = date(year + (month == 12), month % 12 + 1, 1)
    last_day = (next_month - timedelta(days=1)).day
    return date(year, month, min(start.day, last_day))


def is_closed(day: date) -> bool:
    """Government offices are closed: weekend, national holiday, or 29 Dec-3 Jan."""
    if day.weekday() >= 5 or jpholiday.is_holiday(day):
        return True
    return (day.month == 12 and day.day >= 29) or (day.month == 1 and day.day <= 3)


def next_open_day(day: date) -> date:
    while is_closed(day):
        day += timedelta(days=1)
    return day


def due_date(rule: Deadline, facts: Facts) -> tuple[date, bool, Fact | None] | None:
    """(due date, shifted, capped_by), or None if the fact it is counted from is unknown."""
    start = facts.get(rule.from_)
    if start is None:
        return None
    if rule.plus_months:
        due = add_months(start, rule.plus_months)
    else:
        due = start + timedelta(days=rule.plus_days) - timedelta(days=rule.minus_days)
    shifted = False
    if rule.shift == "next_business_day":
        moved = next_open_day(due)
        shifted, due = moved != due, moved
    capped_by: Fact | None = None
    if rule.not_after is not None:
        cap = facts.get(rule.not_after)
        if cap is not None and cap < due:
            due, capped_by, shifted = cap, rule.not_after, False
    return due, shifted, capped_by


def applies(step: Step, facts: Facts) -> bool | None:
    """True or False, or None when it depends on a fact we do not know yet."""
    condition = step.applies_if
    if condition is None or condition.visa_category is None:
        return True
    if facts.visa_category is None:
        return None
    return facts.visa_category in condition.visa_category


def calculate_step(step: Step, facts: Facts, today: date, lang: str = "en") -> DueStep:
    ok = applies(step, facts)
    if ok is False:
        return DueStep(id=step.id, status="not_applicable")
    unknown = ok is None
    rule = step.deadline
    if rule is None:
        return DueStep(id=step.id, status="no_deadline", condition_unknown=unknown)
    words = rule.describe(lang)
    result = due_date(rule, facts)
    if result is None:
        return DueStep(
            id=step.id,
            status="missing_fact",
            rule=words,
            trigger=rule.from_,
            missing_fact=rule.from_,
            condition_unknown=unknown,
        )
    due, shifted, capped_by = result
    days_left = (due - today).days
    return DueStep(
        id=step.id,
        status="due",
        due_date=due,
        days_left=days_left,
        overdue=days_left < 0,
        rule=words,
        trigger=rule.from_,
        capped_by=capped_by,
        shifted=shifted,
        condition_unknown=unknown,
    )


def calculate(
    event: LifeEvent, facts: Facts, today: date | None = None, lang: str = "en"
) -> list[DueStep]:
    """All applicable steps of `event`: dated steps first by date, then the rest in file order."""
    today = today or today_tokyo()
    results = [calculate_step(s, facts, today, lang) for s in event.steps]
    kept = [r for r in results if r.status != "not_applicable"]
    order = {r.id: i for i, r in enumerate(kept)}
    return sorted(kept, key=lambda r: (r.due_date is None, r.due_date or today, order[r.id]))

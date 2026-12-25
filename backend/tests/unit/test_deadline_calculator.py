"""Deadline calculator: examples and property-based tests (docs/PROJECT_PLAN.md §9)."""

from datetime import UTC, date, datetime, timedelta

from hypothesis import given
from hypothesis import strategies as st

from app.deadlines.calculator import (
    Facts,
    add_months,
    calculate,
    due_date,
    is_closed,
    next_open_day,
    today_tokyo,
)
from app.deadlines.rules import Deadline, LifeEvent

dates = st.dates(min_value=date(2000, 1, 1), max_value=date(2099, 12, 31))


def rule(**kw: object) -> Deadline:
    return Deadline.model_validate({"from": "last_working_day", **kw})


def due(r: Deadline, start: date, **facts: date) -> date:
    result = due_date(r, Facts(last_working_day=start, **facts))
    assert result is not None
    return result[0]


EVENT = LifeEvent.model_validate(
    {
        "event": "x",
        "title_en": "X",
        "title_ja": "X",
        "steps": [
            {
                "id": "later",
                "title_en": "L",
                "title_ja": "L",
                "deadline": {"from": "last_working_day", "plus_days": 30},
            },
            {
                "id": "work_only",
                "title_en": "W",
                "title_ja": "W",
                "applies_if": {"visa_category": ["work"]},
                "deadline": {"from": "last_working_day", "plus_days": 14},
            },
            {"id": "no_date", "title_en": "N", "title_ja": "N"},
            {
                "id": "needs_departure",
                "title_en": "D",
                "title_ja": "D",
                "deadline": {"from": "departure_date"},
            },
            {
                "id": "soon",
                "title_en": "S",
                "title_ja": "S",
                "deadline": {"from": "last_working_day", "plus_days": 14},
            },
        ],
    }
)


# --- examples -------------------------------------------------------------------------------


def test_day_of_the_fact_is_not_counted() -> None:
    assert due(rule(plus_days=14), date(2027, 4, 1)) == date(2027, 4, 15)
    assert due(rule(), date(2027, 4, 1)) == date(2027, 4, 1)
    assert due(rule(minus_days=3), date(2027, 4, 1)) == date(2027, 3, 29)


def test_months_clamp_to_month_end() -> None:
    assert add_months(date(2027, 1, 31), 1) == date(2027, 2, 28)
    assert add_months(date(2028, 1, 31), 1) == date(2028, 2, 29)
    assert add_months(date(2027, 3, 31), 1) == date(2027, 4, 30)
    assert add_months(date(2026, 12, 25), 12) == date(2027, 12, 25)
    assert add_months(date(2027, 11, 30), 3) == date(2028, 2, 29)


def test_year_end_and_holidays_shift_only_when_asked() -> None:
    # 25 Dec 2026 + 14 days = Fri 8 Jan 2027: open, no shift.
    assert due(rule(plus_days=14, shift="next_business_day"), date(2026, 12, 25)) == date(
        2027, 1, 8
    )
    # 16 Dec 2026 + 14 days = Wed 30 Dec: closed until Mon 4 Jan 2027.
    assert due(rule(plus_days=14), date(2026, 12, 16)) == date(2026, 12, 30)
    shifted = due_date(
        rule(plus_days=14, shift="next_business_day"), Facts(last_working_day=date(2026, 12, 16))
    )
    assert shifted == (date(2027, 1, 4), True, None)
    # Coming of Age Day, Mon 11 Jan 2027 -> Tue 12 Jan.
    assert is_closed(date(2027, 1, 11))
    assert next_open_day(date(2027, 1, 9)) == date(2027, 1, 12)
    assert not is_closed(date(2027, 1, 12))


def test_not_after_caps_the_date() -> None:
    r = Deadline.model_validate(
        {"from": "departure_date", "plus_months": 12, "not_after": "residence_card_expiry"}
    )
    start = date(2027, 1, 31)
    assert due_date(r, Facts(departure_date=start)) == (date(2028, 1, 31), False, None)
    capped = due_date(r, Facts(departure_date=start, residence_card_expiry=date(2027, 6, 30)))
    assert capped == (date(2027, 6, 30), False, "residence_card_expiry")


def test_missing_fact_gives_no_date() -> None:
    assert due_date(rule(plus_days=14), Facts()) is None


def test_calculate_orders_and_filters() -> None:
    facts = Facts(visa_category="study", last_working_day=date(2027, 3, 31))
    out = calculate(EVENT, facts, today=date(2027, 4, 10), lang="en")
    assert [s.id for s in out] == ["soon", "later", "no_date", "needs_departure"]
    soon = out[0]
    assert soon.status == "due" and soon.due_date == date(2027, 4, 14)
    assert soon.days_left == 4 and not soon.overdue
    assert soon.rule == "within 14 days after your last working day"
    assert out[2].status == "no_deadline" and out[2].due_date is None
    assert out[3].status == "missing_fact" and out[3].missing_fact == "departure_date"


def test_calculate_visa_conditions_and_overdue() -> None:
    work = calculate(
        EVENT,
        Facts(visa_category="work", last_working_day=date(2027, 3, 1)),
        today=date(2027, 3, 20),
        lang="ja",
    )
    ids = [s.id for s in work]
    assert ids[:3] == ["work_only", "soon", "later"]
    assert work[0].overdue and work[0].days_left == -5 and work[0].rule == "退職日から14日以内"
    unknown = calculate(EVENT, Facts(last_working_day=date(2027, 3, 1)), today=date(2027, 3, 1))
    flagged = {s.id for s in unknown if s.condition_unknown}
    assert flagged == {"work_only"}


def test_today_is_tokyo_date() -> None:
    # 20:00 UTC on 31 Dec is already 1 Jan in Tokyo.
    assert today_tokyo(datetime(2026, 12, 31, 20, 0, tzinfo=UTC)) == date(2027, 1, 1)
    assert isinstance(today_tokyo(), date)


# --- properties ------------------------------------------------------------------------------


@given(dates, st.integers(0, 400))
def test_days_after_are_exact_and_never_before_the_trigger(start: date, n: int) -> None:
    result = due(rule(plus_days=n), start)
    assert result >= start
    assert result - start == timedelta(days=n)


@given(dates, st.integers(1, 366))
def test_days_before_are_never_after_the_trigger(start: date, n: int) -> None:
    assert due(rule(minus_days=n), start) == start - timedelta(days=n)


@given(dates, st.integers(0, 120))
def test_months_land_in_the_right_month(start: date, n: int) -> None:
    result = add_months(start, n)
    assert result >= start
    assert (result.year * 12 + result.month) - (start.year * 12 + start.month) == n
    assert result.day <= start.day
    assert result.day == start.day or (result + timedelta(days=1)).day == 1  # clamped to month end


@given(dates, dates, st.integers(0, 24))
def test_months_keep_order(a: date, b: date, n: int) -> None:
    first, second = sorted((a, b))
    assert add_months(first, n) <= add_months(second, n)


@given(dates, st.integers(1, 24))
def test_twelve_months_is_one_year(start: date, years: int) -> None:
    result = add_months(start, 12 * years)
    assert (result.year, result.month) == (start.year + years, start.month)


@given(dates, st.integers(1, 60))
def test_shift_lands_on_an_open_day_soon_after(start: date, n: int) -> None:
    plain = due(rule(plus_days=n), start)
    moved = due(rule(plus_days=n, shift="next_business_day"), start)
    assert plain <= moved <= plain + timedelta(days=10)
    assert not is_closed(moved)
    assert (moved == plain) == (not is_closed(plain))


@given(dates, st.integers(0, 24), dates)
def test_cap_is_never_exceeded(start: date, n: int, cap: date) -> None:
    r = Deadline.model_validate(
        {"from": "last_working_day", "plus_months": n, "not_after": "residence_card_expiry"}
    )
    result = due_date(r, Facts(last_working_day=start, residence_card_expiry=cap))
    assert result is not None
    assert result[0] <= cap
    assert result[0] == min(add_months(start, n), cap)

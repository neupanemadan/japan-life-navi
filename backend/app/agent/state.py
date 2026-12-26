"""Agent state (docs/PROJECT_PLAN.md §10, ADR-011).

Only `SituationFacts` is a custom class inside saved checkpoints; it is on the checkpoint
allowlist in `app.agent.checkpoint`. Everything else is built-in types.
"""

from datetime import date
from typing import Literal, get_args

from pydantic import BaseModel, Field

from app.deadlines.calculator import Facts
from app.search.rewrite import Lang

# The life events the planner knows (data/life_events). The agent asks which applies
# if the situation names none of them.
Situation = Literal["leaving_job", "new_job", "temporary_departure"]
SITUATIONS: tuple[Situation, ...] = get_args(Situation)

# What we can ask about: a fact, or which situation applies.
AskField = Literal[
    "situations",
    "visa_category",
    "last_working_day",
    "new_job_start",
    "departure_date",
    "return_date",
]

# Facts the plan cannot be made without, per situation, in the order they are asked.
CRITICAL: dict[Situation, tuple[AskField, ...]] = {
    "leaving_job": ("visa_category", "last_working_day"),
    "new_job": ("visa_category", "new_job_start"),
    "temporary_departure": ("departure_date", "return_date"),
}
ASK_ORDER: tuple[AskField, ...] = (
    "situations",
    "visa_category",
    "last_working_day",
    "new_job_start",
    "departure_date",
    "return_date",
)

MAX_QUESTIONS = 4  # per run; then the plan goes ahead with warnings
MAX_TRIES_PER_FIELD = 2  # a second try shows the expected format


class SituationFacts(Facts):
    """The calculator's facts plus details that do not change dates."""

    city: str | None = None


class SituationState(BaseModel):
    input_text: str
    lang: Lang = "en"
    today: date
    facts: SituationFacts = Field(default_factory=SituationFacts)
    situations: list[Situation] = Field(default_factory=list)
    missing: list[AskField] = Field(default_factory=list)
    asked: list[AskField] = Field(default_factory=list)  # one entry per question asked
    unanswered: list[AskField] = Field(default_factory=list)  # gave up on these
    llm_calls: int = 0
    tokens: int = 0
    warnings: list[str] = Field(default_factory=list)


def missing_facts(situations: list[Situation], facts: SituationFacts) -> list[AskField]:
    """Critical facts still unknown, in asking order. No situation: ask which applies."""
    if not situations:
        return ["situations"]
    needed = {f for s in situations for f in CRITICAL[s]}
    return [f for f in ASK_ORDER if f in needed and getattr(facts, f) is None]


def next_question_field(state: SituationState) -> AskField | None:
    """The fact to ask about next, or None when we have enough or must stop asking."""
    if len(state.asked) >= MAX_QUESTIONS:
        return None
    for name in state.missing:
        if name not in state.unanswered:
            return name
    return None

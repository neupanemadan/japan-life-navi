"""Life-event rules: the format of `data/life_events/<event>.yaml` and its loader.

The rules are data, kept in git and reviewed by a person (docs/PROJECT_PLAN.md §9, ADR-010).
Every step starts as `verified: false`; it becomes `verified: true` only after Madan checks
the deadline against the official page in `source_url`.
"""

from pathlib import Path
from typing import Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from app.crawl.allowlist import is_allowed_url

# The dates a deadline can be counted from. They are facts about the user's situation.
Fact = Literal[
    "last_working_day",
    "new_job_start",
    "departure_date",
    "return_date",
    "residence_card_expiry",
]
VisaCategory = Literal["work", "study", "family", "permanent", "other"]

FACT_LABELS: dict[str, dict[Fact, str]] = {
    "en": {
        "last_working_day": "your last working day",
        "new_job_start": "the day you start the new job",
        "departure_date": "your departure date",
        "return_date": "your return date",
        "residence_card_expiry": "the end of your period of stay",
    },
    "ja": {
        "last_working_day": "退職日",
        "new_job_start": "新しい仕事の開始日",
        "departure_date": "出国日",
        "return_date": "帰国日",
        "residence_card_expiry": "在留期限",
    },
}

ID_PATTERN = r"^[a-z][a-z0-9_]*$"


class RulesError(ValueError):
    """A life-event file is missing, unreadable or breaks the rule format."""


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)


class Deadline(_Model):
    """When a step is due, counted from one fact.

    - `plus_days` / `plus_months`: due that many days or months after the fact. The fact's own
      day is not counted (Civil Code art. 140), so "within 14 days" from 1 April is 15 April.
    - `minus_days`: due that many days before the fact (0 means on the day itself at the latest).
    - `not_after`: if that fact is known and earlier, it becomes the deadline instead.
    - `shift: next_business_day`: if the date falls on a weekend, a national holiday or the
      29 Dec–3 Jan closure, move it to the next open day. Only when the rule says so.
    """

    from_: Fact = Field(alias="from")
    plus_days: int = Field(default=0, ge=0, le=3660)
    plus_months: int = Field(default=0, ge=0, le=120)
    minus_days: int = Field(default=0, ge=0, le=366)
    not_after: Fact | None = None
    shift: Literal["none", "next_business_day"] = "none"

    @model_validator(mode="after")
    def _one_direction(self) -> Self:
        forward = self.plus_days > 0 or self.plus_months > 0
        if forward and self.minus_days > 0:
            raise ValueError("use plus_* or minus_days, not both")
        if self.plus_days > 0 and self.plus_months > 0:
            raise ValueError("use plus_days or plus_months, not both")
        if self.shift != "none" and not forward:
            raise ValueError("shift is only allowed for deadlines after the fact")
        if self.not_after == self.from_:
            raise ValueError("not_after must be a different fact")
        return self

    @property
    def before(self) -> bool:
        return self.minus_days > 0

    def describe(self, lang: str) -> str:
        """The rule in words, e.g. "within 14 days after your last working day"."""
        fact = FACT_LABELS[lang][self.from_]
        if lang == "ja":
            if self.plus_months:
                text = f"{fact}から{self.plus_months}か月以内"
            elif self.plus_days:
                text = f"{fact}から{self.plus_days}日以内"
            elif self.minus_days:
                text = f"{fact}の{self.minus_days}日前まで"
            else:
                text = f"{fact}まで"
            if self.not_after:
                text += f"（{FACT_LABELS[lang][self.not_after]}が先ならその日まで）"
            return text
        if self.plus_months:
            months = "month" if self.plus_months == 1 else "months"
            text = f"within {self.plus_months} {months} after {fact}"
        elif self.plus_days:
            days = "day" if self.plus_days == 1 else "days"
            text = f"within {self.plus_days} {days} after {fact}"
        elif self.minus_days:
            days = "day" if self.minus_days == 1 else "days"
            text = f"at least {self.minus_days} {days} before {fact}"
        else:
            text = f"by {fact}"
        if self.not_after:
            text += f" (or by {FACT_LABELS[lang][self.not_after]}, if that comes first)"
        return text


class AppliesIf(_Model):
    """Conditions for a step. An empty condition means the step always applies."""

    visa_category: list[VisaCategory] | None = Field(default=None, min_length=1)


class Step(_Model):
    id: str = Field(pattern=ID_PATTERN, max_length=60)
    title_en: str = Field(min_length=1)
    title_ja: str = Field(min_length=1)
    applies_if: AppliesIf | None = None
    deadline: Deadline | None = None  # None: there is no fixed date for this step
    office_en: str | None = None
    office_ja: str | None = None
    note_en: str | None = None
    note_ja: str | None = None
    source_url: str | None = None
    verified: bool = False

    @field_validator("source_url")
    @classmethod
    def _official(cls, url: str | None) -> str | None:
        if url is not None and not is_allowed_url(url):
            raise ValueError(f"source_url must be an https URL on an allowlisted domain: {url}")
        return url

    @model_validator(mode="after")
    def _verified_needs_source(self) -> Self:
        if self.verified and self.source_url is None:
            raise ValueError(f"step {self.id}: verified: true needs a source_url")
        return self

    def title(self, lang: str) -> str:
        return self.title_ja if lang == "ja" else self.title_en

    def office(self, lang: str) -> str | None:
        return self.office_ja if lang == "ja" else self.office_en

    def note(self, lang: str) -> str | None:
        return self.note_ja if lang == "ja" else self.note_en


class LifeEvent(_Model):
    event: str = Field(pattern=ID_PATTERN, max_length=60)
    title_en: str = Field(min_length=1)
    title_ja: str = Field(min_length=1)
    summary_en: str | None = None
    summary_ja: str | None = None
    steps: list[Step] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique_ids(self) -> Self:
        ids = [s.id for s in self.steps]
        dupes = sorted({i for i in ids if ids.count(i) > 1})
        if dupes:
            raise ValueError(f"duplicate step ids: {', '.join(dupes)}")
        return self

    def title(self, lang: str) -> str:
        return self.title_ja if lang == "ja" else self.title_en

    def summary(self, lang: str) -> str | None:
        return self.summary_ja if lang == "ja" else self.summary_en

    @property
    def verified_steps(self) -> int:
        return sum(s.verified for s in self.steps)


def load_life_event(path: Path) -> LifeEvent:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise RulesError(f"{path.name}: cannot read: {exc}") from exc
    try:
        event = LifeEvent.model_validate(raw)
    except ValidationError as exc:
        raise RulesError(f"{path.name}: {exc}") from exc
    if event.event != path.stem:
        raise RulesError(f"{path.name}: event is {event.event!r}, expected {path.stem!r}")
    return event


def load_life_events(directory: Path) -> dict[str, LifeEvent]:
    """Load every `*.yaml` file in `directory`, keyed by event name, in file-name order."""
    if not directory.is_dir():
        raise RulesError(f"life-events directory not found: {directory}")
    events = [load_life_event(p) for p in sorted(directory.glob("*.yaml"))]
    return {e.event: e for e in events}

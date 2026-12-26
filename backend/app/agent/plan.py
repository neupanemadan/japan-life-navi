"""The plan: steps from reviewed rules, dates from the calculator, sources, verification.

Everything here is code. The LLM is not asked to pick dates, sources or verdicts (ADR-012).

A step is **verified** only when all of these hold:
- its rule was reviewed against the official page in `source_url` (`verified: true`);
- its due date could be calculated, if the rule has a deadline;
- that official page has not changed since it was last confirmed;
- it applies to the person (no unknown visa condition).
Passages found by search are attached as related official sources. They help the reader but
never make a step verified on their own: search always returns something.
"""

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.answer.cited import DISCLAIMER
from app.deadlines.calculator import DueStep, Status
from app.deadlines.rules import LifeEvent, Step
from app.search.rewrite import Lang

SourceStatus = Literal["fresh", "refreshed", "unverified", "not_crawled"]
Reason = Literal[
    "rule_not_reviewed",
    "no_official_source",
    "date_missing",
    "source_changed",
    "condition_unknown",
]

REASONS: dict[Lang, dict[Reason, str]] = {
    "en": {
        "rule_not_reviewed": "the rule has not been checked against the official page yet",
        "no_official_source": "no official source was found",
        "date_missing": "the date could not be calculated (a date in your situation is missing)",
        "source_changed": "the official page changed since it was checked",
        "condition_unknown": "it depends on your status of residence, which is not known",
    },
    "ja": {
        "rule_not_reviewed": "公式ページとの照合がまだ済んでいません",
        "no_official_source": "公式の情報源が見つかりませんでした",
        "date_missing": "必要な日付が分からないため期限を計算できません",
        "source_changed": "確認後に公式ページが更新されました",
        "condition_unknown": "在留資格によって必要かどうかが変わります（在留資格が不明です）",
    },
}
WARN_UNVERIFIED: dict[Lang, str] = {
    "en": "{n} of {total} steps are not verified. Check them with the responsible office.",
    "ja": "{total}件中{n}件の手続きは未確認です。担当窓口で確認してください。",
}


class PlanSource(BaseModel):
    url: str
    kind: Literal["rule", "related"]  # rule: the page the rule was reviewed against
    title: str | None = None
    agency: str | None = None
    document_id: int | None = None
    chunk_id: int | None = None
    heading_path: str | None = None
    page: int | None = None
    page_updated_at: date | None = None
    last_checked_at: datetime | None = None
    status: SourceStatus = "not_crawled"
    changed: bool = False


class PlanStep(BaseModel):
    event: str
    id: str
    title: str
    title_ja: str  # the search query for this step
    office: str | None = None
    note: str | None = None
    rule: str | None = None  # the deadline rule in words
    date_status: Status
    due_date: date | None = None
    days_left: int | None = None
    overdue: bool = False
    missing_fact: str | None = None
    capped_by: str | None = None
    shifted: bool = False
    condition_unknown: bool = False
    rule_reviewed: bool = False
    sources: list[PlanSource] = Field(default_factory=list)
    status: Literal["verified", "unverified"] = "unverified"
    reasons: list[Reason] = Field(default_factory=list)


class PlanEvent(BaseModel):
    event: str
    title: str


class Plan(BaseModel):
    lang: Lang
    today: date
    events: list[PlanEvent]
    steps: list[PlanStep]
    verified_steps: int
    warnings: list[str]
    disclaimer: str


def plan_step(event: LifeEvent, step: Step, due: DueStep, lang: Lang) -> PlanStep:
    sources = [PlanSource(url=step.source_url, kind="rule")] if step.source_url else []
    return PlanStep(
        event=event.event,
        id=step.id,
        title=step.title(lang),
        title_ja=step.title_ja,
        office=step.office(lang),
        note=step.note(lang),
        rule=due.rule,
        date_status=due.status,
        due_date=due.due_date,
        days_left=due.days_left,
        overdue=due.overdue,
        missing_fact=due.missing_fact,
        capped_by=due.capped_by,
        shifted=due.shifted,
        condition_unknown=due.condition_unknown,
        rule_reviewed=step.verified,
        sources=sources,
    )


def timeline_order(steps: list[PlanStep]) -> list[PlanStep]:
    """Dated steps by date, then the rest, keeping the given order for ties."""
    index = {(s.event, s.id): i for i, s in enumerate(steps)}
    return sorted(
        steps, key=lambda s: (s.due_date is None, s.due_date or date.max, index[(s.event, s.id)])
    )


def verify_step(step: PlanStep) -> PlanStep:
    reasons: list[Reason] = []
    if not step.rule_reviewed:
        reasons.append("rule_not_reviewed")
    if not step.sources:
        reasons.append("no_official_source")
    if step.date_status == "missing_fact":
        reasons.append("date_missing")
    if any(s.kind == "rule" and s.changed for s in step.sources):
        reasons.append("source_changed")
    if step.condition_unknown:
        reasons.append("condition_unknown")
    return step.model_copy(
        update={"reasons": reasons, "status": "unverified" if reasons else "verified"}
    )


def build_plan(
    lang: Lang, today: date, events: list[PlanEvent], steps: list[PlanStep], warnings: list[str]
) -> Plan:
    ordered = timeline_order(steps)
    verified = sum(s.status == "verified" for s in ordered)
    all_warnings = list(warnings)
    if verified < len(ordered):
        text = WARN_UNVERIFIED[lang].format(n=len(ordered) - verified, total=len(ordered))
        all_warnings.append(text)
    return Plan(
        lang=lang,
        today=today,
        events=events,
        steps=ordered,
        verified_steps=verified,
        warnings=all_warnings,
        disclaimer=DISCLAIMER[lang],
    )


def render(plan: Plan) -> str:
    """The plan as plain text, for the terminal and logs."""
    ja = plan.lang == "ja"
    lines = [" / ".join(e.title for e in plan.events) or ("計画" if ja else "Plan"), ""]
    for step in plan.steps:
        when = step.due_date.isoformat() if step.due_date else ("期限なし" if ja else "no date")
        if step.date_status == "missing_fact":
            when = "日付不明" if ja else "date unknown"
        mark = "✓" if step.status == "verified" else "?"
        lines.append(f"{mark} {when}  {step.title}")
        if step.rule:
            lines.append(f"    {step.rule}")
        if step.office:
            lines.append(f"    {step.office}")
        for source in step.sources:
            updated = source.page_updated_at.isoformat() if source.page_updated_at else "-"
            label = source.title or source.url
            lines.append(f"    [{source.kind}] {label} ({updated}, {source.status}) {source.url}")
        for reason in step.reasons:
            lines.append(f"    ! {REASONS[plan.lang][reason]}")
    lines.append("")
    lines.extend(f"! {w}" for w in plan.warnings)
    lines.append(plan.disclaimer)
    return "\n".join(lines)

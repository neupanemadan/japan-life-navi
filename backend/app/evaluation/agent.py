"""Agent evaluation: run the planner on scenarios and score the plans (plan §15, ADR-013).

A scenario is a situation, the answers a person would give, and what a correct plan holds:

    {"id": "s01", "situation": "...", "today": "2027-01-20",
     "answers": {"return_date": "2027-04-05"},
     "expected": {"questions": ["return_date"], "events": ["temporary_departure"],
                  "dates": {"special_reentry_declaration": "2027-02-05"},
                  "absent": ["isa_notification_contract_end"]}}

Scores per scenario:
- completed: the run reached a plan;
- clarification: the set of questions asked equals the expected set;
- step recall: expected steps (in `dates` and `steps`) present in the plan, and `absent` ones not;
- deadline exact-match: expected dates that match exactly;
- citation validity: every cited source is on an allowlisted domain and exists in the index;
- task success: all of the above are right;
- plus LLM and tool calls, tokens, cost, agent time and wall time.
A question with no answer in the scenario is answered "don't know".
"""

import json
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from langgraph.checkpoint.memory import InMemorySaver
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.checkpoint import serializer
from app.agent.graph import AgentDeps, RunResult, build_graph, resume_run, start_run
from app.agent.plan import Plan
from app.crawl.allowlist import is_allowed_url
from app.db.models import Document
from app.llm.client import LLMError

MAX_TURNS = 8


class Expected(BaseModel):
    questions: list[str] = Field(default_factory=list)
    events: list[str] = Field(default_factory=list)
    dates: dict[str, date] = Field(default_factory=dict)
    steps: list[str] = Field(default_factory=list)  # expected without a date check
    absent: list[str] = Field(default_factory=list)


class Scenario(BaseModel):
    id: str
    situation: str
    today: date
    answers: dict[str, str] = Field(default_factory=dict)
    expected: Expected


@dataclass
class ScenarioResult:
    id: str
    completed: bool
    error: str | None
    asked: list[str]
    clarification_correct: bool
    events_correct: bool
    step_recall: float
    deadline_exact: float | None  # None: the scenario expects no dates
    citation_valid: float | None  # None: the plan cites nothing
    task_success: bool
    steps: int
    verified_steps: int
    llm_calls: int
    tool_calls: int
    tokens: int
    cost_usd: float
    agent_seconds: float
    wall_seconds: float
    wrong_dates: dict[str, str | None] = field(default_factory=dict)
    missing_steps: list[str] = field(default_factory=list)


@dataclass
class AgentSummary:
    scenarios: int
    task_success: float
    completed: float
    clarification: float
    events: float
    step_recall: float
    deadline_exact: float | None
    citation_valid: float | None
    avg_llm_calls: float
    avg_tool_calls: float
    avg_tokens: float
    avg_cost_usd: float
    avg_agent_seconds: float
    avg_wall_seconds: float
    results: list[ScenarioResult]


def read_scenarios(path: Path) -> list[Scenario]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return [Scenario.model_validate_json(line) for line in lines if line.strip()]


async def valid_citations(session: AsyncSession, plan: Plan) -> float | None:
    sources = [s for step in plan.steps for s in step.sources]
    if not sources:
        return None
    ids = {s.document_id for s in sources if s.document_id is not None}
    known = set((await session.execute(select(Document.id).where(Document.id.in_(ids)))).scalars())
    ok = [
        is_allowed_url(s.url) and (s.document_id is None or s.document_id in known) for s in sources
    ]
    return sum(ok) / len(ok)


def score(scenario: Scenario, plan: Plan | None, asked: list[str]) -> dict[str, Any]:
    exp = scenario.expected
    got = {s.id: s for s in plan.steps} if plan else {}
    wanted = list(dict.fromkeys([*exp.dates, *exp.steps]))
    missing = [s for s in wanted if s not in got]
    present_absent = [s for s in exp.absent if s in got]
    checks = len(wanted) + len(exp.absent)
    recall = (checks - len(missing) - len(present_absent)) / checks if checks else 1.0
    wrong: dict[str, str | None] = {}
    for step, when in exp.dates.items():
        actual = got[step].due_date if step in got else None
        if actual != when:
            wrong[step] = actual.isoformat() if actual else None
    exact = (len(exp.dates) - len(wrong)) / len(exp.dates) if exp.dates else None
    return {
        "clarification_correct": set(asked) == set(exp.questions),
        "events_correct": plan is not None and [e.event for e in plan.events] == exp.events,
        "step_recall": recall,
        "deadline_exact": exact,
        "wrong_dates": wrong,
        "missing_steps": missing + [f"not expected: {s}" for s in present_absent],
    }


async def run_scenario(
    deps: AgentDeps, session: AsyncSession | None, scenario: Scenario
) -> ScenarioResult:
    graph = build_graph(deps, InMemorySaver(serde=serializer()))
    run_id = str(uuid.uuid4())
    started = time.monotonic()
    result: RunResult | None = None
    error = None
    try:
        result = await start_run(graph, run_id, scenario.situation, today=scenario.today)
        turns = 0
        while result.status == "needs_clarification" and result.question and turns < MAX_TURNS:
            turns += 1
            answer = scenario.answers.get(result.question.field, "don't know")
            result = await resume_run(graph, run_id, answer)
    except LLMError as exc:
        error = f"LLM: {exc}"
    wall = time.monotonic() - started
    state = result.state if result else None
    plan = result.plan if result else None
    asked: list[str] = list(dict.fromkeys(state.asked)) if state else []
    scores = score(scenario, plan, asked)
    citations = await valid_citations(session, plan) if session and plan else None
    completed = plan is not None and error is None
    success = (
        completed
        and scores["clarification_correct"]
        and scores["events_correct"]
        and scores["step_recall"] == 1.0
        and scores["deadline_exact"] in (None, 1.0)
        and citations in (None, 1.0)
    )
    return ScenarioResult(
        id=scenario.id,
        completed=completed,
        error=error,
        asked=asked,
        citation_valid=citations,
        task_success=success,
        steps=len(plan.steps) if plan else 0,
        verified_steps=plan.verified_steps if plan else 0,
        llm_calls=state.llm_calls if state else 0,
        tool_calls=state.tool_calls if state else 0,
        tokens=state.tokens if state else 0,
        cost_usd=state.cost_usd if state else 0.0,
        agent_seconds=round(state.seconds, 2) if state else 0.0,
        wall_seconds=round(wall, 2),
        **scores,
    )


def _mean(values: list[float]) -> float:
    return round(sum(values) / len(values), 4) if values else 0.0


def _mean_or_none(values: list[float | None]) -> float | None:
    known = [v for v in values if v is not None]
    return _mean(known) if known else None


def summarise(results: list[ScenarioResult]) -> AgentSummary:
    return AgentSummary(
        scenarios=len(results),
        task_success=_mean([float(r.task_success) for r in results]),
        completed=_mean([float(r.completed) for r in results]),
        clarification=_mean([float(r.clarification_correct) for r in results]),
        events=_mean([float(r.events_correct) for r in results]),
        step_recall=_mean([r.step_recall for r in results]),
        deadline_exact=_mean_or_none([r.deadline_exact for r in results]),
        citation_valid=_mean_or_none([r.citation_valid for r in results]),
        avg_llm_calls=_mean([float(r.llm_calls) for r in results]),
        avg_tool_calls=_mean([float(r.tool_calls) for r in results]),
        avg_tokens=_mean([float(r.tokens) for r in results]),
        avg_cost_usd=_mean([r.cost_usd for r in results]),
        avg_agent_seconds=_mean([r.agent_seconds for r in results]),
        avg_wall_seconds=_mean([r.wall_seconds for r in results]),
        results=results,
    )


async def evaluate_agent(
    deps: AgentDeps, session: AsyncSession | None, scenarios: list[Scenario]
) -> AgentSummary:
    return summarise([await run_scenario(deps, session, s) for s in scenarios])


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.0%}"


def agent_markdown(summary: AgentSummary, meta: dict[str, str]) -> str:
    lines = ["# Agent evaluation", ""]
    lines += [f"- {k}: {v}" for k, v in meta.items()]
    lines += [
        "",
        "| Metric | Value |",
        "| --- | --- |",
        f"| Task success | {_pct(summary.task_success)} |",
        f"| Completed | {_pct(summary.completed)} |",
        f"| Clarification correct | {_pct(summary.clarification)} |",
        f"| Events correct | {_pct(summary.events)} |",
        f"| Step recall | {_pct(summary.step_recall)} |",
        f"| Deadline exact-match | {_pct(summary.deadline_exact)} |",
        f"| Citation validity | {_pct(summary.citation_valid)} |",
        f"| LLM calls per run | {summary.avg_llm_calls:.1f} |",
        f"| Tool calls per run | {summary.avg_tool_calls:.1f} |",
        f"| Tokens per run | {summary.avg_tokens:.0f} |",
        f"| Cost per run (USD) | {summary.avg_cost_usd:.4f} |",
        f"| Agent time per run (s) | {summary.avg_agent_seconds:.1f} |",
        f"| Wall time per run (s) | {summary.avg_wall_seconds:.1f} |",
        "",
        "| Scenario | Success | Asked | Steps (verified) | Recall | Dates | Notes |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for r in summary.results:
        notes = []
        if r.error:
            notes.append(r.error)
        if not r.clarification_correct:
            notes.append("questions differ")
        if not r.events_correct:
            notes.append("events differ")
        notes += [f"{k}: got {v}" for k, v in r.wrong_dates.items()]
        notes += r.missing_steps
        lines.append(
            f"| {r.id} | {'yes' if r.task_success else 'no'} | {', '.join(r.asked) or '-'} | "
            f"{r.steps} ({r.verified_steps}) | {r.step_recall:.0%} | {_pct(r.deadline_exact)} | "
            f"{'; '.join(notes) or '-'} |"
        )
    return "\n".join(lines) + "\n"


def write_agent_results(
    folder: Path, name: str, summary: AgentSummary, meta: dict[str, str]
) -> tuple[Path, Path]:
    folder.mkdir(parents=True, exist_ok=True)
    md = folder / f"{name}.md"
    js = folder / f"{name}.json"
    md.write_text(agent_markdown(summary, meta), encoding="utf-8")
    js.write_text(
        json.dumps({"meta": meta, **asdict(summary)}, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    return md, js

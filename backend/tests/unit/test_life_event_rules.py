"""Rule format and loader (ADR-010), including the real files in data/life_events."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from app.config import get_settings
from app.deadlines.review import main as review_main
from app.deadlines.review import review_lines
from app.deadlines.rules import Deadline, LifeEvent, RulesError, Step, load_life_events

DATA = Path(__file__).resolve().parents[3] / "data" / "life_events"

STEP = {"id": "a", "title_en": "A", "title_ja": "あ"}


def write(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / f"{name}.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_repo_rules_load() -> None:
    events = load_life_events(DATA)
    assert set(events) == {"leaving_job", "new_job", "temporary_departure"}
    for event in events.values():
        for step in event.steps:
            assert step.title_en and step.title_ja
            if step.verified:
                assert step.source_url is not None


def test_default_setting_points_at_repo_rules() -> None:
    assert get_settings().life_events_dir.resolve() == DATA


def test_from_alias_and_describe() -> None:
    rule = Deadline.model_validate({"from": "last_working_day", "plus_days": 14})
    assert rule.from_ == "last_working_day"
    assert rule.describe("en") == "within 14 days after your last working day"
    assert rule.describe("ja") == "退職日から14日以内"
    month = Deadline.model_validate(
        {"from": "departure_date", "plus_months": 1, "not_after": "residence_card_expiry"}
    )
    assert month.describe("en").startswith("within 1 month after your departure date (or by")
    assert "在留期限" in month.describe("ja")
    assert Deadline.model_validate({"from": "new_job_start"}).describe("en") == (
        "by the day you start the new job"
    )
    before = Deadline.model_validate({"from": "departure_date", "minus_days": 3})
    assert before.before and before.describe("ja") == "出国日の3日前まで"


@pytest.mark.parametrize(
    "rule",
    [
        {"from": "last_working_day", "plus_days": 1, "minus_days": 1},
        {"from": "last_working_day", "plus_days": 1, "plus_months": 1},
        {"from": "last_working_day", "minus_days": 1, "shift": "next_business_day"},
        {"from": "last_working_day", "not_after": "last_working_day"},
        {"from": "last_working_day", "plus_days": -1},
        {"from": "birthday", "plus_days": 1},
        {"from": "last_working_day", "plus_days": 1, "unknown": True},
    ],
)
def test_bad_deadlines_are_rejected(rule: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        Deadline.model_validate(rule)


def test_step_source_must_be_allowlisted_and_verified_needs_source() -> None:
    ok = Step.model_validate({**STEP, "source_url": "https://www.isa.go.jp/en/x.html"})
    assert ok.source_url
    with pytest.raises(ValidationError, match="allowlisted"):
        Step.model_validate({**STEP, "source_url": "https://example.com/x"})
    with pytest.raises(ValidationError, match="needs a source_url"):
        Step.model_validate({**STEP, "verified": True})


def test_duplicate_step_ids_are_rejected() -> None:
    with pytest.raises(ValidationError, match="duplicate step ids: a"):
        LifeEvent.model_validate(
            {"event": "x", "title_en": "X", "title_ja": "X", "steps": [STEP, STEP]}
        )


def test_loader_errors(tmp_path: Path) -> None:
    with pytest.raises(RulesError, match="not found"):
        load_life_events(tmp_path / "missing")
    write(
        tmp_path,
        "other",
        "event: x\ntitle_en: X\ntitle_ja: X\nsteps: [{id: a, title_en: A, title_ja: A}]\n",
    )
    with pytest.raises(RulesError, match="expected 'other'"):
        load_life_events(tmp_path)


def test_loader_reports_bad_yaml_and_bad_fields(tmp_path: Path) -> None:
    write(tmp_path, "x", "event: [unclosed\n")
    with pytest.raises(RulesError, match=r"x.yaml: cannot read"):
        load_life_events(tmp_path)
    write(tmp_path, "x", "event: x\ntitle_en: X\ntitle_ja: X\nsteps: []\n")
    with pytest.raises(RulesError, match=r"x.yaml:"):
        load_life_events(tmp_path)


def test_review_lists_unverified_steps(capsys: pytest.CaptureFixture[str]) -> None:
    events = load_life_events(DATA)
    lines, pending = review_lines(events)
    total = sum(len(e.steps) for e in events.values())
    verified = total - pending
    assert lines[-1] == f"{verified}/{total} steps verified, {pending} to review."
    assert any("[TODO]" in line for line in lines) == (pending > 0)

    assert review_main([str(DATA)]) == 0
    assert review_main([str(DATA), "--strict"]) == (1 if pending else 0)
    assert "steps verified" in capsys.readouterr().out


def test_review_reports_load_errors(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert review_main([str(tmp_path / "missing")]) == 2
    assert "error:" in capsys.readouterr().err

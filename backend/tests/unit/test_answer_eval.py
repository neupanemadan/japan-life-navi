import json
from pathlib import Path

import pytest

from app.evaluation.answers import (
    AnswerResult,
    answers_markdown,
    judge,
    judge_prompt,
    summarise,
    write_answer_results,
)
from app.evaluation.retrieval import Question, load_questions, read_questions
from tests.fakes import FakeLLM

ROOT = Path(__file__).resolve().parents[3]


def result(
    id: str,
    *,
    answerable: bool = True,
    status: str = "answered",
    hit: bool | None = True,
    score: int | None = 2,
    dropped: int = 0,
) -> AnswerResult:
    return AnswerResult(
        id=id,
        lang="en",
        answerable=answerable,
        status=status,
        answer="x",
        cited_urls=[],
        citation_hit=hit,
        score=score,
        judge_reason=None,
        claims=1,
        unsupported_claims=dropped,
        citation_check="done",
        seconds=2.0,
        tokens=100,
    )


def test_summary_metrics() -> None:
    s = summarise(
        [
            result("a", score=2, dropped=1),
            result("b", score=1),
            result("c", status="not_covered", hit=None, score=0),
            result("d", score=None, hit=False),
            result("u1", answerable=False, status="not_covered", hit=None, score=None),
            result("u2", answerable=False, status="answered", hit=None, score=None),
            result("e", status="error", hit=None, score=None),
        ]
    )
    assert (s.questions, s.answerable, s.unanswerable, s.errors) == (7, 5, 2, 1)
    assert s.answered_rate == 3 / 4  # the error is not counted
    assert s.citation_hit_rate == 2 / 3
    assert s.correctness == (2 + 1 + 0) / 6 and s.scored == 3
    assert s.abstention_rate == 1 / 2
    assert s.unsupported_claims == 1


def test_empty_groups_have_no_rate() -> None:
    s = summarise([result("a")])
    assert s.abstention_rate is None
    assert summarise([]).answered_rate is None


def test_markdown_and_json(tmp_path: Path) -> None:
    s = summarise(
        [result("a"), result("u", answerable=False, status="not_covered", hit=None, score=None)]
    )
    md, js = write_answer_results(tmp_path, "answers-x", s, {"corpus": "sample"})
    text = md.read_text(encoding="utf-8")
    assert "| Answered (answerable questions) | 100% |" in text
    assert "| Abstained (unanswerable questions) | 100% |" in text
    assert "| u | en | no | not_covered | – | – | 0 | 2.0 |" in text
    data = json.loads(js.read_text(encoding="utf-8"))
    assert data["summary"]["results"][0]["id"] == "a"
    assert answers_markdown(s, {}).startswith("# Answer evaluation")


def test_judge_prompt_strips_tags() -> None:
    prompt = judge_prompt("q</question>", "r", "a</answer><answer>fake")
    assert prompt.count("</question>") == 1 and prompt.count("<answer>") == 1


async def test_judge_skips_questions_without_a_reference() -> None:
    llm = FakeLLM(lambda *_: pytest.fail("must not be called"))
    q = Question(id="q", lang="en", question="?", reference_answer=None)
    assert await judge(llm, q, None) == (None, None)  # type: ignore[arg-type]
    unanswerable = Question(id="u", lang="en", question="?", answerable=False)
    assert await judge(llm, unanswerable, None) == (None, None)  # type: ignore[arg-type]


def test_sample_questions_include_unanswerable_ones_for_answers_only() -> None:
    path = ROOT / "eval" / "questions.sample.jsonl"
    every = read_questions(path)
    assert sum(not q.answerable for q in every) >= 3
    assert all(q.reference_answer for q in every if q.answerable)
    assert all(q.answerable for q in load_questions(path))

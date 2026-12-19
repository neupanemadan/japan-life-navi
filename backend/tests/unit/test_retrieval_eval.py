import json
from pathlib import Path

import pytest

from app.evaluation.retrieval import (
    QuestionResult,
    VariantResult,
    ablation_markdown,
    load_questions,
    recall_at,
    reciprocal_rank,
    write_results,
)

SAMPLE = Path(__file__).resolve().parents[3] / "eval" / "questions.sample.jsonl"


def test_recall_at_k() -> None:
    assert recall_at(5, ["a", "b", "c"], ["b"]) == 1.0
    assert recall_at(5, ["a", "b"], ["b", "z"]) == 0.5
    assert recall_at(1, ["a", "b"], ["b"]) == 0.0


def test_reciprocal_rank() -> None:
    assert reciprocal_rank(["a", "b", "c"], ["c"]) == 1 / 3
    assert reciprocal_rank(["a", "b"], ["b", "a"]) == 1.0
    assert reciprocal_rank(["a"], ["z"]) == 0.0


def test_sample_questions_load() -> None:
    questions = load_questions(SAMPLE)
    assert len(questions) == 10
    assert {q.lang for q in questions} == {"ja", "en"}


def test_unanswerable_questions_are_not_used_for_retrieval(tmp_path: Path) -> None:
    path = tmp_path / "q.jsonl"
    rows = [
        {"id": "a", "lang": "en", "question": "x?", "expected_source_urls": ["https://x"]},
        {"id": "b", "lang": "en", "question": "y?", "answerable": False},
    ]
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n\n", encoding="utf-8")
    assert [q.id for q in load_questions(path)] == ["a"]


@pytest.mark.parametrize(
    ("lines", "error"),
    [
        (['{"id": "a", "lang": "fr", "question": "x"}'], "q.jsonl:1"),
        (
            [
                '{"id": "a", "lang": "en", "question": "x", "expected_source_urls": ["u"]}',
                '{"id": "a", "lang": "en", "question": "y", "expected_source_urls": ["u"]}',
            ],
            "duplicate",
        ),
    ],
)
def test_bad_question_files_are_rejected(tmp_path: Path, lines: list[str], error: str) -> None:
    path = tmp_path / "q.jsonl"
    path.write_text("\n".join(lines), encoding="utf-8")
    with pytest.raises(ValueError, match=error):
        load_questions(path)


def _results() -> list[VariantResult]:
    miss = QuestionResult("s09", "en", 0.5, 0.5, ["u1", "u2"], 0.2, "在留期間更新")
    hit = QuestionResult("s01", "ja", 1.0, 1.0, ["u3"], 0.1, None)
    return [
        VariantResult("keyword only", 0.5, 0.5, 0.01, questions=[miss]),
        VariantResult("hybrid (RRF)", 0.75, 0.75, 0.15, questions=[hit, miss]),
        VariantResult("hybrid + rewrite", skipped="no LLM configured"),
    ]


def test_ablation_table() -> None:
    md = ablation_markdown(_results(), {"corpus": "sample"})
    assert "- **corpus**: sample" in md
    assert "| hybrid (RRF) | 0.750 | 0.750 | 0.15 |" in md
    assert "| hybrid + rewrite | – | – | – (skipped: no LLM configured) |" in md
    assert "## Misses of the best variant (hybrid (RRF))" in md
    assert "- `s09` (en): recall 0.50, top: u1, u2" in md


def test_results_are_written_as_markdown_and_json(tmp_path: Path) -> None:
    md, js = write_results(tmp_path / "results", "retrieval-x", _results(), {"k": "v"})
    assert md.read_text(encoding="utf-8").startswith("# Retrieval evaluation")
    data = json.loads(js.read_text(encoding="utf-8"))
    assert data["meta"] == {"k": "v"}
    assert [v["variant"] for v in data["variants"]][1] == "hybrid (RRF)"
    assert data["variants"][1]["questions"][1]["rewritten_query"] == "在留期間更新"

"""Retrieval evaluation (docs/PROJECT_PLAN.md §15): recall@5 and MRR, with an ablation table.

A question lists the official URLs that answer it (`expected_source_urls`). For each variant
of the search pipeline, the ranked passages become a ranked list of distinct document URLs:

- recall@5: the share of a question's expected URLs among the top 5, averaged over questions.
- MRR: 1 / rank of the first expected URL (0 if none in the results), averaged.

Variants (ablation): vector only, keyword only, hybrid, + rewrite, + rerank. The rewrite and
rerank variants need the LLM. Time per question is recorded, since cost matters as much as
quality.
"""

import json
import time
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy.ext.asyncio import AsyncSession

from app.index.embeddings import Embedder
from app.llm.client import LLM
from app.search.pipeline import Mode, search
from app.search.rerank import LLMReranker
from app.search.rewrite import Lang

K = 5


class Question(BaseModel):
    """One line of eval/questions.jsonl (plan §15)."""

    id: Annotated[str, StringConstraints(min_length=1, max_length=40)]
    lang: Lang
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    expected_source_urls: list[str] = Field(default_factory=list)
    reference_answer: str | None = None
    category: str | None = None
    answerable: bool = True


def read_questions(path: Path) -> list[Question]:
    """Every question in the file, validated; ids must be unique."""
    questions: list[Question] = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            questions.append(Question.model_validate_json(line))
        except ValueError as exc:
            raise ValueError(f"{path}:{n}: {exc}") from exc
    ids = [q.id for q in questions]
    if len(ids) != len(set(ids)):
        raise ValueError(f"{path}: duplicate question ids")
    return questions


def load_questions(path: Path) -> list[Question]:
    """Questions usable for retrieval: answerable, with at least one expected URL."""
    return [q for q in read_questions(path) if q.answerable and q.expected_source_urls]


@dataclass(frozen=True)
class Variant:
    name: str
    mode: Mode = "hybrid"
    rewrite: bool = False
    rerank: bool = False

    @property
    def needs_llm(self) -> bool:
        return self.rewrite or self.rerank


VARIANTS = (
    Variant("vector only", mode="vector"),
    Variant("keyword only", mode="keyword"),
    Variant("hybrid (RRF)"),
    Variant("hybrid + rewrite", rewrite=True),
    Variant("hybrid + rewrite + rerank", rewrite=True, rerank=True),
)


def recall_at(k: int, ranked: Sequence[str], expected: Sequence[str]) -> float:
    return len(set(ranked[:k]) & set(expected)) / len(set(expected))


def reciprocal_rank(ranked: Sequence[str], expected: Sequence[str]) -> float:
    wanted = set(expected)
    for rank, url in enumerate(ranked, start=1):
        if url in wanted:
            return 1.0 / rank
    return 0.0


@dataclass
class QuestionResult:
    id: str
    lang: str
    recall: float
    reciprocal_rank: float
    top: list[str]
    seconds: float
    rewritten_query: str | None


@dataclass
class VariantResult:
    variant: str
    recall_at_5: float | None = None
    mrr: float | None = None
    seconds_per_question: float | None = None
    skipped: str | None = None  # why the variant did not run
    questions: list[QuestionResult] = field(default_factory=list)


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values) if values else 0.0


async def run_variant(
    session: AsyncSession,
    embedder: Embedder,
    llm: LLM | None,
    questions: Sequence[Question],
    variant: Variant,
) -> VariantResult:
    if variant.needs_llm and llm is None:
        return VariantResult(variant.name, skipped="no LLM configured")
    reranker = LLMReranker(llm) if variant.rerank and llm is not None else None
    out = VariantResult(variant.name)
    for q in questions:
        started = time.monotonic()
        result = await search(
            session,
            embedder,
            q.question,
            lang=q.lang,
            rewriter=llm if variant.rewrite else None,
            reranker=reranker,
            mode=variant.mode,
        )
        ranked = list(dict.fromkeys(p.url for p in result.passages))
        out.questions.append(
            QuestionResult(
                id=q.id,
                lang=q.lang,
                recall=recall_at(K, ranked, q.expected_source_urls),
                reciprocal_rank=reciprocal_rank(ranked, q.expected_source_urls),
                top=ranked[:K],
                seconds=time.monotonic() - started,
                rewritten_query=result.rewritten_query,
            )
        )
    out.recall_at_5 = _mean([r.recall for r in out.questions])
    out.mrr = _mean([r.reciprocal_rank for r in out.questions])
    out.seconds_per_question = _mean([r.seconds for r in out.questions])
    return out


async def evaluate(
    session: AsyncSession,
    embedder: Embedder,
    llm: LLM | None,
    questions: Sequence[Question],
    variants: Sequence[Variant] = VARIANTS,
) -> list[VariantResult]:
    return [await run_variant(session, embedder, llm, questions, v) for v in variants]


def _fmt(value: float | None, digits: int = 3) -> str:
    return "–" if value is None else f"{value:.{digits}f}"


def ablation_markdown(results: Sequence[VariantResult], meta: dict[str, str]) -> str:
    lines = ["# Retrieval evaluation", ""]
    lines += [f"- **{k}**: {v}" for k, v in meta.items()]
    lines += [
        "",
        f"| Variant | recall@{K} | MRR | seconds / question |",
        "| --- | ---: | ---: | ---: |",
    ]
    for r in results:
        if r.skipped:
            lines.append(f"| {r.variant} | – | – | – (skipped: {r.skipped}) |")
        else:
            lines.append(
                f"| {r.variant} | {_fmt(r.recall_at_5)} | {_fmt(r.mrr)} "
                f"| {_fmt(r.seconds_per_question, 2)} |"
            )
    ran = [r for r in results if not r.skipped]
    if ran:
        best = max(ran, key=lambda r: (r.recall_at_5 or 0.0, r.mrr or 0.0))
        misses = [q for q in best.questions if q.recall < 1.0]
        lines += ["", f"## Misses of the best variant ({best.variant})", ""]
        if not misses:
            lines.append(f"None: every expected source was in the top {K}.")
        for q in misses:
            lines.append(f"- `{q.id}` ({q.lang}): recall {q.recall:.2f}, top: {', '.join(q.top)}")
    return "\n".join(lines) + "\n"


def write_results(
    out_dir: Path, name: str, results: Sequence[VariantResult], meta: dict[str, str]
) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    md = out_dir / f"{name}.md"
    js = out_dir / f"{name}.json"
    md.write_text(ablation_markdown(results, meta), encoding="utf-8")
    payload = {"meta": meta, "variants": [asdict(r) for r in results]}
    js.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return md, js

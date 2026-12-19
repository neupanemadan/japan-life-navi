"""The whole retrieval evaluation on the sample corpus, with fakes: every variant runs, the
metrics are consistent, and the table is written. The real numbers come from
`make eval-retrieval` with the local models."""

from pathlib import Path

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.crawl.storage import LocalStorage
from app.evaluation.retrieval import VARIANTS, evaluate, load_questions, write_results
from app.index.indexer import index_pending
from app.search.rerank import Ranking
from app.search.rewrite import JapaneseQuery
from tests.corpus import load_corpus
from tests.fakes import FakeEmbedder, FakeLLM

SAMPLE = Path(__file__).resolve().parents[3] / "eval" / "questions.sample.jsonl"

# A fake LLM that knows the official terms for the sample questions.
TERMS = {
    "immigration": "所属機関に関する届出",
    "unemployment": "雇用保険の基本手当",
    "pension": "国民年金への切替",
    "renew": "在留期間の更新",
    "tax": "確定申告",
}


def fake_reply(system: str, user: str, schema: type[BaseModel]) -> BaseModel:
    if schema is JapaneseQuery:
        lower = user.lower()
        term = next((v for k, v in TERMS.items() if k in lower), "在留")
        return JapaneseQuery(japanese_query=term)
    return Ranking(ranking=[])  # keep the hybrid order


async def test_ablation_on_the_sample_corpus(session: AsyncSession, tmp_path: Path) -> None:
    storage = LocalStorage(tmp_path)
    await load_corpus(session, storage)
    await index_pending(session, storage, FakeEmbedder())
    questions = load_questions(SAMPLE)

    results = await evaluate(session, FakeEmbedder(), FakeLLM(fake_reply), questions)

    by_name = {r.variant: r for r in results}
    assert [r.variant for r in results] == [v.name for v in VARIANTS]
    assert all(r.skipped is None and len(r.questions) == 10 for r in results)
    for r in results:
        assert r.recall_at_5 is not None and 0 <= r.recall_at_5 <= 1
        assert r.mrr is not None and 0 <= r.mrr <= 1
    # With fake (meaningless) vectors, English questions only match through the rewrite.
    keyword = by_name["keyword only"]
    rewrite = by_name["hybrid + rewrite"]
    assert rewrite.recall_at_5 is not None and keyword.recall_at_5 is not None
    assert rewrite.recall_at_5 > keyword.recall_at_5
    en = [q for q in rewrite.questions if q.lang == "en"]
    assert all(q.rewritten_query for q in en)

    md, _ = write_results(tmp_path / "results", "retrieval-test", results, {"corpus": "sample"})
    assert "| hybrid + rewrite + rerank |" in md.read_text(encoding="utf-8")


async def test_llm_variants_are_skipped_without_an_llm(
    session: AsyncSession, tmp_path: Path
) -> None:
    storage = LocalStorage(tmp_path)
    await load_corpus(session, storage)
    await index_pending(session, storage, FakeEmbedder())

    results = await evaluate(session, FakeEmbedder(), None, load_questions(SAMPLE)[:2])

    assert [r.skipped for r in results] == [
        None,
        None,
        None,
        "no LLM configured",
        "no LLM configured",
    ]

"""The whole answer evaluation on the sample corpus, with a fake LLM playing every role
(rewrite, answer, citation check, judge). The real numbers come from `make eval-answers`."""

import re
from pathlib import Path

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.answer.check import Verdicts
from app.answer.cited import Draft
from app.crawl.storage import LocalStorage
from app.evaluation.answers import Judgement, evaluate_answers, write_answer_results
from app.evaluation.retrieval import read_questions
from app.index.indexer import index_pending
from app.search.rewrite import JapaneseQuery
from tests.corpus import load_corpus
from tests.fakes import FakeEmbedder, FakeLLM

SAMPLE = Path(__file__).resolve().parents[3] / "eval" / "questions.sample.jsonl"
OFF_TOPIC = ("driving", "マイナンバー", "minimum wage")


def fake_reply(system: str, user: str, schema: type[BaseModel]) -> BaseModel:
    if schema is JapaneseQuery:
        return JapaneseQuery(japanese_query="届出")
    if schema is Draft:
        question = re.search(r"<question>\n(.*?)\n</question>", user, re.S)
        assert question is not None
        if any(t in question.group(1) for t in OFF_TOPIC):
            return Draft(status="not_covered")
        return Draft.model_validate(
            {"status": "answered", "claims": [{"text": "A fact.", "passages": [1]}]}
        )
    if schema is Verdicts:
        return Verdicts.model_validate({"verdicts": [{"claim": 1, "supported": True}]})
    assert schema is Judgement
    return Judgement(score=2, reason="Matches the reference.")


async def test_answer_evaluation_on_the_sample_corpus(
    session: AsyncSession, tmp_path: Path
) -> None:
    storage = LocalStorage(tmp_path)
    await load_corpus(session, storage)
    await index_pending(session, storage, FakeEmbedder())
    questions = read_questions(SAMPLE)
    llm = FakeLLM(fake_reply)

    s = await evaluate_answers(session, FakeEmbedder(), llm, questions)

    assert (s.questions, s.answerable, s.unanswerable, s.errors) == (13, 10, 3, 0)
    assert s.answered_rate == 1.0
    assert s.abstention_rate == 1.0
    assert s.correctness == 1.0 and s.scored == 10
    assert s.citation_hit_rate is not None
    assert all(r.citation_check == "done" for r in s.results if r.status == "answered")
    schemas = {name for _, _, name in llm.calls}
    assert schemas == {"JapaneseQuery", "Draft", "Verdicts", "Judgement"}

    md, _ = write_answer_results(tmp_path / "results", "answers-test", s, {"corpus": "sample"})
    assert "| Questions (answerable / unanswerable) | 13 (10 / 3) |" in md.read_text("utf-8")


async def test_an_llm_outage_counts_as_errors(session: AsyncSession, tmp_path: Path) -> None:
    storage = LocalStorage(tmp_path)
    await load_corpus(session, storage)
    await index_pending(session, storage, FakeEmbedder())
    llm = FakeLLM()
    llm.fail = True

    s = await evaluate_answers(session, FakeEmbedder(), llm, read_questions(SAMPLE)[:2])

    assert s.errors == 2 and s.answered_rate is None

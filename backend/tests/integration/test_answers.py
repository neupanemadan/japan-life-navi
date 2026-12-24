"""`/api/ask` and `answer_question` over the sample corpus, with a fake LLM."""

import re
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from pydantic import BaseModel
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.answer.cited import DISCLAIMER, NOT_COVERED, Draft, answer_question
from app.api.ask import get_llm
from app.api.ask import router as ask_router
from app.api.search import get_embedder, get_reranker, get_rewriter, get_session
from app.crawl.storage import LocalStorage
from app.db.models import Document
from app.index.indexer import index_pending
from app.search.rerank import NoReranker
from tests.corpus import load_corpus
from tests.fakes import FakeEmbedder, FakeLLM

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)


def cite_passage_containing(needle: str, claim: str) -> Callable[..., BaseModel]:
    """A fake LLM that cites the quoted passage whose text contains `needle`."""

    def reply(_system: str, user: str, _schema: type[BaseModel]) -> BaseModel:
        for n, body in re.findall(r'<passage n="(\d+)">\n(.*?)</passage>', user, re.S):
            if needle in body:
                return Draft.model_validate(
                    {
                        "status": "answered",
                        "claims": [{"text": claim, "passages": [int(n)]}],
                        "followups": ["What documents do I need?"],
                    }
                )
        return Draft(status="not_covered")

    return reply


@pytest.fixture
async def docs(session: AsyncSession, tmp_path: Path) -> dict[str, int]:
    storage = LocalStorage(tmp_path)
    ids = await load_corpus(session, storage)
    await index_pending(session, storage, FakeEmbedder())
    return ids


async def test_answer_cites_chunks_and_lists_sources_with_dates(
    session: AsyncSession, docs: dict[str, int]
) -> None:
    llm = FakeLLM(cite_passage_containing("14日以内", "Notify Immigration within 14 days."))

    a = await answer_question(
        session, FakeEmbedder(), llm, "退職したら入管への届出は何日以内？", now=NOW
    )

    assert a.status == "answered"
    assert a.lang == "ja"
    [claim] = a.claims
    [source] = a.sources
    cited = next(p for p in a.passages if p.chunk_id == claim.chunk_ids[0])
    assert "14日以内" in cited.text
    assert source.document_id == cited.document_id
    assert source.url == cited.url and source.agency == "ISA"
    assert a.text == "Notify Immigration within 14 days.[1]"
    assert a.disclaimer == DISCLAIMER["ja"]
    assert a.model == "fake-llm" and a.usage is not None
    # The quoted passages and the question reached the LLM; the language rule too.
    system, user, schema = llm.calls[0]
    assert schema == "Draft"
    assert "in Japanese" in system
    assert "<question>\n退職したら入管への届出は何日以内？\n</question>" in user


async def test_freshness_follows_the_last_check(
    session: AsyncSession, docs: dict[str, int]
) -> None:
    llm = FakeLLM(cite_passage_containing("14日以内", "Within 14 days."))
    question = "入管への届出は何日以内？"

    stale = await answer_question(session, FakeEmbedder(), llm, question, now=NOW)
    assert stale.freshness == "stale"  # never checked
    assert not stale.sources[0].checked_recently

    await session.execute(
        update(Document)
        .where(Document.id == stale.sources[0].document_id)
        .values(last_checked_at=NOW - timedelta(hours=1))
    )
    await session.commit()
    fresh = await answer_question(session, FakeEmbedder(), llm, question, now=NOW)
    assert fresh.freshness == "fresh"
    assert fresh.sources[0].last_checked_at == NOW - timedelta(hours=1)


async def test_not_covered_when_the_llm_finds_no_answer(
    session: AsyncSession, docs: dict[str, int]
) -> None:
    llm = FakeLLM(lambda *_: Draft(status="not_covered"))
    a = await answer_question(session, FakeEmbedder(), llm, "How do I get a driving licence?")
    assert (a.status, a.text, a.sources, a.freshness) == (
        "not_covered",
        NOT_COVERED["en"],
        [],
        None,
    )
    assert a.disclaimer == DISCLAIMER["en"]


async def test_no_passages_means_not_covered_without_calling_the_llm(
    session: AsyncSession, docs: dict[str, int]
) -> None:
    llm = FakeLLM(lambda *_: pytest.fail("the LLM must not be called"))
    a = await answer_question(
        session, FakeEmbedder(), llm, "保険料の免除", topic="health_insurance"
    )
    assert a.status == "not_covered"
    assert llm.calls == [] and a.model is None


@pytest.fixture
async def client(session: AsyncSession, docs: dict[str, int]) -> AsyncIterator[httpx.AsyncClient]:
    app = FastAPI()
    app.include_router(ask_router)
    llm = FakeLLM(cite_passage_containing("14日以内", "Notify Immigration within 14 days."))

    async def same_session() -> AsyncIterator[AsyncSession]:
        yield session

    app.dependency_overrides[get_session] = same_session
    app.dependency_overrides[get_embedder] = FakeEmbedder
    app.dependency_overrides[get_llm] = lambda: llm
    app.dependency_overrides[get_rewriter] = lambda: None
    app.dependency_overrides[get_reranker] = NoReranker
    app.state.fake_llm = llm
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def test_api_ask_returns_claims_sources_and_disclaimer(
    client: httpx.AsyncClient, docs: dict[str, int]
) -> None:
    response = await client.post(
        "/api/ask", json={"question": "When must I notify Immigration?", "lang": "en"}
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "answered"
    assert body["answer"] == "Notify Immigration within 14 days.[1]"
    assert body["claims"][0]["chunk_ids"] and body["claims"][0]["sources"] == [1]
    source = body["sources"][0]
    assert source["n"] == 1
    assert source["url"].startswith("https://www.isa.go.jp/test/corpus/")
    assert {"page_updated_at", "last_checked_at", "checked_recently", "pages"} <= set(source)
    assert body["followups"] == ["What documents do I need?"]
    assert body["freshness"] == "stale"
    assert body["disclaimer"] == DISCLAIMER["en"]
    assert body["usage"]["prompt_tokens"] == 100


async def test_api_ask_reports_an_llm_outage_as_problem_json(
    client: httpx.AsyncClient, docs: dict[str, int]
) -> None:
    transport = client._transport
    assert isinstance(transport, httpx.ASGITransport)
    app = transport.app
    assert isinstance(app, FastAPI)
    app.state.fake_llm.fail = True

    response = await client.post("/api/ask", json={"question": "届出の期限は？"})

    assert response.status_code == 503
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["title"] == "Answer service unavailable"


@pytest.mark.parametrize(
    "body", [{}, {"question": ""}, {"question": "x" * 501}, {"question": "q", "lang": "fr"}]
)
async def test_api_ask_rejects_bad_requests(
    client: httpx.AsyncClient, body: dict[str, object]
) -> None:
    assert (await client.post("/api/ask", json=body)).status_code == 422

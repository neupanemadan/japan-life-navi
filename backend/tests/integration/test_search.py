from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.search import get_embedder, get_reranker, get_rewriter, get_session
from app.api.search import router as search_router
from app.auth.deps import Authenticator, install_auth
from app.crawl.storage import LocalStorage
from app.db.models import Document, Source
from app.index.chunker import chunk_sections
from app.index.indexer import embedding_input, index_pending
from app.parse.encoding import decode_html
from app.parse.html import parse_html
from app.search.hybrid import Passage, hybrid_search
from app.search.pipeline import search
from app.search.rerank import LLMReranker, NoReranker, Ranking
from app.search.rewrite import JapaneseQuery
from tests.corpus import PAGES, load_corpus
from tests.fakes import FakeEmbedder, FakeLLM

PENSION_REWRITER = FakeLLM(lambda *_: JapaneseQuery(japanese_query="国民年金への切替"))


@pytest.fixture
async def docs(session: AsyncSession, tmp_path: Path) -> dict[str, int]:
    storage = LocalStorage(tmp_path)
    ids = await load_corpus(session, storage)
    await index_pending(session, storage, FakeEmbedder())
    return ids


def _docs(passages: list[Passage]) -> list[int]:
    return [p.document_id for p in passages]


async def test_keyword_search_finds_japanese_passages(
    session: AsyncSession, docs: dict[str, int]
) -> None:
    result = await hybrid_search(session, FakeEmbedder(), "基本手当の受給要件")

    assert result.vector_search
    top = result.passages[0]
    assert top.document_id == docs["employment_insurance_sjis.html"]
    assert top.keyword_rank == 1
    assert {"基本", "手当", "受給", "要件"} <= set(result.query_tokens)


async def test_spelling_variants_match(session: AsyncSession, docs: dict[str, int]) -> None:
    # The page says 届け出てください; the query uses the noun 届出.
    result = await hybrid_search(session, FakeEmbedder(), "届出")
    assert docs["immigration_notification.html"] in _docs(result.passages)[:3]


async def test_passages_carry_source_metadata(session: AsyncSession, docs: dict[str, int]) -> None:
    result = await hybrid_search(session, FakeEmbedder(), "収入印紙 手数料")
    pdf = next(p for p in result.passages if p.document_id == docs["renewal.pdf"])
    assert pdf.page == 1
    assert pdf.url.endswith("/renewal.pdf")
    assert (pdf.agency, pdf.topic) == ("ISA", "visa")
    assert pdf.title == "在留期間更新許可申請の手引き"


async def test_vector_search_ranks_the_matching_chunk_first(
    session: AsyncSession, docs: dict[str, int]
) -> None:
    # The fake embedder gives identical text an identical vector.
    page = parse_html(decode_html((PAGES / "tax_english.html").read_bytes()))
    [chunk] = chunk_sections(page.sections)

    result = await hybrid_search(session, FakeEmbedder(), embedding_input(page.title, chunk))

    vector_first = next(p for p in result.passages if p.vector_rank == 1)
    assert vector_first.document_id == docs["tax_english.html"]
    assert result.passages[0].document_id == docs["tax_english.html"]


async def test_topic_filter(session: AsyncSession, docs: dict[str, int]) -> None:
    result = await hybrid_search(session, FakeEmbedder(), "退職 14日以内", topic="pension")
    assert set(_docs(result.passages)) == {docs["pension_kanji_dates.html"]}


async def test_disabled_sources_are_not_searched(
    session: AsyncSession, docs: dict[str, int]
) -> None:
    pension = await session.get(Document, docs["pension_kanji_dates.html"])
    assert pension is not None
    await session.execute(
        update(Source).where(Source.id == pension.source_id).values(enabled=False)
    )
    await session.commit()

    result = await hybrid_search(session, FakeEmbedder(), "国民年金への切替")

    assert docs["pension_kanji_dates.html"] not in _docs(result.passages)


async def test_keyword_results_still_come_when_embeddings_are_down(
    session: AsyncSession, docs: dict[str, int]
) -> None:
    down = FakeEmbedder()
    down.fail = True

    result = await hybrid_search(session, down, "国民年金への切替")

    assert not result.vector_search
    assert result.passages[0].document_id == docs["pension_kanji_dates.html"]
    assert all(p.vector_rank is None for p in result.passages)


async def test_query_of_only_particles_uses_vectors_only(
    session: AsyncSession, docs: dict[str, int]
) -> None:
    result = await hybrid_search(session, FakeEmbedder(), "のはに")
    assert result.query_tokens == []
    assert result.passages and all(p.keyword_rank is None for p in result.passages)


async def test_limit(session: AsyncSession, docs: dict[str, int]) -> None:
    result = await hybrid_search(session, FakeEmbedder(), "在留", limit=2)
    assert len(result.passages) == 2


# --- API ---------------------------------------------------------------------------------


@pytest.fixture
async def client(session: AsyncSession, docs: dict[str, int]) -> AsyncIterator[httpx.AsyncClient]:
    app = FastAPI()
    install_auth(app, Authenticator.disabled())
    app.include_router(search_router)

    async def same_session() -> AsyncIterator[AsyncSession]:
        yield session

    app.dependency_overrides[get_session] = same_session
    app.dependency_overrides[get_embedder] = FakeEmbedder
    app.dependency_overrides[get_rewriter] = lambda: PENSION_REWRITER
    app.dependency_overrides[get_reranker] = NoReranker
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def test_api_search(client: httpx.AsyncClient, docs: dict[str, int]) -> None:
    response = await client.post("/api/search", json={"query": " 国民年金への切替 ", "limit": 3})

    assert response.status_code == 200
    body = response.json()
    assert body["query"] == "国民年金への切替"
    assert body["vector_search"] is True
    assert len(body["results"]) == 3
    top = body["results"][0]
    assert top["document_id"] == docs["pension_kanji_dates.html"]
    assert set(top) >= {"text", "url", "agency", "title", "page_updated_at", "last_checked_at"}
    assert (body["rewritten_query"], body["reranker"]) == (None, "none")  # Japanese: no rewrite


async def test_api_rewrites_english_questions(
    client: httpx.AsyncClient, docs: dict[str, int]
) -> None:
    response = await client.post("/api/search", json={"query": "switching my pension", "limit": 3})

    body = response.json()
    assert body["rewritten_query"] == "国民年金への切替"
    assert body["results"][0]["document_id"] == docs["pension_kanji_dates.html"]


@pytest.mark.parametrize(
    "body",
    [
        {"query": ""},
        {"query": "   "},
        {"query": "x" * 501},
        {"query": "年金", "topic": "cooking"},
        {"query": "年金", "limit": 0},
        {"query": "年金", "limit": 21},
        {"query": "年金", "lang": "fr"},
    ],
)
async def test_api_rejects_bad_requests(client: httpx.AsyncClient, body: dict[str, object]) -> None:
    assert (await client.post("/api/search", json=body)).status_code == 422


# --- pipeline: rewrite and rerank ---------------------------------------------------------


async def test_english_question_finds_japanese_page_through_the_rewrite(
    session: AsyncSession, docs: dict[str, int]
) -> None:
    question = "How do I switch to the national pension after leaving my job?"

    without = await search(session, FakeEmbedder(), question, mode="keyword")
    with_rewrite = await search(
        session, FakeEmbedder(), question, mode="keyword", rewriter=PENSION_REWRITER
    )

    pension = docs["pension_kanji_dates.html"]
    assert pension not in _docs(without.passages)  # English words do not match Japanese text
    assert with_rewrite.rewritten_query == "国民年金への切替"
    assert _docs(with_rewrite.passages)[0] == pension


async def test_japanese_questions_are_not_rewritten(
    session: AsyncSession, docs: dict[str, int]
) -> None:
    llm = FakeLLM(lambda *_: JapaneseQuery(japanese_query="無関係"))
    result = await search(session, FakeEmbedder(), "国民年金への切替", rewriter=llm)
    assert result.rewritten_query is None and llm.calls == []


async def test_reranker_reorders_candidates_and_limit_applies_after(
    session: AsyncSession, docs: dict[str, int]
) -> None:
    plain = await search(session, FakeEmbedder(), "在留", limit=3)
    last = len((await search(session, FakeEmbedder(), "在留", limit=20)).passages)
    reranker = LLMReranker(FakeLLM(lambda *_: Ranking(ranking=[last])))

    reranked = await search(session, FakeEmbedder(), "在留", limit=3, reranker=reranker)

    assert reranked.reranker == "llm:fake-llm"
    assert len(reranked.passages) == 3
    assert reranked.passages[0].chunk_id not in {p.chunk_id for p in plain.passages}

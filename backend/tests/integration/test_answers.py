"""`/api/ask`, `/api/ask/stream` and `answer_question` over the sample corpus, with a fake LLM."""

import json
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from fastapi import FastAPI
from pydantic import BaseModel
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.answer.check import Verdicts
from app.answer.cited import (
    DISCLAIMER,
    NOT_COVERED,
    WARN_CHANGED,
    WARN_UNVERIFIED,
    Draft,
    answer_question,
)
from app.api.ask import get_checker, get_freshness_ctx, get_llm
from app.api.ask import router as ask_router
from app.api.search import get_embedder, get_reranker, get_rewriter, get_session
from app.auth.deps import Authenticator, install_auth
from app.crawl.allowlist import is_fetchable_url
from app.crawl.fetcher import Fetcher
from app.crawl.storage import LocalStorage
from app.db.models import Document
from app.db.session import create_engine, create_sessionmaker
from app.index.indexer import index_pending
from app.search.rerank import NoReranker
from tests.corpus import BASE, PAGES, load_corpus
from tests.fakes import FakeEmbedder, FakeLLM, FakeQueue, cite_passage_containing

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)


async def _no_sleep(_: float) -> None:
    return None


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


async def test_without_a_recheck_the_stored_dates_decide_freshness(
    session: AsyncSession, docs: dict[str, int]
) -> None:
    llm = FakeLLM(cite_passage_containing("14日以内", "Within 14 days."))
    question = "入管への届出は何日以内？"

    old = await answer_question(session, FakeEmbedder(), llm, question, now=NOW)
    assert old.freshness == "unverified"  # never checked, and re-checking is off
    assert old.sources[0].status == "unverified"
    assert old.warnings == [WARN_UNVERIFIED["ja"]]

    await session.execute(
        update(Document)
        .where(Document.id == old.sources[0].document_id)
        .values(last_checked_at=NOW - timedelta(hours=1))
    )
    await session.commit()
    fresh = await answer_question(session, FakeEmbedder(), llm, question, now=NOW)
    assert fresh.freshness == "fresh" and fresh.warnings == []
    assert fresh.sources[0].last_checked_at == NOW - timedelta(hours=1)


async def test_the_citation_check_drops_unsupported_claims(
    session: AsyncSession, docs: dict[str, int]
) -> None:
    def two_claims(_s: str, user: str, _schema: type[BaseModel]) -> BaseModel:
        return Draft.model_validate(
            {
                "status": "answered",
                "claims": [
                    {"text": "Within 30 days.", "passages": [1]},
                    {"text": "Supported claim.", "passages": [1]},
                ],
            }
        )

    checker = FakeLLM(
        lambda *_: Verdicts.model_validate(
            {"verdicts": [{"claim": 1, "supported": False}, {"claim": 2, "supported": True}]}
        )
    )
    a = await answer_question(
        session, FakeEmbedder(), FakeLLM(two_claims), "届出の期限", checker=checker, now=NOW
    )

    assert a.citation_check == "done" and a.unsupported_claims == 1
    assert [(c.text, c.supported) for c in a.claims] == [("Supported claim.", True)]
    assert a.text == "Supported claim.[1]"
    assert a.usage is not None and a.usage.prompt_tokens == 200  # answer + check
    _, prompt, schema = checker.calls[0]
    assert schema == "Verdicts" and "Within 30 days." in prompt


async def test_a_failed_citation_check_keeps_claims_and_says_so(
    session: AsyncSession, docs: dict[str, int]
) -> None:
    checker = FakeLLM()
    checker.fail = True
    llm = FakeLLM(cite_passage_containing("14日以内", "Within 14 days."))
    a = await answer_question(session, FakeEmbedder(), llm, "届出の期限", checker=checker)
    assert a.status == "answered" and a.citation_check == "failed"
    assert a.claims[0].supported is None


@pytest.fixture
def site() -> Iterator[respx.MockRouter]:
    with respx.mock(assert_all_called=False) as r:
        r.get("https://www.isa.go.jp/robots.txt").respond(404)
        yield r


@pytest.fixture
async def freshness_ctx(db_url: str, tmp_path: Path) -> AsyncIterator[dict[str, Any]]:
    engine = create_engine(db_url)
    async with httpx.AsyncClient() as client:
        yield {
            "sessionmaker": create_sessionmaker(engine),
            # The sample URLs are refused by the real allowlist; here the network is mocked.
            "fetcher": Fetcher(
                client,
                user_agent="TestBot/1.0 (test)",
                max_retries=0,
                sleep=_no_sleep,
                is_allowed=lambda url: url.startswith(BASE) or is_fetchable_url(url),
            ),
            "storage": LocalStorage(tmp_path / "fresh"),
            "redis": FakeQueue(),
        }
    await engine.dispose()


async def test_cited_pages_are_rechecked_and_unchanged_ones_count_as_fresh(
    session: AsyncSession,
    docs: dict[str, int],
    site: respx.MockRouter,
    freshness_ctx: dict[str, Any],
) -> None:
    site.get(url__startswith=BASE).mock(
        side_effect=lambda req: httpx.Response(
            200,
            content=(PAGES / str(req.url).rsplit("/", 1)[-1]).read_bytes(),
            headers={"content-type": "text/html"},
        )
    )
    llm = FakeLLM(cite_passage_containing("14日以内", "Within 14 days."))

    a = await answer_question(
        session, FakeEmbedder(), llm, "届出の期限", freshness_ctx=freshness_ctx
    )

    assert [s.status for s in a.sources] == ["refreshed"]
    assert not a.sources[0].changed
    assert a.sources[0].last_checked_at is not None
    assert a.freshness == "fresh" and a.warnings == []
    assert freshness_ctx["redis"].jobs == {}  # nothing to re-index


async def test_a_page_that_changed_is_flagged_and_queued_for_reindexing(
    session: AsyncSession,
    docs: dict[str, int],
    site: respx.MockRouter,
    freshness_ctx: dict[str, Any],
) -> None:
    site.get(url__startswith=BASE).respond(
        200,
        html="<html><body><main><h1>届出</h1><p>30日以内に届け出てください。</p></main></body></html>",
    )
    llm = FakeLLM(cite_passage_containing("14日以内", "Within 14 days."))

    a = await answer_question(
        session, FakeEmbedder(), llm, "届出の期限", lang="en", freshness_ctx=freshness_ctx
    )

    assert a.sources[0].status == "refreshed" and a.sources[0].changed
    assert a.freshness == "changed"
    assert a.warnings == [WARN_CHANGED["en"]]
    [(function, args)] = freshness_ctx["redis"].jobs.values()
    assert (function, args) == ("index_document", (a.sources[0].document_id,))


async def test_a_site_that_cannot_be_reached_gives_could_not_verify(
    session: AsyncSession,
    docs: dict[str, int],
    site: respx.MockRouter,
    freshness_ctx: dict[str, Any],
) -> None:
    site.get(url__startswith=BASE).respond(503)
    llm = FakeLLM(cite_passage_containing("14日以内", "Within 14 days."))

    a = await answer_question(
        session, FakeEmbedder(), llm, "届出の期限", lang="en", freshness_ctx=freshness_ctx
    )

    assert a.status == "answered"  # the stored copy is still used
    assert a.sources[0].status == "unverified"
    assert a.freshness == "unverified"
    assert a.warnings == [WARN_UNVERIFIED["en"]]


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
    install_auth(app, Authenticator.disabled())
    app.include_router(ask_router)
    llm = FakeLLM(cite_passage_containing("14日以内", "Notify Immigration within 14 days."))

    async def same_session() -> AsyncIterator[AsyncSession]:
        yield session

    app.dependency_overrides[get_session] = same_session
    app.dependency_overrides[get_embedder] = FakeEmbedder
    app.dependency_overrides[get_llm] = lambda: llm
    app.dependency_overrides[get_rewriter] = lambda: None
    app.dependency_overrides[get_reranker] = NoReranker
    app.dependency_overrides[get_checker] = lambda: None
    app.dependency_overrides[get_freshness_ctx] = lambda: None
    app.state.fake_llm = llm
    engine = session.bind
    assert isinstance(engine, AsyncEngine)
    app.state.sessionmaker = create_sessionmaker(engine)  # used by /api/ask/stream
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
    assert {"page_updated_at", "last_checked_at", "status", "changed", "pages"} <= set(source)
    assert body["followups"] == ["What documents do I need?"]
    assert body["freshness"] == "unverified" and body["warnings"]
    assert body["citation_check"] == "off" and body["unsupported_claims"] == 0
    assert body["claims"][0]["supported"] is None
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


def events(text: str) -> list[tuple[str, dict[str, Any]]]:
    """Parse a Server-Sent Events body into (event, data) pairs."""
    out = []
    for block in text.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines())
        out.append((lines["event"], json.loads(lines["data"])))
    return out


def app_of(client: httpx.AsyncClient) -> FastAPI:
    transport = client._transport
    assert isinstance(transport, httpx.ASGITransport) and isinstance(transport.app, FastAPI)
    return transport.app


async def test_stream_sends_stages_then_the_same_answer(
    client: httpx.AsyncClient, docs: dict[str, int]
) -> None:
    body = {"question": "When must I notify Immigration?", "lang": "en"}
    r = await client.post("/api/ask/stream", json=body)
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/event-stream")
    assert r.headers["cache-control"] == "no-cache"
    got = events(r.text)
    assert [e for e, _ in got] == ["stage", "stage", "answer"]
    assert got[0][1] == {"stage": "searching"}
    assert got[1][1]["stage"] == "writing" and got[1][1]["passages"] >= 1
    answer = got[2][1]
    plain = (await client.post("/api/ask", json=body)).json()
    assert answer["answer"] == plain["answer"] == "Notify Immigration within 14 days.[1]"
    assert answer["sources"] == plain["sources"] and answer["disclaimer"]


async def test_stream_reports_the_citation_check(
    client: httpx.AsyncClient, docs: dict[str, int]
) -> None:
    checker = FakeLLM(
        lambda *_: Verdicts.model_validate({"verdicts": [{"claim": 1, "supported": True}]})
    )
    app_of(client).dependency_overrides[get_checker] = lambda: checker
    r = await client.post("/api/ask/stream", json={"question": "届出の期限は？"})
    got = events(r.text)
    assert [d.get("stage", e) for e, d in got] == ["searching", "writing", "checking", "answer"]
    assert got[2][1]["claims"] == 1
    assert got[3][1]["citation_check"] == "done"


async def test_stream_reports_an_llm_outage_as_an_error_event(
    client: httpx.AsyncClient, docs: dict[str, int]
) -> None:
    app_of(client).state.fake_llm.fail = True
    r = await client.post("/api/ask/stream", json={"question": "届出の期限は？"})
    assert r.status_code == 200  # the stream had started; the error is its last event
    event, data = events(r.text)[-1]
    assert event == "error" and data["status"] == 503
    assert data["title"] == "Answer service unavailable"


async def test_stream_rejects_bad_requests_before_streaming(client: httpx.AsyncClient) -> None:
    assert (await client.post("/api/ask/stream", json={"question": ""})).status_code == 422

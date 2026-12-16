import asyncio
import time
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.crawl.fetcher import Fetcher
from app.crawl.freshness import ensure_fresh
from app.crawl.storage import LocalStorage
from app.db.models import Document, Source
from app.db.session import create_engine, create_sessionmaker

ISA = "https://www.isa.go.jp/test/fresh.html"
MHLW = "https://www.mhlw.go.jp/test/fresh.html"
NOW = datetime(2026, 1, 1, 3, 0, tzinfo=UTC)  # a fixed "now", before any real request


async def _no_sleep(_: float) -> None:
    return None


@pytest.fixture
def router() -> Iterator[respx.MockRouter]:
    with respx.mock(assert_all_called=False) as r:
        r.get("https://www.isa.go.jp/robots.txt").respond(404)
        r.get("https://www.mhlw.go.jp/robots.txt").respond(404)
        yield r


@pytest.fixture
async def ctx(db_url: str, tmp_path: Path) -> AsyncIterator[dict[str, Any]]:
    engine = create_engine(db_url)
    async with httpx.AsyncClient() as client:
        yield {
            "sessionmaker": create_sessionmaker(engine),
            "fetcher": Fetcher(client, user_agent="TestBot/1.0 (test)", sleep=_no_sleep),
            "storage": LocalStorage(tmp_path),
        }
    await engine.dispose()


async def _doc(
    session: AsyncSession,
    url: str = ISA,
    checked_ago: timedelta = timedelta(hours=7),
    status: int = 200,
    enabled: bool = True,
) -> int:
    """A stored document last checked `checked_ago` before NOW."""
    source = Source(url=url, agency="x", topic="visa", lang="ja", kind="html", enabled=enabled)
    session.add(source)
    await session.flush()
    doc = Document(
        source_id=source.id,
        url=url,
        title="old title",
        content_text="# old",
        etag='"v1"',
        http_status=status,
        fetched_at=NOW - timedelta(days=3),
        last_checked_at=NOW - checked_ago,
    )
    session.add(doc)
    await session.commit()
    return doc.id


@pytest.fixture(autouse=True)
async def _clean(session: AsyncSession) -> None:
    await session.execute(delete(Source))
    await session.commit()


async def _fresh(ctx: dict[str, Any], *ids: int, **kw: Any) -> Any:
    return await ensure_fresh(ctx, ids, now=lambda: NOW, **kw)


async def test_recently_checked_document_is_fresh_without_a_request(
    session: AsyncSession, ctx: dict[str, Any], router: respx.MockRouter
) -> None:
    doc_id = await _doc(session, checked_ago=timedelta(hours=5))
    route = router.get(ISA)

    [result] = (await _fresh(ctx, doc_id)).values()

    assert (result.status, result.verified) == ("fresh", True)
    assert result.confirmed_at == NOW - timedelta(hours=5)
    assert not route.called


async def test_old_document_is_rechecked(
    session: AsyncSession, ctx: dict[str, Any], router: respx.MockRouter
) -> None:
    doc_id = await _doc(session)
    route = router.get(ISA).respond(304)

    result = (await _fresh(ctx, doc_id))[doc_id]

    assert (result.status, result.changed) == ("refreshed", False)
    assert route.calls.last.request.headers["If-None-Match"] == '"v1"'
    session.expire_all()
    doc = await session.get(Document, doc_id)
    assert doc is not None and doc.last_checked_at == result.confirmed_at
    assert result.confirmed_at is not None and result.confirmed_at > NOW


async def test_recheck_that_finds_new_content_reports_the_change(
    session: AsyncSession, ctx: dict[str, Any], router: respx.MockRouter
) -> None:
    doc_id = await _doc(session)
    router.get(ISA).respond(
        200, content="<h1>新しい内容</h1>".encode(), headers={"Content-Type": "text/html"}
    )

    result = (await _fresh(ctx, doc_id))[doc_id]

    assert (result.status, result.changed) == ("refreshed", True)
    session.expire_all()
    doc = await session.get(Document, doc_id)
    assert doc is not None and doc.title == "新しい内容" and doc.needs_reindex


async def test_slow_site_times_out_and_keeps_the_stored_copy(
    session: AsyncSession, ctx: dict[str, Any], router: respx.MockRouter
) -> None:
    doc_id = await _doc(session)

    async def slow(_: httpx.Request) -> httpx.Response:
        await asyncio.sleep(5)
        return httpx.Response(200, content=b"<h1>late</h1>")

    router.get(ISA).mock(side_effect=slow)
    started = time.monotonic()

    result = (await _fresh(ctx, doc_id, fetch_timeout=0.1))[doc_id]

    assert time.monotonic() - started < 2
    assert (result.status, result.verified) == ("unverified", False)
    assert result.confirmed_at == NOW - timedelta(hours=7)
    session.expire_all()
    doc = await session.get(Document, doc_id)
    assert doc is not None
    assert (doc.title, doc.last_checked_at) == ("old title", NOW - timedelta(hours=7))


async def test_server_error_is_unverified(
    session: AsyncSession, ctx: dict[str, Any], router: respx.MockRouter
) -> None:
    doc_id = await _doc(session)
    router.get(ISA).respond(503)

    result = (await _fresh(ctx, doc_id))[doc_id]

    assert result.status == "unverified"
    session.expire_all()
    doc = await session.get(Document, doc_id)
    assert doc is not None and doc.content_text == "# old"  # stored copy kept


async def test_a_failed_last_check_is_not_fresh(
    session: AsyncSession, ctx: dict[str, Any], router: respx.MockRouter
) -> None:
    # Checked an hour ago, but the site answered 503 then: confirm again.
    doc_id = await _doc(session, checked_ago=timedelta(hours=1), status=503)
    route = router.get(ISA).respond(304)

    result = (await _fresh(ctx, doc_id))[doc_id]

    assert result.status == "refreshed" and route.called


async def test_disabled_source_and_unknown_document_are_unverified(
    session: AsyncSession, ctx: dict[str, Any], router: respx.MockRouter
) -> None:
    doc_id = await _doc(session, enabled=False)
    route = router.get(ISA)

    results = await _fresh(ctx, doc_id, 999_999)

    assert results[doc_id].status == "unverified"
    assert (results[999_999].status, results[999_999].confirmed_at) == ("unverified", None)
    assert not route.called


async def test_documents_are_checked_in_parallel_once_each(
    session: AsyncSession, ctx: dict[str, Any], router: respx.MockRouter
) -> None:
    isa = await _doc(session, url=ISA)
    mhlw = await _doc(session, url=MHLW)

    async def slow_304(_: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.3)
        return httpx.Response(304)

    isa_route = router.get(ISA).mock(side_effect=slow_304)
    router.get(MHLW).mock(side_effect=slow_304)
    started = time.monotonic()

    results = await _fresh(ctx, isa, mhlw, isa)

    assert time.monotonic() - started < 0.55  # parallel, not 0.6 s in a row
    assert {r.status for r in results.values()} == {"refreshed"}
    assert isa_route.call_count == 1

from collections.abc import AsyncIterator, Iterator
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.crawl.fetcher import Fetcher
from app.crawl.jobs import fetch_document, fetch_source
from app.crawl.storage import LocalStorage
from app.db.models import Document, Source
from app.db.session import create_engine, create_sessionmaker
from app.parse.reparse import reparse_all
from tests.fakes import FakeQueue
from tests.pdfs import renewal_guide

URL = "https://www.isa.go.jp/test/job.html"
ROBOTS = "https://www.isa.go.jp/robots.txt"


async def _no_sleep(_: float) -> None:
    return None


@pytest.fixture
def router() -> Iterator[respx.MockRouter]:
    with respx.mock(assert_all_called=False) as r:
        r.get(ROBOTS).respond(404)
        yield r


@pytest.fixture
async def ctx(db_url: str, tmp_path: Path) -> AsyncIterator[dict[str, Any]]:
    engine = create_engine(db_url)
    async with httpx.AsyncClient() as client:
        yield {
            "sessionmaker": create_sessionmaker(engine),
            "fetcher": Fetcher(client, user_agent="TestBot/1.0 (test)", sleep=_no_sleep),
            "storage": LocalStorage(tmp_path),
            "redis": FakeQueue(),
        }
    await engine.dispose()


async def _add_source(
    session: AsyncSession, enabled: bool = True, follow_pdfs: bool = False, kind: str = "html"
) -> int:
    await session.execute(delete(Source))
    source = Source(
        url=URL,
        agency="ISA",
        topic="visa",
        lang="ja",
        kind=kind,
        enabled=enabled,
        follow_pdfs=follow_pdfs,
    )
    session.add(source)
    await session.commit()
    return source.id


async def _document(session: AsyncSession) -> Document:
    session.expire_all()
    doc = await session.scalar(select(Document).where(Document.url == URL))
    assert doc is not None
    return doc


async def test_fetch_stores_raw_and_updates_document(
    session: AsyncSession, ctx: dict[str, Any], router: respx.MockRouter
) -> None:
    source_id = await _add_source(session)
    router.get(URL).respond(
        200, content=b"<html>v1</html>", headers={"ETag": '"v1"', "Content-Type": "text/html"}
    )

    assert await fetch_source(ctx, source_id) == "ok"

    doc = await _document(session)
    assert doc.http_status == 200
    assert doc.etag == '"v1"'
    assert doc.content_type == "text/html"
    assert doc.fetched_at is not None and doc.last_checked_at is not None
    assert doc.raw_sha256 is not None
    assert ctx["storage"].get(doc.raw_sha256) == b"<html>v1</html>"


async def test_second_fetch_is_conditional_and_keeps_raw(
    session: AsyncSession, ctx: dict[str, Any], router: respx.MockRouter
) -> None:
    source_id = await _add_source(session)
    route = router.get(URL)
    route.side_effect = [
        httpx.Response(200, content=b"v1", headers={"ETag": '"v1"'}),
        httpx.Response(304),
    ]

    await fetch_source(ctx, source_id)
    first = await _document(session)
    raw, fetched_at = first.raw_sha256, first.fetched_at

    assert await fetch_source(ctx, source_id) == "not_modified"
    assert route.calls.last.request.headers["If-None-Match"] == '"v1"'
    doc = await _document(session)
    assert (doc.raw_sha256, doc.fetched_at, doc.http_status) == (raw, fetched_at, 304)
    assert doc.last_checked_at is not None and fetched_at is not None
    assert doc.last_checked_at > fetched_at


async def test_disabled_or_missing_source_is_skipped(
    session: AsyncSession, ctx: dict[str, Any]
) -> None:
    source_id = await _add_source(session, enabled=False)
    assert await fetch_source(ctx, source_id) == "skipped"
    assert await fetch_source(ctx, 999_999) == "skipped"


FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "pages"


async def test_fetched_html_is_parsed_into_the_document(
    session: AsyncSession, ctx: dict[str, Any], router: respx.MockRouter
) -> None:
    source_id = await _add_source(session)
    body = (FIXTURE / "employment_insurance_sjis.html").read_bytes()
    router.get(URL).respond(200, content=body, headers={"Content-Type": "text/html"})

    await fetch_source(ctx, source_id)

    doc = await _document(session)
    assert doc.title == "雇用保険の基本手当について"
    assert doc.page_updated_at == date(2026, 11, 20)
    assert doc.page_updated_raw == "更新日:2026年11月20日"
    assert doc.content_text is not None
    assert doc.content_text.startswith("# 雇用保険の基本手当について")
    assert "厚生労働省" not in doc.content_text  # site header removed


async def test_parser_crash_keeps_the_download(
    session: AsyncSession,
    ctx: dict[str, Any],
    router: respx.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(*_: object) -> None:
        raise RuntimeError("parser bug")

    monkeypatch.setattr("app.crawl.jobs.parse_raw", boom)
    source_id = await _add_source(session)
    router.get(URL).respond(200, content=b"<h1>x</h1>", headers={"Content-Type": "text/html"})

    assert await fetch_source(ctx, source_id) == "ok"
    doc = await _document(session)
    assert doc.raw_sha256 is not None and doc.title is None


async def test_reparse_rebuilds_documents_from_raw_storage(
    session: AsyncSession, ctx: dict[str, Any], router: respx.MockRouter
) -> None:
    source_id = await _add_source(session)
    body = (FIXTURE / "immigration_notification.html").read_bytes()
    router.get(URL).respond(200, content=body, headers={"Content-Type": "text/html"})
    await fetch_source(ctx, source_id)

    doc = await _document(session)
    doc.title, doc.content_text, doc.page_updated_at = None, None, None  # e.g. an older parser
    await session.commit()

    assert await reparse_all(session, ctx["storage"]) == (1, 0)
    doc = await _document(session)
    assert doc.title == "所属（契約）機関に関する届出"
    assert doc.page_updated_at == date(2025, 4, 1)


# --- PDFs linked from a source page (follow_pdfs) -------------------------------------------

PDF_A = "https://www.isa.go.jp/test/files/renewal.pdf"
PDF_B = "https://www.isa.go.jp/test/files/notice.pdf"
LINKING_PAGE = b"""<html><body><main><h1>Forms</h1>
<a href="files/renewal.pdf">guide</a>
<a href="/test/files/notice.pdf#page=2">notice</a>
<a href="files/renewal.pdf">same PDF again</a>
<a href="https://example.com/outside.pdf">not allowlisted</a>
<a href="other.html">a page, not a PDF</a>
</main></body></html>"""


async def _pdf_docs(session: AsyncSession) -> dict[str, int]:
    session.expire_all()
    rows = await session.execute(select(Document.url, Document.id).where(Document.url != URL))
    return {url: doc_id for url, doc_id in rows}


async def test_follow_pdfs_creates_documents_and_queues_fetches(
    session: AsyncSession, ctx: dict[str, Any], router: respx.MockRouter
) -> None:
    source_id = await _add_source(session, follow_pdfs=True)
    router.get(URL).respond(200, content=LINKING_PAGE, headers={"Content-Type": "text/html"})

    await fetch_source(ctx, source_id)

    docs = await _pdf_docs(session)
    assert set(docs) == {PDF_A, PDF_B}
    queued = ctx["redis"].jobs
    assert sorted(args for _, args in queued.values()) == sorted((i,) for i in docs.values())
    assert {name for name, _ in queued.values()} == {"fetch_document"}


async def test_unchanged_page_still_queues_known_pdfs(
    session: AsyncSession, ctx: dict[str, Any], router: respx.MockRouter
) -> None:
    source_id = await _add_source(session, follow_pdfs=True)
    route = router.get(URL)
    route.side_effect = [
        httpx.Response(200, content=LINKING_PAGE, headers={"ETag": '"v1"'}),
        httpx.Response(304),
    ]
    await fetch_source(ctx, source_id)
    ctx["redis"] = FakeQueue()  # the next day: a fresh queue

    assert await fetch_source(ctx, source_id) == "not_modified"
    assert len(ctx["redis"].jobs) == 2


async def test_source_without_follow_pdfs_ignores_links(
    session: AsyncSession, ctx: dict[str, Any], router: respx.MockRouter
) -> None:
    source_id = await _add_source(session)
    router.get(URL).respond(200, content=LINKING_PAGE, headers={"Content-Type": "text/html"})

    await fetch_source(ctx, source_id)

    assert await _pdf_docs(session) == {}
    assert ctx["redis"].jobs == {}


async def test_fetch_document_parses_the_pdf(
    session: AsyncSession, ctx: dict[str, Any], router: respx.MockRouter
) -> None:
    source_id = await _add_source(session, follow_pdfs=True)
    router.get(URL).respond(200, content=LINKING_PAGE, headers={"Content-Type": "text/html"})
    # Many servers send PDFs as octet-stream: the %PDF- signature decides.
    router.get(PDF_A).respond(
        200, content=renewal_guide(), headers={"Content-Type": "application/octet-stream"}
    )
    await fetch_source(ctx, source_id)
    doc_id = (await _pdf_docs(session))[PDF_A]

    assert await fetch_document(ctx, doc_id) == "ok"

    session.expire_all()
    doc = await session.get(Document, doc_id)
    assert doc is not None and doc.content_text is not None
    assert doc.page_updated_at == date(2025, 4, 1)
    assert "<!-- page 2 -->" in doc.content_text
    assert doc.raw_sha256 is not None


async def test_fetch_document_skipped_when_source_disabled(
    session: AsyncSession, ctx: dict[str, Any], router: respx.MockRouter
) -> None:
    source_id = await _add_source(session, follow_pdfs=True)
    router.get(URL).respond(200, content=LINKING_PAGE, headers={"Content-Type": "text/html"})
    await fetch_source(ctx, source_id)
    doc_id = (await _pdf_docs(session))[PDF_A]
    source = await session.get(Source, source_id)
    assert source is not None
    source.enabled = False
    await session.commit()

    assert await fetch_document(ctx, doc_id) == "skipped"
    assert await fetch_document(ctx, 999_999) == "skipped"

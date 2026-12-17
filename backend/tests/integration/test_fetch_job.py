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
from app.crawl.jobs import daily_crawl, fetch_document, fetch_source
from app.crawl.storage import LocalStorage
from app.db.models import Document, DocumentVersion, Source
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
    pdf_jobs = sorted(args for name, args in queued.values() if name == "fetch_document")
    assert pdf_jobs == sorted((i,) for i in docs.values())
    page = await _document(session)
    assert [args for name, args in queued.values() if name == "index_document"] == [(page.id,)]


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
    assert [name for name, _ in ctx["redis"].jobs.values()] == ["index_document"]  # page only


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


# --- Change detection (Day 7) ---------------------------------------------------------------


async def _versions(session: AsyncSession, doc_id: int) -> list[DocumentVersion]:
    rows = await session.scalars(
        select(DocumentVersion)
        .where(DocumentVersion.document_id == doc_id)
        .order_by(DocumentVersion.id)
    )
    return list(rows)


async def test_modified_fixture_creates_a_version_and_reindex_flag(
    session: AsyncSession, ctx: dict[str, Any], router: respx.MockRouter
) -> None:
    source_id = await _add_source(session)
    v1 = (FIXTURE / "immigration_notification.html").read_bytes()
    v2 = v1.replace("14日以内".encode(), "30日以内".encode())
    assert v1 != v2
    route = router.get(URL)
    route.side_effect = [
        httpx.Response(200, content=v1, headers={"Content-Type": "text/html; charset=utf-8"}),
        httpx.Response(200, content=v2, headers={"Content-Type": "text/html; charset=utf-8"}),
    ]

    await fetch_source(ctx, source_id)
    doc = await _document(session)
    assert doc.needs_reindex is True and doc.content_hash is not None
    first_hash, first_changed_at = doc.content_hash, doc.content_changed_at
    doc.needs_reindex = False  # as if Day 8 indexing had run
    await session.commit()

    await fetch_source(ctx, source_id)

    doc = await _document(session)
    first, second = await _versions(session, doc.id)
    assert first.diff_summary is None  # the first version has nothing to compare with
    assert second.content_hash == doc.content_hash != first_hash
    sentence = (
        "就労資格をお持ちの中長期在留者の方で、所属機関との契約が終了した場合や、"
        "新たな契約を結んだ場合は、その日から{}日以内に届け出てください。"
    )
    assert second.diff_summary == (
        f"1 lines removed, 1 lines added\n- {sentence.format(14)}\n+ {sentence.format(30)}"
    )
    assert doc.needs_reindex is True
    assert first_changed_at is not None and doc.content_changed_at is not None
    assert doc.content_changed_at > first_changed_at


async def test_menu_and_footer_changes_are_not_a_new_version(
    session: AsyncSession, ctx: dict[str, Any], router: respx.MockRouter
) -> None:
    source_id = await _add_source(session)
    v1 = (FIXTURE / "immigration_notification.html").read_bytes()
    v2 = v1.replace(b"All Rights Reserved.", b"All Rights Reserved. 2027").replace(
        "お知らせ".encode(), "新着情報".encode()
    )
    assert v1 != v2
    route = router.get(URL)
    route.side_effect = [
        httpx.Response(200, content=v1, headers={"Content-Type": "text/html"}),
        httpx.Response(200, content=v2, headers={"Content-Type": "text/html"}),
    ]
    await fetch_source(ctx, source_id)
    doc = await _document(session)
    doc.needs_reindex = False
    raw_v1 = doc.raw_sha256
    await session.commit()

    await fetch_source(ctx, source_id)

    doc = await _document(session)
    assert doc.raw_sha256 != raw_v1  # the new bytes are still stored
    assert len(await _versions(session, doc.id)) == 1
    assert doc.needs_reindex is False


async def test_not_modified_writes_no_version(
    session: AsyncSession, ctx: dict[str, Any], router: respx.MockRouter
) -> None:
    source_id = await _add_source(session)
    route = router.get(URL)
    route.side_effect = [
        httpx.Response(200, content=b"<h1>x</h1>", headers={"ETag": '"v1"'}),
        httpx.Response(304),
    ]
    await fetch_source(ctx, source_id)
    await fetch_source(ctx, source_id)

    doc = await _document(session)
    assert len(await _versions(session, doc.id)) == 1


async def test_daily_crawl_queues_enabled_sources_once_per_day(
    session: AsyncSession, ctx: dict[str, Any]
) -> None:
    source_id = await _add_source(session)

    assert await daily_crawl(ctx) == (1, 0)
    assert await daily_crawl(ctx) == (0, 1)  # a second run on the same day queues nothing
    [(name, args)] = ctx["redis"].jobs.values()
    assert (name, args) == ("fetch_source", (source_id,))


async def test_reparse_skips_a_broken_pdf_and_continues(
    session: AsyncSession, ctx: dict[str, Any], router: respx.MockRouter
) -> None:
    source_id = await _add_source(session)
    router.get(URL).respond(
        200,
        content=(FIXTURE / "immigration_notification.html").read_bytes(),
        headers={"Content-Type": "text/html"},
    )
    await fetch_source(ctx, source_id)
    session.add(
        Document(
            source_id=source_id,
            url="https://www.isa.go.jp/test/broken.pdf",
            raw_sha256=ctx["storage"].put(b"%PDF-1.7 not really a pdf"),
            content_type="application/pdf",
        )
    )
    await session.commit()

    assert await reparse_all(session, ctx["storage"]) == (1, 1)


async def test_new_content_queues_indexing_once_per_content(
    session: AsyncSession, ctx: dict[str, Any], router: respx.MockRouter
) -> None:
    source_id = await _add_source(session)
    route = router.get(URL)
    route.side_effect = [
        httpx.Response(200, content="<h1>版1</h1>".encode(), headers={"ETag": '"1"'}),
        httpx.Response(304),
        httpx.Response(200, content="<h1>版2</h1>".encode(), headers={"ETag": '"2"'}),
    ]

    for _ in range(3):
        await fetch_source(ctx, source_id)

    doc = await _document(session)
    index_jobs = [
        job_id for job_id, (name, _) in ctx["redis"].jobs.items() if name == "index_document"
    ]
    assert len(index_jobs) == 2  # version 1 and version 2; nothing for the 304
    assert doc.content_hash is not None
    assert f"index:{doc.id}:{doc.content_hash[:16]}" in index_jobs

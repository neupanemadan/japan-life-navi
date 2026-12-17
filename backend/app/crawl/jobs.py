"""Ingestion jobs. Run by the arq worker (app/workers/settings.py).

- daily_crawl(): cron, once a day (Tokyo time): queues fetch_source for every enabled source.
- fetch_source(source_id): a page or PDF listed in data/sources.yaml.
- fetch_document(document_id): a PDF found on a source page with `follow_pdfs: true`.

Each job fetches politely, stores the raw bytes, parses them and updates the document row.
A content change writes a new version, flags the document for re-indexing (changes.py) and
queues index_document (app/index/indexer.py), so the search index follows the daily crawl.
A source page with follow_pdfs also queues a fetch for every PDF it links to, including PDFs
found on earlier days, so they are re-checked daily even when the page itself is unchanged.
"""

import asyncio
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.crawl.changes import record_fetched
from app.crawl.discover import pdf_links
from app.crawl.fetcher import Fetcher, FetchResult
from app.crawl.storage import RawStorage
from app.db.models import Document, Source
from app.observability.logging import get_logger
from app.parse.document import parse_raw
from app.parse.model import ParsedPage

log = get_logger(__name__)
TOKYO = ZoneInfo("Asia/Tokyo")


class JobQueue(Protocol):
    async def enqueue_job(self, function: str, *args: Any, _job_id: str | None = None) -> Any: ...


def fetch_job_id(source_id: int, day: date) -> str:
    """Idempotency key: one fetch per source per (Tokyo) day."""
    return f"fetch:{source_id}:{day.isoformat()}"


def fetch_document_job_id(document_id: int, day: date) -> str:
    """Idempotency key: one fetch per discovered PDF per (Tokyo) day."""
    return f"fetch-doc:{document_id}:{day.isoformat()}"


def index_job_id(document_id: int, content_hash: str) -> str:
    """Idempotency key: one indexing job per document content."""
    return f"index:{document_id}:{content_hash[:16]}"


async def _queue_index(ctx: dict[str, Any], doc: Document) -> None:
    if doc.content_hash is None:
        return
    queue: JobQueue = ctx["redis"]
    await queue.enqueue_job(
        "index_document", doc.id, _job_id=index_job_id(doc.id, doc.content_hash)
    )


def today_tokyo() -> date:
    return datetime.now(TOKYO).date()


@dataclass
class Refreshed:
    result: FetchResult
    page: ParsedPage | None  # set only when new content was downloaded and parsed
    changed: bool = False  # the content is new or changed: a version was written


def _parse(body: bytes, content_type: str | None, url: str) -> ParsedPage | None:
    """A parser bug must not lose the fetch: the raw bytes are already stored, so the page can
    be re-parsed later with `make parse`."""
    try:
        return parse_raw(body, content_type, url)
    except Exception:
        log.exception("parse_failed", url=url)
        return None


async def refresh_document(
    ctx: dict[str, Any], session: AsyncSession, doc: Document, fetch_timeout: float | None = None
) -> Refreshed:
    """Fetch `doc` again and update its row (not committed). `fetch_timeout` limits only the network
    part: on TimeoutError nothing on the row has changed yet."""
    fetcher: Fetcher = ctx["fetcher"]
    storage: RawStorage = ctx["storage"]
    async with asyncio.timeout(fetch_timeout):
        result = await fetcher.fetch(doc.url, etag=doc.etag, last_modified=doc.last_modified)
    now = datetime.now(UTC)
    doc.last_checked_at = now
    doc.http_status = result.status
    page = None
    changed = False
    if result.outcome == "ok" and result.body is not None:
        doc.raw_sha256 = storage.put(result.body)
        doc.content_type = result.content_type
        doc.etag = result.etag
        doc.last_modified = result.last_modified
        doc.fetched_at = now
        page = _parse(result.body, result.content_type, result.final_url)
        if page is not None:
            changed = record_fetched(session, doc, page, now)
    elif result.outcome == "not_modified":
        doc.etag = result.etag or doc.etag
        doc.last_modified = result.last_modified or doc.last_modified
    log.info(
        "fetch_done",
        document_id=doc.id,
        url=doc.url,
        outcome=result.outcome,
        status=result.status,
        reason=result.reason,
        bytes=len(result.body) if result.body else 0,
        changed=changed,
    )
    return Refreshed(result, page, changed)


async def _queue_pdfs(
    ctx: dict[str, Any], session: AsyncSession, source: Source, fetched: Refreshed
) -> int:
    """Create documents for newly linked PDFs and queue today's fetch for all of the source's
    PDFs. Returns how many jobs were queued."""
    if fetched.page is not None:
        for url in pdf_links(fetched.page.links, fetched.result.final_url):
            if await session.scalar(select(Document.id).where(Document.url == url)) is None:
                session.add(Document(source_id=source.id, url=url))
        await session.commit()

    pdf_ids = (
        await session.scalars(
            select(Document.id)
            .where(Document.source_id == source.id, Document.url != source.url)
            .order_by(Document.id)
        )
    ).all()
    queue: JobQueue = ctx["redis"]
    day = today_tokyo()
    queued = 0
    for doc_id in pdf_ids:
        job = await queue.enqueue_job(
            "fetch_document", doc_id, _job_id=fetch_document_job_id(doc_id, day)
        )
        queued += job is not None
    return queued


async def fetch_source(ctx: dict[str, Any], source_id: int) -> str:
    """Fetch one source and update its document row. Returns the fetch outcome."""
    sessionmaker: async_sessionmaker[AsyncSession] = ctx["sessionmaker"]
    async with sessionmaker() as session:
        source = await session.get(Source, source_id)
        if source is None or not source.enabled:
            log.info("fetch_skipped", source_id=source_id)
            return "skipped"

        doc = await session.scalar(select(Document).where(Document.url == source.url))
        if doc is None:
            doc = Document(source_id=source.id, url=source.url)
            session.add(doc)
            await session.flush()

        fetched = await refresh_document(ctx, session, doc)
        await session.commit()
        if fetched.changed:
            await _queue_index(ctx, doc)

        if source.follow_pdfs and fetched.result.outcome in ("ok", "not_modified"):
            queued = await _queue_pdfs(ctx, session, source, fetched)
            log.info("pdfs_queued", source_id=source_id, queued=queued)
    return fetched.result.outcome


async def fetch_document(ctx: dict[str, Any], document_id: int) -> str:
    """Fetch a PDF discovered on a source page. Skipped if its source is disabled."""
    sessionmaker: async_sessionmaker[AsyncSession] = ctx["sessionmaker"]
    async with sessionmaker() as session:
        doc = await session.get(Document, document_id)
        source = await session.get(Source, doc.source_id) if doc else None
        if doc is None or source is None or not source.enabled or not source.follow_pdfs:
            log.info("fetch_skipped", document_id=document_id)
            return "skipped"
        fetched = await refresh_document(ctx, session, doc)
        await session.commit()
        if fetched.changed:
            await _queue_index(ctx, doc)
    return fetched.result.outcome


async def enqueue_fetch_all(queue: JobQueue, session: AsyncSession, day: date) -> tuple[int, int]:
    """Queue a fetch for every enabled source. Returns (queued, already_queued_today)."""
    ids = (await session.scalars(select(Source.id).where(Source.enabled).order_by(Source.id))).all()
    queued = 0
    for source_id in ids:
        job = await queue.enqueue_job(
            "fetch_source", source_id, _job_id=fetch_job_id(source_id, day)
        )
        queued += job is not None  # arq returns None when that job id already exists
    return queued, len(ids) - queued


async def daily_crawl(ctx: dict[str, Any]) -> tuple[int, int]:
    """Cron job (app/workers/settings.py): queue today's fetch for every enabled source.
    Safe to run twice: the job ids are per source per day."""
    sessionmaker: async_sessionmaker[AsyncSession] = ctx["sessionmaker"]
    async with sessionmaker() as session:
        queued, already = await enqueue_fetch_all(ctx["redis"], session, today_tokyo())
    log.info("daily_crawl_queued", queued=queued, already_queued=already)
    return queued, already

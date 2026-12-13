"""Ingestion jobs. Run by the arq worker (app/workers/settings.py)."""

from datetime import UTC, date, datetime
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.crawl.fetcher import Fetcher
from app.crawl.storage import RawStorage
from app.db.models import Document, Source
from app.observability.logging import get_logger
from app.parse.document import apply_parsed, parse_raw

log = get_logger(__name__)
TOKYO = ZoneInfo("Asia/Tokyo")


def fetch_job_id(source_id: int, day: date) -> str:
    """Idempotency key: one fetch per source per (Tokyo) day."""
    return f"fetch:{source_id}:{day.isoformat()}"


def today_tokyo() -> date:
    return datetime.now(TOKYO).date()


def _parse_into(doc: Document, body: bytes, content_type: str | None, url: str) -> None:
    """Parse a fresh download. A parser bug must not lose the fetch: the raw bytes are already
    stored, so the page can be re-parsed later with `make parse`."""
    try:
        page = parse_raw(body, content_type, url)
    except Exception:
        log.exception("parse_failed", url=url)
        return
    if page is not None:
        apply_parsed(doc, page)


async def fetch_source(ctx: dict[str, Any], source_id: int) -> str:
    """Fetch one source and update its document row. Returns the fetch outcome."""
    sessionmaker: async_sessionmaker[AsyncSession] = ctx["sessionmaker"]
    fetcher: Fetcher = ctx["fetcher"]
    storage: RawStorage = ctx["storage"]

    async with sessionmaker() as session:
        source = await session.get(Source, source_id)
        if source is None or not source.enabled:
            log.info("fetch_skipped", source_id=source_id)
            return "skipped"

        doc = await session.scalar(select(Document).where(Document.url == source.url))
        if doc is None:
            doc = Document(source_id=source.id, url=source.url)
            session.add(doc)

        result = await fetcher.fetch(source.url, etag=doc.etag, last_modified=doc.last_modified)
        now = datetime.now(UTC)
        doc.last_checked_at = now
        doc.http_status = result.status

        if result.outcome == "ok" and result.body is not None:
            doc.raw_sha256 = storage.put(result.body)
            doc.content_type = result.content_type
            doc.etag = result.etag
            doc.last_modified = result.last_modified
            doc.fetched_at = now
            _parse_into(doc, result.body, result.content_type, result.final_url)
        elif result.outcome == "not_modified":
            doc.etag = result.etag or doc.etag
            doc.last_modified = result.last_modified or doc.last_modified

        await session.commit()

    log.info(
        "fetch_done",
        source_id=source_id,
        url=source.url,
        outcome=result.outcome,
        status=result.status,
        reason=result.reason,
        bytes=len(result.body) if result.body else 0,
    )
    return result.outcome


class JobQueue(Protocol):
    async def enqueue_job(self, function: str, *args: Any, _job_id: str | None = None) -> Any: ...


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

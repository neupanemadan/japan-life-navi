"""On-demand freshness check before answering (docs/PROJECT_PLAN.md §7.4, ADR-004).

`ensure_fresh(ctx, document_ids)` makes sure every cited document was confirmed against the
official site within `max_age` (6 h). Older ones are re-fetched in parallel, each with a
2-second limit on the network call. When that fails or times out, the answer still uses the
stored copy, and the caller shows "could not verify" for that source.

The fetcher stays polite here too: robots.txt applies, and a second request to the same site
within 3 s waits its turn, so it usually runs out of time and is reported as unverified.
"""

import asyncio
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.crawl.jobs import queue_index, refresh_document
from app.db.models import Document, Source
from app.observability.logging import get_logger

log = get_logger(__name__)

MAX_AGE = timedelta(hours=6)
TIMEOUT_SECONDS = 2.0

Status = Literal["fresh", "refreshed", "unverified"]


@dataclass(frozen=True)
class Freshness:
    document_id: int
    # fresh: confirmed within max_age; refreshed: confirmed just now;
    # unverified: could not confirm, so the stored copy is shown with a warning.
    status: Status
    confirmed_at: datetime | None  # last time the official site confirmed this content
    changed: bool = False  # refreshed, and the official content had changed

    @property
    def verified(self) -> bool:
        return self.status != "unverified"


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _confirmed_at(doc: Document) -> datetime | None:
    """The last check counts only if the site answered with the content (200) or 304."""
    return doc.last_checked_at if doc.http_status in (200, 304) else doc.fetched_at


async def _check(
    ctx: dict[str, Any],
    document_id: int,
    max_age: timedelta,
    fetch_timeout: float,
    now: Callable[[], datetime],
) -> Freshness:
    sessionmaker: async_sessionmaker[AsyncSession] = ctx["sessionmaker"]
    async with sessionmaker() as session:
        doc = await session.get(Document, document_id)
        if doc is None:
            return Freshness(document_id, "unverified", None)
        confirmed = _confirmed_at(doc)
        if confirmed is not None and now() - confirmed <= max_age:
            return Freshness(document_id, "fresh", confirmed)
        source = await session.get(Source, doc.source_id)
        if source is None or not source.enabled:
            return Freshness(document_id, "unverified", confirmed)

        try:
            refreshed = await refresh_document(ctx, session, doc, fetch_timeout=fetch_timeout)
            await session.commit()
        except TimeoutError:
            log.warning("freshness_timeout", document_id=document_id, url=doc.url)
            return Freshness(document_id, "unverified", confirmed)
        except Exception:
            log.exception("freshness_failed", document_id=document_id, url=doc.url)
            await session.rollback()
            return Freshness(document_id, "unverified", confirmed)

        if refreshed.changed and "redis" in ctx:
            try:
                await queue_index(ctx, doc)
            except Exception:  # the answer must not fail because the queue is down
                log.exception("freshness_reindex_not_queued", document_id=document_id)
        if refreshed.result.outcome in ("ok", "not_modified"):
            return Freshness(document_id, "refreshed", doc.last_checked_at, refreshed.changed)
        return Freshness(document_id, "unverified", confirmed)


async def ensure_fresh(
    ctx: dict[str, Any],
    document_ids: Iterable[int],
    *,
    max_age: timedelta = MAX_AGE,
    fetch_timeout: float = TIMEOUT_SECONDS,
    now: Callable[[], datetime] = _utcnow,
) -> dict[int, Freshness]:
    """Check each document once, all in parallel. `ctx` holds sessionmaker, fetcher, storage
    and optionally redis (an arq pool), used to queue re-indexing of pages that changed."""
    ids = list(dict.fromkeys(document_ids))
    results = await asyncio.gather(*(_check(ctx, i, max_age, fetch_timeout, now) for i in ids))
    return {r.document_id: r for r in results}

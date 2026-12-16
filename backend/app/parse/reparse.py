"""Re-parse every stored page without fetching again: `uv run python -m app.parse.reparse`.

A parser change is not a change of the official page: no new version is written, but a
document whose parsed text changed is flagged for re-indexing (app/crawl/changes.py)."""

import asyncio
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.crawl.changes import record_reparsed
from app.crawl.storage import LocalStorage, RawStorage
from app.db.models import Document
from app.db.session import create_engine, create_sessionmaker
from app.observability.logging import configure_logging, get_logger
from app.parse.document import parse_raw

log = get_logger(__name__)


async def reparse_all(session: AsyncSession, storage: RawStorage) -> tuple[int, int]:
    """Returns (parsed, skipped). Skipped: a type we do not parse, a missing raw file, or a
    file the parser rejects (logged)."""
    parsed = skipped = 0
    now = datetime.now(UTC)
    docs = await session.scalars(select(Document).where(Document.raw_sha256.is_not(None)))
    for doc in docs:
        if doc.raw_sha256 is None:  # excluded by the query; keeps the type checker exact
            continue
        try:
            page = parse_raw(storage.get(doc.raw_sha256), doc.content_type, doc.url)
        except FileNotFoundError:
            log.warning("raw_missing", document_id=doc.id, url=doc.url)
            page = None
        except Exception:  # e.g. PdfError: one bad file must not stop the whole run
            log.exception("parse_failed", document_id=doc.id, url=doc.url)
            page = None
        if page is None:
            skipped += 1
            continue
        record_reparsed(session, doc, page, now)
        parsed += 1
    await session.commit()
    return parsed, skipped


async def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level, json=settings.log_json)
    engine = create_engine(settings.database_url)
    try:
        async with create_sessionmaker(engine)() as session:
            parsed, skipped = await reparse_all(session, LocalStorage(settings.storage_dir))
    finally:
        await engine.dispose()
    log.info("reparse_done", parsed=parsed, skipped=skipped)


if __name__ == "__main__":
    asyncio.run(main())

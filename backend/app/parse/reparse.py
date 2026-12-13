"""Re-parse every stored page without fetching again: `uv run python -m app.parse.reparse`."""

import asyncio

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.crawl.storage import LocalStorage, RawStorage
from app.db.models import Document
from app.db.session import create_engine, create_sessionmaker
from app.observability.logging import configure_logging, get_logger
from app.parse.document import apply_parsed, parse_raw

log = get_logger(__name__)


async def reparse_all(session: AsyncSession, storage: RawStorage) -> tuple[int, int]:
    """Returns (parsed, skipped). Skipped: not HTML yet, or the raw file is missing."""
    parsed = skipped = 0
    docs = await session.scalars(select(Document).where(Document.raw_sha256.is_not(None)))
    for doc in docs:
        if doc.raw_sha256 is None:  # excluded by the query; keeps the type checker exact
            continue
        try:
            page = parse_raw(storage.get(doc.raw_sha256), doc.content_type, doc.url)
        except FileNotFoundError:
            log.warning("raw_missing", document_id=doc.id, url=doc.url)
            page = None
        if page is None:
            skipped += 1
            continue
        apply_parsed(doc, page)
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

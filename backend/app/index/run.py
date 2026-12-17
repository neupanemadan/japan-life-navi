"""`make index`: build chunks and vectors (`uv run python -m app.index.run [--all]`)."""

import argparse
import asyncio
import sys

import httpx

from app.config import get_settings
from app.crawl.storage import LocalStorage
from app.db.session import create_engine, create_sessionmaker
from app.index.embeddings import EmbeddingError, build_embedder
from app.index.indexer import index_pending
from app.observability.logging import configure_logging, get_logger

log = get_logger(__name__)


async def main(all_documents: bool) -> int:
    settings = get_settings()
    configure_logging(settings.log_level, json=settings.log_json)
    engine = create_engine(settings.database_url)
    try:
        async with (
            httpx.AsyncClient(timeout=settings.embedding_timeout_seconds) as client,
            create_sessionmaker(engine)() as session,
        ):
            embedder = build_embedder(settings, client)
            report = await index_pending(
                session, LocalStorage(settings.storage_dir), embedder, all_documents
            )
    except EmbeddingError as exc:
        log.error("index_stopped", error=str(exc))
        return 1
    finally:
        await engine.dispose()
    log.info("index_done", documents=report.documents, chunks=report.chunks, failed=report.failed)
    return 1 if report.failed else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--all", action="store_true", help="rebuild every document")
    sys.exit(asyncio.run(main(parser.parse_args().all)))

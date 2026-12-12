"""Seed `data/sources.yaml` into the database: `uv run python -m app.seed [path]`."""

import asyncio
import sys
from pathlib import Path

from app.config import get_settings
from app.crawl.sources import load_sources, seed_sources
from app.db.session import create_engine, create_sessionmaker
from app.observability.logging import configure_logging, get_logger

DEFAULT_PATH = Path(__file__).resolve().parents[2] / "data" / "sources.yaml"


async def main(path: Path) -> None:
    settings = get_settings()
    configure_logging(settings.log_level, json=settings.log_json)
    log = get_logger("seed")

    entries = load_sources(path)
    engine = create_engine(settings.database_url)
    try:
        async with create_sessionmaker(engine)() as session:
            result = await seed_sources(session, entries)
    finally:
        await engine.dispose()
    log.info(
        "sources_seeded",
        file=str(path),
        total=len(entries),
        inserted=result.inserted,
        updated=result.updated,
        disabled=result.disabled,
    )


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_PATH))

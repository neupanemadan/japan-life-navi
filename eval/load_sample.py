"""Load the sample pages into your local database, to try the app before real sources exist.

    make sample-data

The sample pages are the test fixtures (URLs under https://www.isa.go.jp/test/corpus/). They
are for local development only: they are not real official pages. This refuses to run when
the database holds any other source, so crawled data is never replaced. `make seed` and
`make crawl` later replace the sample pages with the real link list.
"""

import asyncio
import sys

import httpx
from common import load_sample_corpus
from sqlalchemy import func, select

from app.config import get_settings
from app.db.models import Source
from app.db.session import create_engine, create_sessionmaker
from app.index.embeddings import build_embedder
from tests.corpus import BASE


async def main() -> int:
    settings = get_settings()
    if settings.app_env == "prod":
        print("refusing: sample pages are never loaded in production")
        return 1
    engine = create_engine(settings.database_url)
    try:
        async with create_sessionmaker(engine)() as session:
            other = await session.scalar(
                select(func.count()).select_from(Source).where(~Source.url.startswith(BASE))
            )
            if other:
                print(f"refusing: {other} real source(s) in the database would be replaced")
                return 1
            async with httpx.AsyncClient(timeout=settings.embedding_timeout_seconds) as http:
                await load_sample_corpus(session, build_embedder(settings, http))
            n = await session.scalar(select(func.count()).select_from(Source))
    finally:
        await engine.dispose()
    print(f"loaded {n} sample pages (local development only, not real official pages)")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

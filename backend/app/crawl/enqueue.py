"""Queue today's fetch job for every enabled source: `uv run python -m app.crawl.enqueue`."""

import asyncio

from arq import create_pool
from arq.connections import RedisSettings

from app.config import get_settings
from app.crawl.jobs import enqueue_fetch_all, today_tokyo
from app.db.session import create_engine, create_sessionmaker
from app.observability.logging import configure_logging, get_logger


async def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level, json=settings.log_json)
    day = today_tokyo()
    redis = await create_pool(RedisSettings.from_dsn(settings.redis_url))
    engine = create_engine(settings.database_url)
    try:
        async with create_sessionmaker(engine)() as session:
            queued, skipped = await enqueue_fetch_all(redis, session, day)
    finally:
        await engine.dispose()
        await redis.aclose()
    get_logger("enqueue").info("fetch_jobs_queued", day=str(day), queued=queued, skipped=skipped)


if __name__ == "__main__":
    asyncio.run(main())

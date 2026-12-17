"""Runs the real arq queue + worker against Redis. Needs TEST_REDIS_URL (a Redis DB that can be
flushed, e.g. redis://localhost:6379/15); skipped when unset."""

import os
from collections.abc import AsyncIterator, Iterator
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from arq import create_pool
from arq.connections import ArqRedis, RedisSettings
from arq.worker import Worker, func
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.crawl.fetcher import Fetcher
from app.crawl.jobs import enqueue_fetch_all, fetch_source
from app.crawl.storage import LocalStorage
from app.db.models import Chunk, Document, Source
from app.db.session import create_engine, create_sessionmaker
from app.index.indexer import index_document_job
from tests.fakes import FakeEmbedder

SITE = "https://www.isa.go.jp"
QUEUE = "test:crawl"
DAY = date(2026, 12, 13)


async def _no_sleep(_: float) -> None:
    return None


@pytest.fixture
async def redis() -> AsyncIterator[ArqRedis]:
    url = os.environ.get("TEST_REDIS_URL")
    if not url:
        pytest.skip("TEST_REDIS_URL not set")
    pool = await create_pool(RedisSettings.from_dsn(url), default_queue_name=QUEUE)
    await pool.flushdb()
    yield pool
    await pool.flushdb()
    await pool.aclose()


@pytest.fixture
def router() -> Iterator[respx.MockRouter]:
    with respx.mock(assert_all_called=False) as r:
        r.get(f"{SITE}/robots.txt").respond(404)
        r.get(url__startswith=f"{SITE}/test/").respond(200, content=b"page")
        yield r


@pytest.fixture
async def ctx(db_url: str, tmp_path: Path) -> AsyncIterator[dict[str, Any]]:
    engine = create_engine(db_url)
    async with httpx.AsyncClient() as client:
        yield {
            "sessionmaker": create_sessionmaker(engine),
            "fetcher": Fetcher(client, user_agent="TestBot/1.0 (test)", sleep=_no_sleep),
            "storage": LocalStorage(tmp_path),
            "embedder": FakeEmbedder(),
        }
    await engine.dispose()


async def test_enqueue_is_idempotent_and_worker_fetches_all(
    session: AsyncSession, redis: ArqRedis, ctx: dict[str, Any], router: respx.MockRouter
) -> None:
    await session.execute(delete(Source))
    session.add_all(
        [
            Source(
                url=f"{SITE}/test/{n}.html",
                agency="ISA",
                topic="visa",
                lang="ja",
                kind="html",
                enabled=enabled,
            )
            for n, enabled in (("a", True), ("b", True), ("off", False))
        ]
    )
    await session.commit()

    assert await enqueue_fetch_all(redis, session, DAY) == (2, 0)  # disabled source not queued
    assert await enqueue_fetch_all(redis, session, DAY) == (0, 2)  # same day: already queued

    worker = Worker(
        [func(fetch_source, max_tries=1), func(index_document_job, name="index_document")],
        redis_pool=redis,
        queue_name=QUEUE,
        burst=True,
        ctx=ctx,
        handle_signals=False,
        poll_delay=0.01,
    )
    assert await worker.run_check() == 4  # 2 fetches, then 2 indexing jobs they queued

    assert await enqueue_fetch_all(redis, session, DAY) == (0, 2)  # results kept: still deduped
    session.expire_all()
    docs = (await session.scalars(select(Document).order_by(Document.url))).all()
    assert [(d.url.rsplit("/", 1)[1], d.http_status) for d in docs] == [
        ("a.html", 200),
        ("b.html", 200),
    ]
    for d in docs:
        assert not d.needs_reindex
    chunks = (await session.scalars(select(Chunk).order_by(Chunk.document_id))).all()
    assert [c.text for c in chunks] == ["page", "page"]
    assert all(c.embedding is not None for c in chunks)

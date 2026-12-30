"""Rate limits and the daily cap on a real Redis (ADR-014). Needs TEST_REDIS_URL (a DB that
can be wiped, e.g. redis://localhost:6379/15)."""

import asyncio
import os
from collections.abc import AsyncIterator
from datetime import datetime

import pytest
from redis.asyncio import Redis

from app.auth.limits import LimiterUnavailableError, LimitExceededError, Limits, RateLimiter
from app.deadlines.calculator import TOKYO


@pytest.fixture
async def redis() -> AsyncIterator[Redis]:
    url = os.environ.get("TEST_REDIS_URL")
    if not url:
        pytest.skip("TEST_REDIS_URL not set")
    client: Redis = Redis.from_url(url)
    await client.flushdb()
    try:
        yield client
    finally:
        await client.flushdb()
        await client.aclose()


def limiter(redis: Redis, user: int = 3, client: int = 100, daily: int = 5) -> RateLimiter:
    return RateLimiter(redis, Limits(user, client, daily))


async def test_user_bucket(redis: Redis) -> None:
    rl = limiter(redis, user=3)
    for _ in range(3):
        await rl.check("alice", "web")
    with pytest.raises(LimitExceededError) as exc:
        await rl.check("alice", "web")
    assert exc.value.kind == "user"
    assert 1 <= exc.value.retry_after <= 20  # one token comes back every 20 s
    await rl.check("bob", "web")  # other users are not affected


async def test_client_bucket_is_shared_by_users(redis: Redis) -> None:
    rl = limiter(redis, user=10, client=2)
    await rl.check("alice", "mcp")
    await rl.check("bob", "mcp")
    with pytest.raises(LimitExceededError) as exc:
        await rl.check("carol", "mcp")
    assert exc.value.kind == "client"


async def test_concurrent_requests_cannot_overspend(redis: Redis) -> None:
    rl = limiter(redis, user=5)
    results = await asyncio.gather(
        *(rl.check("alice", "web") for _ in range(20)), return_exceptions=True
    )
    assert sum(r is None for r in results) == 5


async def test_daily_cap_counts_questions_only(redis: Redis) -> None:
    rl = limiter(redis, user=100, daily=2)
    await rl.check("alice", "web")  # not a question
    await rl.check("alice", "web", question=True)
    await rl.check("alice", "web", question=True)
    with pytest.raises(LimitExceededError) as exc:
        await rl.check("alice", "web", question=True)
    assert exc.value.kind == "daily"
    assert 0 < exc.value.retry_after <= 24 * 3600
    assert await redis.ttl(f"cap:alice:{datetime.now(TOKYO).date().isoformat()}") > 0


async def test_daily_cap_resets_at_tokyo_midnight(redis: Redis) -> None:
    rl = limiter(redis, daily=1)
    late = datetime(2027, 1, 4, 23, 59, 30, tzinfo=TOKYO)
    await rl._count_question("alice", late)
    with pytest.raises(LimitExceededError) as exc:
        await rl._count_question("alice", late)
    assert exc.value.retry_after == 30
    await rl._count_question("alice", datetime(2027, 1, 5, 0, 0, 1, tzinfo=TOKYO))


async def test_redis_down_fails_closed() -> None:
    down: Redis = Redis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=0.2)
    try:
        with pytest.raises(LimiterUnavailableError):
            await limiter(down).check("alice", "web")
    finally:
        await down.aclose()

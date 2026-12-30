"""Rate limits and the daily question cap, in Redis (plan §11, ADR-014).

- Token bucket per user and per client: `limit` requests per minute, refilled continuously.
  The bucket is updated in one Lua script, so concurrent requests cannot both take the last
  token.
- Daily cap per user on questions (`/api/ask` and new plans), counted per Tokyo day.
Redis is required: if it cannot be reached the request is refused (fail closed), because these
limits also protect the LLM budget.
"""

import math
from dataclasses import dataclass
from datetime import datetime, timedelta

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.deadlines.calculator import TOKYO

# KEYS[1] bucket; ARGV: capacity, refill per second. Returns {allowed, retry_after_ms}.
BUCKET_SCRIPT = """
local capacity = tonumber(ARGV[1])
local rate = tonumber(ARGV[2])
local now = redis.call('TIME')
local t = tonumber(now[1]) + tonumber(now[2]) / 1000000
local state = redis.call('HMGET', KEYS[1], 'tokens', 'at')
local tokens = tonumber(state[1]) or capacity
local at = tonumber(state[2]) or t
tokens = math.min(capacity, tokens + (t - at) * rate)
local allowed = 0
local wait = 0
if tokens >= 1 then
  tokens = tokens - 1
  allowed = 1
else
  wait = math.ceil((1 - tokens) / rate * 1000)
end
redis.call('HSET', KEYS[1], 'tokens', tokens, 'at', t)
redis.call('EXPIRE', KEYS[1], math.ceil(capacity / rate) + 60)
return {allowed, wait}
"""


class LimitExceededError(Exception):
    def __init__(self, kind: str, retry_after: int) -> None:
        super().__init__(kind)
        self.kind = kind  # user | client | daily
        self.retry_after = retry_after


class LimiterUnavailableError(Exception):
    pass


@dataclass(frozen=True)
class Limits:
    per_user_per_minute: int
    per_client_per_minute: int
    questions_per_day: int


class RateLimiter:
    def __init__(self, redis: Redis, limits: Limits) -> None:
        self._redis = redis
        self._limits = limits
        self._bucket = redis.register_script(BUCKET_SCRIPT)

    async def _take(self, key: str, per_minute: int, kind: str) -> None:
        allowed, wait_ms = await self._bucket(keys=[key], args=[per_minute, per_minute / 60])
        if not int(allowed):
            raise LimitExceededError(kind, max(1, math.ceil(int(wait_ms) / 1000)))

    async def check(self, subject: str, client_id: str, question: bool = False) -> None:
        """Raises LimitExceededError or LimiterUnavailableError."""
        try:
            await self._take(f"rl:user:{subject}", self._limits.per_user_per_minute, "user")
            await self._take(f"rl:client:{client_id}", self._limits.per_client_per_minute, "client")
            if question:
                await self._count_question(subject)
        except RedisError as exc:
            raise LimiterUnavailableError(str(exc)) from exc

    async def _count_question(self, subject: str, now: datetime | None = None) -> None:
        now = (now or datetime.now(TOKYO)).astimezone(TOKYO)
        key = f"cap:{subject}:{now.date().isoformat()}"
        count = int(await self._redis.incr(key))
        if count == 1:
            await self._redis.expire(key, 2 * 24 * 3600)
        if count > self._limits.questions_per_day:
            midnight = datetime.combine(now.date() + timedelta(days=1), datetime.min.time(), TOKYO)
            raise LimitExceededError("daily", max(1, math.ceil((midnight - now).total_seconds())))

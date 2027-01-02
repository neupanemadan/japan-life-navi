"""Polite HTTP fetcher (docs/PROJECT_PLAN.md §7.2).

- Only https URLs on the allowlist, checked again on every redirect hop.
- Obeys robots.txt (cached per host) including Crawl-delay.
- At least `min_delay` seconds between requests to the same host (robots.txt requests included).
- Conditional GET with If-None-Match / If-Modified-Since.
- Retries timeouts, network errors, 429 and 5xx with exponential backoff (honours Retry-After).
- Stops reading a response once it exceeds `max_bytes`.
"""

import asyncio
import time
from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from typing import Literal
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from app.crawl.allowlist import is_fetchable_url
from app.observability.logging import get_logger

log = get_logger(__name__)

Clock = Callable[[], float]
Sleep = Callable[[float], Awaitable[None]]
Outcome = Literal["ok", "not_modified", "http_error", "blocked", "error"]

MAX_REDIRECTS = 5
MAX_RETRY_AFTER_SECONDS = 60.0
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})


@dataclass(frozen=True)
class FetchResult:
    url: str
    final_url: str
    outcome: Outcome
    status: int | None = None
    body: bytes | None = None
    content_type: str | None = None
    etag: str | None = None
    last_modified: str | None = None
    reason: str | None = None


class RobotsRules:
    """Parsed robots.txt, or a blanket allow/deny when there is no usable file."""

    def __init__(self, parser: RobotFileParser | None = None, *, allow: bool = False) -> None:
        self._parser = parser
        self._allow = allow

    @classmethod
    def parse(cls, text: str) -> "RobotsRules":
        parser = RobotFileParser()
        parser.parse(text.splitlines())
        return cls(parser)

    def can_fetch(self, agent: str, url: str) -> bool:
        return self._parser.can_fetch(agent, url) if self._parser else self._allow

    def crawl_delay(self, agent: str) -> float | None:
        delay = self._parser.crawl_delay(agent) if self._parser else None
        return float(delay) if delay is not None else None


ALLOW_ALL = RobotsRules(allow=True)
DENY_ALL = RobotsRules(allow=False)


class DomainRateLimiter:
    """Allows one request per host every `delay` seconds. Requests to one host queue up."""

    def __init__(self, min_delay: float, clock: Clock, sleep: Sleep) -> None:
        self.min_delay = min_delay
        self._clock = clock
        self._sleep = sleep
        self._next_at: dict[str, float] = {}
        self._locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    async def wait(self, host: str, delay: float | None = None) -> None:
        gap = max(self.min_delay, delay or 0.0)
        async with self._locks[host]:
            now = self._clock()
            start = max(now, self._next_at.get(host, now))
            if start > now:
                await self._sleep(start - now)
            self._next_at[host] = start + gap


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("Retry-After")
    if not value:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            seconds = parsedate_to_datetime(value).timestamp() - time.time()
        except (TypeError, ValueError):
            return None
    return min(max(seconds, 0.0), MAX_RETRY_AFTER_SECONDS)


class Fetcher:
    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        user_agent: str,
        min_delay: float = 3.0,
        max_retries: int = 3,
        max_bytes: int = 20 * 1024 * 1024,
        backoff_base: float = 1.0,
        robots_ttl: float = 24 * 3600,
        is_allowed: Callable[[str], bool] = is_fetchable_url,
        clock: Clock = time.monotonic,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self._client = client
        self.user_agent = user_agent
        self._robots_agent = user_agent.split("/", 1)[0]
        self.max_retries = max_retries
        self.max_bytes = max_bytes
        self.backoff_base = backoff_base
        self.robots_ttl = robots_ttl
        self._is_allowed = is_allowed
        self._clock = clock
        self._sleep = sleep
        self._limiter = DomainRateLimiter(min_delay, clock, sleep)
        self._robots: dict[str, tuple[float, RobotsRules]] = {}
        self._robots_locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    async def fetch(
        self, url: str, *, etag: str | None = None, last_modified: str | None = None
    ) -> FetchResult:
        current = url
        for _ in range(MAX_REDIRECTS + 1):
            if not self._is_allowed(current):
                return FetchResult(url, current, "blocked", reason="not_allowlisted")
            robots = await self._robots_for(current)
            if not robots.can_fetch(self._robots_agent, current):
                return FetchResult(url, current, "blocked", reason="robots_disallow")

            headers = {}
            if etag:
                headers["If-None-Match"] = etag
            if last_modified:
                headers["If-Modified-Since"] = last_modified
            result = await self._get_with_retries(url, current, headers, robots)
            if isinstance(result, FetchResult):
                return result
            current = result  # redirect target; check allowlist + robots again
        return FetchResult(url, current, "error", reason="too_many_redirects")

    async def _get_with_retries(
        self, url: str, current: str, headers: dict[str, str], robots: RobotsRules
    ) -> FetchResult | str:
        crawl_delay = robots.crawl_delay(self._robots_agent)
        extra_wait = 0.0
        last_reason = "unknown"
        last_status: int | None = None
        for attempt in range(self.max_retries + 1):
            if attempt:
                await self._sleep(max(extra_wait, self.backoff_base * 2 ** (attempt - 1)))
            await self._limiter.wait(_host(current), crawl_delay)
            try:
                async with self._client.stream("GET", current, headers=headers) as resp:
                    # Note: httpx's `is_redirect` is true for every 3xx, including 304.
                    if resp.has_redirect_location:
                        return urljoin(current, resp.headers["Location"])
                    if resp.status_code in RETRY_STATUSES:
                        extra_wait = _retry_after(resp) or 0.0
                        last_status = resp.status_code
                        last_reason = f"http_{resp.status_code}"
                        log.info(
                            "fetch_retry", url=current, status=resp.status_code, attempt=attempt + 1
                        )
                        continue
                    return await self._read(url, current, resp)
            except httpx.TimeoutException:
                last_status, last_reason = None, "timeout"
            except httpx.TransportError as exc:
                last_status, last_reason = None, f"network_{type(exc).__name__}"
            extra_wait = 0.0
            log.info("fetch_retry", url=current, reason=last_reason, attempt=attempt + 1)

        outcome: Outcome = "http_error" if last_status else "error"
        return FetchResult(
            url, current, outcome, last_status, reason=f"{last_reason}_after_retries"
        )

    async def _read(self, url: str, current: str, resp: httpx.Response) -> FetchResult:
        validators = {
            "etag": resp.headers.get("ETag"),
            "last_modified": resp.headers.get("Last-Modified"),
        }
        if resp.status_code == 304:
            return FetchResult(url, current, "not_modified", 304, **validators)
        if resp.status_code != 200:
            return FetchResult(
                url, current, "http_error", resp.status_code, reason=f"http_{resp.status_code}"
            )
        chunks: list[bytes] = []
        size = 0
        async for chunk in resp.aiter_bytes():
            size += len(chunk)
            if size > self.max_bytes:
                return FetchResult(url, current, "error", 200, reason="too_large")
            chunks.append(chunk)
        return FetchResult(
            url,
            current,
            "ok",
            200,
            body=b"".join(chunks),
            content_type=resp.headers.get("Content-Type"),
            **validators,
        )

    async def _robots_for(self, url: str) -> RobotsRules:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        async with self._robots_locks[origin]:
            cached = self._robots.get(origin)
            if cached and self._clock() < cached[0]:
                return cached[1]
            parser, ttl = await self._load_robots(origin)
            self._robots[origin] = (self._clock() + ttl, parser)
            return parser

    async def _load_robots(self, origin: str) -> tuple[RobotsRules, float]:
        """Rules for robots.txt responses (conservative reading of RFC 9309):
        200 → parse; 401/403 → deny all; other 4xx → allow all;
        5xx or network error → deny all, and try again in an hour.
        Redirects are followed (max 5) only to allowlisted URLs."""
        target = f"{origin}/robots.txt"
        for _ in range(MAX_REDIRECTS + 1):
            if not self._is_allowed(target):
                return DENY_ALL, self.robots_ttl
            await self._limiter.wait(_host(target))
            try:
                resp = await self._client.get(target)
            except httpx.HTTPError as exc:
                log.warning("robots_unreachable", origin=origin, error=type(exc).__name__)
                return DENY_ALL, 3600.0
            if not resp.has_redirect_location:
                break
            target = urljoin(target, resp.headers["Location"])
        else:
            return DENY_ALL, 3600.0

        status = resp.status_code
        if status == 200:
            return RobotsRules.parse(resp.text), self.robots_ttl
        if status >= 500:
            log.warning("robots_deny_all", origin=origin, status=status)
            return DENY_ALL, 3600.0
        if status in (401, 403) or 300 <= status < 400:
            log.warning("robots_deny_all", origin=origin, status=status)
            return DENY_ALL, self.robots_ttl
        return ALLOW_ALL, self.robots_ttl


def build_client(user_agent: str, timeout: float) -> httpx.AsyncClient:
    """HTTP client for crawling. Redirects are followed by the Fetcher, not httpx."""
    return httpx.AsyncClient(
        headers={"User-Agent": user_agent, "Accept-Language": "ja,en;q=0.8"},
        timeout=httpx.Timeout(timeout),
        follow_redirects=False,
    )

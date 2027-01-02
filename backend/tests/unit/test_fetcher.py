from collections.abc import AsyncIterator, Iterator
from typing import Any

import httpx
import pytest
import respx

from app.crawl.fetcher import Fetcher

UA = "JapanLifeNaviBot/0.1 (+https://example.test)"
SITE = "https://www.isa.go.jp"
PAGE = f"{SITE}/en/page.html"
ROBOTS = f"{SITE}/robots.txt"
OPEN_ROBOTS = "User-agent: *\nDisallow: /private/\n"


class FakeClock:
    """Replaces time.monotonic and asyncio.sleep so tests never really wait."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def router() -> Iterator[respx.MockRouter]:
    with respx.mock(assert_all_called=False) as r:
        r.get(ROBOTS).respond(200, text=OPEN_ROBOTS)
        yield r


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(headers={"User-Agent": UA}, follow_redirects=False) as c:
        yield c


@pytest.fixture
def fetcher(client: httpx.AsyncClient, clock: FakeClock) -> Fetcher:
    return make_fetcher(client, clock)


def make_fetcher(client: httpx.AsyncClient, clock: FakeClock, **kw: Any) -> Fetcher:
    return Fetcher(client, user_agent=UA, clock=clock, sleep=clock.sleep, **kw)


async def test_200_returns_body_and_validators(fetcher: Fetcher, router: respx.MockRouter) -> None:
    route = router.get(PAGE).respond(
        200,
        content="<html>在留</html>".encode(),
        headers={"Content-Type": "text/html", "ETag": '"v1"', "Last-Modified": "Mon, 01 Dec"},
    )
    result = await fetcher.fetch(PAGE)

    assert result.outcome == "ok"
    assert result.status == 200
    assert result.body == "<html>在留</html>".encode()
    assert (result.etag, result.last_modified) == ('"v1"', "Mon, 01 Dec")
    assert result.content_type == "text/html"
    assert route.calls.last.request.headers["User-Agent"] == UA


async def test_conditional_get_and_304(fetcher: Fetcher, router: respx.MockRouter) -> None:
    route = router.get(PAGE).respond(304, headers={"ETag": '"v1"'})
    result = await fetcher.fetch(PAGE, etag='"v1"', last_modified="Mon, 01 Dec")

    assert result.outcome == "not_modified"
    assert result.status == 304
    assert result.body is None
    sent = route.calls.last.request.headers
    assert (sent["If-None-Match"], sent["If-Modified-Since"]) == ('"v1"', "Mon, 01 Dec")


async def test_404_is_not_retried(fetcher: Fetcher, router: respx.MockRouter) -> None:
    route = router.get(PAGE).respond(404)
    result = await fetcher.fetch(PAGE)

    assert (result.outcome, result.status) == ("http_error", 404)
    assert route.call_count == 1


async def test_timeout_is_retried_with_backoff_then_fails(
    fetcher: Fetcher, router: respx.MockRouter, clock: FakeClock
) -> None:
    route = router.get(PAGE).mock(side_effect=httpx.ConnectTimeout("slow"))
    result = await fetcher.fetch(PAGE)

    assert result.outcome == "error"
    assert result.reason == "timeout_after_retries"
    assert route.call_count == 4  # 1 try + 3 retries
    # robots.txt at t=0, then the page 3 s later. Backoff sleeps (1, 2, 4 s) count towards the
    # 3 s per-host gap, so the limiter only tops up the rest: tries at t=3, 6, 9 and 13.
    assert clock.sleeps == [3.0, 1.0, 2.0, 2.0, 1.0, 4.0]
    assert clock.now == 13.0


async def test_5xx_then_success(fetcher: Fetcher, router: respx.MockRouter) -> None:
    route = router.get(PAGE)
    route.side_effect = [httpx.Response(503), httpx.Response(200, content=b"ok")]
    result = await fetcher.fetch(PAGE)

    assert (result.outcome, result.body) == ("ok", b"ok")
    assert route.call_count == 2


async def test_429_waits_for_retry_after(
    fetcher: Fetcher, router: respx.MockRouter, clock: FakeClock
) -> None:
    route = router.get(PAGE)
    route.side_effect = [
        httpx.Response(429, headers={"Retry-After": "30"}),
        httpx.Response(200, content=b"ok"),
    ]
    result = await fetcher.fetch(PAGE)

    assert result.outcome == "ok"
    assert 30.0 in clock.sleeps


async def test_5xx_every_time_gives_http_error(fetcher: Fetcher, router: respx.MockRouter) -> None:
    router.get(PAGE).respond(502)
    result = await fetcher.fetch(PAGE)

    assert (result.outcome, result.status, result.reason) == (
        "http_error",
        502,
        "http_502_after_retries",
    )


async def test_robots_disallow_blocks_without_requesting_page(
    fetcher: Fetcher, router: respx.MockRouter
) -> None:
    private = f"{SITE}/private/x.html"
    route = router.get(private).respond(200)
    result = await fetcher.fetch(private)

    assert (result.outcome, result.reason) == ("blocked", "robots_disallow")
    assert route.call_count == 0


@pytest.mark.parametrize(
    ("robots_status", "allowed"),
    [(404, True), (410, True), (401, False), (403, False), (500, False), (503, False)],
)
async def test_robots_status_rules(
    client: httpx.AsyncClient, clock: FakeClock, robots_status: int, allowed: bool
) -> None:
    with respx.mock(assert_all_called=False) as router:
        router.get(ROBOTS).respond(robots_status)
        router.get(PAGE).respond(200, content=b"ok")
        result = await make_fetcher(client, clock).fetch(PAGE)
    assert (result.outcome == "ok") is allowed


async def test_robots_network_error_blocks(client: httpx.AsyncClient, clock: FakeClock) -> None:
    with respx.mock(assert_all_called=False) as router:
        router.get(ROBOTS).mock(side_effect=httpx.ConnectError("down"))
        result = await make_fetcher(client, clock).fetch(PAGE)
    assert (result.outcome, result.reason) == ("blocked", "robots_disallow")


async def test_robots_is_cached_per_host(fetcher: Fetcher, router: respx.MockRouter) -> None:
    router.get(PAGE).respond(200)
    router.get(f"{SITE}/other.html").respond(200)
    await fetcher.fetch(PAGE)
    await fetcher.fetch(f"{SITE}/other.html")
    assert router.routes[0].call_count == 1  # the robots.txt route


async def test_waits_between_requests_to_same_host_only(
    fetcher: Fetcher, router: respx.MockRouter, clock: FakeClock
) -> None:
    other_site = "https://www.nenkin.go.jp"
    router.get(PAGE).respond(200)
    router.get(f"{SITE}/b.html").respond(200)
    router.get(f"{other_site}/robots.txt").respond(404)
    router.get(f"{other_site}/a.html").respond(200)

    await fetcher.fetch(PAGE)  # robots.txt at t=0, page at t=3
    assert clock.now == 3.0
    await fetcher.fetch(f"{other_site}/a.html")  # new host: robots at t=3, page at t=6
    assert clock.now == 6.0
    await fetcher.fetch(f"{SITE}/b.html")  # isa.go.jp last used at t=3, so t=6 is fine
    assert clock.now == 6.0
    await fetcher.fetch(f"{SITE}/b.html")  # must wait until t=9
    assert clock.now == 9.0


async def test_robots_crawl_delay_raises_the_delay(
    client: httpx.AsyncClient, clock: FakeClock
) -> None:
    with respx.mock(assert_all_called=False) as router:
        router.get(ROBOTS).respond(200, text="User-agent: *\nCrawl-delay: 10\n")
        router.get(PAGE).respond(200)
        fetcher = make_fetcher(client, clock)
        await fetcher.fetch(PAGE)
        start = clock.now
        await fetcher.fetch(PAGE)
    assert clock.now - start == 10.0


async def test_follows_redirect_within_allowlist(
    fetcher: Fetcher, router: respx.MockRouter
) -> None:
    target = f"{SITE}/en/new.html"
    router.get(PAGE).respond(301, headers={"Location": "/en/new.html"})
    router.get(target).respond(200, content=b"moved")
    result = await fetcher.fetch(PAGE)

    assert (result.outcome, result.final_url, result.body) == ("ok", target, b"moved")
    assert result.url == PAGE


async def test_redirect_off_allowlist_is_blocked(
    fetcher: Fetcher, router: respx.MockRouter
) -> None:
    evil = router.get("https://evil.example.com/").respond(200)
    router.get(PAGE).respond(302, headers={"Location": "https://evil.example.com/"})
    result = await fetcher.fetch(PAGE)

    assert (result.outcome, result.reason) == ("blocked", "not_allowlisted")
    assert evil.call_count == 0


async def test_redirect_loop_stops(fetcher: Fetcher, router: respx.MockRouter) -> None:
    router.get(PAGE).respond(302, headers={"Location": PAGE})
    result = await fetcher.fetch(PAGE)
    assert (result.outcome, result.reason) == ("error", "too_many_redirects")


async def test_not_allowlisted_url_makes_no_request(
    fetcher: Fetcher, router: respx.MockRouter
) -> None:
    route = router.get("https://example.com/").respond(200)
    result = await fetcher.fetch("https://example.com/")
    assert (result.outcome, result.reason) == ("blocked", "not_allowlisted")
    assert route.call_count == 0


async def test_response_over_size_limit_is_rejected(
    client: httpx.AsyncClient, router: respx.MockRouter, clock: FakeClock
) -> None:
    router.get(PAGE).respond(200, content=b"x" * 101)
    result = await make_fetcher(client, clock, max_bytes=100).fetch(PAGE)
    assert (result.outcome, result.reason, result.body) == ("error", "too_large", None)


async def test_robots_redirect_is_followed_within_allowlist(
    client: httpx.AsyncClient, clock: FakeClock
) -> None:
    with respx.mock(assert_all_called=False) as router:
        router.get(ROBOTS).respond(301, headers={"Location": "https://isa.go.jp/robots.txt"})
        router.get("https://isa.go.jp/robots.txt").respond(200, text="User-agent: *\nDisallow: /\n")
        router.get(PAGE).respond(200)
        result = await make_fetcher(client, clock).fetch(PAGE)
    assert (result.outcome, result.reason) == ("blocked", "robots_disallow")


async def test_robots_redirect_off_allowlist_denies(
    client: httpx.AsyncClient, clock: FakeClock
) -> None:
    with respx.mock(assert_all_called=False) as router:
        router.get(ROBOTS).respond(302, headers={"Location": "https://evil.example.com/robots.txt"})
        evil = router.get("https://evil.example.com/robots.txt").respond(200, text="")
        result = await make_fetcher(client, clock).fetch(PAGE)
    assert (result.outcome, evil.call_count) == ("blocked", 0)


async def test_3xx_without_location_is_an_http_error(
    fetcher: Fetcher, router: respx.MockRouter
) -> None:
    router.get(PAGE).respond(301)
    result = await fetcher.fetch(PAGE)
    assert (result.outcome, result.status) == ("http_error", 301)


async def test_sample_pages_are_blocked_without_a_request(
    fetcher: Fetcher, router: respx.MockRouter
) -> None:
    route = router.get(url__startswith="https://www.isa.go.jp/test/").respond(200, text="ok")
    result = await fetcher.fetch("https://www.isa.go.jp/test/corpus/renewal.pdf")
    assert result.outcome == "blocked" and result.reason == "not_allowlisted"
    assert not route.called

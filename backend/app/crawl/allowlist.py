"""Domains we are allowed to crawl (docs/PROJECT_PLAN.md §7.1).

A URL is allowed if its host is one of these domains or a subdomain of one.
City domains are added here after Madan picks them and reviews their terms of use.

The sample pages (test fixtures, also loaded by `make sample-data`) have made-up URLs under
`SAMPLE_PREFIX`. The fetcher checks `is_fetchable_url`, which refuses them: neither the daily
crawl nor the freshness re-check ever requests a page that does not exist.
"""

from urllib.parse import urlsplit

ALLOWED_DOMAINS: frozenset[str] = frozenset(
    {
        "isa.go.jp",
        "moj.go.jp",
        "mhlw.go.jp",  # includes hellowork.mhlw.go.jp
        "nenkin.go.jp",
        "nta.go.jp",
    }
)


SAMPLE_PREFIX = "https://www.isa.go.jp/test/corpus/"


def is_sample_url(url: str) -> bool:
    return url.startswith(SAMPLE_PREFIX)


def is_allowed_url(url: str, allowed: frozenset[str] = ALLOWED_DOMAINS) -> bool:
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.username or parts.password or parts.port:
        return False
    host = (parts.hostname or "").rstrip(".").lower()
    return any(host == d or host.endswith("." + d) for d in allowed)


def is_fetchable_url(url: str) -> bool:
    """What the fetcher may request: an allowlisted URL that is not a sample page."""
    return is_allowed_url(url) and not is_sample_url(url)

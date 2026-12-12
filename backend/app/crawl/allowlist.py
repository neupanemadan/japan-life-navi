"""Domains we are allowed to crawl (docs/PROJECT_PLAN.md §7.1).

A URL is allowed if its host is one of these domains or a subdomain of one.
City domains are added here after Madan picks them and reviews their terms of use.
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


def is_allowed_url(url: str, allowed: frozenset[str] = ALLOWED_DOMAINS) -> bool:
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.username or parts.password or parts.port:
        return False
    host = (parts.hostname or "").rstrip(".").lower()
    return any(host == d or host.endswith("." + d) for d in allowed)

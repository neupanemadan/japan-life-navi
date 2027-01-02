import pytest

from app.crawl.allowlist import is_allowed_url, is_fetchable_url, is_sample_url


@pytest.mark.parametrize(
    "url",
    [
        "https://www.isa.go.jp/en/applications/procedures/index.html",
        "https://isa.go.jp/",
        "https://www.hellowork.mhlw.go.jp/",
        "https://WWW.NTA.GO.JP/taxes/",
        "https://www.nenkin.go.jp./",
    ],
)
def test_allowed(url: str) -> None:
    assert is_allowed_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "http://www.isa.go.jp/",  # not https
        "https://evilisa.go.jp/",  # lookalike, not a subdomain
        "https://isa.go.jp.evil.com/",  # allowlisted name as a prefix
        "https://www.example.com/?u=isa.go.jp",  # domain only in the query
        "https://user:pass@www.isa.go.jp/",  # credentials in URL
        "https://www.isa.go.jp:8443/",  # non-default port
        "https://www.city.example.lg.jp/",  # city not chosen yet
        "not a url",
        "",
    ],
)
def test_rejected(url: str) -> None:
    assert not is_allowed_url(url)


def test_sample_pages_are_never_fetched() -> None:
    """`make sample-data` pages have made-up URLs on a real government host."""
    sample = "https://www.isa.go.jp/test/corpus/renewal.pdf"
    assert is_sample_url(sample) and is_allowed_url(sample)  # an official host, for rule files
    assert not is_fetchable_url(sample)
    assert is_fetchable_url("https://www.isa.go.jp/en/procedures/index.html")
    assert not is_fetchable_url("https://example.com/")

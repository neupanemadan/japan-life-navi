from app.crawl.discover import pdf_links
from app.parse.html import parse_html

BASE = "https://www.isa.go.jp/applications/procedures/index.html"


def test_resolves_filters_and_dedupes() -> None:
    hrefs = [
        "/content/001.pdf",  # root-relative
        "002.PDF",  # relative, upper case
        "https://www.isa.go.jp/content/001.pdf#page=2",  # same file, fragment dropped
        "https://www.moj.go.jp/forms/a.pdf?v=3",  # other allowed domain, query kept
        "https://example.com/evil.pdf",  # not allowlisted
        "http://www.isa.go.jp/plain-http.pdf",  # not https
        "/content/page.html",  # not a PDF
        "javascript:void(0)",
        "mailto:info@isa.go.jp",
        "#top",
    ]
    assert pdf_links(hrefs, BASE) == [
        "https://www.isa.go.jp/content/001.pdf",
        "https://www.isa.go.jp/applications/procedures/002.PDF",
        "https://www.moj.go.jp/forms/a.pdf?v=3",
    ]


def test_limit_per_page() -> None:
    hrefs = [f"/c/{i}.pdf" for i in range(50)]
    assert len(pdf_links(hrefs, BASE, limit=30)) == 30


def test_only_links_in_main_content_are_seen() -> None:
    page = parse_html(
        "<body><nav><a href='/menu.pdf'>menu</a></nav>"
        "<main><h1>Forms</h1><p>Download the <a href='/form.pdf'>application form</a> "
        "and read the <a href='/guide.pdf'>guide</a> before you apply.</p></main>"
        "<footer><a href='/privacy.pdf'>privacy</a></footer></body>"
    )
    assert pdf_links(page.links, BASE) == [
        "https://www.isa.go.jp/form.pdf",
        "https://www.isa.go.jp/guide.pdf",
    ]

"""Find PDFs linked from an allowed page (`follow_pdfs: true` in sources.yaml, plan §7.1).

Only links in the page's main content count (menus and footers are already removed by the
parser). A link must end in .pdf and be on the allowlist; at most MAX_PDFS_PER_PAGE are kept,
in page order.
"""

from urllib.parse import urljoin, urlsplit, urlunsplit

from app.crawl.allowlist import is_allowed_url

MAX_PDFS_PER_PAGE = 30


def pdf_links(hrefs: list[str], base_url: str, limit: int = MAX_PDFS_PER_PAGE) -> list[str]:
    found: list[str] = []
    for href in hrefs:
        if href.lower().startswith(("javascript:", "mailto:", "tel:", "#")):
            continue
        parts = urlsplit(urljoin(base_url, href))
        url = urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, ""))  # no #fragment
        if not parts.path.lower().endswith(".pdf") or not is_allowed_url(url):
            continue
        if url not in found:
            found.append(url)
        if len(found) == limit:
            break
    return found

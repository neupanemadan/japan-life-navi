"""Parse stored raw bytes and copy the results onto a document row."""

from urllib.parse import urlsplit

from app.db.models import Document
from app.parse.encoding import decode_html
from app.parse.html import ParsedPage, parse_html


def is_html(content_type: str | None, url: str) -> bool:
    if content_type:
        return "html" in content_type.lower()
    path = urlsplit(url).path.lower()
    return path.endswith((".html", ".htm", "/")) or "." not in path.rsplit("/", 1)[-1]


def parse_raw(body: bytes, content_type: str | None, url: str) -> ParsedPage | None:
    """Parsed page, or None for content we cannot parse yet (PDFs come on Day 6)."""
    if not is_html(content_type, url):
        return None
    return parse_html(decode_html(body, content_type))


def apply_parsed(doc: Document, page: ParsedPage) -> None:
    doc.title = page.title
    doc.content_text = page.markdown
    doc.page_updated_at = page.page_updated_at
    doc.page_updated_raw = page.page_updated_raw

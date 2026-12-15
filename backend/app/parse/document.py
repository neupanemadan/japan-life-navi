"""Parse stored raw bytes and copy the results onto a document row."""

from urllib.parse import urlsplit

from app.db.models import Document
from app.parse.encoding import decode_html
from app.parse.html import parse_html
from app.parse.model import ParsedPage
from app.parse.pdf import parse_pdf


def is_pdf(content_type: str | None, url: str, body: bytes = b"") -> bool:
    if body.startswith(b"%PDF-"):
        return True
    if content_type:
        return "pdf" in content_type.lower()
    return urlsplit(url).path.lower().endswith(".pdf")


def is_html(content_type: str | None, url: str) -> bool:
    if content_type:
        return "html" in content_type.lower()
    path = urlsplit(url).path.lower()
    return path.endswith((".html", ".htm", "/")) or "." not in path.rsplit("/", 1)[-1]


def parse_raw(body: bytes, content_type: str | None, url: str) -> ParsedPage | None:
    """Parsed page, or None for a type we do not parse. PDFs are recognised by their
    `%PDF-` signature too, since servers often send them as application/octet-stream.
    Raises PdfError for unreadable PDFs."""
    if is_pdf(content_type, url, body):
        return parse_pdf(body)
    if is_html(content_type, url):
        return parse_html(decode_html(body, content_type))
    return None


def apply_parsed(doc: Document, page: ParsedPage) -> None:
    doc.title = page.title
    doc.content_text = page.markdown
    doc.page_updated_at = page.page_updated_at
    doc.page_updated_raw = page.page_updated_raw

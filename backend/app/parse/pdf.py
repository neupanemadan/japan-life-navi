"""Turn an official PDF into page-numbered sections (docs/PROJECT_PLAN.md §7.3).

- Uses pdfplumber (MIT); see ADR-003 for why not PyMuPDF.
- One section per page, with its page number kept for citations.
- Tables become Markdown and stay in reading order: text lines and tables on a page are sorted
  by their position from the top. Text that sits inside a table is not repeated as a paragraph.
  A merged cell's text is kept in its first cell only (pdfplumber gives None for the rest).
- Lines are joined into paragraphs unless there is a vertical gap; a line wrap between
  two Japanese characters adds no space.
- Update date: same labelled-date rule as HTML (dates.py), over all pages.
- Encrypted, broken or very long PDFs raise PdfError.
"""

import io
import re
from typing import Any

import pdfplumber
from pdfplumber.page import Page

from app.parse.dates import extract_update_date
from app.parse.model import ParsedPage, Section, rows_to_markdown
from app.parse.normalize import clean_inline

MAX_PAGES = 300
PARAGRAPH_GAP = 0.8  # a gap larger than 0.8 × line height starts a new paragraph
_WORD_FILE_PREFIX = re.compile(r"^(microsoft (word|excel|powerpoint) - )", re.I)
_FILE_NAME = re.compile(r"\.(docx?|xlsx?|pptx?|pdf|jtd|odt)$", re.I)


class PdfError(Exception):
    """The PDF cannot be read: encrypted, damaged, or too long."""


def _inside(line: dict[str, Any], box: tuple[float, float, float, float]) -> bool:
    x0, top, x1, bottom = box
    mid_y = (line["top"] + line["bottom"]) / 2
    return bool(top <= mid_y <= bottom and line["x0"] < x1 and line["x1"] > x0)


def _paragraphs(lines: list[dict[str, Any]]) -> list[str]:
    paragraphs: list[list[str]] = []
    prev: dict[str, Any] | None = None
    for line in lines:
        height = line["bottom"] - line["top"]
        if prev is None or line["top"] - prev["bottom"] > PARAGRAPH_GAP * height:
            paragraphs.append([])
        paragraphs[-1].append(line["text"])
        prev = line
    # Joined with spaces; clean_inline drops the ones between Japanese characters.
    return [text for p in paragraphs if (text := clean_inline(" ".join(p)))]


def _page_blocks(page: Page) -> list[str]:
    tables = page.find_tables()
    boxes = [t.bbox for t in tables]
    lines = [ln for ln in page.extract_text_lines() if not any(_inside(ln, b) for b in boxes)]

    # (top, kind, payload) in reading order; text runs between tables become paragraphs.
    items: list[tuple[float, str, Any]] = [(ln["top"], "line", ln) for ln in lines]
    items += [(t.bbox[1], "table", t) for t in tables]
    items.sort(key=lambda i: i[0])

    blocks: list[str] = []
    run: list[dict[str, Any]] = []
    for _, kind, payload in items:
        if kind == "line":
            run.append(payload)
            continue
        blocks += _paragraphs(run)
        run = []
        if table := rows_to_markdown(payload.extract()):
            blocks.append(table)
    blocks += _paragraphs(run)
    return blocks


def _title(metadata: dict[str, Any], sections: list[Section]) -> str | None:
    raw = metadata.get("Title")
    title = raw.strip() if isinstance(raw, str) else ""
    title = _FILE_NAME.sub("", _WORD_FILE_PREFIX.sub("", title)).strip()
    if title and title.lower() not in ("untitled", "無題"):
        return title
    if sections and sections[0].blocks:
        first_line = sections[0].blocks[0].splitlines()[0]
        return first_line[:120] if not first_line.startswith("|") else None
    return None


def parse_pdf(body: bytes) -> ParsedPage:
    try:
        with pdfplumber.open(io.BytesIO(body)) as pdf:
            if len(pdf.pages) > MAX_PAGES:
                raise PdfError(f"too many pages: {len(pdf.pages)} > {MAX_PAGES}")
            sections = [
                Section(heading_path=(), level=0, blocks=blocks, page=page.page_number)
                for page in pdf.pages
                if (blocks := _page_blocks(page))
            ]
            metadata = dict(pdf.metadata or {})
    except PdfError:
        raise
    except Exception as exc:  # pdfminer raises many types for damaged/encrypted files
        raise PdfError(f"{type(exc).__name__}: {exc}") from exc

    all_text = "\n".join(s.text for s in sections)
    updated_at, updated_raw = extract_update_date(all_text)
    return ParsedPage(_title(metadata, sections), sections, updated_at, updated_raw)

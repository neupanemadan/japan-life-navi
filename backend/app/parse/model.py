"""What a parser returns, for HTML pages and PDFs alike."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date

from app.parse.normalize import clean_inline, normalize


@dataclass
class Section:
    heading_path: tuple[str, ...]  # e.g. ("所属機関に関する届出", "届出の方法", "窓口")
    level: int  # 0 for text before the first heading, and for PDF pages
    blocks: list[str] = field(default_factory=list)
    page: int | None = None  # PDF page number (1-based), for citations

    @property
    def heading(self) -> str:
        return self.heading_path[-1] if self.heading_path else ""

    @property
    def text(self) -> str:
        return "\n\n".join(self.blocks)


@dataclass
class ParsedPage:
    title: str | None
    sections: list[Section]
    page_updated_at: date | None
    page_updated_raw: str | None
    links: list[str] = field(default_factory=list)  # hrefs in the main content, as written

    @property
    def markdown(self) -> str:
        """Display text: headings as Markdown, original characters kept. PDF page starts are
        marked with an HTML comment, invisible when rendered: <!-- page 3 -->."""
        parts: list[str] = []
        page: int | None = None
        for s in self.sections:
            if s.page is not None and s.page != page:
                page = s.page
                parts.append(f"<!-- page {page} -->")
            if s.level:
                parts.append(f"{'#' * s.level} {s.heading}")
            parts.extend(s.blocks)
        return "\n\n".join(parts)

    @property
    def normalized_text(self) -> str:
        """NFKC text for hashing and search."""
        return normalize(self.markdown)


def rows_to_markdown(rows: Sequence[Sequence[str | None]]) -> str:
    """A grid of cells to a Markdown table; the first row is the header.
    Empty rows are dropped, short rows padded, `|` escaped, cell line breaks become spaces."""
    clean = [
        [clean_inline(c or "").replace("\n", " ").replace("|", "\\|") for c in row] for row in rows
    ]
    clean = [r for r in clean if any(r)]
    if not clean:
        return ""
    width = max(len(r) for r in clean)
    clean = [r + [""] * (width - len(r)) for r in clean]
    lines = ["| " + " | ".join(clean[0]) + " |", "|" + " --- |" * width]
    lines += ["| " + " | ".join(r) + " |" for r in clean[1:]]
    return "\n".join(lines)

"""Turn an official HTML page into clean sections (docs/PROJECT_PLAN.md §7.3).

1. Pick the main content: <main>, [role=main], then common Japanese CMS ids (#tmp_contents,
   #contents, #main …), else <body>.
2. Drop scripts, navigation, breadcrumbs (パンくず), sidebars, share buttons, and page
   headers/footers that hold no heading.
3. Walk the content in order: h1–h6 start sections and keep their hierarchy; paragraphs, lists,
   definition lists and tables (as Markdown) become blocks of the current section.
4. The update date is read from the whole page (it often sits in the footer); see dates.py.
"""

import re
from dataclasses import dataclass, field
from datetime import date

from selectolax.lexbor import LexborHTMLParser, LexborNode

from app.parse.dates import extract_update_date
from app.parse.normalize import LINE_BREAK, clean_inline, normalize

MAIN_SELECTORS = [
    "main",
    "[role=main]",
    "#tmp_contents",
    "#main-contents",
    "#main_contents",
    "#mainContents",
    "#contents",
    "#content",
    "#main",
    "article",
    ".contents",
    ".main",
]
MIN_MAIN_CHARS = 40

DROP_TAGS = [
    "script", "style", "noscript", "template", "iframe", "svg", "canvas", "form",
    "button", "input", "select", "textarea", "nav", "aside", "img", "video", "audio",
]  # fmt: skip
_BOILERPLATE = re.compile(
    r"(?:^|[-_ ])(?:breadcrumbs?|pankuzu|topic-?path|g-?nav|global-?nav|side-?nav|local-?nav|"
    r"l-?nav|sidebar|side-?menu|skip(?:-?link)?|page-?top|sns|share|social|print(?:-?btn)?|"
    r"header|footer|site-?header|site-?footer|banner)(?:$|[-_ ])",
    re.I,
)
HEADINGS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}
BLOCKS = {"p", "pre", "blockquote", "address", "figcaption", "caption", "summary"}
CONTAINERS = {
    "div", "section", "article", "main", "body", "header", "footer", "figure",
    "details", "center", "td", "th",
}  # fmt: skip


@dataclass
class Section:
    heading_path: tuple[str, ...]  # e.g. ("所属機関に関する届出", "届出の方法", "窓口")
    level: int  # 0 for text before the first heading
    blocks: list[str] = field(default_factory=list)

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

    @property
    def markdown(self) -> str:
        """Display text: headings as Markdown, original characters kept."""
        parts: list[str] = []
        for s in self.sections:
            if s.level:
                parts.append(f"{'#' * s.level} {s.heading}")
            parts.extend(s.blocks)
        return "\n\n".join(parts)

    @property
    def normalized_text(self) -> str:
        """NFKC text for hashing and search."""
        return normalize(self.markdown)


def _is_boilerplate(node: LexborNode) -> bool:
    attrs = node.attributes
    names = " ".join(filter(None, (attrs.get("id"), attrs.get("class"), attrs.get("role"))))
    if not names:
        return False
    if node.tag in ("header", "footer") or _BOILERPLATE.search(names):
        # Keep a header that carries the page heading (<article><header><h1>…).
        return node.css_first("h1, h2") is None
    return False


def _pick_main(doc: LexborHTMLParser) -> LexborNode | None:
    for selector in MAIN_SELECTORS:
        for node in doc.css(selector):
            if len(node.text(strip=True)) >= MIN_MAIN_CHARS:
                return node
    return doc.body


def _inline_text(node: LexborNode) -> str:
    return clean_inline(node.text(deep=True, separator=""))


def _table_to_markdown(table: LexborNode) -> str:
    """Rows and merged cells to a Markdown grid. A rowspan cell's text is repeated in each row
    it covers, so every row reads correctly on its own. A colspan cell fills its first column;
    the other columns it covers stay empty, so its text is never read as another column's."""
    grid: list[list[str]] = []
    pending: dict[tuple[int, int], str] = {}  # (row, col) -> text from a rowspan above
    own_rows = [row for row in table.css("tr") if _owner_table(row) == table.mem_id]
    for r, row in enumerate(own_rows):  # a nested table is flattened into its cell's text
        cells: list[str] = []
        col = 0
        for cell in row.iter():
            if cell.tag not in ("td", "th"):
                continue
            while (r, col) in pending:
                cells.append(pending.pop((r, col)))
                col += 1
            text = _inline_text(cell).replace("\n", " ").replace("|", "\\|")
            colspan = _span(cell, "colspan")
            rowspan = _span(cell, "rowspan")
            for c in range(col, col + colspan):
                value = text if c == col else ""
                cells.append(value)
                for extra in range(1, rowspan):
                    pending[(r + extra, c)] = value
            col += colspan
        while (r, col) in pending:
            cells.append(pending.pop((r, col)))
            col += 1
        if any(cells):
            grid.append(cells)
    if not grid:
        return ""
    width = max(len(r) for r in grid)
    rows = [r + [""] * (width - len(r)) for r in grid]
    lines = ["| " + " | ".join(rows[0]) + " |", "|" + " --- |" * width]
    lines += ["| " + " | ".join(r) + " |" for r in rows[1:]]
    return "\n".join(lines)


def _owner_table(node: LexborNode) -> int | None:
    parent = node.parent
    while parent is not None and parent.tag != "table":
        parent = parent.parent
    return parent.mem_id if parent is not None else None


def _span(cell: LexborNode, name: str) -> int:
    value = cell.attributes.get(name) or "1"
    return max(1, min(int(value), 50)) if value.isdigit() else 1


def _list_to_markdown(node: LexborNode, depth: int = 0) -> list[str]:
    lines: list[str] = []
    ordered = node.tag == "ol"
    n = 0
    for item in node.iter():
        if item.tag != "li":
            continue
        n += 1
        # The item's own text, without its sub-lists (those become indented lines).
        own: list[str] = []
        nested: list[LexborNode] = []
        for child in item.iter(include_text=True):
            if child.tag in ("ul", "ol"):
                nested.append(child)
            elif child.tag == "-text":
                own.append(child.text_content or "")
            else:
                own.append(child.text(deep=True, separator=""))
        text = clean_inline("".join(own)).replace("\n", " ")
        bullet = f"{n}." if ordered else "-"
        if text:
            lines.append(f"{'  ' * depth}{bullet} {text}")
        for sub in nested:
            lines.extend(_list_to_markdown(sub, depth + 1))
    return lines


def _dl_to_markdown(node: LexborNode) -> str:
    lines: list[str] = []
    for child in node.iter():
        text = _inline_text(child).replace("\n", " ")
        if child.tag == "dt" and text:
            lines.append(f"**{text}**")
        elif child.tag == "dd" and text:
            lines.append(text)
    return "\n".join(lines)


class _Walker:
    def __init__(self) -> None:
        self.sections = [Section(heading_path=(), level=0)]
        self._inline: list[str] = []

    @property
    def current(self) -> Section:
        return self.sections[-1]

    def add(self, block: str) -> None:
        if block.strip():
            self.current.blocks.append(block.strip())

    def flush(self) -> None:
        if self._inline:
            self.add(clean_inline("".join(self._inline)))
            self._inline = []

    def heading(self, level: int, text: str) -> None:
        self.flush()
        if not text:
            return
        parents = [s for s in reversed(self.sections) if 0 < s.level < level]
        path = (*parents[0].heading_path, text) if parents else (text,)
        self.sections.append(Section(heading_path=path, level=level))

    def walk(self, node: LexborNode) -> None:
        for child in node.iter(include_text=True):
            tag = child.tag
            if tag == "-text":
                self._inline.append(child.text_content or "")
            elif tag in HEADINGS:
                self.heading(HEADINGS[tag], _inline_text(child).replace("\n", " "))
            elif tag == "table":
                self.flush()
                self.add(_table_to_markdown(child))
            elif tag in ("ul", "ol"):
                self.flush()
                self.add("\n".join(_list_to_markdown(child)))
            elif tag == "dl":
                self.flush()
                self.add(_dl_to_markdown(child))
            elif tag in BLOCKS:
                self.flush()
                self.add(_inline_text(child))
            elif tag in CONTAINERS or tag in ("ul", "li", "dd"):
                self.flush()
                self.walk(child)
                self.flush()
            elif tag == "hr":
                self.flush()
            elif tag and not tag.startswith("-"):
                # Inline element (a, span, strong, …): its text joins the current paragraph,
                # unless it hides block content (e.g. <span><p>…</p></span>).
                if child.css_first("p, div, table, ul, ol, h1, h2, h3, h4, h5, h6"):
                    self.flush()
                    self.walk(child)
                    self.flush()
                else:
                    self._inline.append(child.text(deep=True, separator=""))

    def result(self) -> list[Section]:
        self.flush()
        return [s for s in self.sections if s.blocks or s.level]


def parse_html(html: str) -> ParsedPage:
    doc = LexborHTMLParser(html)
    for br in doc.css("br"):
        br.replace_with(LINE_BREAK)
    whole_page_text = doc.body.text(separator="\n") if doc.body else ""
    updated_at, updated_raw = extract_update_date(whole_page_text)

    main = _pick_main(doc)
    title_node = (main.css_first("h1") if main else None) or doc.css_first("h1")
    title = _inline_text(title_node).replace("\n", " ") if title_node else None
    if not title and (t := doc.css_first("title")):
        title = re.split(r"\s*[|｜]\s*|\s+-\s+", _inline_text(t))[0] or None
    if main is None:
        return ParsedPage(title, [], updated_at, updated_raw)

    for node in main.css(", ".join(DROP_TAGS)):
        node.decompose()
    for node in main.css("[id], [class], [role], header, footer"):
        if node is not main and _is_boilerplate(node):
            node.decompose()

    walker = _Walker()
    walker.walk(main)
    return ParsedPage(title, walker.result(), updated_at, updated_raw)

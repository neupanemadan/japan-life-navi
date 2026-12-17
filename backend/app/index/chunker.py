"""Section-based chunking for Japanese text (docs/PROJECT_PLAN.md §7.5).

- A chunk never splits a sentence. Sentences end at 。！？ (and ．), at a newline, or, in
  English, at . ! ? followed by a space. A single sentence longer than MAX_CHARS is cut.
- Chunks grow to at most MAX_CHARS (800) characters. When a section is longer, the next chunk
  starts with the previous chunk's last sentence (1-sentence overlap).
- A new section starts a new chunk once the current one has MIN_CHARS (300). Shorter sections
  are merged with what follows; the chunk keeps the heading path they share.
- A PDF page change always starts a new chunk, so every chunk cites exactly one page.
- A table split across chunks repeats its header row in each part.
"""

import re
from dataclasses import dataclass, field
from typing import Literal

from app.parse.model import Section

MIN_CHARS = 300
MAX_CHARS = 800
# Room kept for a heading or a table header in front of a piece of a very long sentence or
# row, so no chunk is ever longer than max_chars.
HEADING_CHARS = 80
HEADROOM = 100

# Lazily up to the first sentence end: Japanese 。．！？ (plus closing brackets), or ASCII .!?
# followed by whitespace, or the end of the line. Leading spaces stay with the sentence, so
# joining the pieces of a line gives the line back.
_SENTENCE = re.compile(r".*?(?:[。．！？!?]+[」』）)]*|[.!?]+(?=\s)|$)")

Kind = Literal["heading", "text", "row"]


@dataclass(frozen=True)
class Chunk:
    ordinal: int
    heading_path: tuple[str, ...]
    text: str
    page: int | None


@dataclass(frozen=True)
class _Unit:
    text: str
    sep: str  # put before the text when it follows another unit in the same chunk
    kind: Kind
    table_header: str = ""  # for table rows: header + separator lines


def split_sentences(line: str) -> list[str]:
    return [s for s in _SENTENCE.findall(line) if s.strip()]


def _cut(text: str, size: int) -> list[str]:
    return [text[i : i + size] for i in range(0, len(text), size)]


def _block_units(block: str, max_chars: int) -> list[_Unit]:
    lines = [line for line in block.split("\n") if line.strip()]
    if not lines:
        return []
    if lines[0].startswith("|") and len(lines) >= 2 and lines[1].startswith("|"):
        header = "\n".join(lines[:2])[: max_chars // 4]
        return [
            _Unit(piece, "\n", "row", header)
            for row in lines[2:]
            for piece in _cut(row, max_chars - len(header) - HEADROOM)
        ]
    units: list[_Unit] = []
    for line in lines:
        for i, sentence in enumerate(split_sentences(line)):
            sep = "" if i else "\n"
            for j, piece in enumerate(_cut(sentence, max_chars - HEADROOM)):
                units.append(_Unit(piece, sep if j == 0 else "", "text"))
    return units


def _section_units(section: Section, max_chars: int) -> list[_Unit]:
    units: list[_Unit] = []
    if section.level and section.heading:
        heading = f"{'#' * section.level} {section.heading}"[:HEADING_CHARS]
        units.append(_Unit(heading, "\n\n", "heading"))
    for block in section.blocks:
        block_units = _block_units(block, max_chars)
        if block_units:  # a new block is a new paragraph
            first = block_units[0]
            block_units[0] = _Unit(first.text, "\n\n", first.kind, first.table_header)
        units += block_units
    return units


def _common_prefix(paths: list[tuple[str, ...]]) -> tuple[str, ...]:
    prefix = paths[0]
    for path in paths[1:]:
        n = 0
        while n < min(len(prefix), len(path)) and prefix[n] == path[n]:
            n += 1
        prefix = prefix[:n]
    return prefix


@dataclass
class _Builder:
    min_chars: int
    max_chars: int
    chunks: list[Chunk] = field(default_factory=list)
    units: list[_Unit] = field(default_factory=list)
    paths: list[tuple[str, ...]] = field(default_factory=list)
    page: int | None = None
    fresh: int = 0  # units added since the last chunk, overlap not counted

    def _render(self, units: list[_Unit]) -> str:
        parts: list[str] = []
        for i, u in enumerate(units):
            text = u.text if i else u.text.lstrip()
            if u.kind == "row" and (i == 0 or units[i - 1].table_header != u.table_header):
                text = f"{u.table_header}\n{text}"
            parts.append(text if i == 0 else u.sep + text)
        return "".join(parts).strip()

    @property
    def length(self) -> int:
        return len(self._render(self.units)) if self.units else 0

    def flush(self, carry: _Unit | None = None) -> None:
        if self.fresh and self.units:
            self.chunks.append(
                Chunk(
                    ordinal=len(self.chunks),
                    heading_path=_common_prefix(self.paths),
                    text=self._render(self.units),
                    page=self.page,
                )
            )
        self.units = [carry] if carry else []
        self.paths = self.paths[-1:]  # still inside the current section
        self.fresh = 0

    def start_section(self, section: Section) -> None:
        if self.units and (self.length >= self.min_chars or section.page != self.page):
            self.flush()
        if not self.units:
            self.page = section.page
            self.paths = []
        self.paths.append(section.heading_path)

    def add(self, unit: _Unit) -> None:
        if self.fresh and len(self._render([*self.units, unit])) > self.max_chars:
            last = self.units[-1]
            if last.kind == "heading":  # a heading belongs with the text after it
                self.units.pop()
                self.flush(carry=last)
                self.fresh = 1
            else:
                fits = len(self._render([last, unit])) <= self.max_chars
                self.flush(carry=last if fits else None)
        self.units.append(unit)
        self.fresh += 1


def chunk_sections(
    sections: list[Section], min_chars: int = MIN_CHARS, max_chars: int = MAX_CHARS
) -> list[Chunk]:
    builder = _Builder(min_chars, max_chars)
    for section in sections:
        units = _section_units(section, max_chars)
        if not units:
            continue
        builder.start_section(section)
        for unit in units:
            builder.add(unit)
    builder.flush()
    return builder.chunks

"""Change detection (docs/PROJECT_PLAN.md §7.4, ADR-004).

A document's `content_hash` is the SHA-256 of its normalised main content (NFKC, tidy
whitespace). Menus, footers and markup are removed by the parser first, so they never count
as a change. When the hash differs from the stored one:

- a `document_versions` row is written with a short line diff (plain difflib, no LLM),
- `content_changed_at` is set,
- `needs_reindex` is set, so only this document is re-chunked and re-embedded (Day 8).
"""

import difflib
import hashlib
from datetime import datetime
from typing import Protocol

from app.db.models import Document, DocumentVersion
from app.parse.document import apply_parsed
from app.parse.model import ParsedPage
from app.parse.normalize import normalize

MAX_DIFF_LINES = 20
MAX_LINE_CHARS = 200


class Adds(Protocol):
    """The part of a SQLAlchemy session used here; an AsyncSession fits."""

    def add(self, instance: object) -> None: ...


def content_hash(page: ParsedPage) -> str:
    return hashlib.sha256(page.normalized_text.encode("utf-8")).hexdigest()


def _lines(text: str) -> list[str]:
    return [line for line in normalize(text).splitlines() if line]


def _clip(line: str) -> str:
    return line if len(line) <= MAX_LINE_CHARS else line[: MAX_LINE_CHARS - 1] + "…"


def diff_summary(old: str, new: str, max_lines: int = MAX_DIFF_LINES) -> str:
    """A short, readable summary: counts, then changed lines in page order.
    `- ` marks a removed line, `+ ` an added one. Lines are compared after NFKC, so
    full-width versus half-width characters are not reported."""
    a, b = _lines(old), _lines(new)
    changed: list[str] = []
    removed = added = 0
    matcher = difflib.SequenceMatcher(a=a, b=b, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        removed += i2 - i1
        added += j2 - j1
        changed += [f"- {_clip(line)}" for line in a[i1:i2]]
        changed += [f"+ {_clip(line)}" for line in b[j1:j2]]
    summary = [f"{removed} lines removed, {added} lines added", *changed[:max_lines]]
    if len(changed) > max_lines:
        summary.append(f"… {len(changed) - max_lines} more changed lines")
    return "\n".join(summary)


def record_fetched(session: Adds, doc: Document, page: ParsedPage, now: datetime) -> bool:
    """Apply a newly downloaded page. Returns True if the content is new or changed.
    `doc` must already have an id (flushed)."""
    old_text = doc.content_text
    new_hash = content_hash(page)
    apply_parsed(doc, page)
    if new_hash == doc.content_hash:
        return False
    first = doc.content_hash is None or old_text is None
    summary = None if first or old_text is None else diff_summary(old_text, page.markdown)
    session.add(
        DocumentVersion(
            document_id=doc.id, content_hash=new_hash, fetched_at=now, diff_summary=summary
        )
    )
    doc.content_hash = new_hash
    doc.content_changed_at = now
    doc.needs_reindex = True
    return True


def record_reparsed(session: Adds, doc: Document, page: ParsedPage, now: datetime) -> bool:
    """Apply a page re-parsed from stored bytes (`make parse`, after a parser change).

    The official page did not change, so no version is written and `content_changed_at` is
    kept. If the parser output differs, the hash is updated and the document is re-indexed.
    A document that was never hashed gets its first version here."""
    if doc.content_hash is None:
        return record_fetched(session, doc, page, doc.fetched_at or now)
    new_hash = content_hash(page)
    apply_parsed(doc, page)
    if new_hash == doc.content_hash:
        return False
    doc.content_hash = new_hash
    doc.needs_reindex = True
    return True

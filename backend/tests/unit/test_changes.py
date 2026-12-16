from datetime import UTC, datetime

from app.crawl.changes import (
    MAX_LINE_CHARS,
    content_hash,
    diff_summary,
    record_fetched,
    record_reparsed,
)
from app.db.models import Document, DocumentVersion
from app.parse.model import ParsedPage, Section

T1 = datetime(2026, 12, 1, tzinfo=UTC)
T2 = datetime(2026, 12, 2, tzinfo=UTC)


def page(*blocks: str, title: str = "届出") -> ParsedPage:
    return ParsedPage(
        title=title,
        sections=[Section(heading_path=(title,), level=1, blocks=list(blocks))],
        page_updated_at=None,
        page_updated_raw=None,
    )


class FakeSession:
    def __init__(self) -> None:
        self.added: list[object] = []

    def add(self, instance: object) -> None:
        self.added.append(instance)


def versions(session: FakeSession) -> list[DocumentVersion]:
    return [o for o in session.added if isinstance(o, DocumentVersion)]


# --- content_hash ------------------------------------------------------------------------


def test_hash_ignores_width_and_spacing_differences() -> None:
    # NFKC: full-width digits and extra spaces are not a content change.
    assert content_hash(page("期限は１４日以内です。")) == content_hash(
        page("期限は14日以内です。  ")
    )


def test_hash_changes_when_the_text_changes() -> None:
    assert content_hash(page("期限は14日以内です。")) != content_hash(page("期限は30日以内です。"))


def test_hash_is_hex_sha256() -> None:
    h = content_hash(page("x"))
    assert len(h) == 64 and int(h, 16) >= 0


# --- diff_summary ------------------------------------------------------------------------


def test_diff_lists_removed_and_added_lines_with_counts() -> None:
    old = "# 届出\n\n期限は14日以内です。\n\n窓口で提出できます。"
    new = "# 届出\n\n期限は30日以内です。\n\n窓口で提出できます。\n\nオンラインでも提出できます。"
    assert diff_summary(old, new) == (
        "1 lines removed, 2 lines added\n"
        "- 期限は14日以内です。\n"
        "+ 期限は30日以内です。\n"
        "+ オンラインでも提出できます。"
    )


def test_diff_ignores_full_width_only_changes() -> None:
    assert diff_summary("期限は１４日", "期限は14日") == "0 lines removed, 0 lines added"


def test_diff_is_capped() -> None:
    old = "\n".join(f"行{i}" for i in range(50))
    summary = diff_summary(old, "", max_lines=5).splitlines()
    assert summary[0] == "50 lines removed, 0 lines added"
    assert len(summary) == 1 + 5 + 1
    assert summary[-1] == "… 45 more changed lines"


def test_long_lines_are_clipped() -> None:
    line = diff_summary("", "あ" * 500).splitlines()[1]
    assert len(line) == 2 + MAX_LINE_CHARS and line.endswith("…")


# --- record_fetched ----------------------------------------------------------------------


def test_first_content_is_version_one_without_diff() -> None:
    session, doc = FakeSession(), Document(id=1, url="u")

    assert record_fetched(session, doc, page("A"), T1) is True

    [v] = versions(session)
    assert (v.document_id, v.fetched_at, v.diff_summary) == (1, T1, None)
    assert v.content_hash == doc.content_hash == content_hash(page("A"))
    assert doc.content_changed_at == T1
    assert doc.needs_reindex is True
    assert doc.content_text == "# 届出\n\nA"


def test_same_content_writes_nothing() -> None:
    session, doc = FakeSession(), Document(id=1, url="u")
    record_fetched(session, doc, page("A"), T1)
    doc.needs_reindex = False  # indexed since

    assert record_fetched(session, doc, page("A"), T2) is False

    assert len(versions(session)) == 1
    assert doc.content_changed_at == T1
    assert doc.needs_reindex is False


def test_changed_content_writes_a_version_with_diff_and_flags_reindex() -> None:
    session, doc = FakeSession(), Document(id=1, url="u")
    record_fetched(session, doc, page("期限は14日以内"), T1)
    doc.needs_reindex = False

    assert record_fetched(session, doc, page("期限は30日以内"), T2) is True

    first, second = versions(session)
    assert second.fetched_at == T2 and second.content_hash != first.content_hash
    assert (
        second.diff_summary == "1 lines removed, 1 lines added\n- 期限は14日以内\n+ 期限は30日以内"
    )
    assert doc.content_changed_at == T2
    assert doc.needs_reindex is True


def test_title_and_date_are_updated_even_without_a_change() -> None:
    session, doc = FakeSession(), Document(id=1, url="u")
    record_fetched(session, doc, page("A"), T1)
    doc.title = None

    record_fetched(session, doc, page("A"), T2)

    assert doc.title == "届出"


# --- record_reparsed ---------------------------------------------------------------------


def test_reparse_with_new_parser_output_reindexes_without_a_version() -> None:
    session, doc = FakeSession(), Document(id=1, url="u")
    record_fetched(session, doc, page("A"), T1)
    doc.needs_reindex = False

    assert record_reparsed(session, doc, page("A", "B"), T2) is True

    assert len(versions(session)) == 1  # the official page did not change
    assert doc.content_changed_at == T1
    assert doc.needs_reindex is True
    assert doc.content_hash == content_hash(page("A", "B"))


def test_reparse_with_same_output_changes_nothing() -> None:
    session, doc = FakeSession(), Document(id=1, url="u")
    record_fetched(session, doc, page("A"), T1)
    doc.needs_reindex = False

    assert record_reparsed(session, doc, page("A"), T2) is False
    assert doc.needs_reindex is False


def test_reparse_of_a_never_hashed_document_creates_its_first_version() -> None:
    session, doc = FakeSession(), Document(id=1, url="u", fetched_at=T1)

    assert record_reparsed(session, doc, page("A"), T2) is True

    [v] = versions(session)
    assert v.fetched_at == T1  # when the bytes were downloaded, not when re-parsed
    assert doc.needs_reindex is True

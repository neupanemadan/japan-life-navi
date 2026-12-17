from itertools import pairwise

from app.index.chunker import MAX_CHARS, chunk_sections, split_sentences
from app.parse.model import Section


def sentence(i: int) -> str:
    """A ~40-character Japanese sentence with a unique number."""
    return f"第{i:03d}文：在留カードの記載事項に変更があった場合は届け出てください。"


def paragraph(start: int, count: int) -> str:
    return "".join(sentence(i) for i in range(start, start + count))


def section(*blocks: str, path: tuple[str, ...] = ("届出",), page: int | None = None) -> Section:
    return Section(heading_path=path, level=len(path), blocks=list(blocks), page=page)


# --- sentences ---------------------------------------------------------------------------


def test_japanese_sentence_ends() -> None:
    assert split_sentences("届け出てください。期限は？必要です！以上") == [
        "届け出てください。",
        "期限は？",
        "必要です！",
        "以上",
    ]


def test_closing_brackets_stay_with_their_sentence() -> None:
    assert split_sentences("「届出は不要です。」次の場合（注意！）") == [
        "「届出は不要です。」",
        "次の場合（注意！）",
    ]


def test_english_sentences_keep_numbers_together() -> None:
    assert split_sentences("Pay 3.5% tax. File by March 15! Done") == [
        "Pay 3.5% tax.",
        " File by March 15!",
        " Done",
    ]


# --- sizes and overlap -------------------------------------------------------------------


def test_short_section_is_one_chunk_with_heading() -> None:
    [chunk] = chunk_sections([section("期限は14日以内です。")])
    assert chunk.text == "# 届出\n\n期限は14日以内です。"
    assert (chunk.ordinal, chunk.heading_path, chunk.page) == (0, ("届出",), None)


def test_long_section_is_split_on_sentences_within_the_limit() -> None:
    chunks = chunk_sections([section(paragraph(0, 60))])

    assert len(chunks) > 2
    assert all(len(c.text) <= MAX_CHARS for c in chunks)
    for c in chunks:
        body = c.text.removeprefix("# 届出\n\n")
        assert body.startswith("第") and body.endswith("。")  # whole sentences only
    assert [c.ordinal for c in chunks] == list(range(len(chunks)))


def test_next_chunk_starts_with_the_last_sentence_of_the_previous() -> None:
    chunks = chunk_sections([section(paragraph(0, 60))])
    for prev, nxt in pairwise(chunks):
        last = split_sentences(prev.text.splitlines()[-1])[-1]
        assert nxt.text.startswith(last)


def test_every_sentence_is_kept() -> None:
    chunks = chunk_sections([section(paragraph(0, 60))])
    text = "".join(c.text for c in chunks)
    assert all(sentence(i) in text for i in range(60))


def test_one_very_long_sentence_is_cut() -> None:
    chunks = chunk_sections([section("あ" * 2000 + "。")])
    assert all(len(c.text) <= MAX_CHARS for c in chunks)
    assert sum(c.text.count("あ") for c in chunks) >= 2000


# --- sections ----------------------------------------------------------------------------


def test_small_sibling_sections_are_merged_under_their_shared_heading() -> None:
    chunks = chunk_sections(
        [
            section("窓口で提出できます。", path=("届出", "窓口")),
            section("郵送でも提出できます。", path=("届出", "郵送")),
        ]
    )
    [chunk] = chunks
    assert chunk.heading_path == ("届出",)
    assert chunk.text == "## 窓口\n\n窓口で提出できます。\n\n## 郵送\n\n郵送でも提出できます。"


def test_a_section_starts_a_new_chunk_once_the_current_one_is_big_enough() -> None:
    chunks = chunk_sections(
        [
            section(paragraph(0, 9), path=("届出", "窓口")),  # ~360 characters
            section("郵送でも提出できます。", path=("届出", "郵送")),
        ]
    )
    assert [c.heading_path for c in chunks] == [("届出", "窓口"), ("届出", "郵送")]
    assert chunks[1].text.startswith("## 郵送")  # no overlap across sections


def test_a_heading_is_never_left_at_the_end_of_a_chunk() -> None:
    chunks = chunk_sections(
        [
            section(paragraph(0, 7), path=("A",)),  # under 300: merged with the next
            section(paragraph(100, 20), path=("A", "B")),
        ]
    )
    assert all(not c.text.endswith(("# A", "## B")) for c in chunks)
    assert any("## B\n\n第100文" in c.text for c in chunks)


def test_empty_sections_are_skipped() -> None:
    assert chunk_sections([Section(heading_path=(), level=0, blocks=["", "  "])]) == []


# --- PDF pages and tables ----------------------------------------------------------------


def test_pdf_pages_are_never_mixed() -> None:
    chunks = chunk_sections(
        [
            Section(heading_path=(), level=0, blocks=["1ページ目です。"], page=1),
            Section(heading_path=(), level=0, blocks=["2ページ目です。"], page=2),
        ]
    )
    assert [(c.text, c.page) for c in chunks] == [("1ページ目です。", 1), ("2ページ目です。", 2)]


def test_a_split_table_repeats_its_header() -> None:
    header = "| 手続 | 手数料 |\n| --- | --- |"
    rows = "\n".join(f"| 手続{i:03d}の名前をここに書きます | {i}00円 |" for i in range(80))
    chunks = chunk_sections([section(f"{header}\n{rows}")])

    assert len(chunks) > 1
    for c in chunks:
        assert len(c.text) <= MAX_CHARS
        assert header in c.text
    text = "".join(c.text for c in chunks)
    assert all(f"| 手続{i:03d}" in text for i in range(80))

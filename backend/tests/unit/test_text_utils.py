import codecs

import pytest

from app.parse.document import is_html
from app.parse.encoding import decode_html
from app.parse.normalize import LINE_BREAK, clean_inline, normalize

JA = "<p>在留カード①</p>"


@pytest.mark.parametrize(
    ("body", "content_type"),
    [
        (JA.encode("utf-8"), None),
        (codecs.BOM_UTF8 + JA.encode("utf-8"), "text/html; charset=shift_jis"),  # BOM wins
        (JA.encode("cp932"), "text/html; charset=Shift_JIS"),
        (JA.encode("cp932"), "text/html; charset=Windows-31J"),
        (b'<meta charset="shift_jis">' + JA.encode("cp932"), None),
        (
            b"<meta http-equiv='Content-Type' content='text/html; charset=EUC-JP'>"
            + "<p>在留カード</p>".encode("euc_jp"),
            None,
        ),
        (JA.encode("cp932"), None),  # undeclared, not UTF-8: cp932 fallback
        (JA.encode("utf-8"), "text/html; charset=unknown-charset"),  # bad name ignored
    ],
)
def test_decode_html(body: bytes, content_type: str | None) -> None:
    assert "在留カード" in decode_html(body, content_type)


def test_clean_inline_joins_japanese_split_across_source_lines() -> None:
    assert clean_inline("在留期間の\n    更新申請") == "在留期間の更新申請"


def test_clean_inline_keeps_spaces_between_latin_words_and_br_lines() -> None:
    text = f"Apply   online\n now.{LINE_BREAK}24時間  受付"
    assert clean_inline(text) == "Apply online now.\n24時間受付"


def test_normalize_applies_nfkc() -> None:
    assert normalize("ﾈﾝｷﾝ　２０２６年：（Ａ）") == "ネンキン 2026年:(A)"


def test_normalize_keeps_paragraphs_and_drops_extra_blank_lines() -> None:
    assert normalize("a  b\n\n\n\nc\t d ") == "a b\n\nc d"


@pytest.mark.parametrize(
    ("content_type", "url", "expected"),
    [
        ("text/html; charset=utf-8", "https://www.isa.go.jp/a.pdf", True),  # header wins
        ("application/pdf", "https://www.isa.go.jp/a.html", False),
        (None, "https://www.isa.go.jp/a.html", True),
        (None, "https://www.isa.go.jp/en/", True),
        (None, "https://www.isa.go.jp/en/page", True),
        (None, "https://www.isa.go.jp/doc.pdf", False),
    ],
)
def test_is_html(content_type: str | None, url: str, expected: bool) -> None:
    assert is_html(content_type, url) is expected

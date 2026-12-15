from datetime import date

import pytest

from app.parse import pdf as pdf_module
from app.parse.document import is_pdf, parse_raw
from app.parse.pdf import PdfError, parse_pdf
from tests import pdfs


def test_pages_text_and_page_numbers() -> None:
    page = parse_pdf(pdfs.renewal_guide())

    assert page.title == "在留期間更新許可申請の手引き"
    assert [s.page for s in page.sections] == [1, 2]
    assert page.sections[1].blocks == [
        "問い合わせ先",
        "外国人在留総合インフォメーションセンター",
        "最終更新日：令和７年４月１日",
    ]


def test_wrapped_japanese_lines_join_into_one_paragraph() -> None:
    blocks = parse_pdf(pdfs.renewal_guide()).sections[0].blocks
    assert blocks[0] == "在留期間更新許可申請の手引き"
    assert blocks[1] == pdfs.LONG_PARAGRAPH  # wrapped over several lines, no stray spaces


def test_table_is_markdown_in_reading_order_and_not_repeated() -> None:
    blocks = parse_pdf(pdfs.renewal_guide()).sections[0].blocks
    assert blocks[2] == "\n".join(
        [
            "| 方法 | 必要なもの | 手数料 |",
            "| --- | --- | --- |",
            "| 窓口 | 在留カード | 4,000円 |",
            "| 郵送 | 在留カードの写しと申請書 |  |",  # merged cell: first column only
        ]
    )
    assert blocks[3] == "手数料は収入印紙で納付してください。"  # text after the table stays after
    assert sum("在留カードの写し" in b for b in blocks) == 1  # table text not also a paragraph


def test_update_date_found_on_any_page() -> None:
    page = parse_pdf(pdfs.renewal_guide())
    assert (page.page_updated_at, page.page_updated_raw) == (
        date(2025, 4, 1),
        "最終更新日:令和7年4月1日",
    )


def test_markdown_marks_page_starts() -> None:
    md = parse_pdf(pdfs.renewal_guide()).markdown
    assert md.startswith("<!-- page 1 -->\n\n在留期間更新許可申請の手引き")
    assert "\n\n<!-- page 2 -->\n\n問い合わせ先" in md


def test_english_pdf_and_word_file_title_is_cleaned() -> None:
    page = parse_pdf(pdfs.english_notice())
    assert page.title == "notice_en"
    assert page.page_updated_at == date(2026, 12, 1)
    assert "| Renewal | 4,000 yen |" in page.markdown


def test_title_falls_back_to_first_line() -> None:
    assert parse_pdf(pdfs.untitled_form()).title == "申請書記載例"


@pytest.mark.parametrize(
    "body",
    [b"not a pdf", b"%PDF-1.7\n garbage", b""],
    ids=["not-pdf", "damaged", "empty"],
)
def test_unreadable_pdf_raises(body: bytes) -> None:
    with pytest.raises(PdfError):
        parse_pdf(body)


def test_encrypted_pdf_raises() -> None:
    with pytest.raises(PdfError):
        parse_pdf(pdfs.encrypted())


def test_too_many_pages_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pdf_module, "MAX_PAGES", 2)
    assert len(parse_pdf(pdfs.pages(2)).sections) == 2
    with pytest.raises(PdfError, match="too many pages"):
        parse_pdf(pdfs.pages(3))


@pytest.mark.parametrize(
    ("content_type", "url", "body", "expected"),
    [
        ("application/pdf", "https://www.isa.go.jp/a", b"", True),
        (None, "https://www.isa.go.jp/A.PDF", b"", True),
        ("application/octet-stream", "https://www.isa.go.jp/get?id=1", b"%PDF-1.7", True),
        ("text/html", "https://www.isa.go.jp/a.pdf", b"<html>", False),
    ],
)
def test_is_pdf(content_type: str | None, url: str, body: bytes, expected: bool) -> None:
    assert is_pdf(content_type, url, body) is expected


def test_parse_raw_sends_pdf_bytes_to_the_pdf_parser() -> None:
    page = parse_raw(pdfs.untitled_form(), "application/octet-stream", "https://x.go.jp/dl?id=7")
    assert page is not None and page.sections[0].page == 1

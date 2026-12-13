from datetime import date
from pathlib import Path

import pytest

from app.parse.encoding import decode_html
from app.parse.html import ParsedPage, parse_html

PAGES = Path(__file__).resolve().parents[1] / "fixtures" / "pages"

BOILERPLATE = [
    "ホーム",
    "本文へ移動",
    "お知らせ",
    "関連リンク",
    "シェア",
    "ページの先頭へ",
    "Copyright",
    "ignore me",
    ".hidden",
    "政策について",
    "霞が関",  # footer address
    "Site map",
]


def parse(name: str) -> ParsedPage:
    return parse_html(decode_html((PAGES / name).read_bytes()))


def headings(page: ParsedPage) -> list[tuple[int, str]]:
    return [(s.level, " > ".join(s.heading_path)) for s in page.sections]


@pytest.mark.parametrize(
    ("name", "title", "updated", "raw"),
    [
        ("immigration_notification.html", "所属（契約）機関に関する届出", date(2025, 4, 1),
         "最終更新日:令和7年4月1日"),
        ("employment_insurance_sjis.html", "雇用保険の基本手当について", date(2026, 11, 20),
         "更新日:2026年11月20日"),
        ("pension_kanji_dates.html", "国民年金への切替手続き", date(2024, 12, 1),
         "更新日:令和六年十二月一日"),
        ("tax_english.html", "Filing a final income tax return", date(2026, 12, 1),
         "Last updated: December 1, 2026"),
        ("no_update_date.html", "在留期間の更新について", None, None),
    ],
)  # fmt: skip
def test_title_and_update_date(name: str, title: str, updated: date | None, raw: str) -> None:
    page = parse(name)
    assert page.title == title
    assert (page.page_updated_at, page.page_updated_raw) == (updated, raw)


@pytest.mark.parametrize("name", sorted(p.name for p in PAGES.glob("*.html")))
def test_boilerplate_is_removed(name: str) -> None:
    text = parse(name).markdown
    for junk in BOILERPLATE:
        assert junk not in text, f"{junk!r} leaked into {name}"


def test_heading_hierarchy() -> None:
    assert headings(parse("immigration_notification.html")) == [
        (1, "所属（契約）機関に関する届出"),
        (2, "所属（契約）機関に関する届出 > 対象となる方"),
        (2, "所属（契約）機関に関する届出 > 届出の方法"),
        (3, "所属（契約）機関に関する届出 > 届出の方法 > オンライン"),
        (3, "所属（契約）機関に関する届出 > 届出の方法 > 窓口・郵送"),
    ]
    # A level-2 heading after a level-3 one goes back up the tree.
    assert headings(parse("pension_kanji_dates.html"))[-1] == (
        2,
        "国民年金への切替手続き > 保険料の免除",
    )


def test_table_with_merged_cells() -> None:
    section = parse("immigration_notification.html").sections[4]
    assert section.blocks[0] == "\n".join(
        [
            "| 方法 | 必要なもの | 手数料 |",
            "| --- | --- | --- |",
            "| 窓口 | 在留カード | 無料 |",
            "| 窓口 | 届出書 | 無料 |",  # rowspan repeated
            "| 郵送 | 在留カードの写しと届出書 |  |",  # colspan not copied into 手数料
        ]
    )


def test_table_without_thead_uses_first_row_as_header() -> None:
    table = parse("tax_english.html").sections[2].blocks[0]
    assert table.splitlines()[:3] == [
        "| Situation | When to file |",
        "| --- | --- |",
        "| Staying in Japan | February 16 to March 15 of the following year |",
    ]


def test_lists_paragraphs_and_line_breaks() -> None:
    page = parse("immigration_notification.html")
    assert page.sections[1].text == (
        "- 「技術・人文知識・国際業務」の在留資格をお持ちの方\n"
        "  - 派遣社員として働いている方を含みます\n"
        "- 「技能」の在留資格をお持ちの方"
    )
    assert (
        page.sections[3].text
        == "電子届出システムから届け出ることができます。\n24時間受付しています。"
    )
    # A sentence split across source lines is joined without a stray space.
    assert "結んだ場合は、その日から14日以内に" in page.sections[0].text


def test_ordered_and_definition_lists() -> None:
    page = parse("employment_insurance_sjis.html")
    assert page.sections[1].text.splitlines() == [
        "**被保険者期間**",
        "原則として、離職の日以前2年間に12か月以上あること。",
        "**受給期間**",
        "原則として、離職の日の翌日から1年間です。",
    ]
    assert page.sections[2].text.splitlines()[0] == "1. ハローワークで求職の申込み"


def test_header_holding_the_title_is_kept() -> None:
    page = parse("pension_kanji_dates.html")
    assert page.sections[0].heading == "国民年金への切替手続き"
    assert page.sections[0].blocks[0] == "掲載日：令和元年５月１日"


def test_display_keeps_original_characters_and_normalized_text_uses_nfkc() -> None:
    page = parse("pension_kanji_dates.html")
    assert "ﾈﾝｷﾝ手帳" in page.markdown
    assert "ネンキン手帳" in page.normalized_text
    assert "令和元年5月1日" in page.normalized_text


def test_body_fallback_and_text_before_any_heading() -> None:
    page = parse("no_update_date.html")
    assert [s.level for s in page.sections] == [0]
    assert page.sections[0].blocks == [
        "在留期間の更新申請は、在留期間の満了日のおおむね3か月前から受け付けています。",
        "2026年4月1日から、手数料の支払方法が変わりました。",
    ]


def test_markdown_rendering() -> None:
    md = parse("tax_english.html").markdown
    assert md.startswith("# Filing a final income tax return\n\nIf you leave Japan")
    assert "\n\n## Deadlines\n\n| Situation |" in md


def test_empty_and_odd_html_does_not_crash() -> None:
    assert parse_html("").sections == []
    page = parse_html("<html><body><h2></h2><table></table><ul></ul><p>  </p></body></html>")
    assert page.sections == []
    nested = parse_html(
        "<main><h1>T</h1><table><tr><td>a<table><tr><td>inner</td></tr></table></td>"
        "<td>b</td></tr><tr><td>c</td><td>d</td></tr></table>"
        "<p>body text long enough to be the main content area here</p></main>"
    )
    assert nested.sections[0].blocks[0].splitlines() == [
        "| ainner | b |",
        "| --- | --- |",
        "| c | d |",
    ]


def test_inline_tags_join_paragraphs_and_wrapped_blocks_are_split() -> None:
    page = parse_html(
        "<body><h1>T</h1>"
        "<div>申請は<a href='#'>オンライン</a>または<strong>窓口</strong>で行います。"
        "<span class='wrap'><p>第一段落です。</p><p>第二段落です。</p></span>"
        "<font>古い書式の文字</font><hr>区切りの後</div></body>"
    )
    assert page.sections[0].blocks == [
        "申請はオンラインまたは窓口で行います。",
        "第一段落です。",
        "第二段落です。",
        "古い書式の文字",
        "区切りの後",
    ]

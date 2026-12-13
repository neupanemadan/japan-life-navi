from datetime import date

import pytest

from app.parse.dates import extract_update_date
from app.parse.normalize import normalize


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # Japanese eras
        ("最終更新日：令和7年4月1日", date(2025, 4, 1)),
        ("最終更新日：令和７年４月１日", date(2025, 4, 1)),  # full-width digits and colon
        ("更新日:令和元年5月1日", date(2019, 5, 1)),  # first day of Reiwa
        ("掲載日 平成31年4月30日", date(2019, 4, 30)),  # last day of Heisei
        ("更新日：令和六年十二月一日", date(2024, 12, 1)),  # kanji numerals
        ("更新日：令和十年十月二十一日", date(2028, 10, 21)),
        ("掲載日：昭和64年1月7日", date(1989, 1, 7)),  # last day of Showa
        ("更新日：R6.12.1", date(2024, 12, 1)),  # abbreviated era
        ("更新日：H30/4/1", date(2018, 4, 1)),
        # Gregorian
        ("更新日：2026年11月20日", date(2026, 11, 20)),
        ("更新日：２０２６年１１月２０日", date(2026, 11, 20)),
        ("更新日 2026/11/20", date(2026, 11, 20)),
        ("更新日：2026.1.5", date(2026, 1, 5)),
        ("ページ更新日【2026-01-05】", date(2026, 1, 5)),
        # Label after the date
        ("令和6年12月1日更新", date(2024, 12, 1)),
        ("2026年3月31日 掲載", date(2026, 3, 31)),
        # English
        ("Last updated: December 1, 2026", date(2026, 12, 1)),
        ("Updated 1 Dec 2026", date(2026, 12, 1)),
        ("Last modified: 2026-12-01", date(2026, 12, 1)),
        ("Published on Sept. 9, 2026", date(2026, 9, 9)),
    ],
)
def test_finds_labelled_dates(text: str, expected: date) -> None:
    value, raw = extract_update_date(f"本文です。\n{text}\nフッター")
    assert value == expected
    assert raw is not None and raw in normalize(text)  # label + date, as written


@pytest.mark.parametrize(
    "text",
    [
        "更新日：令和元年4月30日",  # before Reiwa began (1 May 2019)
        "更新日：平成32年1月1日",  # Heisei ended in its year 31
        "更新日：昭和65年1月1日",
        "更新日：2026年2月30日",  # no such day
        "更新日：2026/13/01",
        "2026年4月1日から施行します。",  # a date without an update label
        "令和8年1月1日から一部の手続きが変わります。",
        "申請期限：2026年12月31日",  # a deadline, not an update date
        "Valid until December 1, 2026",
        "",
    ],
)
def test_ignores_invalid_or_unlabelled_dates(text: str) -> None:
    assert extract_update_date(text) == (None, None)


def test_strongest_label_wins() -> None:
    text = "掲載日：令和6年1月1日\n本文\n最終更新日：令和5年4月1日\n更新日：令和7年1月1日"
    assert extract_update_date(text)[0] == date(2023, 4, 1)  # 最終更新日 beats newer 更新日


def test_latest_date_wins_for_the_same_label() -> None:
    text = "更新日：2025年1月1日\n本文\n更新日：2026年1月1日"
    assert extract_update_date(text)[0] == date(2026, 1, 1)


def test_raw_keeps_label_and_date() -> None:
    assert extract_update_date("最終更新日：令和７年４月１日") == (
        date(2025, 4, 1),
        "最終更新日:令和7年4月1日",
    )
    assert extract_update_date("令和6年12月1日 更新")[1] == "令和6年12月1日 更新"

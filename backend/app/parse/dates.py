"""Find a page's own update date (docs/PROJECT_PLAN.md §7.3).

Rules:
- Only a date with an update label right next to it counts: 最終更新日 / 更新日 / 掲載日 /
  公開日 / "Last updated" / "Updated" / "Published" before it, or 「更新」「掲載」 after it.
  Dates in the body without a label (e.g. 「2026年4月1日から施行」) are ignored.
- If several are found, the strongest label wins (最終更新日 > 更新日 > 掲載日),
  then the latest date.
- Japanese eras (令和, 平成, 昭和, incl. 元年, kanji numerals, R/H abbreviations) become ISO dates.
  A date outside its era (令和元年4月1日, 平成32年) or that does not exist (2月30日) is rejected.
"""

import re
from dataclasses import dataclass
from datetime import date

from app.parse.normalize import normalize


@dataclass(frozen=True)
class Era:
    first_year: int  # Gregorian year of 元年
    start: date
    end: date | None


ERAS = {
    "令和": Era(2019, date(2019, 5, 1), None),
    "平成": Era(1989, date(1989, 1, 8), date(2019, 4, 30)),
    "昭和": Era(1926, date(1926, 12, 25), date(1989, 1, 7)),
}
ERA_ABBREVIATIONS = {"R": "令和", "H": "平成", "S": "昭和"}

MONTHS = {
    m: i + 1
    for i, names in enumerate(
        [
            ("january", "jan"),
            ("february", "feb"),
            ("march", "mar"),
            ("april", "apr"),
            ("may",),
            ("june", "jun"),
            ("july", "jul"),
            ("august", "aug"),
            ("september", "sep", "sept"),
            ("october", "oct"),
            ("november", "nov"),
            ("december", "dec"),
        ]
    )
    for m in names
}

_KANJI_DIGITS = {
    "〇": 0,
    "一": 1,
    "二": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}
_NUM = r"\d{1,2}|[〇一二三四五六七八九十]{1,3}"
_MONTH = "|".join(sorted(MONTHS, key=len, reverse=True))

DATE_PATTERNS = [
    re.compile(
        rf"(?P<era>令和|平成|昭和)\s*(?P<y>元|{_NUM})\s*年\s*(?P<m>{_NUM})\s*月\s*(?P<d>{_NUM})\s*日"
    ),
    re.compile(
        r"(?<![A-Za-z])(?P<era>[RHS])\s*(?P<y>\d{1,2})[./](?P<m>\d{1,2})[./](?P<d>\d{1,2})(?!\d)"
    ),
    re.compile(r"(?<!\d)(?P<y>\d{4})\s*年\s*(?P<m>\d{1,2})\s*月\s*(?P<d>\d{1,2})\s*日"),
    re.compile(r"(?<!\d)(?P<y>\d{4})[/.-](?P<m>\d{1,2})[/.-](?P<d>\d{1,2})(?!\d)"),
    re.compile(rf"(?i)\b(?P<mn>{_MONTH})\.?\s+(?P<d>\d{{1,2}}),?\s+(?P<y>\d{{4}})\b"),
    re.compile(rf"(?i)\b(?P<d>\d{{1,2}})\s+(?P<mn>{_MONTH})\.?,?\s+(?P<y>\d{{4}})\b"),
]

# Lower number = stronger label.
_LABEL_BEFORE = re.compile(
    r"(?i)(?P<label>最終更新日|更新日|掲載日|公開日|last\s+updated|last\s+modified|updated|"
    r"date\s+of\s+publication|published)\s*(?:on)?\s*[:：]?\s*[\[【(（]?\s*$"
)
_LABEL_AFTER = re.compile(r"^\s*[\]】)）]?\s*(?P<label>更新|掲載|公開)")
_PRIORITY = {
    "最終更新日": 0,
    "last updated": 0,
    "last modified": 0,
    "更新日": 1,
    "更新": 1,
    "updated": 1,
    "掲載日": 2,
    "掲載": 2,
    "公開日": 2,
    "公開": 2,
    "published": 2,
    "date of publication": 2,
}


@dataclass(frozen=True)
class FoundDate:
    value: date
    raw: str  # label + date as written (after NFKC), e.g. "最終更新日:令和7年4月1日"
    priority: int


def _number(text: str) -> int:
    if text == "元":
        return 1
    if text.isdigit():
        return int(text)
    if "十" in text:  # 十, 十二, 二十, 二十一
        tens, _, ones = text.partition("十")
        return (_KANJI_DIGITS[tens] if tens else 1) * 10 + (_KANJI_DIGITS[ones] if ones else 0)
    return int("".join(str(_KANJI_DIGITS[c]) for c in text))


def to_date(match: re.Match[str]) -> date | None:
    """Turn one date match into a real date, or None if it cannot exist."""
    parts = match.groupdict()
    try:
        day = _number(parts["d"])
        month = MONTHS[parts["mn"].lower()] if parts.get("mn") else _number(parts["m"])
        era_name = parts.get("era")
        if era_name:
            era = ERAS[ERA_ABBREVIATIONS.get(era_name, era_name)]
            value = date(era.first_year + _number(parts["y"]) - 1, month, day)
            if value < era.start or (era.end and value > era.end):
                return None
            return value
        return date(int(parts["y"]), month, day)
    except (ValueError, KeyError):
        return None


def find_update_dates(text: str) -> list[FoundDate]:
    text = normalize(text)
    found: list[FoundDate] = []
    taken: list[range] = []
    for pattern in DATE_PATTERNS:
        for m in pattern.finditer(text):
            span = range(m.start(), m.end())
            if any(span.start in t or t.start in span for t in taken):
                continue  # already matched by an earlier, more specific pattern
            value = to_date(m)
            if value is None:
                continue
            before = _LABEL_BEFORE.search(text[max(0, m.start() - 30) : m.start()])
            after = _LABEL_AFTER.match(text[m.end() : m.end() + 6])
            label = before or after
            if not label:
                continue
            taken.append(span)
            key = re.sub(r"\s+", " ", label["label"].lower())
            start = m.start() - len(before.group(0)) if before else m.start()
            end = m.end() + after.end() if after else m.end()
            found.append(FoundDate(value, text[start:end].strip(), _PRIORITY[key]))
    return found


def extract_update_date(text: str) -> tuple[date | None, str | None]:
    """The page's update date and the text it came from, or (None, None)."""
    found = find_update_dates(text)
    if not found:
        return None, None
    best = min(found, key=lambda f: (f.priority, -f.value.toordinal()))
    return best.value, best.raw

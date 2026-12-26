"""Dates written by a person: find them in text and read answers (ADR-011).

Reuses the Japanese and English date patterns of the page parser (app.parse.dates).
"""

import re
import unicodedata
from datetime import date

from app.parse.dates import DATE_PATTERNS, MONTHS, to_date

_MONTH = "|".join(sorted(MONTHS, key=len, reverse=True))
_SUFFIX = r"(?:st|nd|rd|th)?"
# Month and day without a year: 5月1日, May 1, 1st of May, 5/1.
_MONTH_DAY = [
    re.compile(r"(?<!\d)(?P<m>\d{1,2})\s*月\s*(?P<d>\d{1,2})\s*日"),
    re.compile(rf"(?i)\b(?P<mn>{_MONTH})\.?\s+(?P<d>\d{{1,2}}){_SUFFIX}\b"),
    re.compile(rf"(?i)\b(?P<d>\d{{1,2}}){_SUFFIX}\s+(?:of\s+)?(?P<mn>{_MONTH})\b"),
]
_SLASH = re.compile(r"(?<![\d/])(?P<a>\d{1,2})/(?P<b>\d{1,2})(?![\d/])")


def _normal(text: str) -> str:
    return unicodedata.normalize("NFKC", text)


def full_dates(text: str) -> set[date]:
    """Every complete date (with a year) written in the text."""
    found: set[date] = set()
    normal = _normal(text)
    for pattern in DATE_PATTERNS:
        for match in pattern.finditer(normal):
            value = to_date(match)
            if value is not None:
                found.add(value)
    return found


def month_days(text: str) -> set[tuple[int, int]]:
    """Every (month, day) written in the text, with or without a year. 5/1 counts both ways."""
    normal = _normal(text)
    found = {(d.month, d.day) for d in full_dates(normal)}
    for pattern in _MONTH_DAY:
        for match in pattern.finditer(normal):
            parts = match.groupdict()
            month = MONTHS[parts["mn"].lower()] if parts.get("mn") else int(parts["m"])
            found.add((month, int(parts["d"])))
    for match in _SLASH.finditer(normal):
        a, b = int(match["a"]), int(match["b"])
        found.update({(a, b), (b, a)})
    return {(m, d) for m, d in found if 1 <= m <= 12 and 1 <= d <= 31}


def mentions(text: str) -> list[tuple[int, int]]:
    """(month, day) of each date written in the text, once per place it is written."""
    normal = _normal(text)
    found: list[tuple[int, int, tuple[int, int]]] = []
    for pattern in DATE_PATTERNS:
        for match in pattern.finditer(normal):
            value = to_date(match)
            if value is not None:
                found.append((match.start(), match.end(), (value.month, value.day)))
    for pattern in _MONTH_DAY:
        for match in pattern.finditer(normal):
            parts = match.groupdict()
            month = MONTHS[parts["mn"].lower()] if parts.get("mn") else int(parts["m"])
            found.append((match.start(), match.end(), (month, int(parts["d"]))))
    kept: list[tuple[int, int]] = []
    end = -1
    for start, stop, pair in sorted(found, key=lambda f: (f[0], -f[1])):
        if start >= end:  # skip a shorter match inside one already counted
            kept.append(pair)
            end = stop
    return kept


def nearest_year(month: int, day: int, today: date) -> date | None:
    """A date without a year: the one in last, this or next year closest to today."""
    options = []
    for year in (today.year - 1, today.year, today.year + 1):
        try:
            options.append(date(year, month, day))
        except ValueError:
            continue
    return min(options, key=lambda d: abs((d - today).days)) if options else None


def parse_answer_date(text: str, today: date) -> date | None:
    """The single date in an answer, or None if there is none or more than one."""
    full = full_dates(text)
    if len(full) == 1:
        return next(iter(full))
    if full:
        return None
    normal = _normal(text)
    pairs: set[tuple[int, int]] = set()
    for pattern in _MONTH_DAY:
        for match in pattern.finditer(normal):
            parts = match.groupdict()
            month = MONTHS[parts["mn"].lower()] if parts.get("mn") else int(parts["m"])
            pairs.add((month, int(parts["d"])))
    if len(pairs) != 1:
        return None  # "5/1" is ambiguous (May 1 or 5 Jan), so slashes need a year
    month, day = next(iter(pairs))
    return nearest_year(month, day, today)

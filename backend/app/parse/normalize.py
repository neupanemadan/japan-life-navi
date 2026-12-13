"""Text normalisation (docs/PROJECT_PLAN.md §7.3).

`clean_inline` tidies whitespace for display and keeps the original characters.
`normalize` also applies NFKC (full-width digits → ASCII, half-width katakana → full-width),
for hashing, date parsing and search. The original text is what users see.
"""

import re
import unicodedata

# Hiragana, katakana, CJK ideographs, CJK punctuation and full-width forms.
_CJK = r"\u3000-\u303f\u3040-\u30ff\u31f0-\u31ff\u3400-\u4dbf\u4e00-\u9fff\uff00-\uffef"
_SPACE_BETWEEN_CJK = re.compile(rf"(?<=[{_CJK}]) (?=[{_CJK}])")
_SPACES = re.compile(r"[ \t\r\f\v\u00a0]+")
_BLANK_LINES = re.compile(r"\n{3,}")
_WHITESPACE = re.compile(r"[^\S\u2028]+")

# Placeholder for <br>, turned into a newline after whitespace is collapsed.
LINE_BREAK = "\u2028"


def clean_inline(text: str) -> str:
    """Collapse source-formatting whitespace. A line break in the HTML source between two
    Japanese characters is not a space, so it is removed; <br> becomes a real newline."""
    # \s would also match LINE_BREAK (U+2028), so it is excluded here.
    text = _WHITESPACE.sub(" ", text.replace(LINE_BREAK, f" {LINE_BREAK} "))
    text = _SPACE_BETWEEN_CJK.sub("", text)
    lines = (line.strip() for line in text.split(LINE_BREAK))
    return "\n".join(line for line in lines if line)


def normalize(text: str) -> str:
    """NFKC plus tidy whitespace, keeping paragraph breaks."""
    text = unicodedata.normalize("NFKC", text)
    text = "\n".join(_SPACES.sub(" ", line).strip() for line in text.splitlines())
    return _BLANK_LINES.sub("\n\n", text).strip()

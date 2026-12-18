"""Japanese keyword tokens for full-text search (docs/PROJECT_PLAN.md §7.5, ADR-006).

Postgres has no Japanese word splitter, so SudachiPy splits the text and the words are stored
space-separated in `chunks.text_ja_tokens`; Postgres builds the `simple` tsvector from them.

- Both short units (mode A) and compounds (mode C) are kept: 在留カード gives 在留, カード and
  在留カード, so a search for either form matches.
- Words are reduced to their normalised form, so 届出 / 届け出 and 下さい / ください match.
- ASCII words stay as lower-case English (Sudachi would turn "Tax" into タックス).
- Particles, auxiliary verbs, symbols, spaces and common English words (the, how, ...) carry
  no meaning for search and are dropped.
- Text is NFKC-normalised first, so ２０２６ and 2026 are the same token.
"""

import re
import unicodedata
from functools import lru_cache

from sudachipy.sudachipy import Dictionary, SplitMode, Tokenizer  # the typed module

_SKIP_POS = {"助詞", "助動詞", "補助記号", "空白", "記号"}
_ASCII_WORD = re.compile(r"[0-9A-Za-z][0-9A-Za-z.\-']*")
# Characters with a meaning in tsquery syntax; never part of a stored token.
_TSQUERY_SPECIAL = re.compile(r"[\s&|!():*<>'\\]")
MAX_TOKEN_CHARS = 50
# Common English words that would match almost every English passage.
_EN_STOPWORDS = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "can",
        "do",
        "does",
        "for",
        "from",
        "have",
        "how",
        "i",
        "if",
        "in",
        "is",
        "it",
        "my",
        "of",
        "on",
        "or",
        "should",
        "the",
        "to",
        "what",
        "when",
        "where",
        "which",
        "who",
        "will",
        "with",
        "you",
        "your",
    ]
)


@lru_cache(maxsize=1)
def _tokenizer() -> Tokenizer:
    # Loading the dictionary takes a moment, so it is done once per process.
    return Dictionary(dict="core").tokenizer()


def _token(surface: str, normalized: str) -> str | None:
    word = surface.lower().strip(".-'") if _ASCII_WORD.fullmatch(surface) else normalized
    word = _TSQUERY_SPECIAL.sub("", word)
    if not word or word in _EN_STOPWORDS or len(word) > MAX_TOKEN_CHARS:
        return None
    if not any(c.isalnum() for c in word):  # e.g. a lone "%"
        return None
    return word


def tokens(text: str) -> list[str]:
    """Search words of `text`, in order, without duplicates."""
    text = unicodedata.normalize("NFKC", text)
    tokenizer = _tokenizer()
    out: dict[str, None] = {}
    for mode in (SplitMode.A, SplitMode.C):
        for m in tokenizer.tokenize(text, mode):
            if m.part_of_speech()[0] in _SKIP_POS:
                continue
            word = _token(m.surface(), m.normalized_form())
            if word:
                out[word] = None
    return list(out)


def token_string(text: str) -> str:
    """The value stored in chunks.text_ja_tokens."""
    return " ".join(tokens(text))

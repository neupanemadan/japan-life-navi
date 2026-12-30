"""`clarify`: one question at a time, answers read in code (ADR-011).

Questions are fixed text, in the user's language. Answers are parsed without the LLM:
dates with the page parser's patterns, visa and situation by keywords. "I don't know" or a
second unreadable answer stops asking about that fact; the plan then warns that it is missing.
"""

import re
import unicodedata
from dataclasses import dataclass
from datetime import date
from typing import Literal

from pydantic import BaseModel

from app.agent.dates import parse_answer_date
from app.agent.state import SITUATIONS, AskField, Situation
from app.deadlines.rules import VisaCategory
from app.search.rewrite import Lang

QUESTIONS: dict[Lang, dict[AskField, str]] = {
    "en": {
        "situations": "Which of these is happening to you? "
        "1) leaving a job, 2) starting a new job, 3) leaving Japan for a while. "
        "You can pick more than one.",
        "visa_category": "What is your status of residence (visa)? For example Engineer/"
        "Specialist in Humanities/International Services, Student, Dependent, "
        "Permanent Resident.",
        "last_working_day": "What is (or was) your last working day?",
        "new_job_start": "On what date do you start the new job?",
        "departure_date": "On what date do you leave Japan?",
        "return_date": "On what date do you plan to come back to Japan?",
    },
    "ja": {
        "situations": "次のどれに当てはまりますか。"
        "1) 退職する 2) 新しい仕事を始める 3) 一時的に出国する（複数選択可）",
        "visa_category": "在留資格は何ですか。例：技術・人文知識・国際業務、留学、家族滞在、永住者",
        "last_working_day": "最終出勤日（退職日）はいつですか。",
        "new_job_start": "新しい仕事はいつから始まりますか。",
        "departure_date": "出国日はいつですか。",
        "return_date": "日本に戻る予定日はいつですか。",
    },
}
RETRY_HINT: dict[Lang, dict[Literal["date", "choice"], str]] = {
    "en": {
        "date": "Please write one date, like 2027-05-01 or 1 May 2027.",
        "choice": "Please answer with one of the examples or a number.",
    },
    "ja": {
        "date": "日付を1つ、2027年5月1日 のように書いてください。",
        "choice": "例の中から、または番号で答えてください。",
    },
}

_DONT_KNOW = re.compile(
    r"(?i)\b(?:don'?t know|do not know|not sure|no idea|skip|unknown|n/?a)\b|"
    r"わから|分から|わかりません|分かりません|未定|不明|スキップ"
)

_VISA_WORDS: list[tuple[VisaCategory, re.Pattern[str]]] = [
    ("permanent", re.compile(r"(?i)permanent|永住")),
    ("study", re.compile(r"(?i)student|study|留学")),
    (
        "family",
        re.compile(r"(?i)dependent|spouse|child of|long[- ]term resident|家族滞在|配偶者|定住"),
    ),
    (
        "work",
        re.compile(
            r"(?i)engineer|humanities|international services|skilled|specialist|"
            r"highly|professional|work visa|working visa|技術|人文|国際業務|技能|特定技能|"
            r"高度専門|就労"
        ),
    ),
]

# Words that name a situation, in English and Japanese. Used to read answers, and to check
# that a situation the LLM reports is really mentioned (app.agent.extract).
_SITUATION_WORDS: dict[Situation, re.Pattern[str]] = {
    "leaving_job": re.compile(
        r"(?i)\b(?:quit|resign|retir)|leav(?:e|ing) (?:a |my |the )?(?:job|company|employer|work)|"
        r"contract (?:ends|ended|is ending|will end)|last (?:working )?day (?:at|of) work|"
        r"last working day|lay ?off|laid off|退職|辞め|離職|契約(?:が)?終了|解雇"
    ),
    "new_job": re.compile(
        r"(?i)new (?:job|company|employer|position)|start(?:ing)? (?:a |at a |at |my )?"
        r"(?:new )?(?:job|work|company)|join(?:ing)? (?:a |the )?(?:new )?(?:company|employer)|"
        r"入社|転職|就職|新しい(?:仕事|会社|職場)"
    ),
    "temporary_departure": re.compile(
        r"(?i)leav(?:e|ing) japan|abroad|trip|travel|go(?:ing)? (?:back )?home|visit(?:ing)? "
        r"(?:my )?(?:family|home)|fly(?:ing)? (?:out|home|back)|出国|帰国|一時|海外"
    ),
}


# "go to Nepal", "flying back to Vietnam": a capitalised place other than Japan.
_TO_PLACE = re.compile(
    r"\b(?:[Gg]o(?:ing)?|[Ff]ly(?:ing)?|[Hh]ead(?:ing)?|[Rr]eturn(?:ing)?|[Tt]ravel(?:ling)?)"
    r" (?:back )?to (?!Japan\b)[A-Z][a-z]+"
)


def mentioned_situations(text: str) -> set[Situation]:
    """Situations the text names in words (not option numbers)."""
    normal = unicodedata.normalize("NFKC", text)
    found = {s for s, pattern in _SITUATION_WORDS.items() if pattern.search(normal)}
    if _TO_PLACE.search(normal):
        found.add("temporary_departure")
    return found


class Question(BaseModel):
    field: AskField
    text: str
    retry: bool = False


@dataclass(frozen=True)
class Reading:
    """What an answer gave: a value, nothing usable, or "I don't know"."""

    value: date | VisaCategory | list[Situation] | None
    dont_know: bool = False


def question_for(field: AskField, lang: Lang, retry: bool = False) -> Question:
    text = QUESTIONS[lang][field]
    if retry:
        kind: Literal["date", "choice"] = (
            "choice" if field in ("situations", "visa_category") else "date"
        )
        text = f"{text} {RETRY_HINT[lang][kind]}"
    return Question(field=field, text=text, retry=retry)


def read_visa(answer: str) -> VisaCategory | None:
    for category, pattern in _VISA_WORDS:
        if pattern.search(answer):
            return category
    return None


def read_situations(answer: str) -> list[Situation]:
    found = mentioned_situations(answer)
    for number in re.findall(r"(?<!\d)[123](?!\d)", answer):
        found.add(SITUATIONS[int(number) - 1])
    return [s for s in SITUATIONS if s in found]


def read_answer(field: AskField, answer: str, today: date) -> Reading:
    text = unicodedata.normalize("NFKC", answer).strip()[:500]
    if not text or _DONT_KNOW.search(text):
        return Reading(None, dont_know=True)
    if field == "situations":
        return Reading(read_situations(text) or None)
    if field == "visa_category":
        return Reading(read_visa(text))
    return Reading(parse_answer_date(text, today))

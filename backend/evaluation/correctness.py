"""What code alone can say about a reply, before any judge sees it. See docs/evaluation.md.

If the expected answer is a number, an amount, a date, a code or a name, and the reply has it
in none of the accepted forms, the reply is wrong. A value that is there is not enough to be
correct: whether it answers the question is for the judge.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict

from copilot.answers import Answer as Reply
from copilot.answers import Claim, Outcome, Passage
from evaluation.questions import Answer as Expected
from larkfield.validation import contains_term

type Kind = Literal["date", "code", "number", "name", "wording"]

_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_MONTH = rf"(?P<month>{'|'.join(_MONTHS)})[a-z]*\.?"
_DAY = r"(?P<day>\d{1,2})(?:st|nd|rd|th)?\b"
_YEAR = r"(?:,? +(?P<year>\d{4}))?"
_DATES = [
    re.compile(rf"\b{_MONTH} +{_DAY}{_YEAR}"),
    re.compile(rf"\b{_DAY} +(?:of +)?{_MONTH}{_YEAR}"),
    re.compile(r"\b(?P<year>\d{4})-(?P<month>\d{2})-(?P<day>\d{2})\b"),
    re.compile(r"\b(?P<month>\d{1,2})/(?P<day>\d{1,2})/(?P<year>\d{4})\b"),
]
_CODE = re.compile(r"\b[A-Za-z][A-Za-z-]*-\d\w*\b")
_NUMBER = re.compile(r"\d+(?:[.,:/]\d+)*")
_SMALL_WORDS = {"and", "of", "the", "&"}


def _words(text: str) -> list[str]:
    return text.split()


_ONES = _words(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen"
    " fifteen sixteen seventeen eighteen nineteen"
)
_TENS = _words("twenty thirty forty fifty sixty seventy eighty ninety")
_WORDS = (
    {word: number for number, word in enumerate(_ONES)}
    | {word: 10 * number for number, word in enumerate(_TENS, start=2)}
    | {
        f"{ten}-{one}": 10 * tens + ones
        for tens, ten in enumerate(_TENS, start=2)
        for ones, one in enumerate(_ONES[1:10], start=1)
    }
    | {"once": 1, "twice": 2}
)
_NUMBER_WORD = re.compile(rf"\b(?:{'|'.join(sorted(_WORDS, key=len, reverse=True))})\b")


def _dates(text: str) -> set[tuple[int, int, int | None]]:
    found = set()
    for pattern in _DATES:
        for match in pattern.finditer(text.casefold()):
            month = match["month"]
            number = int(month) if month.isdigit() else _MONTHS.index(month[:3]) + 1
            year = match["year"]
            found.add((number, int(match["day"]), int(year) if year else None))
    return found


def _numbers(text: str) -> set[str]:
    """Every number in one common form, so that 3,418 and 3418 or 8:00 and 8 are the same."""
    digits = _NUMBER_WORD.sub(lambda match: str(_WORDS[match[0]]), text.casefold())
    return {_plain(match[0]) for match in _NUMBER.finditer(digits)}


def _plain(number: str) -> str:
    if ":" in number:
        hours, _, minutes = number.partition(":")
        return str(int(hours)) if minutes == "00" else f"{int(hours)}:{minutes}"
    if "/" in number:
        return number
    if re.fullmatch(r"\d{1,3}(,\d{3})+(\.\d+)?", number):
        number = number.replace(",", "")
    try:
        return f"{Decimal(number).normalize():f}"
    except ArithmeticError:  # Such as 1.2.3
        return number


def kind_of(value: str) -> Kind:
    if len(_dates(value)) == 1:
        return "date"
    if _CODE.search(value) or (" " not in value and re.search(r"[-.@]", value.strip("."))):
        return "code" if not value[0].isdigit() and value[0] != "$" else "number"
    if any(character.isdigit() for character in value):
        return "number"
    words = [word for word in value.split() if word.casefold() not in _SMALL_WORDS]
    return "name" if all(word[0].isupper() for word in words) else "wording"


def is_missing(expected: Expected, text: str) -> bool:
    """Whether the text lacks this part for certain. Never true for a wording."""
    kind = kind_of(expected.text)
    if kind == "wording":
        return False
    return not any(_has(form, kind, text) for form in expected.accepted)


def _has(form: str, kind: Kind, text: str) -> bool:
    if kind == "date" and (wanted := _dates(form)):
        found = _dates(text)
        return any(
            ((month, day) == (m, d) and None in (year, y)) or (month, day, year) == (m, d, y)
            for month, day, year in wanted
            for m, d, y in found
        )
    if kind == "code":
        code = _CODE.search(form)
        return contains_term(text, code[0] if code else form)
    # What follows "out of" or "per" is a scale, as in 4.55 out of 5.
    numbers = _numbers(re.split(r" out of | per ", form)[0])
    return numbers <= _numbers(text) if numbers else contains_term(text, form)


class ReplyToGrade(BaseModel):
    """What a judge and a person see of a reply. It does not say which system wrote it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    outcome: Outcome
    claims: tuple[Claim, ...]
    passages: tuple[Passage, ...]

    @classmethod
    def of(cls, reply: Reply) -> "ReplyToGrade":
        return cls(outcome=reply.outcome, claims=reply.claims, passages=reply.passages)

    def cited_by(self, claim: Claim) -> list[Passage]:
        """The passages that a claim cites. A number that does not exist is left out."""
        numbers = {citation.number for citation in claim.citations if citation.chunk_id}
        return [passage for passage in self.passages if passage.number in numbers]


@dataclass(frozen=True, slots=True)
class CodeVerdict:
    correct: bool
    reason: str


def decide_by_code(expected: Sequence[Expected], reply: ReplyToGrade) -> CodeVerdict | None:
    """The verdict on correctness, or None if it needs a judge."""
    if reply.outcome not in (Outcome.ANSWERED, Outcome.NOT_IN_PASSAGES):
        return CodeVerdict(False, f"there is no usable reply: {reply.outcome.value}")
    if not reply.claims:
        says_unknown = reply.outcome is Outcome.NOT_IN_PASSAGES
        if expected:
            return CodeVerdict(False, "the reply gives no answer, but there is one")
        if says_unknown:
            return CodeVerdict(True, "the reply says that the answer is not known")
        return CodeVerdict(False, "the reply is empty and does not say that it does not know")
    text = "\n".join(claim.text for claim in reply.claims)
    missing = [part.text for part in expected if is_missing(part, text)]
    if missing:
        return CodeVerdict(False, f"the reply does not contain {' or '.join(missing)}")
    return None

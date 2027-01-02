"""Finds the values in a text: amounts, percentages, dates, times, codes, addresses and numbers.

Each value gets one common form, so that 3,418 and 3418, or $1.3 million and $1,300,000, are the
same. Nothing here knows whether a value is right. copilot.verifier.check compares them with the
sources, and copilot.verifier.disagreement compares the sources with each other.
"""

import re
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

type Kind = Literal["address", "code", "phone", "date", "time", "money", "percent", "number"]


def _list(words: str) -> list[str]:
    return words.split()


_MONTHS = _list(
    "january february march april may june july august september october november december"
)
_MONTH = "|".join(f"{month}|{month[:3]}" for month in _MONTHS) + "|sept"
_SCALES = {
    "thousand": 1_000,
    "k": 1_000,
    "million": 1_000_000,
    "m": 1_000_000,
    "billion": 1_000_000_000,
}
_SMALL = _list(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen"
    " sixteen seventeen eighteen nineteen twenty"
)
_TENS = {"thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80}
# "one" is left out, because it is mostly no number, as in "the one in Toledo".
_WORDS = {word: n for n, word in enumerate(_SMALL) if n != 1} | _TENS | {"ninety": 90}
_DIGITS = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"

# The order counts: the first pattern that fits takes the text.
_PATTERNS: tuple[tuple[Kind, re.Pattern[str]], ...] = (
    (
        "address",
        re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+|\b[a-z][\w-]*(?:\.[a-z][\w-]*)+\.[a-z]{2,}\b"),
    ),
    ("code", re.compile(r"\b[A-Za-z]{1,8}-\d[\w-]*")),
    ("phone", re.compile(r"\(?\b\d{3}\)?[-. ]\d{3}[-. ]\d{4}\b")),
    (
        "date",
        re.compile(
            rf"\b(?P<y>\d{{4}})-(?P<m>\d{{2}})-(?P<d>\d{{2}})(?!\d)"
            rf"|\b(?P<m2>\d{{1,2}})/(?P<d2>\d{{1,2}})/(?P<y2>\d{{4}})\b"
            rf"|\b(?P<m3>{_MONTH})\.? +(?P<d3>\d{{1,2}})(?:st|nd|rd|th)?\b"
            rf"(?:,? +(?P<y3>\d{{4}})\b)?"
            rf"|\b(?P<d4>\d{{1,2}})(?:st|nd|rd|th)? +(?:of +)?(?P<m4>{_MONTH})\b"
            rf"(?:,? +(?P<y4>\d{{4}})\b)?",
            re.IGNORECASE,
        ),
    ),
    (
        "time",
        re.compile(
            r"\b(?P<h>\d{1,2})(?::(?P<min>\d{2}))?(?::\d{2})? *(?P<half>[ap])\.?m\b\.?"
            r"|\b(?P<h2>\d{1,2}):(?P<min2>\d{2})(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})?",
            re.IGNORECASE,
        ),
    ),
    (
        "money",
        re.compile(
            rf"\$ ?(?P<n>{_DIGITS})(?: ?(?P<scale>thousand|million|billion|k|m)\b)?"
            rf"|\b(?P<n2>{_DIGITS})(?: (?P<scale2>thousand|million|billion))? dollars\b",
            re.IGNORECASE,
        ),
    ),
    ("percent", re.compile(rf"(?P<n>{_DIGITS}) ?(?:%|percent\b|per cent\b)", re.IGNORECASE)),
    (
        "number",
        re.compile(
            rf"(?<![\w.])(?P<n>{_DIGITS})"
            rf"(?:(?:st|nd|rd|th)\b| (?P<scale>thousand|million|billion)\b)?"
            rf"|\b(?P<word>{'|'.join(_WORDS)})(?:-(?P<one>{'|'.join(_SMALL[1:10])}))?\b",
            re.IGNORECASE,
        ),
    ),
)


@dataclass(frozen=True, slots=True)
class Value:
    kind: Kind
    text: str  # as it is written
    key: str  # in the common form
    start: int
    end: int
    unit: str = ""  # the word after a plain number, such as "truck" in "34 box trucks"

    @property
    def amount(self) -> Decimal | None:
        """Of money, percentages and numbers."""
        return Decimal(self.key) if self.kind in ("money", "percent", "number") else None


def find_values(text: str) -> list[Value]:
    """All values, in the order of the text."""
    found: list[Value] = []
    free = re.sub(r"(?<=\d)T(?=\d\d:)", " ", text)  # 2026-07-02T10:11 has a date and a time.
    for kind, pattern in _PATTERNS:
        for match in pattern.finditer(free):
            key = _key(kind, match)
            start, end = match.span()
            if key is None or (kind == "number" and _is_pronoun(text, start, end)):
                continue
            unit = _unit(text[end:]) if kind == "number" else ""
            found.append(Value(kind, match[0], key, start, end, unit))
            # Blanks keep all positions, and no later pattern sees this text again.
            free = free[:start] + " " * (end - start) + free[end:]
    return sorted(found, key=lambda value: value.start)


def _is_pronoun(text: str, start: int, end: int) -> bool:
    """ "The two" counts nothing in "when the two do not match", but it does in "the two vans"."""
    if not text[start].isalpha() or not text[:start].casefold().endswith("the "):
        return False
    following = re.match(r"\s+([A-Za-z']+)", text[end:])
    word = following[1].casefold() if following else ""
    return not word or word in STOP_WORDS or word.endswith("n't")


def _key(kind: Kind, match: re.Match[str]) -> str | None:
    if kind in ("address", "code"):
        return match[0].casefold().rstrip(".")
    if kind == "phone":
        return re.sub(r"\D", "", match[0])
    if kind == "date":
        return _date(match)
    if kind == "time":
        return _time(match)
    parts = match.groupdict()
    if word := parts.get("word"):
        one = parts.get("one")
        return str(_WORDS[word.casefold()] + (_SMALL.index(one.casefold()) if one else 0))
    number = Decimal((parts["n"] or parts["n2"]).replace(",", ""))
    scale = parts.get("scale") or parts.get("scale2")
    return plain(number * _SCALES[scale.casefold()] if scale else number)


def plain(number: Decimal) -> str:
    return f"{number.normalize():f}"


def _date(match: re.Match[str]) -> str | None:
    parts = match.groupdict()
    for n in ("", "2", "3", "4"):
        if month := parts[f"m{n}"]:
            number = (
                int(month)
                if month.isdigit()
                else next(i for i, m in enumerate(_MONTHS, 1) if m.startswith(month[:3].casefold()))
            )
            day = int(parts[f"d{n}"])
            if not (1 <= number <= 12 and 1 <= day <= 31):
                return None
            return f"{parts[f'y{n}'] or '????'}-{number:02}-{day:02}"
    return None


def _time(match: re.Match[str]) -> str | None:
    parts = match.groupdict()
    hour, minute = int(parts["h"] or parts["h2"]), int(parts["min"] or parts["min2"] or 0)
    if parts["half"]:
        hour = hour % 12 + (12 if parts["half"].casefold() == "p" else 0)
    return f"{hour:02}:{minute:02}" if hour < 25 and minute < 60 else None


_FILLERS = frozenset(
    _list("a an and as at by for from in into is of on or out per than that the to")
)


def _unit(rest: str) -> str:
    """The noun that a number counts. Of two words the last one, as in "box trucks"."""
    words = re.match(r"[- ]?([A-Za-z]+)(?: ([A-Za-z]+))?", rest)
    if words is None or words[1].casefold() in _FILLERS:
        return ""
    second = (words[2] or "").casefold()
    is_plural = second.endswith("s") and second not in _FILLERS
    return stem(second if is_plural else words[1])


_ENDINGS = (("ies", "y"), ("ied", "y"), ("ing", ""), ("ed", ""), ("es", "e"), ("s", ""))


def stem(word: str) -> str:
    """Rough, and only to compare words: trucks and truck, tried and try."""
    word = word.casefold()
    if not word.endswith("ss"):
        for end, instead in _ENDINGS:
            if word.endswith(end) and len(word) - len(end) >= 3:
                word = word.removesuffix(end) + instead
                break
    return word.removesuffix("e") if len(word) > 3 else word


def content_words(text: str) -> Iterator[str]:
    """The words that carry meaning, in the order of the text and without values."""
    for value in reversed(find_values(text)):
        text = text[: value.start] + " " + text[value.end :]
    for word in re.findall(r"[A-Za-z]+(?:'[a-z]+)?", text):
        plain_word = word.casefold().split("'")[0]
        if plain_word not in STOP_WORDS and len(plain_word) > 1:
            yield stem(plain_word)


STOP_WORDS = frozenset(
    _list(
        "a about after all also am an and any are as at be been being but by can could did do does"
        " for from get got had has have he her here him his how i if in into is it its just me more"
        " most my no not now of off on one only or other our out over own per she should so some"
        " such than that the their them then there these they this those to too up us was we were"
        " what when where which while who whom whose why will with would you your larkfield company"
        " please much many long old new current currently"
    )
)

"""What code alone can say about a claim: does each value in it stand in a source that it cites?

A value may be written in another way, such as dollars instead of cents. Everything else about the
meaning of a claim is for the model, see copilot.verifier.verify.
"""

import re
from collections.abc import Iterable, Sequence
from datetime import date, timedelta
from decimal import Decimal

from copilot.answers import Claim, Passage
from copilot.verifier.values import Value, content_words, find_values

ORDERS = "orders"  # the container of a query with its rows
_CHANGES = frozenset(
    ["no", "not", "never", "none", "without", "only", "except", "nothing", "until", "if", "unless"]
)


def cited(claim: Claim, passages: Sequence[Passage]) -> list[Passage]:
    numbers = {citation.number for citation in claim.citations if citation.chunk_id}
    return [passage for passage in passages if passage.number in numbers]


def text_of(passage: Passage) -> str:
    """Everything that a reader sees of a source."""
    lines = (passage.title, passage.heading, passage.author or "", f"{passage.day}", passage.text)
    return "\n".join(lines)


def missing_values(text: str, sources: Iterable[Passage]) -> list[str]:
    """The values of the text that stand in none of the sources."""
    sources = list(sources)
    known = [(s, find_values(text_of(s))) for s in sources]
    values = find_values(text)
    missing = [v for v in values if not any(_has(source, there, v) for source, there in known)]
    found = [v for v in values if v not in missing]
    return [v.text for v in missing if not _is_total(v, found)]


def _is_total(value: Value, found: Sequence[Value]) -> bool:
    """A claim may add up what it lists, such as "38 tractors, 34 trucks and 16 vans, 88 in all"."""
    parts = [v.amount for v in found if v.kind == value.kind and v.amount is not None]
    return len(parts) > 1 and sum(parts) == value.amount


def _has(source: Passage, known: Sequence[Value], value: Value) -> bool:
    is_query = source.container == ORDERS
    if value.kind == "date":
        days = [v.key for v in known if v.kind == "date"]
        if is_query:  # A period that ends before July 1 lasts until June 30.
            days += [
                f"{date.fromisoformat(day) - timedelta(days=1)}" for day in days if day[0] != "?"
            ]
        return any(_same_day(day, value.key, source.day.year) for day in days)
    if value.kind == "time":
        # A plain 8 in the source can be the 8 of "7 to 8 PM".
        hour = f"{int(value.key[:2]) % 12 or 12}"
        return any(
            v.key == value.key
            or (v.kind == "time" and _half_day(v.key) == _half_day(value.key))
            or (v.kind == "number" and value.key.endswith(":00") and v.key == hour)
            for v in known
        )
    amount = value.amount
    if amount is None:  # an address, a code or a phone number
        plain_text = text_of(source).casefold()
        return value.key in plain_text or any(
            v.kind == value.kind and v.key == value.key for v in known
        )
    if is_query and value.kind == "number" and amount == _rows(source):
        return True  # "five orders", if the query returned five rows
    return any(
        _same_amount(v, value.kind, amount, value.text, is_query)
        for v in known
        if v.amount is not None
    ) or (value.kind == "number" and any(_part_of(v, value.key) for v in known))


def _same_amount(known: Value, kind: str, amount: Decimal, written: str, is_query: bool) -> bool:
    found = known.amount
    assert found is not None  # noqa: S101
    # A percentage and an amount of money are different things, a plain number can be either.
    if "number" not in (kind, known.kind) and kind != known.kind:
        return False
    if found == amount:
        return True
    if not is_query:
        return False
    # Only a query has amounts in cents, shares such as 0.182 and averages with many digits.
    steps = _last_digit(written)
    return any(
        abs(found * factor - amount) <= steps / 2
        for factor in (Decimal(1), Decimal(1) / 100, Decimal(100))
        if factor == 1 or (factor < 1 and kind == "money") or (factor > 1 and kind == "percent")
    )


def _last_digit(written: str) -> Decimal:
    """0.1 for 18.2, and 1 for a whole number."""
    match = re.search(r"\d\.(\d+)", written)
    return Decimal(1).scaleb(-len(match[1])) if match else Decimal(1)


def _part_of(known: Value, number: str) -> bool:
    """The year of a date, or the number in a code such as FW-882."""
    if known.kind == "date":
        return known.key[:4] == number
    return known.kind == "code" and number in re.findall(r"\d+", known.key)


def _same_day(known: str, wanted: str, year: int) -> bool:
    """A date without a year belongs to the year of the source."""
    if known[5:] != wanted[5:]:
        return False
    years = {known[:4], wanted[:4]}
    return len(years) == 1 or ("????" in years and years <= {"????", str(year), known[:4]})


def _half_day(key: str) -> str:
    return f"{int(key[:2]) % 12}{key[2:]}"


def _rows(source: Passage) -> int:
    lines = source.text.splitlines()
    start = next((i for i, line in enumerate(lines) if line.startswith("Columns with")), len(lines))
    return sum(1 for line in lines[start + 2 :] if line.strip() and line != "(no rows)")


def adds_nothing(shorter: str, claim: str) -> bool:
    """Whether the shorter text only leaves something out of the claim.

    Its words have to come from the claim in the same order, and its values too. A word such as
    "not" may not get lost, because the rest would say the opposite.
    """
    if not shorter.strip() or len(shorter) > len(claim):
        return False
    if not _in_order(list(content_words(shorter)), list(content_words(claim))):
        return False
    if not _in_order(
        [(v.kind, v.key) for v in find_values(shorter)],
        [(v.kind, v.key) for v in find_values(claim)],
    ):
        return False
    return _turning_words(shorter) == _turning_words(claim)


def _in_order(part: Sequence[object], whole: Sequence[object]) -> bool:
    rest = iter(whole)
    return all(item in rest for item in part)


def _turning_words(text: str) -> set[str]:
    words = set(re.findall(r"[a-z]+", text.casefold().replace("n't", " not")))
    return words & _CHANGES

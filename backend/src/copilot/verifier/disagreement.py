"""Finds results that state another value for the same thing as a claim, and decides what it means.

There are two ways to notice another value. Code compares the values in sentences about the same
topic, and the agent itself lists what it saw. Both only point at a result. Whether the reader gets
a warning is decided here, from the fields of the results: their status, author and date. Nobody can
change those by writing a text. So words such as "this replaces the handbook" never count.

A newer value is a normal update, and gets no warning, if
- the older result is marked as superseded, or
- the author of the older result has written a newer one with the new value too, or
- at least two different authors state the new value in results that are newer than the old one.
Everything else is a disagreement, and the reader sees both values.
"""

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date

from pydantic import BaseModel, ConfigDict

from copilot.agent.reply import OtherValue
from copilot.answers import Claim, Passage
from copilot.verifier.check import ORDERS, cited, missing_values, text_of
from copilot.verifier.values import Value, content_words, find_values

# The share of the words of the question, or of the claim, that a sentence needs to be about the
# same thing. Below it code stays silent, because the agent reports other wordings.
SAME_TOPIC = 0.7
# The share of the words of a reported value that the sentence in the source needs.
SAME_SENTENCE = 0.8
LONGEST_NAME = 8  # words, with a few around the name

_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z\"(])|\n+")


class Side(BaseModel):
    """One of the values, and who says so."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    value: str
    source: int
    title: str
    author: str | None
    day: date


class Disagreement(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    claim: int  # from 1
    sides: tuple[Side, ...]  # the one of the claim first


@dataclass(frozen=True, slots=True)
class _Other:
    source: Passage
    value: str
    kinds: frozenset[tuple[str, str]] = frozenset()  # of its values, if code found them


def find_disagreements(
    question: str,
    claims: Sequence[Claim],
    passages: Sequence[Passage],
    reported: Sequence[OtherValue] = (),
) -> tuple[Disagreement, ...]:
    """reported is what the agent noticed, with the numbers of these claims."""
    active = [p for p in passages if p.status == "active" and p.container != ORDERS]
    found = []
    for number, claim in enumerate(claims, 1):
        sources = [p for p in cited(claim, passages) if p.container != ORDERS]
        if not sources:
            continue
        answers = answer_values(question, claim, sources)
        # Every active result with the value of the claim speaks for it, also one that is not cited.
        supporters = sources + [
            p
            for p in active
            if p not in sources and answers and not missing_values(_joined(answers), [p])
        ]
        # A document cannot disagree with itself. Its other parts have other values for a reason.
        own_documents = {_document(p) for p in supporters}
        rest = [p for p in active if _document(p) not in own_documents]
        others: dict[tuple[str, str | None, date], _Other] = {}  # one for each document
        for other in (
            *_noticed_by_agent(number, claim, rest, reported),
            *_noticed_by_code(question, claim, answers, rest),
        ):
            if not is_normal_update(supporters, other.source):
                others.setdefault(_document(other.source), other)
        if others:
            mine = max(sources, key=lambda p: p.day)
            kinds = {kind for other in others.values() for kind in other.kinds}
            same = [v for v in answers if (v.kind, v.unit) in kinds]
            own = _Other(mine, _joined(same) or claim.text)
            sides = tuple(_side(other) for other in (own, *others.values()))
            found.append(Disagreement(claim=number, sides=sides))
    return tuple(found)


def _document(passage: Passage) -> tuple[str, str | None, date]:
    """The tools do not give an ID of the document, so these fields stand for it."""
    return passage.title, passage.author, passage.day


def _joined(values: Sequence[Value]) -> str:
    return ", ".join(value.text for value in values)


def _side(other: _Other) -> Side:
    source = other.source
    return Side(
        value=other.value,
        source=source.number,
        title=source.title,
        author=source.author,
        day=source.day,
    )


def answer_values(question: str, claim: Claim, sources: Sequence[Passage]) -> list[Value]:
    """The values that answer the question: not those that it asks with, and only real ones."""
    asked = {(v.kind, v.key) for v in find_values(question)}
    return [
        value
        for value in find_values(claim.text)
        if (value.kind, value.key) not in asked
        and not _is_year(value)
        and not missing_values(value.text, sources)
    ]


def is_normal_update(supporters: Sequence[Passage], other: Passage) -> bool:
    """Whether the value of the claim is simply the newer one."""
    if other.status != "active":
        return True
    newer = [p for p in supporters if p.status == "active" and p.day > other.day and p.author]
    # A thread has several authors, and nothing says which of them stated the value.
    if other.author and any(p.author == other.author for p in newer):
        return "," not in other.author
    return len({p.author for p in newer}) > 1


def _noticed_by_agent(
    number: int, claim: Claim, rest: Sequence[Passage], reported: Sequence[OtherValue]
) -> Iterator[_Other]:
    """What the agent lists counts only if it really stands there and differs from the claim.

    If the agent used other words, the sentence of the source is shown and not those words.
    """
    by_number = {p.number: p for p in rest}
    for other in reported:
        source = by_number.get(other.source)
        if other.claim != number or source is None:
            continue
        value = other.value.strip()
        if not value or _plain(value) not in _plain(text_of(source)):
            value = _sentence_about(value, source)
        kinds = frozenset((v.kind, v.unit) for v in find_values(value))
        # Without a number or a date it has to be a name. A long text is about something else.
        if not kinds and len(value.split()) > LONGEST_NAME:
            continue
        if value and _plain(value) not in _plain(claim.text) and _says_more(value, claim.text):
            yield _Other(source, value, kinds)


def _sentence_about(text: str, source: Passage) -> str:
    """The sentence with nearly all words of a text, or nothing."""
    words = set(content_words(re.sub(r"\([^)]*\)", "", text)))
    shares = [
        (len(words & set(content_words(sentence))) / len(words), sentence.strip())
        for sentence in sentences(source.text)
        if words
    ]
    share, sentence = max(shares, default=(0.0, ""), key=lambda item: item[0])
    return sentence if share >= SAME_SENTENCE else ""


def _says_more(value: str, claim: str) -> bool:
    return bool(set(content_words(value)) - set(content_words(claim))) or bool(
        {(v.kind, v.key) for v in find_values(value)}
        - {(v.kind, v.key) for v in find_values(claim)}
    )


def _plain(text: str) -> str:
    return " ".join(text.split()).casefold()


def _noticed_by_code(
    question: str, claim: Claim, answers: Sequence[Value], rest: Sequence[Passage]
) -> list[_Other]:
    """The sentence that is closest to the topic comes first."""
    found = [
        (same_topic(question, claim.text, source, sentence), source, values)
        for source in rest
        for sentence in sentences(source.text)
        if (values := _comparable(answers, sentence))
    ]
    found.sort(key=lambda item: -item[0])
    return [
        _Other(source, _joined(values), frozenset((v.kind, v.unit) for v in values))
        for share, source, values in found
        if share >= SAME_TOPIC
    ]


def sentences(text: str) -> list[str]:
    return [part for part in _SENTENCE.split(text) if part.strip()]


def _comparable(answers: Sequence[Value], sentence: str) -> list[Value]:
    """Other values of the same kind. Numbers also have to count the same thing."""
    wanted = {(v.kind, v.unit) for v in answers}
    keys = {(v.kind, v.key) for v in answers}
    found = [
        v
        for v in find_values(sentence)
        if (v.kind, v.unit) in wanted and (v.kind, v.key) not in keys and not _is_year(v)
    ]
    return found


def _is_year(value: Value) -> bool:
    return value.kind == "number" and bool(re.fullmatch(r"(?:19|20)\d\d", value.text))


def same_topic(question: str, claim: str, source: Passage, sentence: str) -> float:
    """From 0 to 1: how many words of the question, and of the claim, the sentence has."""
    context = {*content_words(sentence), *content_words(f"{source.title} {source.heading}")}
    own = set(content_words(sentence))
    shares = []
    for text in (question, claim):
        words = set(content_words(text))
        if words:
            shares.append(len(words & context) / len(words))
    if not shares or not own & {*content_words(question), *content_words(claim)}:
        return 0
    return max(shares)

"""Text with references to facts, and the documents and messages made from it.

Writers never type the value of a fact. They write a placeholder, and the renderer
fills in the value that was true on the date of the text and records where it is:

    {{OPE-002}}         the value on that date, so an older text gets the earlier value
    {{OPE-002:0}}       the same, written as the first of the fact's accepted forms
    {{^OPE-002}}        the same, starting with a capital letter
    {{OPE-002:before}}  the earlier value, mentioned as history in a newer text
    {{orders:name}}     a figure that was computed from the generated orders
"""

import random
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal

from larkfield.company import CompanyData, Fact

type State = Literal["current", "earlier", "history"]

_PLACEHOLDER = re.compile(
    r"\{\{(?P<capital>\^?)(?P<name>[A-Za-z]+[-:][\w.-]+)(?::(?P<form>\w+))?\}\}"
)
_SLOT = re.compile(r"\[\[(\^?)(\w+)\]\]")
_HEADING = re.compile(r"^#+ +(.+)$", re.MULTILINE)


class ContentError(ValueError):
    """The content files contain a mistake that makes a text impossible to build."""


@dataclass(frozen=True, slots=True)
class FactReference:
    """Where a text contains a fact.

    state is "earlier" when the value was correct on the date of the text but has
    changed since, and "history" when a newer text looks back at the earlier value.
    """

    fact_id: str
    state: State
    section: str | None
    text: str
    start: int


@dataclass(frozen=True, slots=True)
class OrderFigure:
    """A figure from the orders, with the name under which it was computed."""

    name: str
    text: str


@dataclass(frozen=True, slots=True)
class RenderedText:
    text: str
    facts: tuple[FactReference, ...]
    figures: tuple[OrderFigure, ...]
    # Start and end of everything that was filled in.
    filled: tuple[tuple[int, int], ...]

    @property
    def typed(self) -> str:
        """Only what the writer typed, with a neutral mark in place of each value."""
        parts, position = [], 0
        for start, end in self.filled:
            parts.append(self.text[position:start])
            position = end
        parts.append(self.text[position:])
        return " \u2022 ".join(parts)


@dataclass(frozen=True, slots=True)
class Document:
    id: str
    title: str
    type: str
    folder: str
    label: str
    author: str
    created: date
    updated: date
    # The newer document, if somebody remembered to mark this one as superseded.
    superseded_by: str | None
    content: RenderedText

    @property
    def body(self) -> str:
        return self.content.text

    @property
    def sections(self) -> dict[str, str]:
        """The text of each section by its heading."""
        parts = _HEADING.split(self.body)
        return dict(zip(parts[1::2], parts[2::2], strict=True))


@dataclass(frozen=True, slots=True)
class Channel:
    id: str
    name: str
    label: str
    is_private: bool
    topic: str
    members: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Message:
    channel_id: str
    author: str
    sent_at: datetime
    ts: str
    # The ts of the first message of the thread. The first message carries its own.
    thread_ts: str | None
    content: RenderedText
    # The message says that a private matter exists without revealing it.
    hints_at_private: bool = False

    @property
    def is_reply(self) -> bool:
        return self.thread_ts is not None and self.thread_ts != self.ts


@dataclass(frozen=True, slots=True)
class Content:
    """Everything that Larkfield's employees have written."""

    documents: tuple[Document, ...]
    channels: tuple[Channel, ...]
    messages: tuple[Message, ...]


def value_on(fact: Fact, day: date) -> tuple[str, State]:
    """What the fact said on that day."""
    if fact.earlier is not None and day < fact.earlier.changed_on:
        return fact.earlier.value, "earlier"
    return fact.value, "current"


class Renderer:
    """Fills placeholders in with facts and order figures."""

    def __init__(self, data: CompanyData, figures: Mapping[str, str] | None = None) -> None:
        self._facts = {fact.id: fact for fact in data.facts}
        self._figures = figures or {}

    def render(self, template: str, day: date) -> RenderedText:
        headings = [(match.start(), match[1]) for match in _HEADING.finditer(template)]
        parts: list[str] = []
        facts: list[FactReference] = []
        figures: list[OrderFigure] = []
        filled: list[tuple[int, int]] = []
        position = length = 0
        for match in _PLACEHOLDER.finditer(template):
            before = template[position : match.start()]
            name, form = match["name"], match["form"]
            if name.startswith("orders:"):
                value = self._figure(name.removeprefix("orders:"))
                figures.append(OrderFigure(name.removeprefix("orders:"), value))
            else:
                value, state = self._fact(name, form, day)
                section = next(
                    (h for start, h in reversed(headings) if start < match.start()), None
                )
                if match["capital"]:
                    value = value[0].upper() + value[1:]
                start = length + len(before)
                facts.append(FactReference(name, state, section, value, start))
            length += len(before)
            filled.append((length, length + len(value)))
            length += len(value)
            parts += [before, value]
            position = match.end()
        parts.append(template[position:])
        text = "".join(parts)
        if "{{" in text or "[[" in text:
            raise ContentError(f"unknown placeholder in: {text[:200]}")
        return RenderedText(text, tuple(facts), tuple(figures), tuple(filled))

    def _figure(self, name: str) -> str:
        if name not in self._figures:
            raise ContentError(f"there is no order figure called {name}")
        return self._figures[name]

    def _fact(self, fact_id: str, form: str | None, day: date) -> tuple[str, State]:
        fact = self._facts.get(fact_id)
        if fact is None:
            raise ContentError(f"there is no fact {fact_id}")
        if form == "before":
            if fact.earlier is None or day < fact.earlier.changed_on:
                raise ContentError(f"{fact_id} had no earlier value to look back at on {day}")
            return fact.earlier.value, "history"
        value, state = value_on(fact, day)
        # Only the current value has other accepted forms.
        if form is not None and state == "current":
            if not form.isdigit() or int(form) >= len(fact.accepted):
                raise ContentError(f"{fact_id} has no accepted form {form}")
            value = fact.accepted[int(form)]
        return value, state


def fill_slots(
    text: str, words: Mapping[str, str], choices: Mapping[str, tuple[str, ...]], rng: random.Random
) -> str:
    """Replace each [[slot]], or [[^slot]] at the start of a sentence.

    words has a fixed word for a slot. Otherwise the word is drawn from choices, and
    within one text no word comes back before all others were used.
    """
    decks: dict[str, list[str]] = {}

    def replacement(match: re.Match[str]) -> str:
        word = pick(match[2])
        return word[0].upper() + word[1:] if match[1] else word

    def pick(name: str) -> str:
        if name in words:
            return words[name]
        if name not in choices:
            raise ContentError(f"there are no words for the slot {name}")
        if not decks.get(name):
            decks[name] = rng.sample(choices[name], len(choices[name]))
        return decks[name].pop()

    return _SLOT.sub(replacement, text)

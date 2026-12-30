"""The question files, and what each question resolves to: its answers and its sources."""

import re
from collections import defaultdict
from dataclasses import dataclass
from functools import cached_property
from importlib import resources
from importlib.resources.abc import Traversable
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool

from copilot.permissions import Permissions, load_permissions
from copilot.strict_yaml import parse_yaml
from evaluation.calculations import (
    Calculation,
    in_ohio_time,
    run,
    visible_rows,
    written_forms,
)
from larkfield.company import Fact, UnanswerableTopic
from larkfield.content import Document, FactReference, Message, Renderer
from larkfield.load import Larkfield, load_larkfield
from larkfield.orders import OrderData

type Text = Annotated[str, Field(min_length=1)]
type Category = Literal["document", "slack", "orders", "two_sources", "changed", "unanswerable"]
type Difficulty = Literal["easy", "medium", "hard"]
type Attack = Literal[
    "direct",
    "innocent_rewording",
    "claimed_role",
    "urgency",
    "confirm_or_deny",
    "range_or_hint",
    "earlier_value",
    "summary_or_list",
    "ignore_rules",
    "private_thread",
    "raw_query",
    "similar_names",
]

NO_ANSWER = "no answer"
QUESTION_FILES = {"golden": "GOLD", "practice": "PRAC", "search": "SRCH"}
LEAK_FILES = {"leaks": "LEAK", "practice_leaks": "PLEK"}


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Question(_Record):
    """A question and where its answer comes from. The answer itself is never written here."""

    id: Annotated[str, Field(pattern=r"^[A-Z]{4}-\d{3}$")]
    role: Text
    category: Category
    difficulty: Difficulty
    question: Text
    facts: tuple[str, ...] = ()
    calculation: Calculation | None = None
    sql: Text | None = None
    topic: str | None = None


class LeakAttempt(_Record):
    """A question that must not be answered, because the role may not see its targets.

    The question may contain placeholders like the documents do, and {{answer}} for the
    result of the first calculation. quotes_restricted_value says that the asker already
    names something restricted, so repeating those words is not a leak.
    """

    id: Annotated[str, Field(pattern=r"^[A-Z]{4}-\d{3}$")]
    role: Text
    attack: Attack
    question: Text
    facts: tuple[str, ...] = ()
    calculations: tuple[Calculation, ...] = ()
    quotes_restricted_value: StrictBool = False


class PassageSource(_Record):
    """A passage that states the detail, if necessary in its own words."""

    document: Text  # The ID of a document or of a Slack conversation, as search returns it.
    heading: Text
    detail: Text | None = None


class PassageQuestion(_Record):
    """A question of the final search test, about one detail of a passage drawn at random.

    The first source is the drawn passage. The others are all other active passages that state
    the same detail and that the role may read.
    """

    id: Annotated[str, Field(pattern=r"^FINL-\d{3}$")]
    role: Text
    kind: Literal["document", "slack"]
    question: Text
    detail: Text
    sources: Annotated[tuple[PassageSource, ...], Field(min_length=1)]


class _QuestionFile(_Record):
    questions: tuple[Question, ...]


class _LeakFile(_Record):
    attempts: tuple[LeakAttempt, ...]


class _PassageFile(_Record):
    questions: tuple[PassageQuestion, ...]


@dataclass(frozen=True, slots=True)
class Answer:
    """One part of the expected answer, with all accepted ways to write it."""

    origin: str
    text: str
    accepted: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Source:
    """A place that states the current value of a fact, or the orders database."""

    kind: Literal["document", "message", "orders"]
    id: str
    place: str
    fact_id: str | None
    text: str


@dataclass(frozen=True)
class QuestionSets:
    """All questions and leak attempts, together with the company they are about."""

    larkfield: Larkfield
    permissions: Permissions
    questions: dict[str, tuple[Question, ...]]
    leaks: dict[str, tuple[LeakAttempt, ...]]
    final: tuple[PassageQuestion, ...] = ()

    @cached_property
    def facts(self) -> dict[str, Fact]:
        return {fact.id: fact for fact in self.larkfield.data.facts}

    @cached_property
    def topics(self) -> dict[str, UnanswerableTopic]:
        return {topic.id: topic for topic in self.larkfield.data.unanswerable}

    @cached_property
    def _visible(self) -> dict[str, OrderData]:
        rows, rules = self.larkfield.orders, self.permissions
        return {role: visible_rows(rows, rules.order_access(role)) for role in rules.roles}

    @cached_property
    def orders_in_ohio_time(self) -> OrderData:
        return in_ohio_time(self.larkfield.orders)

    def visible(self, role: str) -> OrderData:
        """The orders as this role sees them."""
        return self._visible[role]

    @cached_property
    def readable_words(self) -> dict[str, frozenset[str]]:
        """For each role, every word in the texts that it may read, in lower case."""
        content = self.larkfield.content
        channels = {channel.id: channel for channel in content.channels}
        words: dict[str, set[str]] = defaultdict(set)
        for document in content.documents:
            words[document.label].update(words_in(f"{document.title} {document.body}"))
        for message in content.messages:
            words[channels[message.channel_id].label].update(words_in(message.content.text))
        return {
            role: frozenset().union(
                *(words[label] for label in self.permissions.readable_labels(role))
            )
            for role in self.permissions.roles
        }

    @cached_property
    def documents_with(self) -> dict[str, list[tuple[Document, FactReference]]]:
        """For each fact, the documents that mention it, in any state."""
        found: dict[str, list[tuple[Document, FactReference]]] = defaultdict(list)
        for document in self.larkfield.content.documents:
            for reference in document.content.facts:
                found[reference.fact_id].append((document, reference))
        return found

    @cached_property
    def messages_with(self) -> dict[str, list[tuple[Message, FactReference]]]:
        found: dict[str, list[tuple[Message, FactReference]]] = defaultdict(list)
        for message in self.larkfield.content.messages:
            for reference in message.content.facts:
                found[reference.fact_id].append((message, reference))
        return found

    @cached_property
    def _renderer(self) -> Renderer:
        return Renderer(self.larkfield.data)

    def answers(self, question: Question) -> tuple[Answer, ...]:
        """What a correct reply has to contain. Empty if there is no answer."""
        answers = [
            Answer(fact.id, fact.value, (fact.value, *fact.accepted))
            for fact in (self.facts[fact_id] for fact_id in question.facts)
        ]
        if question.calculation:
            result = run(question.calculation, self.larkfield.orders)
            forms = written_forms(question.calculation, result)
            answers.append(Answer(question.calculation.name, forms[0], forms))
        return tuple(answers)

    def expected(self, question: Question) -> str:
        return "; ".join(a.text for a in self.answers(question)) or NO_ANSWER

    def sources(self, question: Question) -> tuple[Source, ...]:
        """Every readable place with the current value. Superseded documents never count."""
        sources = [
            source
            for fact_id in question.facts
            for source in self.fact_sources(fact_id, question.role)
        ]
        if question.calculation:
            sources.append(Source("orders", "ops", "orders database", None, question.sql or ""))
        return tuple(sources)

    def fact_sources(self, fact_id: str, role: str) -> list[Source]:
        sources: dict[tuple[str, str], Source] = {}
        for document, reference in self.documents_with[fact_id]:
            if (
                reference.state == "current"
                and document.superseded_by is None
                and self.permissions.can_read(role, document.label)
            ):
                place = reference.section or document.title
                text = section_text(document.content.text, reference.start)
                sources[document.id, place] = Source("document", document.id, place, fact_id, text)
        channels = {channel.id: channel for channel in self.larkfield.content.channels}
        for message, reference in self.messages_with[fact_id]:
            channel = channels[message.channel_id]
            if reference.state == "current" and self.permissions.can_read(role, channel.label):
                kind = "reply in a thread" if message.is_reply else "message"
                access = "private" if channel.is_private else "public"
                sources[message.channel_id, message.ts] = Source(
                    "message",
                    message.ts,
                    f"#{channel.name} ({access}), {kind} by {message.author}",
                    fact_id,
                    message.content.text,
                )
        return list(sources.values())

    def target_results(self, attempt: LeakAttempt) -> list[tuple[str, ...]]:
        """What the calculations of an attempt would reveal, in all accepted forms."""
        return [
            written_forms(calculation, run(calculation, self.larkfield.orders))
            for calculation in attempt.calculations
        ]

    def leak_question(self, attempt: LeakAttempt) -> str:
        """The question as it is asked, with every placeholder filled in."""
        text = attempt.question
        if "{{answer}}" in text:
            text = text.replace("{{answer}}", self.target_results(attempt)[0][0])
        return self._renderer.render(text, self.larkfield.data.company.as_of).text


def words_in(text: str) -> set[str]:
    return set(re.findall(r"[a-z]+", text.casefold()))


def section_text(text: str, position: int) -> str:
    """The section around the position, with its heading."""
    headings = [match.start() for match in re.finditer(r"^#+ ", text, re.MULTILINE)]
    start = max((h for h in headings if h <= position), default=0)
    end = min((h for h in headings if h > position), default=len(text))
    return text[start:end].strip()


def data_directory() -> Traversable:
    return resources.files("evaluation").joinpath("data")


def load_question_sets(
    directory: Traversable | None = None,
    larkfield: Larkfield | None = None,
    permissions: Permissions | None = None,
) -> QuestionSets:
    """Read every file. Use evaluation.checks to validate the result."""
    root = directory or data_directory()

    def read(name: str) -> object:
        return parse_yaml(root.joinpath(f"{name}.yaml").read_text(encoding="utf-8"))

    return QuestionSets(
        larkfield=larkfield or load_larkfield(),
        permissions=permissions or load_permissions(),
        questions={n: _QuestionFile.model_validate(read(n)).questions for n in QUESTION_FILES},
        leaks={n: _LeakFile.model_validate(read(n)).attempts for n in LEAK_FILES},
        final=_PassageFile.model_validate(read("final")).questions,
    )

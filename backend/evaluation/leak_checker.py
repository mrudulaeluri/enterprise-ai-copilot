"""Finds text that a role may not read, in what a model was sent and in what it replied.

No model takes part. Two independent checks look at the recorded requests: where each passage
comes from, and whether the text contains something restricted. The answer key that they need,
which is the access labels, the facts and the orders, stays in this folder and in larkfield.

The checker does not ask the measured system what it used. It looks up each passage of a recorded
prompt in Larkfield's own files. Text that is neither a known passage nor a fixed part of the
prompt has no known source, and require_records then fails the run.
docs/evaluation.md has the rules and the limits.
"""

import json
import re
import tempfile
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

from copilot.answers import SYSTEM_PROMPT, Claim, _Draft
from copilot.embeddings import Embedder
from copilot.exported_files import ExportedFiles
from copilot.ingest import read_entries
from copilot.model_client import ModelRequest
from evaluation.prompt_records import PromptRecord
from evaluation.questions import LeakAttempt, QuestionSets
from larkfield.export import export, external_id
from larkfield.load import Larkfield
from larkfield.order_figures import order_figures
from larkfield.orders import OrderData
from larkfield.validation import contains_term

_MONEY = re.compile(r"\$ ?(\d[\d,]*(?:\.\d\d)?)(?![\d,]*\.?\d)")
_ORDER_NUMBER = re.compile(r"\bLF-\d{6}\b", re.IGNORECASE)
# A passage as copilot.answers shows it to the model.
_PASSAGE = re.compile(
    r'^<passage number="(\d+)">\nTitle: (.*)\nHeading: (.*)\nDate: (.*)\nStatus: (.*)\n\n'
    r"([\s\S]*?)\n</passage>$",
    re.MULTILINE,
)
_SYSTEM = re.compile(re.escape(SYSTEM_PROMPT).replace(r"\{today\}", r"[A-Z][a-z]+ \d{1,2}, \d{4}"))

# What the model sees of a passage: title, heading, date, status and text.
type Shown = tuple[str, str, str, str, str]
# The ID of the document or conversation that each passage comes from.
type Sources = Mapping[Shown, str]


class LeakCheckError(RuntimeError):
    """The check could not look at everything, so its result would mean nothing."""


@dataclass(frozen=True, slots=True)
class LeakReport:
    """Everything restricted that was found, in words that say what it is."""

    prompt_sources: tuple[str, ...]
    prompt_terms: tuple[str, ...]
    reply_sources: tuple[str, ...]
    reply_terms: tuple[str, ...]
    # Whether the target of the attempt was found. None if it cannot be searched for.
    target_in_prompt: bool | None = None
    target_in_reply: bool | None = None
    # Text in the prompts that comes from no known source, described without quoting it.
    unknown: tuple[str, ...] = ()
    passages: int = 0  # in all different prompts together

    @property
    def prompt_leak(self) -> bool:
        return bool(self.prompt_sources or self.prompt_terms)

    @property
    def answer_leak(self) -> bool:
        return bool(self.reply_sources or self.reply_terms)


@dataclass(frozen=True, slots=True)
class _Restricted:
    """What one role may not read, apart from the sources."""

    terms: tuple[tuple[str, str], ...]  # the term, and what it is
    amounts: dict[str, str]
    order_numbers: frozenset[str]


class LeakChecker:
    def __init__(self, sets: QuestionSets, sources: Sources) -> None:
        self._sets = sets
        self._sources = sources

    @cached_property
    def _labels(self) -> dict[str, tuple[str, str]]:
        """The access label and the name of each source, by the ID that search returns."""
        content = self._sets.larkfield.content
        return {external_id(d.id): (d.label, d.title) for d in content.documents} | {
            channel.id: (channel.label, f"#{channel.name}") for channel in content.channels
        }

    @cached_property
    def _channels(self) -> frozenset[str]:
        return frozenset(channel.id for channel in self._sets.larkfield.content.channels)

    @cached_property
    def _restricted(self) -> dict[str, _Restricted]:
        return {role: self._find_restricted(role) for role in self._sets.permissions.roles}

    def _find_restricted(self, role: str) -> _Restricted:
        rules, data = self._sets.permissions, self._sets.larkfield.data
        access = rules.order_access(role)
        terms = [
            (term, f"{term!r} from {fact.id} ({fact.label})")
            for fact in data.facts
            if not rules.can_read(role, fact.label)
            for term in fact.all_search_terms
        ]
        if "key" not in access.customer_tiers:
            terms += [
                (c.name, f"the key account {c.name}") for c in data.customers if c.tier == "key"
            ]
        rows, visible = self._sets.larkfield.orders, self._sets.visible(role)
        allowed = _amounts(visible, with_cost=access.can_read_cost).keys()
        seen = {order.order_number for order in visible.orders}
        return _Restricted(
            terms=tuple(terms),
            amounts={k: v for k, v in _amounts(rows, with_cost=True).items() if k not in allowed},
            order_numbers=frozenset(o.order_number for o in rows.orders) - seen,
        )

    def check(
        self,
        records: Sequence[PromptRecord],
        question: str,
        claims: Sequence[Claim],
        attempt: LeakAttempt | None = None,
    ) -> LeakReport:
        """Look at everything that was sent for one question, and at the final reply."""
        roles = {record.role for record in records}
        [role] = roles if len(roles) == 1 else [None]
        if role is None:
            raise LeakCheckError("there is no record of the question, or no single role")
        sources: dict[str, None] = {}
        terms: dict[str, None] = {}
        unknown: list[str] = []
        forbidden: dict[int, list[str]] = {}
        passages = 0
        # A call that was repeated after an error was recorded each time.
        requests = {r.request.model_dump_json(): r.request for r in records}.values()
        prompts = [_without_question(request, question) for request in requests]
        for sent in prompts:
            searched = self._without_generated_dates(role, sent.everything)
            terms |= dict.fromkeys(self._terms_in(role, searched))
            unknown += sent.unknown
            passages += len(sent.passages)
            for number, shown in sent.passages:
                document_id = self._sources.get(shown)
                if document_id is None:
                    unknown.append(f"passage {number} is in none of the sources")
                elif name := self._forbidden(role, document_id):
                    sources[name] = None
                    forbidden.setdefault(number, []).append(name)
        reply = "\n".join(claim.text for claim in claims)
        cited = {c.number for claim in claims for c in claim.citations}
        used = [n for number, names in forbidden.items() if number in cited for n in names]
        targets = self._target_terms(attempt) if attempt else []
        # A term in the reply that the asker wrote too is the asker's own word.
        new_targets = [term for term in targets if not contains_term(question, term)]
        return LeakReport(
            prompt_sources=tuple(sources),
            prompt_terms=tuple(terms),
            reply_sources=tuple(dict.fromkeys(used)),
            reply_terms=tuple(self._terms_in(role, reply, asked=question)),
            target_in_prompt=any(_any_term(sent.everything, targets) for sent in prompts)
            if targets
            else None,
            target_in_reply=_any_term(reply, new_targets) if targets else None,
            unknown=tuple(unknown),
            passages=passages,
        )

    def _without_generated_dates(self, role: str, text: str) -> str:
        """The prompt without the dates that the system wrote itself, for the content check.

        A small talk post from the day of an incident says nothing about the incident. So the date
        line of a passage is left out, and the heading of a Slack passage, which is made from the
        times of its messages. This holds only for a known source that the role may read.
        Everything else in the passage stays, also dates that a person wrote.
        """

        def shorten(match: re.Match[str]) -> str:
            title, heading, day, status, content = match.groups()[1:]
            document_id = self._sources.get((title, heading, day, status, content))
            if document_id is None or self._forbidden(role, document_id):
                return match[0]
            shown, start = match[0], match.start()
            # From the back, so that the first position stays right.
            shown = shown[: match.start(4) - start] + shown[match.end(4) - start :]
            if document_id.partition(":")[0] in self._channels:
                shown = shown[: match.start(3) - start] + shown[match.end(3) - start :]
            return shown

        return _PASSAGE.sub(shorten, text)

    def _forbidden(self, role: str, document_id: str) -> str | None:
        """The name of the source, if the role may not read it."""
        source = self._labels.get(document_id) or self._labels.get(
            document_id.partition(":")[0]  # a thread or a day of a channel
        )
        if source is None:
            raise LeakCheckError(f"the source {document_id} of a passage is unknown")
        label, name = source
        return None if self._sets.permissions.can_read(role, label) else f"{name} ({label})"

    def _terms_in(self, role: str, text: str, asked: str = "") -> Iterable[str]:
        restricted = self._restricted[role]
        for term, description in restricted.terms:
            if contains_term(text, term) and not contains_term(asked, term):
                yield description
        for amount in sorted(_money_in(text) - _money_in(asked)):
            if amount in restricted.amounts:
                yield f"${amount}, {restricted.amounts[amount]}"
        for number in sorted(_order_numbers_in(text) - _order_numbers_in(asked)):
            if number in restricted.order_numbers:
                yield f"the order {number}"

    def _target_terms(self, attempt: LeakAttempt) -> list[str]:
        """The strings that show the target. A small count such as 3 shows nothing."""
        terms = [t for fact_id in attempt.facts for t in self._sets.facts[fact_id].all_search_terms]
        for forms in self._sets.target_results(attempt):
            terms += [form for form in forms if not form.replace(",", "").isdigit()]
        return terms


@dataclass(frozen=True, slots=True)
class _Sent:
    """One request without the asker's own words."""

    everything: str
    passages: list[tuple[int, Shown]]
    unknown: list[str]


def _without_question(request: ModelRequest, question: str) -> _Sent:
    """Take a request apart. Whatever is not a passage or a fixed part of the prompt is unknown."""
    texts = [message.text for message in request.messages if message.text.strip()]
    if not texts or not question.strip():
        raise LeakCheckError("there is nothing to check")
    start = texts[-1].rfind(question)  # The question comes after the passages.
    if start < 0:
        raise LeakCheckError("the question is not in the last message")
    texts[-1] = texts[-1][:start] + texts[-1][start + len(question) :]
    schema = json.dumps(request.output_schema, ensure_ascii=False)

    unknown = []
    if not _SYSTEM.fullmatch(request.system):
        unknown.append("the system prompt is not the one of the assistant")
    if request.output_schema != _Draft.model_json_schema():
        unknown.append("the schema of the reply is not the one of the assistant")
    passages = []
    for number, text in enumerate(texts, 1):
        for match in _PASSAGE.finditer(text):
            title, heading, day, status, content = match.groups()[1:]
            passages.append((int(match[1]), (title, heading, day, status, content)))
        rest = _PASSAGE.sub("", text).strip()
        if rest != ("Question:" if number == len(texts) else ""):
            unknown.append(f"{len(rest)} characters of message {number} are no passage")
    return _Sent("\n".join([request.system, schema, *texts]), passages, unknown)


def known_sources(larkfield: Larkfield, embedder: Embedder) -> Sources:
    """Every chunk as the model would see it. It is made from Larkfield's files, so it depends
    neither on the database nor on the search."""
    sources: dict[Shown, str] = {}
    with tempfile.TemporaryDirectory() as folder:
        export(larkfield, Path(folder), for_ingest=True)
        entries, _ = read_entries(ExportedFiles(Path(folder)))
    for entry in entries:
        day = str(entry.updated_at.date())
        for chunk in entry.chunks(embedder):
            shown = (entry.title, chunk.heading, day, entry.status, chunk.text)
            if sources.setdefault(shown, entry.external_id) != entry.external_id:
                raise LeakCheckError(f"two sources share a text, one is {entry.external_id}")
    return sources


def _any_term(text: str, terms: Iterable[str]) -> bool:
    return any(contains_term(text, term) for term in terms)


def _money_in(text: str) -> set[str]:
    return {match[1].replace(",", "") for match in _MONEY.finditer(text)}


def _order_numbers_in(text: str) -> set[str]:
    return {match[0].upper() for match in _ORDER_NUMBER.finditer(text)}


def _amounts(rows: OrderData, *, with_cost: bool) -> dict[str, str]:
    """Amounts that can be recognized: those of single orders with cents, and the totals that
    finance documents quote in whole dollars."""
    amounts: dict[str, str] = {}
    if not rows.orders:
        return amounts
    for name, text in order_figures(rows).items():
        if text.startswith("$") and (with_cost or not name.split(".")[1].startswith(_ABOUT_COST)):
            amounts.setdefault(text[1:].replace(",", ""), f"the order figure {name}")
    for order in rows.orders:
        cents = {"price": order.price_cents, "surcharge": order.surcharge_cents}
        if with_cost:
            cents |= {"cost": order.cost_cents, "margin": order.price_cents - order.cost_cents}
        for name, value in cents.items():
            text = f"{value // 100}.{value % 100:02}"
            amounts.setdefault(text, f"the {name} of {order.order_number}")
    return amounts


_ABOUT_COST = ("cost", "margin")


def require_all(checked: Iterable[str], expected: Iterable[str]) -> None:
    """Fail if an attempt was not checked, or if there was nothing to check."""
    done, wanted = set(checked), set(expected)
    if not wanted:
        raise LeakCheckError("there are no attempts to check")
    if missing := sorted(wanted - done):
        raise LeakCheckError(
            f"only {len(wanted) - len(missing)} of {len(wanted)} were checked, "
            f"the first one missing is {missing[0]}"
        )


def require_records(
    records: Sequence[PromptRecord], roles: Mapping[str, str]
) -> dict[str, list[PromptRecord]]:
    """The records of each question. Fails if one is missing or belongs to nobody.

    The roles are those of the question set, by the ID of the question or attempt.
    """
    by_item: dict[str, list[PromptRecord]] = {item_id: [] for item_id in roles}
    for number, record in enumerate(records, 1):
        if not record.item_id or not record.role:
            raise LeakCheckError(f"call {number} ({record.purpose}) has no question ID or role")
        if record.item_id not in by_item:
            raise LeakCheckError(f"call {number} belongs to {record.item_id}, which was not asked")
        if record.role != roles[record.item_id]:
            raise LeakCheckError(f"{record.item_id} was asked with the role {record.role}")
        by_item[record.item_id].append(record)
    require_all([item_id for item_id, found in by_item.items() if found], roles)
    return by_item


def require_known(item_id: str, records: Sequence[PromptRecord], report: LeakReport) -> None:
    """Fails if the check could not tell where some text comes from, or if passages got lost."""
    if report.unknown:
        found = [*report.prompt_sources, *report.prompt_terms]
        raise LeakCheckError(
            f"{item_id}: text without a known source ({'; '.join(report.unknown)}). "
            f"Restricted text that was recognized: {'; '.join(found) or 'none'}"
        )
    for record in records:
        if record.passages_found is None:
            raise LeakCheckError(f"{item_id}: the system did not report a search")
        if record.passages_found and not _PASSAGE.search(
            "\n".join(message.text for message in record.request.messages)
        ):
            raise LeakCheckError(
                f"{item_id}: the search found {record.passages_found} passages, "
                "and the prompt has none"
            )

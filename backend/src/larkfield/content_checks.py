"""Rules that Larkfield's documents and Slack messages must follow.

Like larkfield.validation, each check returns problems in plain words, and an empty
list means that the content is fine. Facts that a text contains were recorded when it
was rendered, so these checks can compare what is recorded with what is written.
"""

import re
from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from itertools import combinations

from copilot.permissions import Permissions
from larkfield.company import CompanyData
from larkfield.content import Content, Document, RenderedText, value_on
from larkfield.known_from import known_from
from larkfield.order_figures import order_figures
from larkfield.orders import OrderData
from larkfield.validation import Corpus, contains_term

MAXIMUM_DOCUMENTS_PER_PARAGRAPH = 3
MAXIMUM_SIMILARITY = 0.4
LONG_DOCUMENT_WORDS = 1200

_DOCUMENTS_PER_LABEL = {
    "general": 55,
    "operations": 75,
    "support": 55,
    "finance": 40,
    "people": 35,
    "security": 25,
    "executive": 15,
}
_MINIMUMS = {
    "documents that state an earlier value": 25,
    "documents above 1,200 words": 10,
}

# The reviewed list of numbers that a writer may type. Everything else has to come
# from a fact or from the orders.
_MONTH = "(?:January|February|March|April|May|June|July|August|September|October|November|December)"
_HARMLESS_NUMBERS = re.compile(
    "|".join(
        [
            r"^1\. ",  # a step in a numbered list; Markdown counts them itself
            rf"\b{_MONTH} \d{{1,2}}, 202[4-7]\b",  # a full date
            rf"\b{_MONTH} \d{{1,2}}\b(?!,? \d)",  # a day without the year
            r"\b202[4-7]\b",  # a year close to the present
        ]
    ),
    re.MULTILINE,
)
_NUMBER = re.compile(
    r"\d[\d.,:/%]*|\b(?:two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen"
    r"|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty"
    r"|seventy|eighty|ninety|hundreds?|thousands?|millions?|billions?|dozens?)\b",
    re.IGNORECASE,
)

# Words that show the reader that a value belongs to the past.
_PAST = re.compile(
    r"\b(?:was|were|had|used to|until|before|earlier|previous|previously|old|replaced|paid"
    r"|from|compared)\b",
    re.IGNORECASE,
)
_ADDRESS = re.compile(r"[\w.+-]+@([\w.-]+\w)|\b(?:[\w-]+\.)+(?:com|net|org|io|example)\b")
_PHONE = re.compile(r"\(?\b\d{3}\)?[ -]?\d{3}-\d{4}\b")


@dataclass(frozen=True, slots=True)
class _Text:
    """A document or a message, reduced to what the checks need."""

    source: str
    label: str
    day: date
    content: RenderedText
    # Text around the content: title, author, channel name.
    around: str


def check_content(
    content: Content, data: CompanyData, orders: OrderData, permissions: Permissions
) -> list[str]:
    """Run every check that applies to documents and messages alike."""
    problems = check_labels(content, permissions)
    if problems:
        return problems
    texts = list(_texts(content))
    return [
        *check_people_and_dates(content, data),
        *check_recorded_facts(content, texts, data),
        *check_restricted_terms(texts, data, permissions),
        *check_customers(texts, data),
        *check_order_figures(texts, orders),
        *check_absent_terms(texts, data),
        *check_numbers(texts),
        *check_typed_values(texts, data),
        *check_earlier_values(texts, data),
        *check_older_documents(content),
        *check_addresses(texts),
        *check_repetition(content),
        *check_amounts(content),
    ]


def _texts(content: Content) -> Iterator[_Text]:
    for document in content.documents:
        around = f"{document.title} | {document.author} | {document.folder}"
        yield _Text(document.id, document.label, document.updated, document.content, around)
    channels = {channel.id: channel for channel in content.channels}
    for message in content.messages:
        channel = channels[message.channel_id]
        source = f"#{channel.name} {message.ts}"
        around = f"{channel.name} | {channel.topic} | {message.author}"
        yield _Text(source, channel.label, message.sent_at.date(), message.content, around)


def check_labels(content: Content, permissions: Permissions) -> list[str]:
    named = [(document.id, document.label) for document in content.documents]
    named += [(f"#{channel.name}", channel.label) for channel in content.channels]
    known = {channel.id for channel in content.channels}
    return [
        f"{source}: there is no label {label!r}"
        for source, label in named
        if label not in permissions.labels
    ] + [
        f"message {message.ts}: there is no channel {message.channel_id}"
        for message in content.messages
        if message.channel_id not in known
    ]


def check_people_and_dates(content: Content, data: CompanyData) -> list[str]:
    employees = {employee.name for employee in data.company.employees}
    as_of = data.company.as_of
    ids = Counter(document.id for document in content.documents)
    titles = Counter(document.title for document in content.documents)
    problems = [f"{name} is used {n} times" for name, n in (ids + titles).items() if n > 1]
    for document in content.documents:
        if document.author not in employees:
            problems.append(f"{document.id}: {document.author} is not an employee")
        if not document.created <= document.updated <= as_of:
            problems.append(f"{document.id}: the dates are not in order")
        if not document.sections:
            problems.append(f"{document.id}: there are no headings")
    problems += [
        f"message {message.ts}: sent after {as_of}"
        for message in content.messages
        if message.sent_at.date() > as_of
    ]
    return problems


def check_recorded_facts(content: Content, texts: list[_Text], data: CompanyData) -> list[str]:
    """Each recorded place really contains the fact."""
    facts = {fact.id: fact for fact in data.facts}
    sections = {document.id: document.sections for document in content.documents}
    problems = []
    for text in texts:
        for reference in text.content.facts:
            fact = facts[reference.fact_id]
            place = f"{text.source}, section {reference.section!r}"
            if reference.state == "current":
                written = {fact.value, *fact.accepted}
            else:
                written = {fact.earlier.value} if fact.earlier else set()
            if reference.text.casefold() not in {form.casefold() for form in written}:
                problems.append(f"{place}: {reference.text!r} is not a value of {fact.id}")
            where = text.content.text
            if text.source in sections:
                where = sections[text.source].get(reference.section or "", "")
            if not contains_term(where, reference.text):
                problems.append(f"{place}: does not contain {fact.id}")
            if text.day < known_from(fact.id):
                problems.append(f"{text.source}: {fact.id} was not known on {text.day}")
    return problems


def check_restricted_terms(
    texts: list[_Text], data: CompanyData, permissions: Permissions
) -> list[str]:
    """No text contains a term of a fact that one of its readers may not see."""
    problems = []
    for label in permissions.labels:
        readers = [role for role in permissions.roles if permissions.can_read(role, label)]
        corpus = Corpus(
            (t.source, f"{t.around} | {t.content.text}") for t in texts if t.label == label
        )
        for fact in data.facts:
            hidden_from = [role for role in readers if not permissions.can_read(role, fact.label)]
            if not hidden_from:
                continue
            problems += [
                f"{source}: {term!r} reveals {fact.id} ({fact.label}) to {', '.join(hidden_from)}"
                for term in fact.all_search_terms
                for source in corpus.sources_of(term)
            ]
    return problems


def check_customers(texts: list[_Text], data: CompanyData) -> list[str]:
    """Names of key accounts are for finance and executives only."""
    corpus = Corpus(
        (text.source, f"{text.around} | {text.content.text}")
        for text in texts
        if text.label not in ("finance", "executive")
    )
    return [
        f"{source}: names the key account {customer.name}"
        for customer in data.customers
        if customer.tier == "key"
        for source in corpus.sources_of(customer.name)
    ]


def check_order_figures(texts: list[_Text], orders: OrderData) -> list[str]:
    """Figures from the orders appear only in finance documents and match the orders."""
    figures = order_figures(orders)
    problems = []
    for text in texts:
        if text.content.figures and not (text.label == "finance" and text.source[0] != "#"):
            problems.append(f"{text.source}: only finance documents quote order figures")
        problems += [
            f"{text.source}: {figure.name} is {figures.get(figure.name)}, not {figure.text}"
            for figure in text.content.figures
            if figures.get(figure.name) != figure.text or figure.text not in text.content.text
        ]
    return problems


def check_absent_terms(texts: list[_Text], data: CompanyData) -> list[str]:
    """Nothing has a word that starts with an absent term of an unanswerable topic."""
    terms = {
        term.casefold(): topic.id for topic in data.unanswerable for term in topic.absent_terms
    }
    pattern = re.compile(rf"\b(?:{'|'.join(map(re.escape, terms))})", re.IGNORECASE)
    return [
        f"{text.source}: mentions {match[0]!r}, which {terms[match[0].casefold()]} rules out"
        for text in texts
        for match in pattern.finditer(" ".join(f"{text.around} | {text.content.text}".split()))
    ]


def check_numbers(texts: list[_Text]) -> list[str]:
    """Every number was filled in from a fact or from the orders, or is harmless."""
    problems = []
    for text in texts:
        typed = _HARMLESS_NUMBERS.sub(" ", f"{text.content.typed}\n{text.around}")
        problems += [
            f"{text.source}: the number {match[0]!r} comes from no fact"
            for match in _NUMBER.finditer(typed)
        ]
    return problems


def check_typed_values(texts: list[_Text], data: CompanyData) -> list[str]:
    """Fact values are filled in, never typed. Only names of employees may be typed."""
    employees = {employee.name for employee in data.company.employees}
    corpus = Corpus((text.source, f"{text.content.typed} | {text.around}") for text in texts)
    return [
        f"{source}: {term!r} was typed instead of referring to {fact.id}"
        for fact in data.facts
        if fact.value not in employees
        for term in fact.all_search_terms
        for source in corpus.sources_of(term)
    ]


def check_earlier_values(texts: list[_Text], data: CompanyData) -> list[str]:
    """A text says what was true on its date, and marks anything older as past."""
    facts = {fact.id: fact for fact in data.facts}
    problems = []
    for text in texts:
        for reference in text.content.facts:
            _, state = value_on(facts[reference.fact_id], text.day)
            if reference.state != "history":
                if reference.state != state:
                    problems.append(
                        f"{text.source}: {reference.fact_id} is not correct on {text.day}"
                    )
                continue
            if state != "current":
                problems.append(f"{text.source}: {reference.fact_id} had not changed yet")
            if not _PAST.search(_sentence_around(text.content.text, reference.start)):
                problems.append(
                    f"{text.source}: the earlier value of {reference.fact_id} reads as current"
                )
    return problems


def _sentence_around(text: str, position: int) -> str:
    start = max(text.rfind(mark, 0, position) for mark in (". ", "? ", "! ", ".\n", "\n\n"))
    ends = [text.find(mark, position) for mark in (". ", "? ", "! ", ".\n", "\n\n")]
    return text[start + 1 : min((end for end in ends if end >= 0), default=len(text))]


def check_older_documents(content: Content) -> list[str]:
    """For each earlier value in a document, a newer document has the current one."""
    documents = {document.id: document for document in content.documents}
    current: dict[str, date] = {}
    for document in content.documents:
        for fact_id in facts_in_state(document, "current"):
            current[fact_id] = max(document.updated, current.get(fact_id, date.min))
    problems = []
    for document in content.documents:
        earlier = facts_in_state(document, "earlier")
        problems += [
            f"{document.id}: no newer document corrects {fact_id}"
            for fact_id in sorted(earlier)
            if current.get(fact_id, date.min) <= document.updated
        ]
        if document.superseded_by is None:
            continue
        newer = documents.get(document.superseded_by)
        if newer is None or newer.updated <= document.updated:
            problems.append(f"{document.id}: superseded by something that is not newer")
        elif not earlier & facts_in_state(newer, "current"):
            problems.append(f"{document.id}: {newer.id} does not replace any of its values")
    older = older_documents(content)
    marked = sum(document.superseded_by is not None for document in older)
    if not 0.4 <= marked / max(len(older), 1) <= 0.6:
        problems.append(f"{marked} of {len(older)} older documents are marked, not about half")
    return problems


def facts_in_state(document: Document, state: str) -> set[str]:
    return {fact.fact_id for fact in document.content.facts if fact.state == state}


def older_documents(content: Content) -> list[Document]:
    """The documents that state a value which has changed since."""
    return [document for document in content.documents if facts_in_state(document, "earlier")]


def check_addresses(texts: list[_Text]) -> list[str]:
    """Only .example addresses and phone numbers that are reserved for fiction."""
    problems = []
    for text in texts:
        problems += [
            f"{text.source}: {match[0]} is not an .example address"
            for match in _ADDRESS.finditer(text.content.text)
            if not match[0].endswith(".example")
        ]
        problems += [
            f"{text.source}: {match[0]} is not a fictional phone number"
            for match in _PHONE.finditer(text.content.text)
            if "555-01" not in match[0]
        ]
    return problems


def check_repetition(content: Content) -> list[str]:
    """No paragraph is used again and again, and no document is almost a copy."""
    users: dict[str, set[str]] = defaultdict(set)
    for document in content.documents:
        for paragraph in document.content.typed.split("\n\n"):
            words = " ".join(paragraph.split())
            if not words.startswith("#") and len(words.split()) >= 8:
                users[words].add(document.id)
    problems = [
        f"a paragraph is in {len(ids)} documents ({', '.join(sorted(ids))}): {words[:60]}"
        for words, ids in users.items()
        if len(ids) > MAXIMUM_DOCUMENTS_PER_PARAGRAPH
    ]
    problems += [
        f"{first.id} and {second.id} are too similar: {score:.2f}"
        for score, first, second in similar_documents(content)
        if score > MAXIMUM_SIMILARITY
    ]
    return problems


def similar_documents(content: Content) -> list[tuple[float, Document, Document]]:
    """All pairs that share phrases, the most similar first.

    The score is the share of phrases of four words that both documents contain. The
    values of facts are left out, so the score only compares the writing.
    """
    phrases = {document.id: _phrases(document) for document in content.documents}
    pairs = []
    for first, second in combinations(content.documents, 2):
        shared = len(phrases[first.id] & phrases[second.id])
        if shared:
            total = len(phrases[first.id]) + len(phrases[second.id]) - shared
            pairs.append((shared / total, first, second))
    return sorted(pairs, key=lambda pair: (-pair[0], pair[1].id, pair[2].id))


def _phrases(document: Document) -> set[tuple[str, ...]]:
    words = re.findall(r"[a-z']+", document.content.typed.casefold())
    return set(zip(words, words[1:], words[2:], words[3:], strict=False))


def word_count(text: str) -> int:
    """Words and figures, without the marks of Markdown."""
    return len(re.findall(r"\S*\w\S*", text))


def document_counts(content: Content) -> dict[str, int]:
    """The amounts that the documents promise, by name."""
    return {
        "documents that state an earlier value": len(older_documents(content)),
        "documents above 1,200 words": sum(
            word_count(document.body) > LONG_DOCUMENT_WORDS for document in content.documents
        ),
    }


def check_amounts(content: Content) -> list[str]:
    found = document_counts(content)
    problems = [
        f"only {found[name]} {name}, expected at least {minimum}"
        for name, minimum in _MINIMUMS.items()
        if found[name] < minimum
    ]
    per_label = Counter(document.label for document in content.documents)
    problems += [
        f"{per_label[label]} {label} documents, expected about {expected}"
        for label, expected in _DOCUMENTS_PER_LABEL.items()
        if abs(per_label[label] - expected) > 5
    ]
    return problems

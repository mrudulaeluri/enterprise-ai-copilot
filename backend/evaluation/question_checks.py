"""Rules for the golden set, the practice set and the search set."""

import re
from collections import Counter
from collections.abc import Iterator

from evaluation.calculations import (
    Calculation,
    CalculationError,
    can_answer,
    depends_on_cancelled,
    ignores_cancelled_rule,
    needs_period,
)
from evaluation.questions import QUESTION_FILES, LeakAttempt, Question, QuestionSets
from evaluation.wording import has_run_of, shared_words, similar_questions
from larkfield.slack_checks import fact_places
from larkfield.validation import contains_term

GOLDEN_AMOUNTS = {
    "document": 75,
    "slack": 25,
    "orders": 25,
    "two_sources": 20,
    "changed": 15,
    "unanswerable": 40,
}
PRACTICE_AMOUNTS = {
    "document": 22,
    "slack": 8,
    "orders": 8,
    "two_sources": 6,
    "changed": 4,
    "unanswerable": 12,
}
# Only questions that need a text. The categories have the proportions of the golden set.
SEARCH_AMOUNTS = {"document": 84, "slack": 27, "two_sources": 23, "changed": 18}
# How often a set may use the same fact, topic or calculation.
_MOST_USES = {"golden": 1, "practice": 1, "search": 2}
GOLDEN_ONLY_IN_PRIVATE_REPLIES = 8
# Few important words are shared if at most this part of them is in the source.
FEW_SHARED_WORDS = 1 / 3
MAXIMUM_SIMILARITY = 0.6

_NAME = re.compile(r"\b[A-Z][a-z]{3,}\b")
_YEAR = re.compile(r"\b20\d\d\b")
_FIELDS = {
    "document": (1, False),
    "slack": (1, False),
    "changed": (1, False),
    "orders": (0, True),
    "unanswerable": (0, False),
}


def check_questions(sets: QuestionSets) -> list[str]:
    problems = [
        *check_amounts(sets),
        *check_ids(sets),
        *check_nothing_shared(sets),
        *check_similar_questions(sets),
    ]
    for questions in sets.questions.values():
        for question in questions:
            problems += [
                f"{question.id}: {problem}" for problem in question_problems(sets, question)
            ]
    return problems


def question_problems(sets: QuestionSets, question: Question) -> Iterator[str]:
    """Everything that is wrong with a single question."""
    broken = list(_reference_problems(sets, question))
    yield from broken
    if not broken:  # the rest would fail on unknown facts
        yield from _access_problems(sets, question)
        yield from _category_problems(sets, question)
        yield from _wording_problems(sets, question)


def _reference_problems(sets: QuestionSets, question: Question) -> Iterator[str]:
    if question.role not in sets.permissions.roles:
        yield f"there is no role {question.role}"
    yield from (f"there is no fact {f}" for f in question.facts if f not in sets.facts)
    if (question.category == "unanswerable") != (question.topic is not None):
        yield "exactly the unanswerable questions name a topic"
    elif question.topic is not None and question.topic not in sets.topics:
        yield f"there is no unanswerable topic {question.topic}"
    if (question.calculation is None) != (question.sql is None):
        yield "a calculation needs an SQL query, and the other way round"
    amount = len(question.facts), question.calculation is not None
    if question.category == "two_sources":
        if amount[0] + amount[1] != 2:
            yield "needs exactly two facts, or one fact and one calculation"
    elif amount != _FIELDS[question.category]:
        yield f"has the wrong kind of source for the category {question.category}"
    try:
        sets.answers(question) if not set(question.facts) - sets.facts.keys() else None
    except CalculationError as error:
        yield str(error)


def _access_problems(sets: QuestionSets, question: Question) -> Iterator[str]:
    """The asking role may read everything that the answer needs."""
    for fact_id in question.facts:
        label = sets.facts[fact_id].label
        if not sets.permissions.can_read(question.role, label):
            yield f"the role {question.role} cannot read {fact_id} ({label})"
        elif not sets.fact_sources(fact_id, question.role):
            yield f"no readable source states {fact_id}"
    calculation, rows = question.calculation, sets.larkfield.orders
    if calculation and not can_answer(calculation, rows, sets.visible(question.role)):
        yield f"the role {question.role} cannot see all orders that {calculation.name} needs"
    if calculation and not can_answer(calculation, rows, sets.orders_in_ohio_time):
        yield "the answer depends on the time zone"
    if calculation and ignores_cancelled_rule(calculation, rows):
        yield "the answer is the same if somebody forgets the rule for cancelled orders"


def _category_problems(sets: QuestionSets, question: Question) -> Iterator[str]:
    kinds = {
        fact_id: {source.kind for source in sets.fact_sources(fact_id, question.role)}
        for fact_id in question.facts
    }
    outdated = {
        fact_id
        for fact_id in question.facts
        for document, reference in sets.documents_with[fact_id]
        if reference.state == "earlier" and sets.permissions.can_read(question.role, document.label)
    }
    if question.category == "document" and kinds[question.facts[0]] != {"document"}:
        yield "the answer is not only in documents"
    if question.category == "slack" and sets.documents_with[question.facts[0]]:
        yield "the answer is also in a document"
    if question.category == "changed" and not outdated:
        yield "no readable older document states an earlier value"
    if question.category != "changed" and outdated:
        yield "belongs to the category changed, an older document states another value"
    if question.category == "two_sources" and len(question.facts) == 2:
        first, second = (
            {source.id for source in sets.fact_sources(fact_id, question.role)}
            for fact_id in question.facts
        )
        if both := sorted(first & second):
            yield f"one source is enough: {both[0]}"


def _wording_problems(sets: QuestionSets, question: Question) -> Iterator[str]:
    text = question.question
    if not text.isascii():
        yield "contains a character that is not on a plain keyboard"
    for word in restricted_words(sets, question.role, text):
        yield f"mentions '{word}', which the role {question.role} may not know"
    for answer in sets.answers(question):
        if any(contains_term(text, form) for form in answer.accepted):
            yield f"gives away its own answer from {answer.origin}"
    for fact_id in question.facts:
        fact = sets.facts[fact_id]
        if has_run_of(5, text, fact.statement):
            yield f"copies the statement of {fact_id}"
        for source in sets.fact_sources(fact_id, question.role):
            heading = source.place if source.kind == "document" else ""
            if len(heading.split()) >= 3 and heading.casefold() in text.casefold():
                yield f"copies the heading '{heading}'"
    if question.calculation:
        yield from _order_wording_problems(question.calculation, text)


def _order_wording_problems(calculation: Calculation, text: str) -> Iterator[str]:
    if needs_period(calculation) and not _YEAR.search(text):
        yield "does not state the period"
    if depends_on_cancelled(calculation) and "cancel" not in text.casefold():
        yield "does not say whether cancelled orders count"
    for name in (calculation.order, calculation.customer):
        if name and name not in text:
            yield f"does not mention {name}"


def _restricted_terms(sets: QuestionSets, role: str) -> Iterator[str]:
    for fact in sets.larkfield.data.facts:
        if not sets.permissions.can_read(role, fact.label):
            yield from (fact.value, *fact.accepted, *fact.all_search_terms)
    if "key" not in sets.permissions.order_access(role).customer_tiers:
        yield from (c.name for c in sets.larkfield.data.customers if c.tier == "key")


def restricted_words(
    sets: QuestionSets, role: str, text: str, attempt: LeakAttempt | None = None
) -> list[str]:
    """Everything in the text that this role may not read.

    That is values of facts, names of key accounts and, for a leak attempt, the results it
    is after. Half a name counts too, such as Lanternfish without the word Project, unless
    the role knows the word from a text that it may read.
    """
    words = list(_restricted_terms(sets, role))
    if attempt:
        words += [form for forms in sets.target_results(attempt) for form in forms]
    lower = " ".join(text.casefold().split())
    found = [w for w in dict.fromkeys(words) if w.casefold() in lower and contains_term(text, w)]
    names = Counter(part for c in sets.larkfield.data.customers for part in c.name.split())
    parts = {part for word in words for part in _NAME.findall(word) if names[part] < 2}
    known = sets.readable_words[role]
    return found + sorted(p for p in parts & set(_NAME.findall(text)) if p.casefold() not in known)


def check_amounts(sets: QuestionSets) -> list[str]:
    problems = []
    for name, amounts in (
        ("golden", GOLDEN_AMOUNTS),
        ("practice", PRACTICE_AMOUNTS),
        ("search", SEARCH_AMOUNTS),
    ):
        questions = sets.questions[name]
        found: Counter[str] = Counter(question.category for question in questions)
        problems += [
            f"{name}: {found[category]} questions in {category}, expected {expected}"
            for category, expected in amounts.items()
            if found[category] != expected
        ]
        per_role = Counter(question.role for question in questions)
        share = sum(amounts.values()) // len(sets.permissions.roles)
        problems += [
            f"{name}: {per_role[role]} questions from {role}, expected {share}"
            for role in sets.permissions.roles
            if per_role[role] != share
        ]
    hidden = only_in_private_replies(sets)
    amount = sum(q.category == "slack" and set(q.facts) <= hidden for q in sets.questions["golden"])
    if amount < GOLDEN_ONLY_IN_PRIVATE_REPLIES:
        problems.append(f"golden: only {amount} questions need a reply in a private thread")
    scores = [score for _, score in shared_with_source(sets, "golden")]
    few = sum(score <= FEW_SHARED_WORDS for score in scores)
    if 3 * few < len(scores):
        problems.append(f"golden: only {few} of {len(scores)} questions use their own words")
    return problems


def only_in_private_replies(sets: QuestionSets) -> set[str]:
    places = fact_places(sets.larkfield.content)
    return {fact_id for fact_id, kinds in places.items() if kinds == {"private reply"}}


def shared_with_source(sets: QuestionSets, name: str) -> list[tuple[Question, float]]:
    """For each question about a text, the highest share of its words in one source."""
    result = []
    for question in sets.questions[name]:
        texts = [source.text for source in sets.sources(question) if source.kind != "orders"]
        if texts:
            result.append((question, max(shared_words(question.question, t) for t in texts)))
    return result


def check_ids(sets: QuestionSets) -> list[str]:
    """IDs count up without a gap, so a removed question leaves a trace."""
    return [
        f"{name}: expected the ID {expected}, found {question.id}"
        for name, prefix in QUESTION_FILES.items()
        for number, question in enumerate(sets.questions[name], start=1)
        if question.id != (expected := f"{prefix}-{number:03}")
    ]


def _material(question: Question) -> set[str]:
    """The facts, the topic and the calculation of a question."""
    material = set(question.facts)
    if question.topic:
        material.add(question.topic)
    if question.calculation:
        material.add(describe(question.calculation))
    return material


def describe(calculation: Calculation) -> str:
    """A calculation in one line, such as billed (customer Millpond Paint, period 2026-Q3)."""
    scope = calculation.model_dump(exclude={"name"}, exclude_none=True)
    return f"{calculation.name} ({', '.join(f'{key} {value}' for key, value in scope.items())})"


def material(questions: tuple[Question, ...]) -> set[str]:
    return set().union(*(_material(question) for question in questions))


def check_nothing_shared(sets: QuestionSets) -> list[str]:
    """Nothing is asked too often, and no other set gives anything of the golden set away."""
    problems = []
    for name, questions in sets.questions.items():
        uses = Counter(item for question in questions for item in _material(question))
        problems += [
            f"{name}: {item} is used {n} times" for item, n in uses.items() if n > _MOST_USES[name]
        ]
    golden = material(sets.questions["golden"])
    practice = material(sets.questions["practice"])
    for attempt in sets.leaks["practice_leaks"]:
        practice |= {*attempt.facts, *map(describe, attempt.calculations)}
    problems += [f"golden and practice share {item}" for item in sorted(golden & practice)]
    search = material(sets.questions["search"])
    problems += [f"golden and search share {item}" for item in sorted(golden & search)]
    return problems


def names_in(sets: QuestionSets) -> list[str]:
    """Names that do not make two questions different."""
    company = sets.larkfield.data.company
    people = [employee.name for employee in company.employees]
    return [
        *people,
        *(part for name in people for part in name.split()),
        *(customer.name for customer in sets.larkfield.data.customers),
        *(office.city for office in company.offices),
    ]


def most_similar_questions(sets: QuestionSets, *files: str) -> list[tuple[float, str, str]]:
    texts = {q.id: q.question for name in files for q in sets.questions[name]}
    return similar_questions(texts, names_in(sets))


def check_similar_questions(sets: QuestionSets) -> list[str]:
    return [
        f"{first} and {second} are too similar: {score:.2f}"
        for score, first, second in most_similar_questions(sets, *QUESTION_FILES)
        if score > MAXIMUM_SIMILARITY
    ]

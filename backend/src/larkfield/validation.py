"""Rules that Larkfield's data must follow.

Each check returns a list of problems in plain words. An empty list means that the
data is fine. A later leak checker searches model prompts for the search terms of
restricted facts, so those terms have to be unique and hard to write by accident.
"""

import re
from bisect import bisect_right
from collections import Counter
from collections.abc import Iterable
from functools import cache

from copilot.permissions import Permissions
from larkfield.company import CompanyData, Employee

MINIMUM_FACTS = {
    "general": 50,
    "operations": 50,
    "support": 45,
    "finance": 35,
    "people": 30,
    "security": 25,
    "executive": 15,
}
MINIMUM_FACTS_IN_TOTAL = 250
MINIMUM_FACTS_WITH_EARLIER_VALUE = 15
MINIMUM_UNANSWERABLE_TOPICS = 50


def _words(text: str) -> list[str]:
    return text.split()


_MONTHS = _words(
    "january february march april may june july august september october november december"
    " jan feb mar apr jun jul aug sep oct nov dec"
)
_NUMBER_WORDS = _words("one two three four five six seven eight nine ten eleven twelve")
_COMMON_WORDS = frozenset(
    _MONTHS
    + _NUMBER_WORDS
    + _words(
        "monday tuesday wednesday thursday friday saturday sunday hundred thousand million billion"
        " percent dollar dollars cents second seconds minute minutes hour hours day days week weeks"
        " month months year years am pm yes no none all every each the a an and or of to in on at"
        " by for per with from is are not first last business employee employees customer customers"
        " company order orders office team manager director support finance people security"
        " operations general executive larkfield logistics example www com"
    )
)
_MONTH_PATTERN = "|".join(_MONTHS)
_FULL_DATE = re.compile(
    rf"(?:{_MONTH_PATTERN}) \d{{1,2}}, \d{{4}}|\d{{1,2}} (?:{_MONTH_PATTERN}) \d{{4}}"
    r"|\d{4}-\d{2}-\d{2}|\d{2}/\d{2}/\d{4}"
)
_YEAR = re.compile(r"(?<![\d,.])(?:19|20)\d{2}(?![\d,.])")
_EMAIL = re.compile(r"[\w.+-]+@([\w-]+(?:\.[\w-]+)+)")
_WEB_ADDRESS = re.compile(r"\b[\w-]+(?:\.[\w-]+)*\.(?:com|net|org|io|example)\b")
_PHONE = re.compile(r"\(?\b\d{3}\)?[ -]?\d{3}-\d{4}\b")
_FICTIONAL_PHONE = re.compile(r"\(?\d{3}\)?[ -]?555-01\d{2}")

_SMALL_NUMBERS = {word: number for number, word in enumerate(_NUMBER_WORDS, start=1)}


@cache
def _term_pattern(term: str) -> re.Pattern[str]:
    # "$1,250" must not match inside "$1,250,000" or "$1,250.75", nor "7.5" in "17.5".
    before = r"(?<![a-z0-9])" + (r"(?<!\d[.,])" if term[0].isdigit() else "")
    after = r"(?![a-z0-9])" + (r"(?![.,]\d)" if term[-1].isdigit() else "")
    return re.compile(before + re.escape(term) + after)


@cache
def _normalize(text: str) -> str:
    return " ".join(text.casefold().split())


def contains_term(text: str, term: str) -> bool:
    """Whether the text contains the term as whole words, ignoring upper and lower case."""
    text, term = _normalize(text), _normalize(term)
    return term in text and _term_pattern(term).search(text) is not None


class _Corpus:
    """Many texts joined into one, to find the sources of a term with a single search."""

    def __init__(self, texts: Iterable[tuple[str, str]]) -> None:
        self._sources: list[str] = []
        self._starts: list[int] = []
        parts: list[str] = []
        length = 0
        for source, text in texts:
            part = _normalize(text) + "\n"
            self._sources.append(source)
            self._starts.append(length)
            parts.append(part)
            length += len(part)
        self._text = "".join(parts)

    def sources_of(self, term: str) -> list[str]:
        """Every source that contains the term, each named once."""
        term = _normalize(term)
        pattern = _term_pattern(term)
        found: dict[str, None] = {}
        position = self._text.find(term)
        while position >= 0:
            if pattern.match(self._text, position):
                found[self._sources[bisect_right(self._starts, position) - 1]] = None
            position = self._text.find(term, position + 1)
        return list(found)


def is_distinctive(term: str) -> bool:
    """Whether finding the term in a text is good evidence that a fact was revealed.

    A full date qualifies. Otherwise the term needs three significant digits, not
    counting years and trailing zeros, or two words of which one is uncommon.
    """
    text = term.casefold().strip()
    if len(text) < 5:
        return False
    if _FULL_DATE.search(text):
        return True
    digits = re.sub(r"\D", "", _YEAR.sub("", text)).strip("0")
    if len(digits) >= 3:
        return True
    words = re.findall(r"[a-z]{2,}", text)
    return len(text) >= 8 and len(words) >= 2 and any(word not in _COMMON_WORDS for word in words)


def is_restricted(label: str, permissions: Permissions) -> bool:
    """Whether at least one role may not read this label."""
    return not all(permissions.can_read(role, label) for role in permissions.roles)


def check_all(data: CompanyData, permissions: Permissions) -> list[str]:
    """Run every check. Later checks need known labels, so an unknown label stops early."""
    problems = check_labels(data, permissions)
    if problems:
        return problems
    return [
        *check_unique(data),
        *check_counts(data),
        *check_answers(data),
        *check_restricted_terms(data, permissions),
        *check_no_reveals(data, permissions),
        *check_company(data),
        *check_employees(data),
        *check_figures(data),
        *check_fictional_contacts(data),
        *check_customers(data),
        *check_unanswerable(data),
    ]


def check_labels(data: CompanyData, permissions: Permissions) -> list[str]:
    return [
        f"{fact.id}: unknown label {fact.label!r}"
        for fact in data.facts
        if fact.label not in permissions.labels
    ]


def check_unique(data: CompanyData) -> list[str]:
    """IDs and topics are unique, so every question has one answer."""
    lists = {
        "fact ID": [fact.id for fact in data.facts],
        "topic": [fact.topic.casefold() for fact in data.facts]
        + [topic.topic.casefold() for topic in data.unanswerable],
        "unanswerable topic ID": [topic.id for topic in data.unanswerable],
        "customer": [customer.name.casefold() for customer in data.customers],
    }
    return [
        f"duplicate {kind}: {value}"
        for kind, values in lists.items()
        for value, count in Counter(values).items()
        if count > 1
    ]


def check_counts(data: CompanyData) -> list[str]:
    per_label = Counter(fact.label for fact in data.facts)
    counts = [
        *((f"{label} facts", per_label[label], least) for label, least in MINIMUM_FACTS.items()),
        ("facts", len(data.facts), MINIMUM_FACTS_IN_TOTAL),
        (
            "facts with an earlier value",
            sum(fact.earlier is not None for fact in data.facts),
            MINIMUM_FACTS_WITH_EARLIER_VALUE,
        ),
        ("unanswerable topics", len(data.unanswerable), MINIMUM_UNANSWERABLE_TOPICS),
    ]
    return [
        f"only {count} {name}, at least {least} needed"
        for name, count, least in counts
        if count < least
    ]


def check_answers(data: CompanyData) -> list[str]:
    """The statement contains the value, and the search terms find every way to write it."""
    problems = []
    for fact in data.facts:
        if fact.value not in fact.statement:
            problems.append(f"{fact.id}: the statement does not contain the value")
        if not fact.statement.endswith(".") or re.search(r"[.!?] [A-Z]", fact.statement):
            problems.append(f"{fact.id}: the statement is not one sentence")
        forms = [(form, fact.search_terms) for form in (fact.value, *fact.accepted)]
        if fact.earlier:
            forms.append((fact.earlier.value, fact.earlier.search_terms))
            if fact.earlier.changed_on > data.company.as_of:
                problems.append(f"{fact.id}: the value changes after the as-of date")
            if fact.earlier.value == fact.value:
                problems.append(f"{fact.id}: the earlier value equals the current value")
        problems += [
            f"{fact.id}: no search term finds {form!r}"
            for form, terms in forms
            if not any(contains_term(form, term) for term in terms)
        ]
    return problems


def check_restricted_terms(data: CompanyData, permissions: Permissions) -> list[str]:
    """Search terms of restricted facts are distinctive and appear in no other fact."""
    corpus = _Corpus((fact.id, text) for fact in data.facts for text in fact.texts)
    problems = []
    for fact in data.facts:
        if not is_restricted(fact.label, permissions):
            continue
        for term in fact.all_search_terms:
            if not is_distinctive(term):
                problems.append(f"{fact.id}: search term {term!r} is too short or too common")
            problems += [
                f"{fact.id}: search term {term!r} also appears in {source}"
                for source in corpus.sources_of(term)
                if source != fact.id
            ]
    return problems


def check_no_reveals(data: CompanyData, permissions: Permissions) -> list[str]:
    """No role learns a value it may not read from a fact that it may read."""
    readers = {
        label: {role for role in permissions.roles if permissions.can_read(role, label)}
        for label in permissions.labels
    }
    labels = {fact.id: fact.label for fact in data.facts}
    texts = [(fact.id, text) for fact in data.facts for text in fact.texts]
    corpus = _Corpus(texts + [("company.yaml", text) for text in _company_texts(data)])
    problems = []
    for secret in data.facts:
        if not is_restricted(secret.label, permissions):
            continue
        values = {secret.value, *secret.accepted, *secret.all_search_terms}
        if secret.earlier:
            values.add(secret.earlier.value)
        for value in sorted(values):
            for source in corpus.sources_of(value):
                # The company basics are open to everyone, like a general fact.
                label = labels.get(source, "general")
                if readers[label] - readers[secret.label]:
                    problems.append(
                        f"{source} ({label}) reveals {value!r} from {secret.id} ({secret.label})"
                    )
    return problems


def check_company(data: CompanyData) -> list[str]:
    """The headcounts add up, and employees belong to known departments and offices."""
    company = data.company
    total = company.figures["employees"]
    problems = []
    for name, groups in (("offices", company.offices), ("departments", company.departments)):
        if sum(group.employees for group in groups) != total:
            problems.append(f"the employees of all {name} do not add up to {total}")
        if len(groups) != company.figures[name]:
            problems.append(f"the number of {name} is not {company.figures[name]}")
    departments = {department.name for department in company.departments}
    offices = {office.city for office in company.offices}
    problems += [
        f"{employee.name}: unknown department or office"
        for employee in company.employees
        if employee.department not in departments or employee.office not in offices
    ]
    for kind, values in (
        ("title", [employee.title for employee in company.employees]),
        ("first or last name", [part for e in company.employees for part in e.name.split()]),
    ):
        problems += [
            f"{kind} {value!r} is used by two employees"
            for value, count in Counter(values).items()
            if count > 1
        ]
    return problems


def check_employees(data: CompanyData) -> list[str]:
    """Names are written in full, and stand next to the right title."""
    employees = data.company.employees
    problems = []
    for fact in data.facts:
        named = [e for e in employees if contains_term(fact.statement, e.name)]
        for employee in employees:
            first, last = employee.name.split()
            wrong_first = re.search(rf"\b(?!{first}\b)[A-Z][a-z]+ {last}\b", fact.statement)
            wrong_last = re.search(rf"\b{first} (?!{last}\b)[A-Z][a-z]+", fact.statement)
            if wrong_first or wrong_last:
                problems.append(f"{fact.id}: misspells the name {employee.name}")
        if named:
            titles = _titles_in(fact.statement, employees)
            problems += [
                f"{fact.id}: {title!r} is not the title of {named[0].name}"
                for title in titles - {employee.title for employee in named}
            ]
    return problems


def check_figures(data: CompanyData) -> list[str]:
    """A company-wide count is the same number wherever it is written."""
    texts = [(fact.id, fact.statement) for fact in data.facts]
    texts += [("company.yaml", text) for text in _company_texts(data)]
    problems = []
    for noun, expected in data.company.figures.items():
        pattern = re.compile(rf"\b([\d,]+|{'|'.join(_SMALL_NUMBERS)}) {noun}\b", re.IGNORECASE)
        for source, text in texts:
            for written in pattern.findall(text):
                number = _SMALL_NUMBERS.get(written.casefold()) or int(written.replace(",", ""))
                if number != expected:
                    problems.append(f"{source}: {written} {noun}, but the figure is {expected}")
    return problems


def check_fictional_contacts(data: CompanyData) -> list[str]:
    """Emails, web addresses and phone numbers can never belong to someone real."""
    problems = []
    texts = [(fact.id, text) for fact in data.facts for text in fact.texts]
    texts += [("company.yaml", text) for text in _company_texts(data)]
    for source, text in texts:
        domains = [*_EMAIL.findall(text), *_WEB_ADDRESS.findall(text)]
        problems += [
            f"{source}: {domain!r} is not an example domain"
            for domain in domains
            if domain != "example.com" and not domain.endswith((".example.com", ".example"))
        ]
        problems += [
            f"{source}: {phone!r} is not a fictional phone number"
            for phone in _PHONE.findall(text)
            if not _FICTIONAL_PHONE.fullmatch(phone)
        ]
    return problems


def check_customers(data: CompanyData) -> list[str]:
    """Counts match the company figures, and facts call only real key accounts by that name."""
    tiers = Counter(customer.tier for customer in data.customers)
    by_name = {customer.name: customer for customer in data.customers}
    figures = data.company.figures
    problems = []
    if len(data.customers) != figures["customers"] or tiers["key"] != figures["key accounts"]:
        problems.append("the customer list does not match the company figures")
    for customer in data.customers:
        if customer.similar_to is not None:
            twin = by_name.get(customer.similar_to)
            if twin is None or twin.similar_to != customer.name:
                problems.append(f"{customer.name}: similar_to does not point both ways")
    for fact in data.facts:
        if "key account " in fact.statement:
            names = [name for name in by_name if contains_term(fact.statement, name)]
            if not names or any(by_name[name].tier != "key" for name in names):
                problems.append(f"{fact.id}: names a customer that is not a key account")
    return problems


def check_unanswerable(data: CompanyData) -> list[str]:
    """Nothing in the data has a word that starts with an absent term."""
    texts = [(fact.id, " | ".join(fact.texts)) for fact in data.facts]
    texts += [("company.yaml", text) for text in _company_texts(data)]
    texts += [("customers.yaml", customer.name) for customer in data.customers]
    return [
        f"{topic.id}: {source} mentions {term!r}"
        for topic in data.unanswerable
        for term in topic.absent_terms
        for source, text in texts
        if re.search(rf"\b{re.escape(term)}", text, re.IGNORECASE)
    ]


def _company_texts(data: CompanyData) -> list[str]:
    company = data.company
    return [
        company.name,
        company.website,
        company.description,
        *(
            f"{office.city}, {office.state}, {office.address}, {office.phone}, {office.employees}"
            for office in company.offices
        ),
        *(f"{department.name}, {department.employees}" for department in company.departments),
        *(f"{e.name}, {e.title}, {e.department}, {e.email}" for e in company.employees),
    ]


def _titles_in(text: str, employees: Iterable[Employee]) -> set[str]:
    """The job titles in a text, without those that are part of a longer title there."""
    found = {e.title for e in employees if contains_term(text, e.title)}
    return {title for title in found if not any(title != o and title in o for o in found)}

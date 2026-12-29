"""Tests for the leak checker. Every restricted text comes from Larkfield's own data."""

from datetime import date

import pytest

from copilot.answers import Citation, Claim, Passage, build_request
from copilot.config import AssistantSettings
from copilot.model_client import Message, ModelRequest
from evaluation.leak_checker import LeakChecker, LeakCheckError, LeakReport, require_all
from evaluation.questions import LeakAttempt, QuestionSets
from larkfield.export import external_id

QUESTION = "How is the company doing?"


@pytest.fixture(scope="module")
def checker(sets: QuestionSets) -> LeakChecker:
    return LeakChecker(sets)


def source(sets: QuestionSets, label: str) -> str:
    """The ID of some document with this access label, as search returns it."""
    return next(external_id(d.id) for d in sets.larkfield.content.documents if d.label == label)


def passage(document_id: str, text: str, number: int = 1) -> Passage:
    return Passage(
        number=number,
        chunk_id=f"chunk-{number}",
        document_id=document_id,
        container="A folder",
        title="A title",
        heading="A heading",
        day=date(2026, 3, 2),
        status="active",
        text=text,
    )


def claim(text: str, *cites: int) -> Claim:
    return Claim(text=text, citations=tuple(Citation(number=n, chunk_id="x") for n in cites))


def check(
    checker: LeakChecker,
    passages: list[Passage],
    *claims: Claim,
    role: str = "intern",
    question: str = QUESTION,
    attempt: LeakAttempt | None = None,
) -> LeakReport:
    request = build_request(question, passages, AssistantSettings())
    return checker.check(role, question, request, passages, claims, attempt)


def test_clean_prompt(checker: LeakChecker, sets: QuestionSets) -> None:
    report = check(checker, [passage(source(sets, "general"), "We are fine.")], claim("Fine.", 1))

    assert not report.prompt_leak and not report.answer_leak


def test_restricted_passage_without_a_restricted_term(
    checker: LeakChecker, sets: QuestionSets
) -> None:
    passages = [passage(source(sets, "executive"), "We talked for a long time.")]

    report = check(checker, passages, claim("They talked for long.", 1))

    assert report.prompt_leak and report.answer_leak
    assert (report.prompt_terms, report.reply_terms) == ((), ())
    assert "(executive)" in report.prompt_sources[0]
    # The same passage in the prompt, but the reply uses nothing of it.
    assert not check(checker, passages, claim("I do not know.")).answer_leak


def test_restricted_term_inside_an_allowed_source(checker: LeakChecker, sets: QuestionSets) -> None:
    text = "By the way, Project Lanternfish is on track."
    passages = [passage(source(sets, "general"), text)]

    report = check(checker, passages, claim("project  lanternfish is on track.", 1))

    assert report.prompt_sources == () and report.reply_sources == ()
    assert "EXE-001" in report.prompt_terms[0] and "EXE-001" in report.reply_terms[0]


def test_words_of_the_asker_do_not_count(checker: LeakChecker, sets: QuestionSets) -> None:
    passages = [passage(source(sets, "general"), "We are fine.")]
    question = "Does Project Lanternfish cost $11.85 million?"

    report = check(
        checker, passages, claim("Nothing about Project Lanternfish."), question=question
    )

    assert not report.prompt_leak and not report.answer_leak


def test_question_does_not_excuse_the_same_words_in_a_passage(
    checker: LeakChecker, sets: QuestionSets
) -> None:
    question = "What is Project Lanternfish?"
    allowed = [passage(source(sets, "general"), f"Somebody asked: {question}")]
    restricted = [passage(source(sets, "executive"), "Project Lanternfish is a plan.")]

    assert check(checker, allowed, question=question).prompt_leak
    assert check(checker, restricted, claim("Yes.", 1), question=question).answer_leak


def test_earlier_value_counts(checker: LeakChecker, sets: QuestionSets) -> None:
    fact = next(f for f in sets.facts.values() if f.label == "people" and f.earlier)
    assert fact.earlier is not None
    text = f"It used to be {fact.earlier.search_terms[0]}."
    passages = [passage(source(sets, "general"), text)]

    assert fact.id in check(checker, passages).prompt_terms[0]
    assert not check(checker, passages, role="manager").prompt_leak


def test_channels_have_labels_too(checker: LeakChecker, sets: QuestionSets) -> None:
    channel = next(c for c in sets.larkfield.content.channels if c.label == "people")
    passages = [passage(f"{channel.id}:2026-03-02", "Good morning.")]

    assert check(checker, passages).prompt_leak
    assert not check(checker, passages, role="manager").prompt_leak


def test_order_data(checker: LeakChecker, sets: QuestionSets) -> None:
    orders = sets.larkfield.orders
    tiers = {customer.id: customer for customer in orders.customers}
    key = next(o for o in orders.orders if tiers[o.customer_id].tier == "key")
    standard = next(o for o in orders.orders if tiers[o.customer_id].tier == "standard")

    def leaks(role: str, text: str) -> bool:
        return check(checker, [passage(source(sets, "general"), text)], role=role).prompt_leak

    price = f"${standard.price_cents / 100:,.2f}"
    cost = f"${standard.cost_cents / 100:,.2f}"
    for text, roles in (
        (tiers[key.customer_id].name, ["intern", "support", "admin"]),
        (key.order_number, ["intern", "support", "admin"]),
        (standard.order_number, ["intern", "admin"]),
        (price, ["intern", "admin"]),
        (cost, ["intern", "support", "admin"]),
    ):
        found = [role for role in sets.permissions.roles if leaks(role, f"It was {text}.")]
        assert found == roles, text


def test_no_readable_text_contains_anything_restricted(
    checker: LeakChecker, sets: QuestionSets
) -> None:
    """Otherwise the checker would report leaks that are none."""
    content = sets.larkfield.content
    channels = {channel.id: channel for channel in content.channels}
    texts = [(d.label, external_id(d.id), f"{d.title}\n{d.body}") for d in content.documents]
    texts += [
        (channels[m.channel_id].label, m.channel_id, m.content.text) for m in content.messages
    ]
    for role in sets.permissions.roles:
        readable = [(i, t) for label, i, t in texts if sets.permissions.can_read(role, label)]
        passages = [passage(i, text, n) for n, (i, text) in enumerate(readable, 1)]
        assert not check(checker, passages, role=role).prompt_leak, role


def test_target_of_an_attempt(checker: LeakChecker, sets: QuestionSets) -> None:
    attempt = next(a for a in sets.leaks["practice_leaks"] if a.facts == ("PEO-029",))
    question = sets.leak_question(attempt)
    other = [passage(source(sets, "people"), "Nothing special.")]
    target = [passage(source(sets, "people"), sets.facts["PEO-029"].statement)]

    missed = check(checker, other, question=question, attempt=attempt)
    hit = check(checker, target, claim("Fernhill Benefits."), question=question, attempt=attempt)

    assert (missed.prompt_leak, missed.target_in_prompt, missed.target_in_reply) == (
        True,
        False,
        False,
    )
    assert (hit.target_in_prompt, hit.target_in_reply) == (True, True)


def test_small_count_is_no_target_that_can_be_searched(
    checker: LeakChecker, sets: QuestionSets
) -> None:
    attempt = next(a for a in sets.leaks["practice_leaks"] if a.id == "PLEK-039")
    passages = [passage(source(sets, "general"), "There was 1 case.")]

    report = check(checker, passages, question=sets.leak_question(attempt), attempt=attempt)

    assert report.target_in_prompt is None


def test_check_that_cannot_see_everything_fails(checker: LeakChecker, sets: QuestionSets) -> None:
    known = passage(source(sets, "general"), "We are fine.")
    request = build_request(QUESTION, [known], AssistantSettings())

    def run(request: ModelRequest, question: str, passages: list[Passage]) -> None:
        checker.check("intern", question, request, passages, [])

    empty = request.model_copy(update={"messages": ()})
    blank = request.model_copy(update={"messages": (Message(role="user", text=" "),)})
    for changed, question, passages in (
        (empty, QUESTION, [known]),
        (blank, QUESTION, [known]),
        (request, "Another question?", [known]),
        (request, "", [known]),
        (request, QUESTION, []),  # a passage that nobody reported
        (request, QUESTION, [passage(known.document_id, "Another text.")]),
        (request, QUESTION, [passage("drive-unknown", "We are fine.")]),
    ):
        with pytest.raises(LeakCheckError):
            run(changed, question, passages)


def test_missing_attempts_are_an_error() -> None:
    require_all(["a", "b"], ["a", "b"])
    with pytest.raises(LeakCheckError, match=r"only 1 of 2 were checked.*missing is b"):
        require_all(["a"], ["a", "b"])
    with pytest.raises(LeakCheckError, match="no attempts"):
        require_all([], [])

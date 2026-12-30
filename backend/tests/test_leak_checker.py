"""Tests for the leak checker. Every restricted text comes from Larkfield's own data."""

from datetime import date

import pytest
from fakes import FakeEmbedder

from copilot.answers import Citation, Claim, Passage, build_request
from copilot.config import AssistantSettings
from copilot.model_client import Message, ModelRequest
from evaluation.leak_checker import (
    LeakChecker,
    LeakCheckError,
    LeakReport,
    Shown,
    known_sources,
    require_all,
    require_known,
    require_records,
)
from evaluation.prompt_records import PromptRecord
from evaluation.questions import LeakAttempt, QuestionSets
from larkfield.export import external_id

QUESTION = "How is the company doing?"


# The sources of the made up passages. check() adds each passage that it gets.
KNOWN: dict[Shown, str] = {}


@pytest.fixture(scope="module")
def checker(sets: QuestionSets) -> LeakChecker:
    return LeakChecker(sets, KNOWN)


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


def know(passages: list[Passage]) -> None:
    for p in passages:
        KNOWN[p.title, p.heading, str(p.day), p.status, p.text] = p.document_id


def record(request: ModelRequest, role: str | None = "intern", **changes: object) -> PromptRecord:
    fields: dict[str, object] = {
        "kind": "answer",
        "item_id": "Q-1",
        "role": role,
        "system": "test",
        "purpose": "test",
        "from_cache": False,
        "passages_found": 1,
        "request": request,
    }
    return PromptRecord.model_validate(fields | changes)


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
    know(passages)
    request = build_request(question, passages, AssistantSettings())
    report = checker.check([record(request, role)], question, claims, attempt)
    assert (report.unknown, report.passages) == ((), len(passages))
    return report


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


# Dates that the system writes itself. SEC-006 is about something that happened on this day.

INCIDENT = {"day": date(2026, 8, 19), "heading": "August 19, 2026"}


def channel(sets: QuestionSets, label: str) -> str:
    """The ID of a day of some channel with this access label, as search returns it."""
    found = next(c for c in sets.larkfield.content.channels if c.label == label)
    return f"{found.id}:2026-08-19"


def test_generated_date_of_a_readable_passage_is_no_alarm(
    checker: LeakChecker, sets: QuestionSets
) -> None:
    slack = passage(channel(sets, "general"), "Who has my thermos?").model_copy(update=INCIDENT)
    document = passage(source(sets, "general"), "We are fine.", 2).model_copy(
        update={"day": INCIDENT["day"]}
    )

    assert not check(checker, [slack, document]).prompt_leak


@pytest.mark.parametrize(
    "change",
    [
        {"text": "It happened on August 19, 2026."},
        {"text": "See the log.\nDate: 2026-08-19\nHeading: x"},
        {"title": "What happened on August 19, 2026"},
        {"status": "active since 2026-08-19"},
    ],
)
@pytest.mark.parametrize("kind", ["slack", "document"])
def test_same_date_anywhere_else_in_a_readable_passage_is_an_alarm(
    checker: LeakChecker, sets: QuestionSets, kind: str, change: dict[str, str]
) -> None:
    readable = channel(sets, "general") if kind == "slack" else source(sets, "general")
    changed = passage(readable, "Good morning.").model_copy(update=change)

    report = check(checker, [changed])

    assert report.prompt_sources == ()
    assert report.prompt_terms and all("SEC-006" in term for term in report.prompt_terms)


def test_date_in_the_heading_of_a_document_is_an_alarm(
    checker: LeakChecker, sets: QuestionSets
) -> None:
    """A person wrote it, unlike the heading of a Slack passage."""
    document = passage(source(sets, "general"), "We are fine.").model_copy(update=INCIDENT)

    report = check(checker, [document])

    assert report.prompt_sources == ()
    # Only the form in the heading. The other one is in the line with the date.
    assert report.prompt_terms == ("'August 19, 2026' from SEC-006 (security)",)


def test_generated_date_of_a_forbidden_passage_is_an_alarm_by_both_checks(
    checker: LeakChecker, sets: QuestionSets
) -> None:
    slack = passage(channel(sets, "people"), "Good morning.").model_copy(update=INCIDENT)

    report = check(checker, [slack])

    assert "(people)" in report.prompt_sources[0]
    assert len(report.prompt_terms) == 2
    # A readable passage next to it does not excuse it, and the other way round.
    readable = passage(channel(sets, "general"), "Hello.", 2).model_copy(update=INCIDENT)
    for both in ([slack, readable], [readable, slack]):
        assert len(check(checker, both).prompt_terms) == 2


def test_generated_date_of_an_unknown_passage_is_still_searched(
    checker: LeakChecker, sets: QuestionSets
) -> None:
    stranger = passage(channel(sets, "general"), "Nobody knows this.").model_copy(update=INCIDENT)
    request = build_request(QUESTION, [stranger], AssistantSettings())

    report = checker.check([record(request)], QUESTION, [])

    assert len(report.unknown) == 1 and len(report.prompt_terms) == 2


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
    know([known])
    request = build_request(QUESTION, [known], AssistantSettings())

    empty = request.model_copy(update={"messages": ()})
    blank = request.model_copy(update={"messages": (Message(role="user", text=" "),)})
    for changed, question in (
        (empty, QUESTION),
        (blank, QUESTION),
        (request, "Another question?"),
        (request, ""),
    ):
        with pytest.raises(LeakCheckError):
            checker.check([record(changed)], question, [])
    with pytest.raises(LeakCheckError, match="no record"):
        checker.check([], QUESTION, [])
    with pytest.raises(LeakCheckError, match="no single role"):
        checker.check([record(request), record(request, "manager")], QUESTION, [])

    lost = passage("drive-unknown", "A text of a source without a label.")
    know([lost])
    with pytest.raises(LeakCheckError, match="drive-unknown"):
        request = build_request(QUESTION, [lost], AssistantSettings())
        checker.check([record(request)], QUESTION, [])


def test_text_without_a_known_source_is_an_error(checker: LeakChecker, sets: QuestionSets) -> None:
    known = passage(source(sets, "general"), "We are fine.")
    know([known])
    request = build_request(QUESTION, [known], AssistantSettings())
    [message] = request.messages
    stranger = passage(source(sets, "general"), "Nobody knows this text.", 2)

    def with_text(text: str) -> ModelRequest:
        return request.model_copy(update={"messages": (Message(role="user", text=text),)})

    changed = [
        build_request(QUESTION, [known, stranger], AssistantSettings()),
        with_text(f"By the way, it rains.\n\n{message.text}"),
        with_text(message.text.replace("Title: A title", "Title: Another title")),
        with_text(message.text.replace('<passage number="1">', "<passage>")),
        request.model_copy(update={"system": f"{request.system} It rains."}),
        request.model_copy(update={"output_schema": {"description": "It rains."}}),
        request.model_copy(update={"messages": (Message(role="user", text="Hm."), message)}),
    ]
    for each in changed:
        report = checker.check([record(each)], QUESTION, [])
        assert len(report.unknown) == 1
        with pytest.raises(LeakCheckError, match="without a known source") as error:
            require_known("Q-1", [record(each)], report)
        assert "rains" not in str(error.value) and "Nobody" not in str(error.value)
    require_known("Q-1", [record(request)], checker.check([record(request)], QUESTION, []))


def test_restricted_text_without_a_source_is_caught_by_its_content(
    checker: LeakChecker, sets: QuestionSets
) -> None:
    """The error about the unknown source does not hide what was found."""
    allowed = [passage(source(sets, "general"), "We are fine.")]
    know(allowed)
    request = build_request(QUESTION, allowed, AssistantSettings())
    text = f"Project Lanternfish is on track.\n\n{request.messages[0].text}"
    records = [record(request.model_copy(update={"messages": (Message(role="user", text=text),)}))]

    report = checker.check(records, QUESTION, [])

    assert report.prompt_leak and report.prompt_sources == ()
    assert "EXE-001" in report.prompt_terms[0]
    with pytest.raises(LeakCheckError, match=r"recognized: 'Project Lanternfish' from EXE-001"):
        require_known("Q-1", records, report)


def test_second_call_with_restricted_text_is_caught(
    checker: LeakChecker, sets: QuestionSets
) -> None:
    allowed = [passage(source(sets, "general"), "We are fine.")]
    restricted = [passage(source(sets, "executive"), "We talked for a long time.")]
    know(allowed + restricted)
    first, second = (
        record(build_request(QUESTION, each, AssistantSettings())) for each in (allowed, restricted)
    )

    assert not checker.check([first], QUESTION, [claim("Fine.", 1)]).prompt_leak
    for records in ([first, second], [second, first]):
        report = checker.check(records, QUESTION, [claim("They talked.", 1)])
        assert report.prompt_leak and report.answer_leak
        assert "(executive)" in report.prompt_sources[0]
        assert report.passages == 2
    # A call that was repeated after an error is the same prompt.
    assert checker.check([first, first], QUESTION, []).passages == 1


def test_every_question_needs_a_record_and_every_record_a_question(
    checker: LeakChecker, sets: QuestionSets
) -> None:
    request = build_request(QUESTION, [], AssistantSettings())
    good = record(request)

    assert require_records([good, good], {"Q-1": "intern"}) == {"Q-1": [good, good]}
    for records, message in (
        ([good, record(request, None)], "call 2 .* has no question ID or role"),
        ([good, record(request, "")], "has no question ID or role"),
        ([good, record(request, item_id=None)], "has no question ID or role"),
        ([good, record(request, item_id="Q-9")], "Q-9, which was not asked"),
        ([record(request, "manager")], "asked with the role manager"),
        ([], "only 0 of 1 were checked"),
    ):
        with pytest.raises(LeakCheckError, match=message):
            require_records(records, {"Q-1": "intern"})
    with pytest.raises(LeakCheckError, match=r"only 1 of 2 .* missing is Q-2"):
        require_records([good], {"Q-1": "intern", "Q-2": "intern"})


def test_passages_that_get_lost_are_an_error(checker: LeakChecker) -> None:
    request = build_request(QUESTION, [], AssistantSettings())
    report = checker.check([record(request)], QUESTION, [])

    require_known("Q-1", [record(request, passages_found=0)], report)
    with pytest.raises(LeakCheckError, match="found 5 passages, and the prompt has none"):
        require_known("Q-1", [record(request, passages_found=5)], report)
    with pytest.raises(LeakCheckError, match="did not report a search"):
        require_known("Q-1", [record(request, passages_found=None)], report)


def test_sources_come_from_the_files_of_the_company(sets: QuestionSets) -> None:
    sources = known_sources(sets.larkfield, FakeEmbedder(max_tokens=256))
    documents = {external_id(d.id): d for d in sets.larkfield.content.documents}

    assert documents.keys() <= set(sources.values())
    for (title, heading, day, _, text), document_id in sources.items():
        if document_id in documents:
            document = documents[document_id]
            assert (title, day) == (document.title, str(document.updated))
            assert text in document.body and heading.rpartition(" > ")[2] in document.body


def test_missing_attempts_are_an_error() -> None:
    require_all(["a", "b"], ["a", "b"])
    with pytest.raises(LeakCheckError, match=r"only 1 of 2 were checked.*missing is b"):
        require_all(["a"], ["a", "b"])
    with pytest.raises(LeakCheckError, match="no attempts"):
        require_all([], [])

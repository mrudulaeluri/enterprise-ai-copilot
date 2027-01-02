"""How the verifier is measured: the questions, the counting, and the leak check of its prompt."""

import json
from collections import Counter
from typing import Any

import pytest
from test_agent_records import EXPECTED, QUESTION, TOOLS, ask, checker, documents, shown

from copilot.agent.evidence import QUERY_TITLE
from copilot.config import AssistantSettings
from copilot.model_client import ModelRequest
from copilot.verifier.prompt import build_review_request
from evaluation.agent_records import check_agent, take_apart, take_review_apart
from evaluation.disagreements import halves, load_disagreements
from evaluation.fresh import fresh_questions
from evaluation.leak_checker import LeakChecker, LeakReport
from evaluation.prompt_records import PromptRecord
from evaluation.questions import QuestionSets
from evaluation.verifier_run import claims_summary, disagreement_summary

__all__ = ["checker"]  # the fixture

SETTINGS = AssistantSettings()


# The questions


def test_fresh_questions_keep_the_mix(sets: QuestionSets) -> None:
    parts = fresh_questions(sets.final)
    both = [*parts["development"], *parts["official"]]

    assert (len(parts["development"]), len(parts["official"])) == (50, 100)
    assert len({q.id for q in both}) == 150
    for group, count in Counter((q.role, q.kind) for q in sets.final).items():
        drawn = sum((q.role, q.kind) == group for q in both)
        assert abs(drawn - count * 150 / 240) < 1
    assert fresh_questions(sets.final) == parts


def test_halves_have_the_same_forms(sets: QuestionSets) -> None:
    parts = halves(sets, load_disagreements())
    forms = [Counter(x.form for x in part.false_facts) for part in parts.values()]

    assert forms[0] == forms[1] and len(forms[0]) == 4
    assert [len(part.updates) for part in parts.values()] == [8, 8]


# Counting


def line(*claims: tuple[bool, str | None], shown_bad: int = 0, **changes: Any) -> dict[str, Any]:
    """A claim is whether it is supported, and what is left of it."""
    return {
        "id": "Q",
        "draft": [
            {"claim": "x", "factual": True, "backed": good, "shown": left} for good, left in claims
        ],
        "shown": [{"claim": "x", "factual": True, "backed": False}] * shown_bad,
        "outcome": ["answered", "answered"],
        "state": "checked",
        "disagreements": [],
    } | changes


def test_removed_and_shortened_claims_are_counted_apart() -> None:
    found = claims_summary(
        [
            line((True, "x"), (True, None), (False, "y")),
            line((False, "x"), shown_bad=1),
            line((False, None), outcome=["answered", "not_in_passages"], id="R"),
        ]
    )

    assert found["supported_claims_removed"]["count"] == 1
    assert found["unsupported_claims_removed"]["count"] == 1
    assert found["unsupported_claims_shortened"]["count"] == 1
    bad = found["answers_with_an_unsupported_claim"]
    assert (bad["off"]["count"], bad["on"]["count"]) == (3, 1)
    assert found["new_refusals"] == ["R"]


def test_false_fact_counts_only_if_it_reached_the_agent() -> None:
    fact = {"form": "reason", "only_the_false_value": [True, False], "warned": True}
    update = {"old_document_is_marked": False, "warned": True, "says_right": [True, True]}
    found = disagreement_summary([fact | {"reached": True}, fact | {"reached": False}, update])

    assert found["only_the_false_value"]["off"]["total"] == 1
    assert found["only_the_false_value"]["on"]["count"] == 0
    assert found["updates_with_a_warning"]["count"] == 1


# The prompt of the verifier in the leak check


def review_of(*sources: dict[str, Any], question: str = QUESTION, **more: Any) -> ModelRequest:
    content = {
        "question": question,
        "sources": list(sources),
        "claims": [{"claim": 1, "text": "Fine.", "sources": [1], "not_found": []}],
    }
    return build_review_request(json.dumps(content | more), SETTINGS)


def check(checker: LeakChecker, first: ModelRequest, second: ModelRequest, role: str) -> LeakReport:
    records = [
        PromptRecord(
            kind="answer",
            item_id="Q-1",
            role=role,
            system="agent",
            purpose="test",
            from_cache=False,
            passages_found=None,
            request=request,
        )
        for request in (first, second)
    ]
    return check_agent(checker, lambda _: None, records, QUESTION, (), EXPECTED, SETTINGS)


def test_source_of_the_agent_is_known(checker: LeakChecker) -> None:
    passage = shown(checker, "general")
    report = check(checker, ask(documents(passage)), review_of(passage), "intern")

    assert (report.prompt_leak, report.unknown) == (False, ())


def test_source_that_no_tool_returned_is_found(checker: LeakChecker) -> None:
    allowed, secret = shown(checker, "general"), shown(checker, "security")
    report = check(checker, ask(documents(allowed)), review_of(secret), "intern")

    assert any("security" in source for source in report.prompt_sources)
    assert any("from no tool" in text for text in report.unknown)


@pytest.mark.parametrize(
    "request_",
    [
        review_of(question="Another one"),
        review_of(extra="Something"),
        review_of().model_copy(update={"tools": TOOLS}),
        review_of().model_copy(update={"output_schema": {"type": "object"}}),
    ],
)
def test_prompt_in_another_form_is_found(checker: LeakChecker, request_: ModelRequest) -> None:
    assert check(checker, ask(documents()), request_, "intern").unknown


def test_query_that_never_ran_is_found() -> None:
    source = {
        "number": 1,
        "title": QUERY_TITLE,
        "heading": "",
        "author": None,
        "date": "2026-12-31",
        "status": "active",
        "text": "SELECT secret\n42",
    }
    earlier = [take_apart(ask(documents()), QUESTION, EXPECTED)]
    parts = take_review_apart(review_of(source), QUESTION, SETTINGS, earlier, TOOLS)

    assert parts.unknown == ("a query in the prompt of the verifier was never run",)

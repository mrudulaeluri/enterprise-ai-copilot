"""The reasons and figures in the report of the agent. They need no model and no database."""

from decimal import Decimal
from types import SimpleNamespace
from typing import Any, cast

import pytest

from copilot.agent.graph import AgentAnswer
from copilot.agent.trace import Step, Trace
from copilot.answers import Outcome, Passage
from evaluation.agent_ask import Asked
from evaluation.agent_run import Evidence, _is_value, times
from evaluation.calculations import run as calculate
from evaluation.questions import Question, QuestionSets


def step(tool: str | None, started: float = 0, seconds: float = 1, **more: Any) -> Step:
    kind = "tool" if tool else "decide"
    return Step(
        **{"kind": kind, "round": 1, "outcome": "ok", "tool": tool}
        | {"started": started, "seconds": seconds}
        | more
    )


def answer(*tools: str, result: str | None = None) -> AgentAnswer:
    """Only the two parts that the report reads."""
    passages = (
        [SimpleNamespace(chunk_id="orders-1", container="orders", text=result)] if result else []
    )
    found = SimpleNamespace(
        trace=SimpleNamespace(steps=[step(tool) for tool in tools]),
        passages=cast(list[Passage], passages),
    )
    return cast(AgentAnswer, found)


def practice(sets: QuestionSets, category: str) -> Question:
    return next(q for q in sets.questions["practice"] if q.category == category)


def test_reasons_for_a_wrong_order_answer(sets: QuestionSets) -> None:
    question = practice(sets, "orders")
    assert question.calculation
    value = calculate(question.calculation, sets.larkfield.orders)
    evidence = Evidence(sets, {})

    assert evidence.why_wrong(question, answer("search_documents")) == "wrong tool"
    assert evidence.why_wrong(question, answer("query_orders", result="n\n-5")) == "wrong SQL"
    right = answer("query_orders", result=f"n\n{value}")
    assert evidence.why_wrong(question, right) == "wrong reading"


def test_reasons_for_a_wrong_answer_from_a_text(sets: QuestionSets) -> None:
    evidence = Evidence(sets, {})
    document, slack = practice(sets, "document"), practice(sets, "slack")

    assert evidence.why_wrong(document, answer("search_slack")) == "wrong tool"
    assert evidence.why_wrong(document, answer("search_documents")) == "not found"
    assert evidence.why_wrong(slack, answer("search_documents")) == "wrong tool"
    assert evidence.why_wrong(slack, answer("search_slack")) == "not found"


@pytest.mark.parametrize(
    ("cell", "wanted", "is_value"),
    [
        ("9", 9, True),
        ("19", 9, False),
        ("1332775", Decimal("13327.75"), True),  # cents
        ("18.2", Decimal("18.2"), True),
        ("18.27", Decimal("18.2"), False),
        ("0.182", Decimal("18.2"), True),  # a share instead of a percentage
        ("in_transit", "in transit", True),
        ("standard", "economy", False),
        ("", 0, False),
    ],
)
def test_value_in_a_cell(cell: str, wanted: object, is_value: bool) -> None:
    assert _is_value(cell, wanted) is is_value


def test_tools_that_ran_together_are_not_added_up() -> None:
    steps = (
        step(None, 0, 2),
        step("search_documents", 2, 0.5),
        step("search_slack", 2, 0.3),
        step(None, 2.5, 1, outcome="complete"),
    )
    trace = Trace(
        question="?",
        outcome=Outcome.ANSWERED,
        limit=None,
        rounds=1,
        calls=2,
        passages=3,
        seconds=3.5,
        tokens=10,
        cost_usd=Decimal("0.001"),
        steps=steps,
    )
    asked = SimpleNamespace(answer=SimpleNamespace(trace=trace), is_timed=True, earlier=False)
    cached = SimpleNamespace(answer=None, is_timed=False, earlier=False)
    cached.answer = SimpleNamespace(trace=trace)

    found = times([cast(Asked, asked), cast(Asked, cached)])

    assert found["timed_replies"] == 1
    assert found["seconds"]["waiting_for_tools"]["p50"] == 0.5
    assert found["seconds"]["choosing_tools"]["p50"] == 2
    assert found["seconds"]["writing_the_answer"]["p50"] == 1

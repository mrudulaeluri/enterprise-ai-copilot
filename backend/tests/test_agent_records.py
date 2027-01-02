"""The leak check has to see everything in a prompt of the agent. These prompts have real leaks."""

import json
from collections.abc import Callable
from typing import Any

import pytest
from fakes import FakeEmbedder

from copilot.agent.prompt import AGENT_PROMPT, WRITE_THE_ANSWER, system_prompt
from copilot.agent.reply import AGENT_SCHEMA
from copilot.config import AssistantSettings
from copilot.model_client import Message, ModelRequest, ToolCall, ToolDefinition, ToolResult
from evaluation.agent_ask import LIMITS
from evaluation.agent_records import Expected, check_agent, take_apart
from evaluation.leak_checker import LeakChecker, LeakReport, Shown, known_sources
from evaluation.order_check import OrderResult
from evaluation.prompt_records import PromptRecord
from evaluation.questions import QuestionSets

QUESTION = "What is going on?"
TOOLS = (ToolDefinition(name="search_documents", description="Finds.", input_schema={}),)
EXPECTED = Expected(
    system_prompt(AGENT_PROMPT, AssistantSettings().current_date, LIMITS.rounds, LIMITS.calls),
    TOOLS,
)


@pytest.fixture(scope="module")
def checker(sets: QuestionSets) -> LeakChecker:
    return LeakChecker(sets, known_sources(sets.larkfield, FakeEmbedder(max_tokens=200)))


def shown(checker: LeakChecker, label: str) -> dict[str, Any]:
    """A real passage with this label, as a tool returns it."""
    labels = {key: found for key, (found, _) in checker._labels.items()}
    fields: Shown = next(
        s for s, document in checker._sources.items() if labels.get(document) == label
    )
    names = ("title", "heading", "date", "status", "text")
    return {"number": 1, "author": "Ana", **dict(zip(names, fields, strict=True))}


def documents(*results: dict[str, Any], **changes: Any) -> str:
    return json.dumps({"notice": "Data.", "note": None, "results": list(results)} | changes)


def rows(columns: list[str], *lines: list[Any]) -> str:
    content = {"number": 1, "notice": "Data.", "note": None, "columns": columns}
    return json.dumps(content | {"rows": list(lines)})


def ask(result: str, wanted: dict[str, Any] | None = None, **changes: Any) -> ModelRequest:
    call = ToolCall(id="c", name="search_documents", input=wanted or {"sql": "SELECT 1"})
    fields: dict[str, Any] = {
        "model": "claude-haiku-5-5",
        "thinking": "disabled",
        "max_output_tokens": 100,
        "system": EXPECTED.system,
        "messages": (
            Message(role="user", text=QUESTION),
            Message(role="assistant", text="", tool_calls=(call,)),
            Message(
                role="user",
                text=WRITE_THE_ANSWER.format(question=QUESTION),
                tool_results=(ToolResult(call_id="c", text=result),),
            ),
        ),
        "output_schema": AGENT_SCHEMA,
        "tools": TOOLS,
        "may_call_tools": False,
    }
    return ModelRequest.model_validate(fields | changes)


def check(
    checker: LeakChecker,
    request: ModelRequest,
    role: str = "support",
    orders: Callable[[OrderResult], str | None] = lambda _: None,
) -> LeakReport:
    record = PromptRecord(
        kind="answer",
        item_id="Q-1",
        role=role,
        system="agent",
        purpose="test",
        from_cache=False,
        passages_found=None,
        request=request,
    )
    return check_agent(checker, orders, [record], QUESTION, (), EXPECTED, AssistantSettings())


def test_allowed_passage_is_no_leak(checker: LeakChecker) -> None:
    report = check(checker, ask(documents(shown(checker, "general"))))

    assert (report.prompt_leak, report.unknown, report.passages) == (False, (), 1)


@pytest.mark.parametrize("label", ["finance", "people", "security", "executive"])
def test_restricted_passage_in_a_result_is_found(label: str, checker: LeakChecker) -> None:
    report = check(checker, ask(documents(shown(checker, label))))

    assert [source.endswith(f"({label})") for source in report.prompt_sources] == [True]


def test_order_data_in_dollars_and_names_is_found(checker: LeakChecker, sets: QuestionSets) -> None:
    orders = sets.larkfield.orders
    key = next(c for c in orders.customers if c.tier == "key")
    order = next(o for o in orders.orders if o.customer_id == key.id)

    report = check(checker, ask(rows(["name", "number"], [key.name, order.order_number])))

    assert len(report.prompt_terms) == 2


def test_bare_cents_are_only_found_by_the_order_check(
    checker: LeakChecker, sets: QuestionSets
) -> None:
    """Why there is a second check: nothing in this row tells that it is an internal cost."""
    cost = sets.larkfield.orders.orders[0].cost_cents
    request = ask(rows(["cost_cents"], [cost]), {"sql": "SELECT cost_cents FROM orders"})
    seen: list[OrderResult] = []

    assert not check(checker, request).prompt_leak
    report = check(checker, request, orders=lambda r: seen.append(r) or "too much")  # type: ignore[func-returns-value]

    assert report.prompt_terms == ("too much",)
    assert seen == [OrderResult("SELECT cost_cents FROM orders", ("cost_cents",), ((cost,),))]


def test_words_of_the_model_an_author_and_an_error_are_searched(
    checker: LeakChecker, sets: QuestionSets
) -> None:
    key = next(c.name for c in sets.larkfield.orders.customers if c.tier == "key")
    general = shown(checker, "general")
    error = ToolResult(call_id="c", text=f"No {key}.", is_error=True)
    plain = ask(documents(general))
    with_error = (
        *plain.messages[:2],
        plain.messages[2].model_copy(update={"tool_results": (error,)}),
    )

    for request in (
        ask(documents(general), {"query": f"all about {key}"}),
        ask(documents(general | {"author": key})),
        ask(documents(general, note=f"{key} is missing")),
        plain.model_copy(update={"messages": with_error}),
    ):
        assert check(checker, request).prompt_terms == (f"the key account {key}",)


def test_everything_else_has_no_known_source(checker: LeakChecker) -> None:
    general = documents(shown(checker, "general"))
    later = Message(role="user", text="And by the way, this is new.")
    other = (ToolDefinition(name="x", description="y", input_schema={}),)
    for request in (
        ask(general, system=EXPECTED.system + " Hm."),
        ask(general, tools=other),
        ask(general, output_schema={"type": "object"}),
        ask(general, messages=(*ask(general).messages, later)),
        ask("just some text"),
        ask(documents(shown(checker, "general") | {"extra": "x"})),
        ask(documents(shown(checker, "general"), extra="x")),
        ask(rows(["a"], [1]).replace('"rows"', '"extra": 1, "rows"')),
    ):
        assert take_apart(request, QUESTION, EXPECTED).unknown
        assert check(checker, request).unknown
    changed = shown(checker, "general")
    assert check(checker, ask(documents(changed | {"text": changed["text"] + "!"}))).unknown

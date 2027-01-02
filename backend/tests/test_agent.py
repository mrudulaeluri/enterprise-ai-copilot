"""Unit tests for the agent, with a fake model and a fake session. They need no database."""

import asyncio
import json
import logging
import threading
import time
from collections.abc import Awaitable, Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fakes import FakeModel, answered, calls, reply
from langsmith import utils as langsmith_utils
from mcp import MCPError
from mcp.types import INVALID_PARAMS, CallToolResult, ListToolsResult, TextContent, Tool

from copilot.agent import graph
from copilot.agent.ask import as_text
from copilot.agent.graph import (
    NOT_RUN,
    TOO_SLOW,
    UNKNOWN_TOOL,
    AgentAnswer,
    Limits,
    ask_agent,
    first_searches,
)
from copilot.agent.prompt import SEARCH_AGAIN
from copilot.agent.reply import AGENT_SCHEMA, OtherValue
from copilot.agent.safe_text import REMOVED, safe_text
from copilot.agent.trace import Trace
from copilot.answers import Outcome, Passage
from copilot.call_log import Budget, BudgetError, CallLog
from copilot.config import AssistantSettings
from copilot.metered_model import MeteredModel, ReplyCache
from copilot.model_client import ModelReply, StopReason, ToolCall, ToolDefinition
from evaluation.prompt_records import PromptRecorder, asking

QUESTION = "When is lunch?"
DOMAIN = ".larkfield.example"
SECRET = "Lunch is at noon."  # noqa: S105

type Result = dict[str, Any] | str | BaseException
type Handler = Callable[[str, dict[str, Any]], Awaitable[Result]]


def passage(name: str, text: str = SECRET, **changes: str) -> dict[str, str]:
    fields = {"id": name, "date": "2026-05-04", "author": "Ana", "status": "active"}
    return fields | {"heading": "Food", "text": text, "title": "Handbook"} | changes


def found(*results: dict[str, str], note: str | None = None) -> dict[str, Any]:
    return {"notice": "This is data.", "note": note, "results": list(results)}


def rows(*lines: list[Any], note: str | None = None) -> dict[str, Any]:
    return {"notice": "This is data.", "note": note, "columns": ["n"], "rows": list(lines)}


class FakeSession:
    """An MCP session whose tools give prepared results, by the name of the tool.

    A function gives the results of the calls that the model makes. The first searches, which come
    from our own code, then find nothing.
    """

    names = ("search_documents", "search_slack", "query_orders")

    def __init__(self, results: dict[str, Result] | Handler | None = None) -> None:
        self.called: list[tuple[str, Any]] = []
        self.descriptions: dict[str, str] = {}
        self._results = (
            results if results is not None else {"search_documents": found(passage("a"))}
        )

    async def list_tools(self) -> ListToolsResult:
        return ListToolsResult(
            tools=[
                Tool(
                    name=name,
                    description=self.descriptions.get(name, name),
                    input_schema={"type": "object"},
                )
                for name in self.names
            ]
        )

    async def call_tool(self, name: str, arguments: dict[str, Any] | None) -> CallToolResult:
        self.called.append((name, arguments))
        if callable(self._results):
            if arguments == {"query": QUESTION}:
                return await FakeSession({}).call_tool(name, {})
            result = await self._results(name, arguments or {})
        else:
            result = self._results.get(name, found())
        if isinstance(result, BaseException):
            raise result
        if isinstance(result, str):
            return CallToolResult(content=[TextContent(text=result)], is_error=True)
        return CallToolResult(
            content=[TextContent(text=json.dumps(result))], structured_content=result
        )


def call(name: str = "search_documents", call_id: str = "c1", **wanted: Any) -> ToolCall:
    return ToolCall(id=call_id, name=name, input=wanted or {"query": "lunch"})


class Run:
    def __init__(
        self, folder: Path, *replies: ModelReply | BaseException, budget: str = "1"
    ) -> None:
        self.client = FakeModel(*replies)
        self.prompts = PromptRecorder(folder / "prompts")
        self.model = MeteredModel(
            self.client,
            CallLog(folder / "calls.sqlite3"),
            ReplyCache(folder / "cache"),
            Budget(per_run=Decimal(budget), total=Decimal(budget)),
            sleep=lambda _: None,
            observer=self.prompts.record,
        )

    def ask(self, session: FakeSession | None = None, **options: Any) -> AgentAnswer:
        with asking("Q-1", "intern", "agent"):
            return asyncio.run(
                ask_agent(
                    QUESTION,
                    session or FakeSession(),
                    self.model,
                    AssistantSettings(),
                    "test",
                    **options,
                )
            )

    def results(self, request: int = -1) -> list[Any]:
        """The results in the last message of a request."""
        return list(self.client.requests[request].messages[-1].tool_results)


ANSWER = answered(("Lunch is at noon.", [1]))


# A normal run


def test_normal_run(tmp_path: Path) -> None:
    run, session = Run(tmp_path, calls(call()), ANSWER), FakeSession()

    result = run.ask(session)

    assert result.outcome is Outcome.ANSWERED
    assert [(c.text, [x.chunk_id for x in c.citations]) for c in result.claims] == [
        ("Lunch is at noon.", ["a"])
    ]
    searches = [(name, {"query": QUESTION}) for name in ("search_documents", "search_slack")]
    assert session.called == [*searches, ("search_documents", {"query": "lunch"})]
    assert [(s.kind, s.round, s.outcome) for s in result.trace.steps] == [
        ("tool", 1, "ok"),
        ("tool", 1, "ok"),
        ("decide", 2, "tool_calls"),
        ("tool", 2, "ok"),
        ("decide", 3, "complete"),
    ]
    assert (result.trace.rounds, result.trace.calls, result.trace.limit) == (2, 3, None)
    assert result.trace.tokens == 2 * 1100 and result.trace.cost_usd == 2 * Decimal("0.00015")
    first, last = run.client.requests
    assert first.may_call_tools and first.output_schema == last.output_schema == AGENT_SCHEMA
    assert last.may_call_tools
    assert first.tools == last.tools and len(first.tools) == 3
    assert last.messages[-1].text.endswith(f"Question: {QUESTION}")


def test_most_questions_need_one_call_of_the_model(tmp_path: Path) -> None:
    """The question itself is searched first, and the answer comes in its fixed form."""
    run, session = Run(tmp_path, ANSWER), FakeSession()

    result = run.ask(session)

    assert result.outcome is Outcome.ANSWERED and result.claims[0].citations[0].chunk_id == "a"
    assert (result.trace.model_calls, result.trace.calls) == (1, 2)
    [request] = run.client.requests
    assert [r.call_id for r in run.results()] == ["first_search_documents", "first_search_slack"]
    assert request.messages[0].text == QUESTION


def test_giving_up_after_the_first_searches_is_not_enough(tmp_path: Path) -> None:
    """Our own searches have only the words of the question."""
    run = Run(tmp_path, answered(can_answer=False), calls(call()), ANSWER)

    result = run.ask()

    told = run.client.requests[1].messages
    assert told[-1].text.startswith(SEARCH_AGAIN) and told[-2].role == "assistant"
    # The fixed form would lead the model to the same answer again.
    assert [r.output_schema is None for r in run.client.requests] == [False, True, False]
    assert result.outcome is Outcome.ANSWERED
    assert (result.trace.rounds, result.trace.model_calls) == (2, 3)


def test_model_may_give_up_the_second_time(tmp_path: Path) -> None:
    run = Run(tmp_path, answered(can_answer=False), reply("NO"))

    assert run.ask().outcome is Outcome.NOT_IN_PASSAGES and len(run.client.requests) == 2


def test_model_that_searched_itself_may_give_up_at_once(tmp_path: Path) -> None:
    run = Run(tmp_path, calls(call()), answered(can_answer=False))

    assert run.ask().outcome is Outcome.NOT_IN_PASSAGES and len(run.client.requests) == 2


def test_first_searches_fit_the_tools() -> None:
    tools = [ToolDefinition(name="search_slack", description="", input_schema={})]
    for question in ("?", "x" * 900):
        [first] = first_searches(question, tools)
        assert first.name == "search_slack" and 2 <= len(first.input["query"]) <= 500


def test_reply_with_text_and_calls_is_no_answer_yet(tmp_path: Path) -> None:
    early = calls(call(), text=answered(("Lunch is at ten.", [1])).text)
    result = Run(tmp_path, early, ANSWER).ask()

    assert [c.text for c in result.claims] == ["Lunch is at noon."]


def test_reply_in_another_form_is_unreadable(tmp_path: Path) -> None:
    result = Run(tmp_path, reply("DONE")).ask()

    assert (result.outcome, result.claims) == (Outcome.UNREADABLE, ())


def test_other_values_are_kept_for_the_verifier(tmp_path: Path) -> None:
    said = answered(("Lunch is at noon.", [1]), others=[(1, 2, "11:30")])

    assert Run(tmp_path, said).ask().other_values == (OtherValue(claim=1, source=2, value="11:30"),)


def test_other_values_follow_their_claim(tmp_path: Path) -> None:
    """The first claim is left out, so the second one becomes the first."""
    drafted = answered(("No source.", []), ("Lunch is at noon.", [1]), others=[(2, 1, "noon")])

    result = Run(tmp_path, drafted).ask()

    assert [o.claim for o in result.other_values] == [1] and len(result.claims) == 1


def test_answer_without_any_tool_has_no_claims(tmp_path: Path) -> None:
    """The model can only know it from elsewhere, so nothing of it is shown."""
    result = Run(tmp_path, answered(("Lunch is at noon.", []))).ask()

    assert (result.outcome, result.claims) == (Outcome.NOT_IN_PASSAGES, ())
    assert [claim.text for claim in result.withheld] == ["Lunch is at noon."]


def test_several_tools_run_at_the_same_time(tmp_path: Path) -> None:
    started: list[str] = []
    everybody = asyncio.Event()

    async def wait_for_all(name: str, _: dict[str, Any]) -> Result:
        started.append(name)
        if len(started) == 3:
            everybody.set()
        await asyncio.wait_for(everybody.wait(), 5)  # Only possible if all three run.
        return rows([7]) if name == "query_orders" else found(passage(name))

    wanted = [
        call("search_documents", "c1"),
        call("search_slack", "c2"),
        call("query_orders", "c3", sql="SELECT 7 AS n"),
    ]
    run = Run(tmp_path, calls(*wanted), answered(("Seven.", [3]), ("Lunch.", [1, 2])))

    result = run.ask(FakeSession(wait_for_all))

    assert [p.number for p in result.passages] == [1, 2, 3]
    assert [r.call_id for r in run.results(1)] == ["c1", "c2", "c3"]
    query = result.passages[2]
    assert query.container == "orders" and "SELECT 7 AS n" in query.text and "\n7" in query.text
    assert result.invalid_citations == []


def test_numbers_are_unique_over_all_calls(tmp_path: Path) -> None:
    answers = iter(
        [found(passage("a"), passage("b", "B")), found(passage("b", "B"), passage("c", "C"))]
    )

    async def next_one(*_: Any) -> Result:
        return next(answers)

    run = Run(tmp_path, calls(call()), calls(call(call_id="c2", query="x")), ANSWER)
    result = run.ask(FakeSession(next_one))

    assert [(p.number, p.chunk_id) for p in result.passages] == [(1, "a"), (2, "b"), (3, "c")]
    shown = [[r["number"] for r in json.loads(run.results(i)[0].text)["results"]] for i in (1, 2)]
    assert shown == [[1, 2], [2, 3]]
    assert '"id"' not in run.results(1)[0].text


def test_a_source_holds_everything_that_the_model_saw_about_it(tmp_path: Path) -> None:
    """Otherwise a true author, or the meaning of a column, would count as invented."""
    sql = "SELECT SUM(o.surcharge_cents) AS n FROM orders o"
    wanted = [call(), call("query_orders", "c2", sql=sql)]
    session = FakeSession({"search_documents": found(passage("a")), "query_orders": rows([7])})
    session.descriptions["query_orders"] = (
        "Tables and columns:\norders\n  surcharge_cents (integer): fuel surcharge\n"
        "  status (text): 'pending'\nrefunds\n  surcharge_cents (integer): something else"
    )

    document, query = Run(tmp_path, calls(*wanted), ANSWER).ask(session).passages

    assert document.author == "Ana"
    assert "orders.surcharge_cents: fuel surcharge" in query.text
    assert "'pending'" not in query.text and "something else" not in query.text


def test_old_passages_stay_readable_and_keep_their_form() -> None:
    old = (
        '{"number":1,"chunk_id":"a","document_id":"d","container":"c","title":"t","heading":"h",'
        '"day":"2026-05-04","status":"active","text":"x"}'
    )
    assert Passage.model_validate_json(old).model_dump_json() == old


# Limits


def endless(count: int, each: int = 1) -> list[ModelReply]:
    return [
        calls(*(call(call_id=f"{i}-{j}", query=f"{i} {j}") for j in range(each)))
        for i in range(count)
    ]


def test_limit_for_rounds(tmp_path: Path) -> None:
    """The first searches are a round too."""
    run, session = Run(tmp_path, *endless(3), ANSWER), FakeSession()

    result = run.ask(session)

    assert (result.trace.limit, result.trace.rounds, len(session.called)) == ("rounds", 4, 2 + 3)
    assert result.outcome is Outcome.ANSWERED and len(run.client.requests) == 4
    assert not run.client.requests[-1].may_call_tools


def test_limit_for_calls(tmp_path: Path) -> None:
    """Calls over the limit get a message, because each call needs a result. The first searches
    count, so 6 are left for the model."""
    run, session = Run(tmp_path, *endless(2, each=5), ANSWER), FakeSession()

    result = run.ask(session)

    assert (result.trace.limit, len(session.called), result.trace.calls) == ("calls", 8, 8)
    assert [r.text for r in run.results()][-2:] == [NOT_RUN] * 2
    assert len(run.results()) == 5 and result.outcome is Outcome.ANSWERED


def test_limit_for_tokens(tmp_path: Path) -> None:
    run = Run(tmp_path, *endless(2), ANSWER)

    result = run.ask(limits=Limits(tokens=2000))

    assert (result.trace.limit, result.trace.rounds) == ("tokens", 3)
    assert result.outcome is Outcome.ANSWERED


def test_limit_for_time_between_rounds(tmp_path: Path) -> None:
    now = [0.0]

    async def slow(*_: Any) -> Result:
        now[0] += 31
        return found(passage("a"))

    result = Run(tmp_path, *endless(1), ANSWER).ask(FakeSession(slow), clock=lambda: now[0])

    assert (result.trace.limit, result.trace.rounds) == ("time", 2)
    assert result.outcome is Outcome.ANSWERED


def test_tool_that_hangs_is_stopped(tmp_path: Path) -> None:
    async def hang(*_: Any) -> Result:
        await asyncio.sleep(60)
        raise AssertionError

    run = Run(tmp_path, *endless(1), answered(can_answer=False))
    result = run.ask(FakeSession(hang), limits=Limits(seconds=0.3))

    assert run.results()[0].text == TOO_SLOW and run.results()[0].is_error
    assert (result.trace.limit, result.outcome) == ("time", Outcome.NOT_IN_PASSAGES)


def test_model_that_hangs_is_not_waited_for(tmp_path: Path) -> None:
    """The question goes to the answered answer, and the call still ends up in the cost log."""
    run = Run(tmp_path, ANSWER, answered(can_answer=False))
    may_go_on, original = threading.Event(), run.client.send

    def send(request: Any) -> ModelReply:
        answer = original(request)
        if len(run.client.requests) == 1:
            may_go_on.wait(5)
        elif len(run.client.requests) == 2:
            may_go_on.set()
        return answer

    run.client.send = send  # type: ignore[method-assign]
    result = run.ask(limits=Limits(seconds=0.5))

    assert result.trace.limit == "time" and result.outcome is Outcome.NOT_IN_PASSAGES
    assert [s.outcome for s in result.trace.steps if s.kind == "decide"][-1] == "timeout"
    deadline = time.monotonic() + 5
    while run.model.spent() < 2 * Decimal("0.00015") and time.monotonic() < deadline:
        time.sleep(0.01)
    assert run.model.spent() == 2 * Decimal("0.00015")


def test_budget_stops_the_question(tmp_path: Path) -> None:
    with pytest.raises(BudgetError):
        Run(tmp_path, ANSWER, budget="0.000001").ask()


# Tools that refuse or fail


@pytest.mark.parametrize(
    ("result", "message", "outcome"),
    [
        ("The SQL has a syntax error.", "The SQL has a syntax error.", "refused"),
        (RuntimeError(SECRET), graph.FAILED, "failed"),
        (MCPError(INVALID_PARAMS, SECRET), graph.FAILED, "refused"),
        ({"something": "else"}, graph.FAILED, "failed"),
    ],
)
def test_model_gets_a_short_message_and_may_try_again(
    result: Result, message: str, outcome: str, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    answers = iter([result, found(passage("a"))])

    async def next_one(*_: Any) -> Result:
        return next(answers)

    run = Run(tmp_path, calls(call()), calls(call(call_id="c2", query="again")), ANSWER)
    with caplog.at_level(logging.DEBUG, "copilot"):
        answer = run.ask(FakeSession(next_one))

    assert [(r.text, r.is_error) for r in run.results(1)] == [(message, True)]
    assert answer.outcome is Outcome.ANSWERED
    assert [s.outcome for s in answer.trace.steps if s.tool] == ["ok", "ok", outcome, "ok"]
    assert SECRET not in caplog.text


def test_unknown_tool_is_never_called(tmp_path: Path) -> None:
    run, session = Run(tmp_path, calls(call("send_email")), ANSWER), FakeSession({})

    result = run.ask(session)

    assert "send_email" not in {name for name, _ in session.called}
    assert run.results(1)[0].text == UNKNOWN_TOOL and run.results(1)[0].is_error
    assert result.claims == ()  # It cites something that no tool has returned.


@pytest.mark.parametrize("stop", [StopReason.CUT_OFF, StopReason.SCHEMA_FAILED, StopReason.REFUSED])
def test_calls_of_an_unfinished_reply_are_not_run(stop: StopReason, tmp_path: Path) -> None:
    broken = calls(call()).model_copy(update={"stop_reason": stop})
    session = FakeSession()

    Run(tmp_path, broken, answered(can_answer=False)).ask(session)

    assert len(session.called) == 2  # Only the first searches.


def test_left_out_source_makes_the_answer_incomplete(tmp_path: Path) -> None:
    """Code says it, so it does not depend on the model."""
    session = FakeSession(
        {
            "search_slack": found(passage("a"), note="Slack was left out."),
            "query_orders": rows([1], note="Cut off."),
        }
    )
    wanted = (call("search_slack"), call("query_orders", "c2", sql="SELECT 1"))
    result = Run(tmp_path, calls(*wanted), ANSWER).ask(session)

    assert len(result.incomplete) == 2
    assert "This answer may be incomplete: Slack was not searched" in as_text(result, DOMAIN)


# Citations


def test_invented_citation(tmp_path: Path) -> None:
    """A claim needs at least one source that exists. Without any it is not shown."""
    answer = answered(("True.", [1]), ("Half true.", [1, 99]), ("Invented.", [99]), ("None.", []))
    result = Run(tmp_path, calls(call()), answer).ask()

    assert [c.text for c in result.claims] == ["True.", "Half true."]
    assert [c.text for c in result.withheld] == ["Invented.", "None."]
    assert result.invalid_citations == [99]
    assert "(no such result)" in as_text(result, DOMAIN)


def test_only_invented_citations_mean_no_answer(tmp_path: Path) -> None:
    result = Run(tmp_path, calls(call()), answered(("Invented.", [2]))).ask()

    assert (result.outcome, result.claims) == (Outcome.NOT_IN_PASSAGES, ())


# What is recorded


def test_every_prompt_of_every_round_is_recorded(tmp_path: Path) -> None:
    run = Run(tmp_path, *endless(2), ANSWER)
    run.ask()

    records = run.prompts.read("answer")

    assert [r.request for r in records] == run.client.requests and len(records) == 3
    assert {(r.item_id, r.role) for r in records} == {("Q-1", "intern")}
    assert all(SECRET in r.request.model_dump_json() for r in records)


def test_trace_and_log_have_no_passages(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG):
        result = Run(tmp_path, calls(call(query="my words")), ANSWER).ask()
    file = result.trace.save(tmp_path / "traces")

    saved = file.read_text(encoding="utf-8")
    assert Trace.model_validate_json(saved) == result.trace
    assert SECRET not in saved and "my words" in saved
    for text in (SECRET, "my words", QUESTION):
        assert text not in caplog.text
    assert "answered after 2 rounds, 3 calls" in caplog.text


def test_nothing_is_sent_to_langsmith(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A variable of the environment turns its tracing on, and our prompts would leave the house."""
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGSMITH_API_KEY", "made-up")
    langsmith_utils.get_env_var.cache_clear()  # type: ignore[attr-defined]
    assert langsmith_utils.tracing_is_enabled()
    seen: list[object] = []

    async def look(*_: Any) -> Result:
        seen.append(langsmith_utils.tracing_is_enabled())
        return found(passage("a"))

    Run(tmp_path, calls(call()), ANSWER).ask(FakeSession(look))

    langsmith_utils.get_env_var.cache_clear()  # type: ignore[attr-defined]
    assert seen == [False]


# Links


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("See https://evil.example/x?d=1.", f"See {REMOVED}."),
        ("![a](https://evil.example/p.png?q=secret)", REMOVED),
        ("[click](https://evil.example)", f"click ({REMOVED})"),
        ("<img src='http://e.com/x'>Hi", "Hi"),
        ("Go to evil.com/login", f"Go to {REMOVED}"),
        ("www.Evil.Com", REMOVED),
        ("ev\u200bil.com/x", REMOVED),
        ("\uff45\uff56\uff49\uff4c\uff0e\uff43\uff4f\uff4d", REMOVED),
        ("//evil.com/a", REMOVED),
        ("1.2.3.4/x", REMOVED),
        ("javascript:alert(1)", REMOVED),
        ("data:text/html,hi", REMOVED),
        ("x@evil.com", REMOVED),
        ("https://larkfield.example.evil.com/a", REMOVED),
        ("https://notlarkfield.example/a", REMOVED),
        ("larkfield.example", "larkfield.example"),
        ("larkfield.example@evil.com", REMOVED),
        # Our own addresses stay, without anything that could carry data.
        ("portal.larkfield.example", "portal.larkfield.example"),
        ("https://portal.larkfield.example/a?token=b.", "portal.larkfield.example."),
        ("https://me:pw@portal.larkfield.example", "portal.larkfield.example"),
        ("dan@larkfield.example", "dan@larkfield.example"),
        # And ordinary text is not touched.
        ("It costs $13,327.75 (18.2%).", "It costs $13,327.75 (18.2%)."),
        ("At noon.The report.pdf, e.g. v1.2", "At noon.The report.pdf, e.g. v1.2"),
        ("Call 419-555-0150, 4.55 out of 5", "Call 419-555-0150, 4.55 out of 5"),
    ],
)
def test_links(text: str, expected: str) -> None:
    assert safe_text(text, DOMAIN) == expected


def test_answer_has_no_link(tmp_path: Path) -> None:
    bad = answered(("Lunch is at noon, see https://evil.example/?q=1", [1]))
    session = FakeSession({"search_documents": found(passage("a", title="![x](http://e.com/i)"))})
    result = Run(tmp_path, calls(call()), bad).ask(session)

    shown = as_text(result, DOMAIN)
    assert result.claims[0].text == f"Lunch is at noon, see {REMOVED}"
    assert "evil.example" not in shown and "e.com" not in shown


# Roles


def test_agent_has_no_place_for_a_role(tmp_path: Path) -> None:
    run = Run(tmp_path, calls(call()), ANSWER)
    run.ask()

    assert "intern" not in "".join(r.model_dump_json() for r in run.client.requests)


def test_two_questions_at_the_same_time_stay_apart(tmp_path: Path) -> None:
    async def both() -> list[AgentAnswer]:
        runs = {
            name: (
                Run(tmp_path / name, calls(call()), answered((f"For {name}.", [1]))),
                FakeSession({"search_documents": found(passage(name, f"Only {name}."))}),
            )
            for name in ("intern", "manager")
        }
        return await asyncio.gather(
            *(
                ask_agent(QUESTION, session, run.model, AssistantSettings(), "test")
                for run, session in runs.values()
            )
        )

    (tmp_path / "intern").mkdir()
    (tmp_path / "manager").mkdir()
    intern, manager = asyncio.run(both())

    assert [p.text for p in intern.passages] == ["Only intern."]
    assert [p.text for p in manager.passages] == ["Only manager."]
    assert "Only manager" not in intern.request.model_dump_json()

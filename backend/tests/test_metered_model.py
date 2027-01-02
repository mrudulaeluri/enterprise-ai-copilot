"""Tests for the prices, the budgets, the record of calls and the cache."""

import hashlib
import json
import sqlite3
from decimal import Decimal
from pathlib import Path

import pytest
from fakes import FakeModel, reply, request

from copilot import call_log
from copilot.call_log import Budget, BudgetError, CallLog
from copilot.metered_model import ATTEMPTS, MeteredModel, ReplyCache
from copilot.model_client import (
    Message,
    ModelError,
    ModelRequest,
    ModelTimeoutError,
    OverloadedError,
    RateLimitedError,
    RequestRejectedError,
    SpendLimitError,
    StopReason,
    TokenUsage,
    ToolCall,
    ToolDefinition,
    ToolResult,
)
from copilot.pricing import PRICES, UnknownModelError, cost, highest_cost

PLENTY = Budget(per_run=Decimal("0.25"), total=Decimal(10))
# 1,000 input and 100 output tokens on Claude Haiku 5.5, see fakes.reply.
COST = Decimal("0.00015")


class Run:
    """A metered model with its files in a temporary folder."""

    def __init__(self, folder: Path, client: FakeModel, budget: Budget = PLENTY) -> None:
        self.waits: list[float] = []
        self.client = client
        self.log = CallLog(folder / "calls.sqlite3")
        cache = ReplyCache(folder / "cache")
        self.model = MeteredModel(client, self.log, cache, budget, sleep=self.waits.append)


def rows(folder: Path) -> list[tuple[str, int]]:
    connection = sqlite3.connect(folder / "calls.sqlite3")
    try:
        return connection.execute("SELECT outcome, from_cache FROM calls ORDER BY id").fetchall()
    finally:
        connection.close()


# Prices


def test_cost_counts_every_kind_of_token() -> None:
    million = 1_000_000
    usage = TokenUsage(
        input_tokens=million,
        output_tokens=million,
        cache_read_tokens=million,
        cache_write_tokens=million,
    )
    assert cost("claude-sonnet-5-6", usage) == Decimal("14.60")


def test_long_prompts_cost_more_on_haiku() -> None:
    def price(input_tokens: int, cached: int = 0) -> Decimal:
        usage = TokenUsage(input_tokens=input_tokens, output_tokens=0, cache_read_tokens=cached)
        return cost("claude-haiku-5-5", usage)

    assert price(100_000) == Decimal("0.01")
    assert price(100_001) == Decimal("0.0500005")
    # Cached tokens count toward the length too.
    assert price(1, cached=100_000) == Decimal("0.0050005")


def test_unknown_model_is_an_error_and_not_free(tmp_path: Path) -> None:
    client = FakeModel(reply())
    run = Run(tmp_path, client)

    with pytest.raises(UnknownModelError, match="no price for the model 'claude-new'"):
        run.model.send(request(model="claude-new"), "test")

    assert client.requests == [] and rows(tmp_path) == []


@pytest.mark.parametrize("model", PRICES)
def test_highest_cost_is_above_the_real_one(model: str) -> None:
    # Every character is a token of its own, which is worse than any real text.
    text = "é1 \n" * 5000
    usage = TokenUsage(input_tokens=len(text), output_tokens=1000)

    assert highest_cost(request(text, model)) > cost(model, usage)


# Budgets


def test_run_budget_stops_before_the_call(tmp_path: Path) -> None:
    client = FakeModel(reply())
    run = Run(tmp_path, client, Budget(per_run=Decimal("0.0001"), total=Decimal(10)))

    with pytest.raises(BudgetError, match=r"before the call: the run budget is \$0.000100"):
        run.model.send(request(), "test")

    assert client.requests == [] and rows(tmp_path) == []


def test_run_budget_counts_what_the_run_has_spent(tmp_path: Path) -> None:
    highest = highest_cost(request("one"))
    client = FakeModel(reply(), reply(), reply())
    budget = Budget(per_run=highest + COST, total=Decimal(10))
    run = Run(tmp_path, client, budget)

    run.model.send(request("one"), "test")
    run.model.send(request("two"), "test")
    with pytest.raises(BudgetError, match="the run budget"):
        run.model.send(request("six"), "test")
    assert len(client.requests) == 2

    # Another run starts from zero.
    Run(tmp_path, client, budget).model.send(request("six"), "test")


def test_total_budget_counts_all_runs(tmp_path: Path) -> None:
    client = FakeModel(reply(), reply())
    budget = Budget(per_run=Decimal(1), total=highest_cost(request("one")))
    Run(tmp_path, client, budget).model.send(request("one"), "test")

    with pytest.raises(BudgetError, match="the total budget"):
        Run(tmp_path, client, budget).model.send(request("two"), "test")

    assert len(client.requests) == 1


def test_calls_at_the_same_time_count_each_other(tmp_path: Path) -> None:
    """The second call is checked while the first one is still running."""
    budget = Budget(per_run=Decimal(1), total=highest_cost(request("one")) * Decimal("1.5"))
    other = Run(tmp_path, FakeModel(reply()), budget)

    class Overlapping(FakeModel):
        def send(self, request_: ModelRequest) -> object:  # type: ignore[override]
            with pytest.raises(BudgetError, match="the total budget"):
                other.model.send(request("two"), "test")
            return super().send(request_)

    Run(tmp_path, Overlapping(reply()), budget).model.send(request("one"), "test")

    assert other.client.requests == []


def test_every_attempt_is_checked(tmp_path: Path) -> None:
    client = FakeModel(ModelTimeoutError("slow"), reply())
    budget = Budget(per_run=highest_cost(request()) * Decimal("1.5"), total=Decimal(10))
    run = Run(tmp_path, client, budget)

    with pytest.raises(BudgetError):
        run.model.send(request(), "test")

    assert len(client.requests) == 1


# Retries


@pytest.mark.parametrize("error", [RateLimitedError, OverloadedError])
def test_passing_trouble_is_retried(tmp_path: Path, error: type[ModelError]) -> None:
    run = Run(tmp_path, FakeModel(error("busy", wait_seconds=7), error("busy"), reply()))

    result = run.model.send(request(), "test")

    assert run.waits == [7, 2]
    assert result.cost_usd == run.log.spent() == COST
    assert rows(tmp_path) == [(error.outcome, 0), (error.outcome, 0), ("complete", 0)]


def test_retries_have_a_limit(tmp_path: Path) -> None:
    client = FakeModel(*[OverloadedError("busy")] * 10)

    with pytest.raises(OverloadedError):
        Run(tmp_path, client).model.send(request(), "test")

    assert len(client.requests) == ATTEMPTS


@pytest.mark.parametrize(
    "error",
    [
        RequestRejectedError("wrong"),
        SpendLimitError("limit"),
        OverloadedError("told not to", retry=False),
        RateLimitedError("too long", wait_seconds=3600),
    ],
)
def test_hopeless_errors_are_not_retried(tmp_path: Path, error: ModelError) -> None:
    client = FakeModel(error, reply())
    run = Run(tmp_path, client)

    with pytest.raises(type(error)):
        run.model.send(request(), "test")

    assert len(client.requests) == 1 and run.waits == []
    assert run.log.spent() == 0


@pytest.mark.parametrize("error", [ModelTimeoutError("slow", retry=False), KeyboardInterrupt()])
def test_call_with_an_unknown_cost_counts_as_the_highest(
    tmp_path: Path, error: BaseException
) -> None:
    run = Run(tmp_path, FakeModel(error))

    with pytest.raises(type(error)):
        run.model.send(request(), "test")

    assert run.log.spent() == highest_cost(request())


# Cache

# fakes.request() as it was stored before requests had an effort or tools.
OLD_FIELDS = {
    "model": "claude-haiku-5-5",
    "thinking": "disabled",
    "max_output_tokens": 1000,
    "system": "Be brief.",
    "messages": [{"role": "user", "text": "Hello"}],
    "output_schema": None,
}
TOOL = ToolDefinition(name="t", description="d", input_schema={"type": "object"})
CALL = ToolCall(id="1", name="t", input={})
RESULT = ToolResult(call_id="1", text="r")


def test_request_without_tools_keeps_the_key_that_it_always_had(tmp_path: Path) -> None:
    """The key as it was before requests could have tools, computed without our own code."""
    key = hashlib.sha256(json.dumps(["fake", OLD_FIELDS], sort_keys=True).encode()).hexdigest()

    ReplyCache(tmp_path).put("fake", request(), reply())

    assert [file.stem for file in tmp_path.glob("*.json")] == [key]


def test_identical_request_is_free(tmp_path: Path) -> None:
    client = FakeModel(reply("first"), reply("second"))
    first = Run(tmp_path, client).model.send(request(), "test")
    # A cached reply costs nothing, so even an empty budget allows it.
    empty = Run(tmp_path, client, Budget(per_run=Decimal(0), total=Decimal(0)))

    again = empty.model.send(request(), "test")

    assert (first.from_cache, again.from_cache) == (False, True)
    assert again.reply == first.reply and again.cost_usd == 0
    assert len(client.requests) == 1
    assert empty.log.spent() == COST
    assert rows(tmp_path) == [("complete", 0), ("complete", 1)]


@pytest.mark.parametrize(
    "change",
    [
        {"model": "claude-sonnet-5-6"},
        {"thinking": "adaptive"},
        {"effort": "low"},
        {"max_output_tokens": 1001},
        {"system": "Be kind."},
        {"messages": request("Other").messages},
        {"output_schema": {"type": "object"}},
        {"tools": (TOOL,)},
        {"may_call_tools": False},
        {"messages": (Message(role="user", text="Hello", tool_results=(RESULT,)),)},
        {"messages": (Message(role="user", text="Hello", tool_calls=(CALL,)),)},
        {"messages": (Message(role="user", text="Hello", provider_parts=({"type": "x"},)),)},
    ],
)
def test_any_change_to_the_request_is_a_new_call(tmp_path: Path, change: dict[str, object]) -> None:
    # A new field needs a case here.
    # Only keep_prefix has none, because it does not change the reply. The next test covers it.
    assert (len(ModelRequest.model_fields), len(Message.model_fields)) == (10, 5)
    run = Run(tmp_path, FakeModel(reply("one"), reply("two")))
    run.model.send(request(), "test")

    result = run.model.send(request().model_copy(update=change), "test")

    assert not result.from_cache and result.reply.text == "two"


def test_keeping_the_prefix_does_not_make_a_new_call(tmp_path: Path) -> None:
    run = Run(tmp_path, FakeModel(reply("one")))
    run.model.send(request(), "test")

    result = run.model.send(request().model_copy(update={"keep_prefix": True}), "test")

    assert result.from_cache and result.reply.text == "one"


def test_effort_is_part_of_the_cache_key(tmp_path: Path) -> None:
    cache = ReplyCache(tmp_path)
    plain, low = request(), request().model_copy(update={"effort": "low"})
    cache.put("fake", plain, reply("one"))

    assert cache.get("fake", low) is None
    # The key from before the setting existed, so that older replies are still found.
    content = json.dumps(["fake", OLD_FIELDS], sort_keys=True)
    assert (tmp_path / f"{hashlib.sha256(content.encode()).hexdigest()}.json").exists()


def test_schema_failure_is_not_cached(tmp_path: Path) -> None:
    run = Run(tmp_path, FakeModel(reply("", StopReason.SCHEMA_FAILED), reply()))

    run.model.send(request(), "test")

    assert run.model.send(request(), "test").reply.stop_reason is StopReason.COMPLETE


# Totals


def test_costs_are_shown_by_day_purpose_and_model(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COPILOT_MODEL_CALLS_FOLDER", str(tmp_path))
    run = Run(tmp_path, FakeModel(reply(), reply(), reply()))
    run.model.send(request(), "ask")
    run.model.send(request(), "ask")
    run.model.send(request("Other"), "test")
    run.model.send(request(model="claude-sonnet-5-6"), "test")

    assert call_log.main() == 0

    output = [line.split() for line in capsys.readouterr().out.splitlines()]
    assert [line[1:] for line in output[1:4]] == [
        ["ask", "claude-haiku-5-5", "2", "1", "1000", "100", "$0.000150"],
        ["test", "claude-haiku-5-5", "1", "0", "1000", "100", "$0.000150"],
        ["test", "claude-sonnet-5-6", "1", "0", "1000", "100", "$0.003000"],
    ]
    assert output[-1] == ["total", "$0.003300", "of", "$10.00"]


# The observer


def test_observer_sees_every_request_before_it_is_sent(tmp_path: Path) -> None:
    client = FakeModel(ModelTimeoutError("slow"), reply())
    seen: list[tuple[str, str, bool, int]] = []

    def observe(sent: ModelRequest, purpose: str, from_cache: bool) -> None:
        seen.append((sent.messages[0].text, purpose, from_cache, len(client.requests)))

    model = MeteredModel(
        client,
        CallLog(tmp_path / "calls"),
        ReplyCache(tmp_path / "cache"),
        PLENTY,
        sleep=lambda _: None,
        observer=observe,
    )
    model.send(request("one"), "a")
    model.send(request("one"), "b")

    # The last number says how many requests had left before.
    assert seen == [("one", "a", False, 0), ("one", "a", False, 1), ("one", "b", True, 2)]


def test_nothing_is_sent_if_the_observer_fails(tmp_path: Path) -> None:
    client = FakeModel(reply())

    def broken(*_: object) -> None:
        raise OSError("the disk is full")

    model = MeteredModel(
        client, CallLog(tmp_path / "calls"), ReplyCache(tmp_path / "c"), PLENTY, observer=broken
    )

    with pytest.raises(OSError, match="disk is full"):
        model.send(request(), "test")
    assert client.requests == []

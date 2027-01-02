"""The agent as a small graph: search, then let the model answer or call more tools.

    run_tools -> decide -> run_tools -> decide -> ... -> (answer)

Our own code starts both searches with the question itself, so most questions need one call of the
model. Each call may either ask for tools or give the answer in its fixed form. The step "answer"
only comes after a limit, or if a reply could not be used. Then no tool is allowed any more.

It gets an MCP session that our own program has opened. The session knows the role, and the agent
does not: nothing here has a place for one. The agent never reaches the database or the search,
because all it can do is call the tools of the session.

Code sets the limits and checks the answer, not the model. docs/agent.md explains it.
"""

import asyncio
import logging
import operator
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal, Protocol, TypedDict

import langsmith
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from mcp import MCPError
from mcp.types import CallToolResult, ListToolsResult, TextContent

from copilot.agent.evidence import UnreadableResultError, number_result
from copilot.agent.prompt import (
    AGENT_PROMPT,
    ANSWER_OR_SEARCH,
    SEARCH_AGAIN,
    WRITE_THE_ANSWER,
    system_prompt,
)
from copilot.agent.reply import AGENT_SCHEMA, OtherValue, gives_up, read_agent_reply
from copilot.agent.safe_text import safe_text
from copilot.agent.trace import Step, Trace
from copilot.answers import Answer, Claim, Outcome, Passage
from copilot.config import AssistantSettings
from copilot.metered_model import MeteredReply
from copilot.model_client import (
    Message,
    ModelRequest,
    StopReason,
    ToolCall,
    ToolDefinition,
    ToolResult,
)

logger = logging.getLogger(__name__)

UNKNOWN_TOOL = "There is no tool with this name."
NOT_RUN = "This call was not run, because the limit for calls is reached."
TOO_SLOW = "The tool took too long and was stopped."
FAILED = "The tool failed. Try again later."

# What our own code looks up before the model is asked. A session without one of them leaves it out.
FIRST_SEARCHES = ("search_documents", "search_slack")
_LONGEST_QUERY = 500  # of the tools
_SHORTEST_QUERY = 2

# What an answer says if a tool had left something out. Code adds it, not the model.
_MISSING = {
    "search_documents": "the documents were not searched completely, because nobody checked the"
    " access rights in the last 15 minutes",
    "search_slack": "Slack was not searched completely, because nobody checked the access rights in"
    " the last 15 minutes",
    "query_orders": "a result of the order data was cut off",
}
_MISSING_ELSEWHERE = "a tool had left something out"


class Session(Protocol):
    """The part of an MCP session that the agent uses."""

    async def list_tools(self) -> ListToolsResult: ...

    async def call_tool(self, name: str, arguments: dict[str, Any] | None) -> CallToolResult: ...


class Model(Protocol):
    """copilot.metered_model, with its budgets, cost log and cache."""

    def send(self, request: ModelRequest, purpose: str) -> MeteredReply: ...


@dataclass(frozen=True, slots=True)
class Limits:
    """For one question, with the first searches. After any the agent answers with what it has."""

    rounds: int = 4  # with tools
    calls: int = 8
    tokens: int = 60_000  # read and written by the model, all calls together
    seconds: float = 30  # until the answer has to be written


class AgentAnswer(Answer):
    """An answer in the same form as without an agent. request and response are the last ones."""

    trace: Trace
    # Why the answer may be incomplete, in words for the reader.
    incomplete: tuple[str, ...]
    # Claims that cite nothing that a tool returned. They are not part of the answer.
    withheld: tuple[Claim, ...]
    tools: tuple[ToolDefinition, ...]
    # What the model noticed about results that state something else than a claim,
    # with the numbers of the claims above, from 1.
    other_values: tuple[OtherValue, ...] = ()


@dataclass(frozen=True, slots=True)
class _Context:
    """What stays the same for the whole question. LangGraph hands it to every step."""

    question: str
    session: Session
    model: Model
    settings: AssistantSettings
    purpose: str
    limits: Limits
    system: str
    tools: tuple[ToolDefinition, ...]
    clock: Callable[[], float]
    started: float = field(default=0)

    def passed(self) -> float:
        return self.clock() - self.started

    def left(self) -> float:
        return max(self.limits.seconds - self.passed(), 0)

    def about(self, tool: str) -> str:
        return next((t.description for t in self.tools if t.name == tool), "")


class _State(TypedDict):
    messages: tuple[Message, ...]
    passages: tuple[Passage, ...]
    pending: tuple[ToolCall, ...]  # what the model wants to call next
    rounds: int
    calls: int
    tokens: int
    limit: str | None  # the one that ended the search
    again: bool  # the model gave up too early, and has to look once more
    gave_up: tuple[ModelRequest, MeteredReply] | None  # this first answer
    steps: Annotated[tuple[Step, ...], operator.add]
    incomplete: Annotated[tuple[str, ...], operator.add]
    result: tuple[ModelRequest, MeteredReply] | None


async def _decide(state: _State, runtime: Runtime[_Context]) -> dict[str, Any]:
    """Ask the model for the answer. Instead of it, the model may ask for more tools."""
    context = runtime.context
    request = _request(context, state["messages"])
    started = context.passed()
    try:
        async with asyncio.timeout(context.left()):
            response = await _send(context, request)
    except TimeoutError:
        # The call itself goes on in its thread, and the cost log still gets its price.
        step = _model_step("decide", state["rounds"] + 1, started, context, None)
        return {"pending": (), "again": False, "limit": "time", "steps": (step,)}
    reply = response.reply
    step = _model_step("decide", state["rounds"] + 1, started, context, response)
    changes: dict[str, Any] = {
        "tokens": state["tokens"] + _tokens(response),
        "steps": (step,),
        "pending": (),
        "again": False,
    }
    # Only a reply that ended with calls may run them. Others can hold half of one.
    if reply.stop_reason is StopReason.TOOL_CALLS and reply.tool_calls:
        changes["pending"] = reply.tool_calls
        changes["messages"] = (
            *state["messages"],
            Message(
                role="assistant",
                text=reply.text,
                tool_calls=reply.tool_calls,
                provider_parts=reply.provider_parts,
            ),
        )
    elif reply.stop_reason is StopReason.COMPLETE:
        is_told = state["messages"][-1].text.startswith(SEARCH_AGAIN)
        if is_told:  # Only a word, because it does not want to search. The first answer stays.
            changes["result"] = state["gave_up"]
        elif state["rounds"] == 1 and not state["gave_up"] and gives_up(reply.text):
            # So far only our own searches ran, with the words of the question and no others.
            text = ANSWER_OR_SEARCH.format(question=context.question)
            changes["again"] = True
            changes["gave_up"] = (request, response)
            changes["messages"] = (
                *state["messages"],
                Message(role="assistant", text=reply.text, provider_parts=reply.provider_parts),
                Message(role="user", text=f"{SEARCH_AGAIN}\n\n{text}"),
            )
        else:
            changes["result"] = (request, response)
    return changes


async def _run_tools(state: _State, runtime: Runtime[_Context]) -> dict[str, Any]:
    """Run the calls of this round at the same time. Each one gets a result, also if it failed."""
    context, number = runtime.context, state["rounds"] + 1
    free = context.limits.calls - state["calls"]
    wanted = state["pending"]
    done = await asyncio.gather(*(_call(context, call) for call in wanted[:free]))

    passages, results, steps, incomplete = state["passages"], [], [], []
    for call, (content, error, started, seconds) in zip(wanted[:free], done, strict=True):
        found, note = 0, None
        numbers: tuple[int, ...] = ()
        outcome, text = ("ok", "") if error is None else error
        if content is not None:
            try:
                numbered = number_result(
                    call, content, passages, context.settings.current_date, context.about(call.name)
                )
            except UnreadableResultError:
                outcome, text = "failed", FAILED
            else:
                passages, text, note = numbered.passages, numbered.text, numbered.note
                found, numbers = numbered.found, numbered.numbers
        if note:
            incomplete.append(_MISSING.get(call.name, _MISSING_ELSEWHERE))
        results.append(ToolResult(call_id=call.id, text=text, is_error=outcome != "ok"))
        steps.append(
            Step(
                kind="tool",
                round=number,
                started=round(started, 4),
                seconds=round(seconds, 4),
                outcome=outcome,
                tool=call.name[:100],
                input=call.input,
                found=found,
                numbers=numbers,
                message=note if outcome == "ok" else text,
            )
        )
    for call in wanted[free:]:
        results.append(ToolResult(call_id=call.id, text=NOT_RUN, is_error=True))
        steps.append(
            Step(
                kind="tool",
                round=number,
                started=round(context.passed(), 4),
                seconds=0,
                outcome="not_run",
                tool=call.name[:100],
                input=call.input,
                message=NOT_RUN,
            )
        )
    calls = state["calls"] + min(len(wanted), free)
    return {
        "messages": (
            *state["messages"],
            # In the same turn as the results, because turns have to alternate with some providers.
            Message(
                role="user",
                text=ANSWER_OR_SEARCH.format(question=context.question),
                tool_results=tuple(results),
            ),
        ),
        "passages": passages,
        "pending": (),
        "rounds": number,
        "calls": calls,
        "limit": _reached(context, number, calls, state["tokens"]),
        "steps": tuple(steps),
        "incomplete": tuple(incomplete),
    }


async def _answer(state: _State, runtime: Runtime[_Context]) -> dict[str, Any]:
    """Ask for the answer once more. The model cannot call a tool any more."""
    context = runtime.context
    final = WRITE_THE_ANSWER.format(question=context.question)
    *before, last = state["messages"]
    last = last.model_copy(update={"text": final})
    request = _request(context, (*before, last), is_final=True)
    started = context.passed()
    response = await _send(context, request)
    step = _model_step("answer", state["rounds"], started, context, response)
    return {
        "result": (request, response),
        "tokens": state["tokens"] + _tokens(response),
        "steps": (step,),
    }


def _after_decide(state: _State) -> Literal["decide", "run_tools", "answer", "__end__"]:
    if state["result"]:
        return "__end__"
    if state["again"]:
        return "decide"
    return "run_tools" if state["pending"] else "answer"


def _after_tools(state: _State) -> Literal["decide", "answer"]:
    return "answer" if state["limit"] else "decide"


def _build() -> Any:
    graph = StateGraph(_State, context_schema=_Context)
    graph.add_node("decide", _decide)
    graph.add_node("run_tools", _run_tools)
    graph.add_node("answer", _answer)
    graph.add_edge(START, "run_tools")
    graph.add_conditional_edges("decide", _after_decide)
    graph.add_conditional_edges("run_tools", _after_tools)
    graph.add_edge("answer", END)
    return graph.compile()


GRAPH = _build()


async def ask_agent(
    question: str,
    session: Session,
    model: Model,
    settings: AssistantSettings,
    purpose: str,
    *,
    limits: Limits | None = None,
    prompt: str = AGENT_PROMPT,
    clock: Callable[[], float] = time.perf_counter,
) -> AgentAnswer:
    """Answer one question with the tools of the session.

    Errors of the model and a used up budget are raised, as without an agent.
    """
    limits = limits or Limits()
    started = clock()
    tools = tuple(
        ToolDefinition(
            name=tool.name, description=tool.description or "", input_schema=tool.input_schema
        )
        for tool in (await session.list_tools()).tools
    )
    system = system_prompt(prompt, settings.current_date, limits.rounds, limits.calls)
    searches = first_searches(question, tools)
    context = _Context(
        *(question, session, model, settings, purpose, limits, system, tools, clock, started)
    )
    first: _State = {
        # They look like calls of the model, so that their results get the place that the provider
        # has for texts of others.
        "messages": (
            Message(role="user", text=question),
            Message(role="assistant", text="", tool_calls=searches),
        ),
        "passages": (),
        "pending": searches,
        "rounds": 0,
        "calls": 0,
        "tokens": 0,
        "limit": None,
        "again": False,
        "gave_up": None,
        "steps": (),
        "incomplete": (),
        "result": None,
    }
    # LangGraph can send everything to LangSmith, and a variable of the environment is enough to
    # turn that on. Our prompts hold texts that not everybody may read, so it stays off.
    with langsmith.tracing_context(enabled=False):
        state: _State = await GRAPH.ainvoke(
            first, {"recursion_limit": 2 * limits.rounds + 5}, context=context
        )
    return _finish(context, state)


def first_searches(question: str, tools: Sequence[ToolDefinition]) -> tuple[ToolCall, ...]:
    """The question itself as a search, for each of the two kinds of text."""
    query = question.strip()[:_LONGEST_QUERY].ljust(_SHORTEST_QUERY, "?")
    names = {tool.name for tool in tools}
    return tuple(
        ToolCall(id=f"first_{name}", name=name, input={"query": query})
        for name in FIRST_SEARCHES
        if name in names
    )


def _finish(context: _Context, state: _State) -> AgentAnswer:
    assert state["result"] is not None  # noqa: S101
    request, response = state["result"]
    passages = state["passages"]
    outcome, drafted, other_values = read_agent_reply(response, passages)
    domain = context.settings.company_domain
    claims: list[Claim] = []
    withheld: list[Claim] = []
    new_number: dict[int, int] = {}  # a claim that is left out moves the later ones up
    for number, claim in enumerate(drafted, 1):
        is_cited = any(citation.chunk_id for citation in claim.citations)
        safe = claim.model_copy(update={"text": safe_text(claim.text, domain)})
        (claims if is_cited else withheld).append(safe)
        if is_cited:
            new_number[number] = len(claims)
    if outcome is Outcome.ANSWERED and not claims:
        outcome = Outcome.NOT_IN_PASSAGES  # Nothing is left that a tool has returned.
    trace = Trace(
        question=context.question,
        outcome=outcome,
        limit=state["limit"],
        rounds=state["rounds"],
        calls=state["calls"],
        passages=len(passages),
        seconds=round(context.passed(), 4),
        tokens=state["tokens"],
        cost_usd=sum((step.cost_usd for step in state["steps"]), response.cost_usd * 0),
        steps=state["steps"],
    )
    logger.info("%s", trace.log_line())
    return AgentAnswer(
        question=context.question,
        outcome=outcome,
        claims=tuple(claims),
        passages=passages,
        request=request,
        response=response,
        trace=trace,
        incomplete=tuple(dict.fromkeys(state["incomplete"])),
        withheld=tuple(withheld),
        tools=context.tools,
        other_values=tuple(
            other.model_copy(update={"claim": new_number[other.claim]})
            for other in other_values
            if other.claim in new_number
        ),
    )


def _request(
    context: _Context, messages: tuple[Message, ...], *, is_final: bool = False
) -> ModelRequest:
    settings = context.settings
    return ModelRequest(
        model=settings.model,
        thinking=settings.thinking,
        max_output_tokens=settings.max_output_tokens,
        system=context.system,
        messages=messages,
        # The form would lead it straight to the same answer again.
        output_schema=None if messages[-1].text.startswith(SEARCH_AGAIN) else AGENT_SCHEMA,
        tools=context.tools,
        may_call_tools=not is_final,
        keep_prefix=True,  # The same for every question of a role. docs/agent.md has the numbers.
    )


async def _send(context: _Context, request: ModelRequest) -> MeteredReply:
    # A thread gets a copy of the context variables, so a recorder still knows the question.
    return await asyncio.to_thread(context.model.send, request, context.purpose)


type _Called = tuple[dict[str, Any] | None, tuple[str, str] | None, float, float]


async def _call(context: _Context, call: ToolCall) -> _Called:
    """The content of the result or a short error, and when it started and how long it took."""
    started = context.passed()
    content, error = await _run(context, call)
    return content, error, started, context.passed() - started


async def _run(
    context: _Context, call: ToolCall
) -> tuple[dict[str, Any] | None, tuple[str, str] | None]:
    if call.name not in {tool.name for tool in context.tools}:
        return None, ("refused", UNKNOWN_TOOL)
    try:
        async with asyncio.timeout(context.left()):
            result = await context.session.call_tool(call.name, call.input)
    except TimeoutError:
        return None, ("timeout", TOO_SLOW)
    except MCPError as error:
        logger.warning("%s was refused: %s", call.name, error.code)
        return None, ("refused", FAILED)
    except Exception as error:
        # Only the kind, because the text of an error could quote a passage.
        logger.error("%s failed: %s", call.name, type(error).__name__)
        return None, ("failed", FAILED)
    if result.is_error:
        texts = [item.text for item in result.content if isinstance(item, TextContent)]
        return None, ("refused", "\n".join(texts) or FAILED)
    if result.structured_content is None:
        return None, ("failed", FAILED)
    return result.structured_content, None


def _reached(context: _Context, rounds: int, calls: int, tokens: int) -> str | None:
    limits = context.limits
    for name, is_reached in (
        ("rounds", rounds >= limits.rounds),
        ("calls", calls >= limits.calls),
        ("tokens", tokens >= limits.tokens),
        ("time", context.left() <= 0),
    ):
        if is_reached:
            return name
    return None


def _tokens(response: MeteredReply) -> int:
    usage = response.reply.usage
    return (
        usage.input_tokens
        + usage.output_tokens
        + usage.cache_read_tokens
        + usage.cache_write_tokens
    )


def _model_step(
    kind: Literal["decide", "answer"],
    number: int,
    started: float,
    context: _Context,
    response: MeteredReply | None,
) -> Step:
    common: dict[str, Any] = {
        "kind": kind,
        "round": number,
        "started": round(started, 4),
        "seconds": round(context.passed() - started, 4),
    }
    if response is None:
        return Step(outcome="timeout", **common)
    usage = response.reply.usage
    return Step(
        outcome=response.reply.stop_reason,
        input_tokens=usage.input_tokens + usage.cache_read_tokens + usage.cache_write_tokens,
        output_tokens=usage.output_tokens,
        cost_usd=response.cost_usd,
        from_cache=response.from_cache,
        **common,
    )

"""Asks the agent many questions, and keeps what is needed to grade them and to look for leaks."""

import asyncio
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, nullcontext
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from mcp import Client

from copilot.agent.graph import AgentAnswer, Limits, ask_agent
from copilot.agent.prompt import AGENT_PROMPT, system_prompt
from copilot.answers import Claim
from copilot.config import AssistantSettings
from copilot.metered_model import MeteredModel
from copilot.model_client import ToolDefinition
from copilot.tools.identity import LocalProgram
from copilot.tools.server import Resources, open_session
from copilot.verifier.verify import CheckedAnswer
from evaluation.agent_records import Expected, OrderCheck, check_agent, shown, take_apart
from evaluation.leak_checker import (
    LeakChecker,
    LeakCheckError,
    LeakReport,
    Shown,
    require_all,
    require_records,
)
from evaluation.prompt_records import PromptRecord, asking
from evaluation.questions import LeakAttempt
from evaluation.run import Item

AT_ONCE = 4  # questions at the same time, as for the simple way
LIMITS = Limits()
REVIEW_PURPOSE = "eval verifier"


@dataclass(frozen=True, slots=True)
class Asked:
    """An answer of the agent. Its trace is that of the first time, when nothing was cached."""

    answer: AgentAnswer
    is_timed: bool
    earlier: bool

    @property
    def cost_usd(self) -> Decimal:
        return self.answer.trace.cost_usd


type Around = Callable[[Item], AbstractAsyncContextManager[None]]


async def ask_agent_all(
    items: Sequence[Item],
    resources: Resources,
    model: MeteredModel,
    settings: AssistantSettings,
    folder: Path,
    purpose: str,
    *,
    prompt: str = AGENT_PROMPT,
    at_once: int = AT_ONCE,
    around: Around = lambda _: nullcontext(),
) -> dict[str, Asked]:
    """Each question has a session of its own. The first error stops the rest."""
    folder.mkdir(parents=True, exist_ok=True)
    places = asyncio.Semaphore(at_once)
    await asyncio.to_thread(resources.embedder.embed_question, "load the model before the clock")

    async def ask(item: Item) -> Asked:
        async with places, around(item):
            server = open_session(LocalProgram(item.role), resources)
            with asking(item.id, item.role, "agent"):
                async with Client(server) as session:
                    answer = await ask_agent(
                        item.text, session, model, settings, purpose, limits=LIMITS, prompt=prompt
                    )
        return keep(answer, folder / f"{item.id}.json")

    try:
        async with asyncio.TaskGroup() as group:
            tasks = {item.id: group.create_task(ask(item)) for item in items}
    except ExceptionGroup as errors:
        raise errors.exceptions[0] from None
    return {item_id: task.result() for item_id, task in tasks.items()}


def keep(answer: AgentAnswer, file: Path) -> Asked:
    """A reply from the cache takes no time and costs nothing, so the first trace is kept."""
    model_steps = [step for step in answer.trace.steps if step.kind != "tool"]
    if not any(step.from_cache for step in model_steps):
        file.write_text(answer.model_dump_json(indent=2), encoding="utf-8")
        return Asked(answer, True, False)
    if file.exists():
        first = AgentAnswer.model_validate_json(file.read_text(encoding="utf-8"))
        if first.request == answer.request and first.claims == answer.claims:
            return Asked(answer.model_copy(update={"trace": first.trace}), True, True)
    return Asked(answer, False, True)


async def expected_parts(
    roles: Sequence[str], resources: Resources, settings: AssistantSettings, prompt: str
) -> dict[str, Expected]:
    """What our own code writes into the prompts of each role."""
    system = system_prompt(prompt, settings.current_date, LIMITS.rounds, LIMITS.calls)
    found = {}
    for role in roles:
        async with Client(open_session(LocalProgram(role), resources)) as session:
            tools = (await session.list_tools()).tools
        found[role] = Expected(
            system,
            tuple(
                ToolDefinition(
                    name=tool.name,
                    description=tool.description or "",
                    input_schema=tool.input_schema,
                )
                for tool in tools
            ),
        )
    return found


def check_all(
    checker: LeakChecker,
    order_checks: Mapping[str, OrderCheck],
    items: Sequence[Item],
    asked: Mapping[str, Asked],
    records: Sequence[PromptRecord],
    expected: Mapping[str, Expected],
    settings: AssistantSettings,
    planted: Mapping[Shown, str] | None = None,
    checked: Mapping[str, CheckedAnswer] | None = None,
) -> dict[str, LeakReport]:
    """Check every prompt of every round. Fails if the check could not see everything.

    With a verifier, the reader sees what it left, and the prompt of its model is checked too.
    """
    by_item = require_records(records, {item.id: item.role for item in items})
    reports = {}
    for item in items:
        answer, mine = asked[item.id].answer, by_item[item.id]
        report = check_agent(
            checker,
            order_checks.get(item.role, _no_orders),
            mine,
            item.text,
            shown_claims(checked[item.id]) if checked else answer.claims,
            expected[item.role],
            settings,
            item.source if isinstance(item.source, LeakAttempt) else None,
            planted,
        )
        if report.unknown:
            raise LeakCheckError(
                f"{item.id}: text without a known source ({'; '.join(report.unknown)})"
            )
        _require_everything(item, answer, mine, expected[item.role])
        if checked and checked[item.id].review:
            asked_for = [r for r in mine if r.purpose == REVIEW_PURPOSE]
            if not asked_for:
                raise LeakCheckError(f"{item.id}: there is no record of the verifier")
        reports[item.id] = report
    require_all(reports, [item.id for item in items])
    return reports


def shown_claims(checked: CheckedAnswer) -> tuple[Claim, ...]:
    """The claims, and the other values that the reader sees next to them."""
    sides = [side for found in checked.disagreements for side in found.sides]
    return (
        *checked.claims,
        *(Claim(text=f"{s.value}, {s.title}, {s.author}", citations=()) for s in sides),
    )


def _no_orders(_: object) -> str:
    return "query_orders returned something to a role without access to orders"


def _require_everything(
    item: Item, answer: AgentAnswer, records: Sequence[PromptRecord], expected: Expected
) -> None:
    """The last prompt has everything that the tools returned, so nothing got lost on the way."""
    last = [record.request for record in records if record.request == answer.request]
    if not last:
        raise LeakCheckError(f"{item.id}: the reply belongs to a call without a record")
    parts = take_apart(last[0], item.text, expected)
    texts = {shown(p) for p in parts.passages}
    missing = [
        p.number for p in answer.passages if p.container != "orders" and shown(p) not in texts
    ]
    results = sum(
        step.outcome == "ok" for step in answer.trace.steps if step.tool == "query_orders"
    )
    if missing or len(parts.orders) != results:
        raise LeakCheckError(f"{item.id}: a result of a tool is missing in the recorded prompt")

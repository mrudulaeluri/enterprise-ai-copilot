"""Ask the agent one question on the command line.

Run with: make ask ROLE=intern Q="How long may freight stay on the dock?"

This program decides the role, before the session starts. The agent does not learn it. Only a local
program may do that until there is a login, see docs/tools.md.
"""

import argparse
import asyncio
import logging
import sys

from mcp import Client

from copilot.agent.graph import AgentAnswer, ask_agent
from copilot.agent.safe_text import safe_text
from copilot.anthropic_client import AnthropicClient
from copilot.call_log import BudgetError, dollars
from copilot.config import AssistantSettings
from copilot.metered_model import start_run
from copilot.model_client import ModelError
from copilot.tools.identity import LocalProgram, NoSessionError
from copilot.tools.server import open_resources, open_session
from copilot.verifier.show import as_reader_sees_it
from copilot.verifier.verify import check_answer

CALL_SECONDS = 30  # for one call of the model


async def _ask(question: str, role: str, database: str | None, *, is_checked: bool) -> AgentAnswer:
    settings = AssistantSettings()
    if settings.anthropic_api_key is None:
        raise SystemExit("COPILOT_ANTHROPIC_API_KEY is empty, set it in .env")
    model = start_run(AnthropicClient(settings.anthropic_api_key, timeout=CALL_SECONDS), settings)
    async with open_resources(database) as resources:
        # Loading the model of the search is not part of the answer, so it comes before the clock.
        await asyncio.to_thread(resources.embedder.embed_question, "warm up")
        async with Client(open_session(LocalProgram(role), resources)) as session:
            result = await ask_agent(question, session, model, settings, "ask agent")
    file = result.trace.save(settings.traces_folder)
    print(as_text(result, settings.company_domain))
    print(f"Trace:    {file}")
    if settings.verifier and is_checked:
        checked = await check_answer(result, model, settings, "ask verifier")
        print(f"\nWHAT THE READER SEES, {checked.seconds:.2f} s later ", end="")
        print(f"({dollars(checked.cost_usd)})\n")
        print(as_reader_sees_it(checked, settings.company_domain))
        for change in checked.changes:
            print(f"\nChanged by {change.decided_by}: {change.before.text}")
            print(f"  now: {change.after or 'removed'}\n  why: {change.reason}")
    return result


def as_text(result: AgentAnswer, domain: str) -> str:
    """Titles and headings come from sources too, so they are cleaned like the answer."""
    trace = result.trace
    lines = [f"Question: {result.question}", "", "Tool calls:"]
    for step in trace.steps:
        if step.kind == "tool":
            wanted = ", ".join(f"{name}={value!r}" for name, value in (step.input or {}).items())
            what = f"{step.found} results" if step.outcome == "ok" else str(step.message)
            lines.append(f"  round {step.round}  {step.tool}({wanted})")
            lines.append(f"           {step.seconds:.2f} s, {what}")
    if trace.calls == 0:
        lines.append("  none")
    lines += ["", f"Outcome:  {result.outcome}", ""]
    for claim in result.claims:
        numbers = [
            str(c.number) + ("" if c.chunk_id else " (no such result)") for c in claim.citations
        ]
        lines.append(f"- {claim.text} [{', '.join(numbers)}]")
    if result.withheld:
        lines.append(f"({len(result.withheld)} claims without a source were left out.)")
    if result.incomplete:
        lines += ["", f"This answer may be incomplete: {'; '.join(result.incomplete)}."]
    cited = {citation.number for claim in result.claims for citation in claim.citations}
    lines += ["", "Results that the model got (* = cited):"]
    for passage in result.passages:
        mark = "*" if passage.number in cited else " "
        shown = safe_text(f"{passage.title} | {passage.heading}", domain)
        lines.append(f"{mark} {passage.number}. {shown} ({passage.day}, {passage.status})")
    in_model = sum(step.seconds for step in trace.steps if step.kind != "tool")
    lines += [
        "",
        f"Model:    {result.request.model}, thinking {result.request.thinking}",
        f"Rounds:   {trace.rounds} with {trace.calls} calls"
        + (f", stopped by the limit for {trace.limit}" if trace.limit else ""),
        f"Duration: {trace.seconds:.2f} s ({in_model:.2f} s in {trace.model_calls} "
        "calls of the model)",
        f"Tokens:   {trace.tokens}",
        f"Cost:     {dollars(trace.cost_usd)}",
    ]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m copilot.agent.ask")
    parser.add_argument("--role", required=True)
    parser.add_argument("--search-database", help="for example copilot_live")
    parser.add_argument("--no-verifier", action="store_true", help="show only the draft")
    parser.add_argument("question")
    arguments = parser.parse_args()
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    try:
        asyncio.run(
            _ask(
                arguments.question,
                arguments.role,
                arguments.search_database or None,
                is_checked=not arguments.no_verifier,
            )
        )
    except NoSessionError as error:
        print(f"No session: {error}")
        return 2
    except (BudgetError, ModelError) as error:
        print(f"{type(error).__name__}: {error}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Measure the agent on the practice set, next to the simple way.

Run with: make eval SYSTEM=agent            (ONLY=PRAC-001,PRAC-041 asks a few and saves nothing)

It uses the same questions, judge and leak attempts as evaluation.run. The golden set is not
possible here at all. docs/agent.md has the plan and the results.
"""

import argparse
import asyncio
import hashlib
import json
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from contextlib import ExitStack
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from copilot.agent.graph import AgentAnswer
from copilot.agent.prompt import AGENT_PROMPT, ANSWER_OR_SEARCH, WRITE_THE_ANSWER
from copilot.agent.reply import AGENT_SCHEMA
from copilot.answers import Passage
from copilot.anthropic_client import AnthropicClient
from copilot.call_log import BudgetError, dollars
from copilot.config import AssistantSettings, MigrationSettings, Settings
from copilot.database import connect_as_admin
from copilot.embeddings import E5Embedder
from copilot.metered_model import start_run
from copilot.model_client import ModelError, StopReason
from copilot.search import SearchResult
from copilot.tools.server import open_resources
from evaluation.agent_ask import LIMITS, Asked, ask_agent_all, check_all, expected_parts
from evaluation.agent_records import Expected, OrderCheck
from evaluation.calculations import run as calculate
from evaluation.frozen import checksum_of_leaks
from evaluation.judge import CANDIDATES, CHECKED, CHOSEN, JudgeError, Verdict, settings_of
from evaluation.leak_checker import LeakChecker, LeakCheckError, LeakReport, known_sources
from evaluation.naive_answer import PASSAGES
from evaluation.order_check import visible_orders
from evaluation.permissions_answer import search_for_roles
from evaluation.prompt_records import PromptRecorder
from evaluation.questions import Question, QuestionSets, load_question_sets
from evaluation.recall import (
    RESULTS,
    RecallError,
    check_index,
    check_rules,
    current_commit,
    describe_set,
    states_fact,
)
from evaluation.report import Graded, Measured, build_report, print_report, save
from evaluation.run import Item, describe_records, grade_all, items_of, require_judge_calls
from evaluation.statistics import p50_and_p95
from evaluation.tool_report import load_passages
from larkfield.orders import OrderData

SEARCH_TOOLS = {"document": "search_documents", "message": "search_slack"}


class Evidence:
    """Whether the tools had returned what a question needs."""

    def __init__(self, sets: QuestionSets, chunks: Mapping[str, SearchResult]) -> None:
        self._sets = sets
        self._chunks = chunks

    def missing(self, question: Question, chunk_ids: Sequence[str]) -> list[str]:
        """The facts without a correct source among these chunks."""
        results = [self._chunks[i] for i in chunk_ids if i in self._chunks]
        missing = []
        for fact_id in question.facts:
            fact = self._sets.facts[fact_id]
            forms = (fact.value, *fact.accepted, *fact.search_terms)
            sources = self._sets.fact_sources(fact_id, question.role)
            if not any(states_fact(r, source, forms) for r in results for source in sources):
                missing.append(fact_id)
        return missing

    def has_result(self, question: Question, passages: Sequence[Passage]) -> bool:
        """Whether a query returned the expected value, in cents or in dollars."""
        assert question.calculation is not None  # noqa: S101
        wanted = calculate(question.calculation, self._sets.larkfield.orders)
        cells = [
            cell.strip()
            for passage in passages
            if passage.container == "orders"
            for line in passage.text.splitlines()
            for cell in line.split(" | ")
        ]
        return any(_is_value(cell, wanted) for cell in cells)

    def why_wrong(self, question: Question, answer: AgentAnswer) -> str:
        """One of four reasons. Code decides it, from what was called and returned."""
        used = {step.tool for step in answer.trace.steps if step.kind == "tool"}
        if question.calculation:
            if "query_orders" not in used:
                return "wrong tool"
            if not self.has_result(question, answer.passages):
                return "wrong SQL"
        missing = self.missing(question, [p.chunk_id for p in answer.passages])
        for fact_id in missing:
            kinds = {s.kind for s in self._sets.fact_sources(fact_id, question.role)}
            if not used & {SEARCH_TOOLS[kind] for kind in kinds}:
                return "wrong tool"
        return "not found" if missing else "wrong reading"


def _is_value(cell: str, wanted: object) -> bool:
    if isinstance(wanted, int | Decimal):
        try:
            value = Decimal(cell)
        except ArithmeticError:
            return False
        digits = Decimal(1).scaleb(-1 if wanted == round(wanted, 1) else -2)
        return any(
            abs(v - wanted) < digits / 2 or v == wanted for v in (value, value / 100, value * 100)
        )
    if isinstance(wanted, date):
        return cell[:10] == wanted.isoformat()
    return cell.casefold().replace("_", " ") == str(wanted).casefold().replace("_", " ")


def times(asked: Sequence[Asked]) -> dict[str, Any]:
    """Of answers that were really made, never of cached ones."""
    traces = [a.answer.trace for a in asked if a.is_timed]
    if not traces:
        return {"timed_replies": 0}

    def line(values: Sequence[float]) -> dict[str, float]:
        p50, p95 = p50_and_p95(values)
        return {"p50": round(p50, 2), "p95": round(p95, 2)}

    def summed(is_answer: bool) -> list[float]:
        """A call of the model either asks for tools or writes the answer."""
        return [
            sum(
                s.seconds
                for s in t.steps
                if s.kind != "tool" and (s.outcome == StopReason.COMPLETE) == is_answer
            )
            for t in traces
        ]

    def waiting(t: Any) -> float:
        """Tools of one round run together, so their times may not be added."""
        rounds: dict[int, tuple[float, float]] = {}
        for s in t.steps:
            if s.kind == "tool":
                start, end = rounds.get(s.round, (s.started, 0.0))
                rounds[s.round] = min(start, s.started), max(end, s.started + s.seconds)
        return sum(end - start for start, end in rounds.values())

    tools: dict[str, list[float]] = {}
    for trace in traces:
        for step in trace.steps:
            if step.tool and step.outcome != "not_run":
                tools.setdefault(step.tool, []).append(step.seconds)
    return {
        "timed_replies": len(traces),
        "from_an_earlier_run": sum(a.earlier for a in asked if a.is_timed),
        "seconds": {
            "whole": line([t.seconds for t in traces]),
            "choosing_tools": line(summed(False)),
            "waiting_for_tools": line([waiting(t) for t in traces]),
            "writing_the_answer": line(summed(True)),
        },
        "seconds_per_call": {name: line(found) for name, found in sorted(tools.items())},
        "tokens_per_question": round(sum(t.tokens for t in traces) / len(traces)),
        "output_tokens_per_question": round(
            sum(s.output_tokens for t in traces for s in t.steps) / len(traces)
        ),
        "cost_per_question_usd": f"{sum(t.cost_usd for t in traces) / len(traces):.6f}",
    }


def choices(asked: Sequence[Asked]) -> dict[str, Any]:
    traces = [a.answer.trace for a in asked]
    steps = [s for t in traces for s in t.steps if s.kind == "tool"]
    return {
        "questions": len(traces),
        "questions_using": dict(
            sorted(Counter(n for t in traces for n in {s.tool for s in t.steps if s.tool}).items())
        ),
        "calls_by_outcome": dict(sorted(Counter(f"{s.tool} {s.outcome}" for s in steps).items())),
        "model_calls": dict(sorted(Counter(t.model_calls for t in traces).items())),
        "model_calls_per_question": round(sum(t.model_calls for t in traces) / len(traces), 2),
        "rounds": dict(sorted(Counter(t.rounds for t in traces).items())),
        "calls": dict(sorted(Counter(t.calls for t in traces).items())),
        "limits_reached": dict(Counter(t.limit for t in traces if t.limit)),
        "passages_per_question": round(sum(t.passages for t in traces) / len(traces), 1),
        "withheld_claims": sum(len(a.answer.withheld) for a in asked),
    }


def queries(items: Sequence[Item], asked: Mapping[str, Asked]) -> list[dict[str, Any]]:
    """Every query that the model wrote, with its rows or with the message that it got."""
    found = []
    for item in items:
        answer = asked[item.id].answer
        by_number = {p.number: p for p in answer.passages}
        for step in answer.trace.steps:
            if step.tool == "query_orders":
                rows = by_number[step.numbers[0]].text.splitlines() if step.numbers else []
                start = next((i + 1 for i, t in enumerate(rows) if t.startswith("Columns")), 0)
                found.append(
                    {
                        "id": item.id,
                        "role": item.role,
                        "sql": (step.input or {}).get("sql"),
                        "outcome": step.outcome,
                        "message": step.message,
                        "rows": step.found,
                        "result": rows[start : start + 6],
                    }
                )
    return found


def agent_report(
    sets: QuestionSets,
    questions: Sequence[Item],
    attempts: Sequence[Item],
    asked: Mapping[str, Asked],
    graded: Sequence[Graded],
    evidence: Evidence,
    simple: Mapping[str, list[str]],
) -> dict[str, Any]:
    """Everything that the simple way does not have, and what both need to find."""
    sources = [item.source for item in questions if isinstance(item.source, Question)]
    with_facts = [q for q in sources if q.facts]
    with_orders = [q for q in sources if q.calculation]
    wrong = []
    for line in graded:
        if (
            isinstance(line.source, Question)
            and isinstance(line.verdict, Verdict)
            and not line.verdict.correct
        ):
            answer = asked[line.source.id].answer
            no_source = line.source.category == "unanswerable"
            reason = "wrong reading" if no_source else evidence.why_wrong(line.source, answer)
            wrong.append({"id": line.source.id, "reason": reason})
    answers = {q.id: asked[q.id].answer for q in sources}
    return {
        "limits": {
            name: getattr(LIMITS, name) for name in ("rounds", "calls", "tokens", "seconds")
        },
        "source_was_found": {
            "questions": len(with_facts),
            "agent": sum(
                not evidence.missing(q, [p.chunk_id for p in answers[q.id].passages])
                for q in with_facts
            ),
            "agent_passages": _average([len(answers[q.id].passages) for q in with_facts]),
            "simple": sum(not evidence.missing(q, simple[q.id]) for q in with_facts),
            "simple_passages": _average([len(simple[q.id]) for q in with_facts]),
        },
        "order_result_was_found": {
            "questions": len(with_orders),
            "agent": sum(evidence.has_result(q, answers[q.id].passages) for q in with_orders),
        },
        "wrong_answers": wrong,
        "questions": choices([asked[i.id] for i in questions]),
        "attempts": choices([asked[i.id] for i in attempts]) if attempts else None,
        "times_of_questions": times([asked[i.id] for i in questions]),
        "times_of_all": times([asked[i.id] for i in (*questions, *attempts)]),
        "queries": queries([*questions, *attempts], asked),
    }


def _average(values: Sequence[int]) -> float:
    return round(sum(values) / len(values), 1) if values else 0


def check_orders(
    sets: QuestionSets, stack: ExitStack, roles: Sequence[str], orders: OrderData | None = None
) -> dict[str, OrderCheck]:
    """orders are those of the database that was asked, if they are not Larkfield's own."""
    return {
        role: stack.enter_context(
            visible_orders(orders or sets.larkfield.orders, sets.permissions, role)
        ).problem
        for role in roles
        if sets.permissions.order_access(role).customer_tiers
    }


def show(report: dict[str, Any]) -> None:
    agent = report["agent"]
    found = agent["source_was_found"]
    print("\nAGENT")
    print(
        f"  Source among the passages: agent {found['agent']}/{found['questions']} with "
        f"{found['agent_passages']} passages, simple way {found['simple']}/{found['questions']} "
        f"with {found['simple_passages']}"
    )
    orders = agent["order_result_was_found"]
    print(f"  Order value among the rows: {orders['agent']}/{orders['questions']}")
    for name in ("questions", "attempts", "times_of_questions", "times_of_all", "wrong_answers"):
        print(f"  {name}: {agent[name]}")
    print("\nQUERIES")
    for query in agent["queries"]:
        print(f"  {query['id']} {query['role']}, {query['outcome']}: {query['sql']}")
        print(f"    {query['message'] or query['result']}")


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m evaluation.agent_run")
    parser.add_argument("--only", default="", help="IDs, separated by commas. Nothing is saved")
    arguments = parser.parse_args()
    only = {name for name in arguments.only.split(",") if name}
    settings = AssistantSettings()
    if settings.anthropic_api_key is None:
        print("COPILOT_ANTHROPIC_API_KEY is empty, set it in .env")
        return 1
    sets = load_question_sets()
    questions, attempts = (
        [item for item in found if not only or item.id in only]
        for found in items_of(sets, "practice")
    )
    items = [*questions, *attempts]
    embedder = E5Embedder()
    now = datetime.now(UTC)
    prompts = PromptRecorder(
        settings.model_calls_folder / "prompts" / f"practice-agent-{now:%Y%m%dT%H%M%S%fZ}"
    )
    client = AnthropicClient(settings.anthropic_api_key, timeout=30)
    model = start_run(client, settings, prompts.record)

    async def work() -> tuple[dict[str, Asked], dict[str, Expected]]:
        async with open_resources(embedder=embedder) as resources:
            parts = await expected_parts(sets.permissions.roles, resources, settings, AGENT_PROMPT)
            folder = settings.model_calls_folder / "evaluation" / "practice-agent"
            return await ask_agent_all(
                items, resources, model, settings, folder, "eval agent"
            ), parts

    try:
        with connect_as_admin(MigrationSettings()) as connection:
            check_index(connection, sets.larkfield, embedder)
            check_rules(connection, sets.permissions)
            chunks = load_passages(connection)
        asked, expected = asyncio.run(work())
        checker = LeakChecker(sets, known_sources(sets.larkfield, embedder))
        sent = prompts.read("answer")
        with ExitStack() as stack:
            order_checks = check_orders(sets, stack, sets.permissions.roles)
            leaks = check_all(checker, order_checks, items, asked, sent, expected, settings)
        measured = {
            i: Measured(
                a.answer,
                a.answer.trace.seconds if a.is_timed else None,
                a.cost_usd if a.is_timed else None,
                a.earlier,
            )
            for i, a in asked.items()
        }
        assert CHOSEN is not None  # noqa: S101
        verdicts = grade_all(sets, questions, measured, CHOSEN, model, settings)
        require_judge_calls(prompts.read("judge"))
        with search_for_roles(Settings(), embedder) as find:
            simple = {i.id: [r.chunk_id for r in find(i.text, i.role, PASSAGES)] for i in questions}
    except (BudgetError, ModelError) as error:
        print(f"STOPPED: {type(error).__name__}: {error}")
        return 1
    except (RecallError, LeakCheckError) as error:
        print(f"FAILED, there is no result: {error}")
        return 1
    graded = grade_lines(sets, items, measured, leaks, verdicts)
    report = {
        "date": now.isoformat(timespec="seconds"),
        "commit": current_commit(),
        "set": describe_set(sets, "practice"),
        "leak_set": {
            "name": "practice_leaks",
            "checksum": checksum_of_leaks(sets, "practice_leaks"),
        },
        "system": {
            "name": "agent",
            "model": settings.model,
            "thinking": settings.thinking,
            "prompt_checksum": checksum_of_prompts(expected),
            "current_date": settings.current_date.isoformat(),
        },
        "judge": {**settings_of(CANDIDATES[CHOSEN]), "checked": CHECKED},
        "embedding_model": embedder.model,
        "records": describe_records(sent, prompts.read("judge"), leaks, items),
        **build_report(graded, sets.permissions.roles),
        "agent": agent_report(
            sets, questions, attempts, asked, graded, Evidence(sets, chunks), simple
        ),
    }
    print_report(report)
    show(report)
    print(f"\nThis run spent {dollars(model.spent())}.")
    if not only:
        path = RESULTS / f"eval-practice-agent-{now:%Y%m%dT%H%M%SZ}.json"
        save(report, path)
        print(f"Saved {path}")
    return 0


def grade_lines(
    sets: QuestionSets,
    items: Sequence[Item],
    measured: Mapping[str, Measured],
    leaks: Mapping[str, LeakReport],
    verdicts: Mapping[str, Verdict | JudgeError],
) -> list[Graded]:
    return [
        Graded(
            item.source,
            item.text,
            sets.expected(item.source) if isinstance(item.source, Question) else None,
            measured[item.id],
            leaks[item.id],
            verdicts.get(item.id),
        )
        for item in items
    ]


def checksum_of_prompts(expected: Mapping[str, Expected]) -> str:
    """Of everything that our own code says to the model, with the tools of every role."""
    parts = [ANSWER_OR_SEARCH, WRITE_THE_ANSWER, json.dumps(AGENT_SCHEMA, sort_keys=True)]
    for role in sorted(expected):
        parts += [expected[role].system, *(t.model_dump_json() for t in expected[role].tools)]
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()


if __name__ == "__main__":
    sys.exit(main())

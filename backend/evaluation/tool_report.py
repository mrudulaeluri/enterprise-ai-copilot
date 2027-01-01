"""Measure the tools of the agent without a language model.

Run with: python -m evaluation.tool_report

An agent will choose the tool itself. Here each question gets the right one, which its sources tell.
So this shows what the tools can do and not what an agent will make of them. It uses the practice
questions and the search questions, which are all for tuning now, and never the golden set.

Questions with two sources count for both search tools together. So they get up to 10 passages,
twice as many as the others, and their numbers are not comparable with a search over everything.
"""

import asyncio
import json
import sys
import time
from collections import defaultdict
from contextlib import AsyncExitStack
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from mcp import Client

from copilot.config import MigrationSettings, Settings
from copilot.database import connect_as_admin
from copilot.embeddings import E5Embedder, Embedder
from copilot.search import SearchResult
from copilot.tools.identity import LocalProgram
from copilot.tools.server import open_resources, open_session
from evaluation.calculations import run
from evaluation.permissions_answer import search_for_roles
from evaluation.questions import Question, QuestionSets, load_question_sets
from evaluation.recall import (
    RESULTS,
    Outcome,
    RecallError,
    check_index,
    check_rules,
    counted_questions,
    current_commit,
    describe_set,
    measure,
    percentiles,
)

SETS = ("practice", "search")
K = 5
ROUNDS = 3
DOCUMENTS, SLACK, ORDERS = "search_documents", "search_slack", "query_orders"

type Key = tuple[str, str, str]  # tool, role and input


class Tools:
    """One session for each role. It counts the time of every call, with the protocol."""

    def __init__(self, sessions: dict[str, Client]) -> None:
        self._sessions = sessions
        self.seconds: dict[str, list[float]] = defaultdict(list)

    async def call(self, tool: str, role: str, arguments: dict[str, Any]) -> dict[str, Any]:
        started = time.perf_counter()
        result = await self._sessions[role].call_tool(tool, arguments)
        self.seconds[tool].append(time.perf_counter() - started)
        if result.is_error or result.structured_content is None:
            raise RecallError(f"{tool} failed for {role}: {result.content}")
        if result.structured_content["note"]:
            raise RecallError(f"{tool} left something out: {result.structured_content['note']}")
        content: dict[str, Any] = result.structured_content
        return content


def right_tools(sets: QuestionSets, question: Question) -> set[str]:
    """The tools with a source for each fact. Documents go first if a fact is in both."""
    tools = set()
    for fact in question.facts:
        kinds = {source.kind for source in sets.fact_sources(fact, question.role)}
        tools.add(SLACK if kinds == {"message"} else DOCUMENTS)
    return tools if question.category != "two_sources" else {DOCUMENTS, SLACK}


def scores(
    sets: QuestionSets,
    name: str,
    found: dict[Key, list[SearchResult]],
    everything: list[Outcome],
) -> dict[str, Any]:
    by_tool = {
        tool: measure(sets, name, lambda q, role, _, tool=tool: found[tool, role, q])  # type: ignore[misc]
        for tool in (DOCUMENTS, SLACK)
    }
    groups: dict[str, list[tuple[bool, bool]]] = defaultdict(list)
    misses = []
    for documents, slack, old in zip(*by_tool.values(), everything, strict=True):
        question = old.question
        tools = right_tools(sets, question)
        used = [o for t, o in ((DOCUMENTS, documents), (SLACK, slack)) if t in tools]
        is_found = all(any(o.ranks[fact] is not None for o in used) for fact in question.facts)
        for group in (question.category, "all"):
            groups[group].append((is_found, old.found_within(K)))
        if not is_found:
            misses.append({"question_id": question.id, "tools": sorted(tools)})
    return {
        "set": describe_set(sets, name),
        f"recall@{K}": {
            group: {
                "questions": len(pairs),
                "right_tool": round(sum(tool for tool, _ in pairs) / len(pairs), 4),
                "search_over_everything": round(sum(old for _, old in pairs) / len(pairs), 4),
            }
            for group, pairs in sorted(groups.items())
        },
        "misses": misses,
    }


async def ask_tools(
    sets: QuestionSets, embedder: Embedder
) -> tuple[dict[Key, list[str]], list[dict[str, Any]], dict[str, Any]]:
    """The IDs that the search tools find, the order questions, and the times."""
    questions = [q for name in SETS for q in counted_questions(sets, name)]
    orders = [q for q in sets.questions["practice"] if q.category == "orders"]
    found: dict[Key, list[str]] = {}
    async with open_resources(embedder=embedder) as resources, AsyncExitStack() as stack:
        sessions = {
            role: await stack.enter_async_context(
                Client(open_session(LocalProgram(role), resources))
            )
            for role in sets.permissions.roles
        }
        tools = Tools(sessions)
        for tool in (DOCUMENTS, SLACK):
            for q in questions:
                answer = await tools.call(tool, q.role, {"query": q.question, "limit": K})
                found[tool, q.role, q.question] = [r["id"] for r in answer["results"]]

        checked = []
        for q in orders:
            if q.sql is None or q.calculation is None:
                raise RecallError(f"{q.id} has no query")
            answer = await tools.call(ORDERS, q.role, {"sql": q.sql})
            expected = run(q.calculation, sets.larkfield.orders)
            checked.append(
                {
                    "question_id": q.id,
                    "role": q.role,
                    "expected": str(expected),
                    "rows": answer["rows"],
                    "is_right": is_same(answer["rows"], expected),
                }
            )

        tools.seconds.clear()  # The first calls also warm up the model and the connections.
        practice = counted_questions(sets, "practice")
        for _ in range(ROUNDS):
            for tool in (DOCUMENTS, SLACK):
                for q in practice:
                    await tools.call(tool, q.role, {"query": q.question, "limit": K})
            for _ in range(5):
                for q in orders:
                    await tools.call(ORDERS, q.role, {"sql": q.sql})
        times = {t: {"calls": len(s), **percentiles(s)} for t, s in tools.seconds.items()}
    return found, checked, times


def is_same(rows: list[list[Any]], expected: object) -> bool:
    if len(rows) != 1 or len(rows[0]) != 1:
        return False
    value = str(rows[0][0])
    if isinstance(expected, int | Decimal):
        return Decimal(value) == expected
    # A time comes as text that starts with the day.
    return value[:10] == expected.isoformat() if isinstance(expected, date) else value == expected


def main() -> int:
    sets = load_question_sets()
    embedder = E5Embedder()
    try:
        with connect_as_admin(MigrationSettings()) as connection:
            check_index(connection, sets.larkfield, embedder)
            check_rules(connection, sets.permissions)
        with search_for_roles(Settings(), embedder) as find:
            everything = {
                name: measure(sets, name, lambda q, role, _: find(q, role, K)) for name in SETS
            }
        ids, orders, times = asyncio.run(ask_tools(sets, embedder))
        with connect_as_admin(MigrationSettings()) as connection:
            passages = load_passages(connection)
        found = {key: [passages[i] for i in chunk_ids] for key, chunk_ids in ids.items()}
        now = datetime.now(UTC)
        report = {
            "date": now.isoformat(timespec="seconds"),
            "commit": current_commit(),
            "model": embedder.model,
            "sets": {name: scores(sets, name, found, everything[name]) for name in SETS},
            "orders": orders,
            "milliseconds_per_call": times,
        }
    except RecallError as error:
        print(f"REFUSED: {error}")
        return 1
    show(report)
    path = RESULTS / f"tools-{now:%Y%m%dT%H%M%SZ}.json"
    path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"\nSaved {path}")
    return 0 if all(order["is_right"] for order in orders) else 1


def load_passages(connection: Any) -> dict[str, SearchResult]:
    """The tools return less than the check of a fact needs, for example no time of a message."""
    rows = connection.execute(
        """
        SELECT c.id, d.external_id, d.kind, d.title, d.container, d.authors, d.status,
               d.updated_at, c.heading, c.text, c.message_timestamps, 0.0
        FROM kb.chunks c JOIN kb.documents d ON d.external_id = c.document_id
        """
    ).fetchall()
    return {row[0]: SearchResult(*row) for row in rows}


def show(report: dict[str, Any]) -> None:
    for name, result in report["sets"].items():
        print(f"{name}, recall@{K}\n{'':<14}{'questions':>10}{'right tool':>12}{'everything':>12}")
        for group, row in result[f"recall@{K}"].items():
            print(
                f"{group:<14}{row['questions']:>10}{row['right_tool']:>12.3f}"
                f"{row['search_over_everything']:>12.3f}"
            )
        print("missed: " + (", ".join(m["question_id"] for m in result["misses"]) or "none") + "\n")
    for order in report["orders"]:
        state = "right" if order["is_right"] else f"WRONG, expected {order['expected']}"
        print(f"{order['question_id']} {order['role']:<8} {order['rows']} {state}")
    print()
    for tool, row in report["milliseconds_per_call"].items():
        print(f"{tool:<17}{row['calls']:>5} calls: p50 {row['p50']} ms, p95 {row['p95']} ms")


if __name__ == "__main__":
    sys.exit(main())

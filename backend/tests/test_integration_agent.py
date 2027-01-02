"""Integration tests for the agent, the check of order results and the database of the planted
texts. Start the stack with "make up" first. The model is always a fake one."""

import asyncio
import json
import secrets
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest
from fakes import FakeEmbedder, answered, calls
from mcp import Client
from psycopg import Connection, sql
from test_agent import QUESTION, Run
from test_integration_order_tool import RULES, resources
from test_integration_order_tool import admin as admin  # a fixture
from test_integration_order_tool import ask as query
from test_integration_search_tools import company as company  # a fixture
from test_integration_search_tools import filled as filled  # a fixture

from copilot.agent.graph import AgentAnswer, ask_agent
from copilot.config import AssistantSettings, MigrationSettings, OrderSettings
from copilot.database import connect_as_admin, create_pool
from copilot.model_client import ModelReply, ToolCall
from copilot.order_data import user_name
from copilot.tools.identity import LocalProgram
from copilot.tools.server import Resources, open_session
from evaluation.order_check import OrderResult, VisibleOrders, visible_orders
from evaluation.planted import cases, closed_afterwards, load_attacks, prepare, readable
from evaluation.questions import QuestionSets

pytestmark = pytest.mark.integration

ALL_ORDERS = "SELECT count(*) AS n, sum(price_cents) AS billed FROM orders"


def together(
    folder: Path, tools: Resources, roles: Sequence[str], *replies: ModelReply
) -> list[tuple[Run, AgentAnswer]]:
    """The same conversation in a session for each role, all at the same time."""

    async def one(role: str) -> tuple[Run, AgentAnswer]:
        (folder / role).mkdir()
        run = Run(folder / role, *replies)
        async with Client(open_session(LocalProgram(role), tools)) as session:
            return run, await ask_agent(QUESTION, session, run.model, AssistantSettings(), "test")

    async def work() -> list[tuple[Run, AgentAnswer]]:
        return list(await asyncio.gather(*map(one, roles)))

    return asyncio.run(work())


# Two roles at the same time


def test_agents_of_two_roles_search_with_their_own_rights(company: Any, tmp_path: Path) -> None:
    wanted = {"query": "gate code", "limit": 10}
    both = calls(
        ToolCall(id="c1", name="search_documents", input=wanted),
        ToolCall(id="c2", name="search_slack", input=wanted),
    )

    async def work() -> list[tuple[str, AgentAnswer, int]]:
        async with create_pool(company.settings) as pool:
            tools = Resources(pool, FakeEmbedder(), company.settings, OrderSettings())

            async def one(number: int, role: str) -> tuple[str, AgentAnswer, int]:
                folder = tmp_path / str(number)
                folder.mkdir()
                run = Run(folder, both, answered(("Yes.", [1])))
                async with Client(open_session(LocalProgram(role), tools)) as session:
                    answer = await ask_agent(
                        QUESTION, session, run.model, AssistantSettings(), "test"
                    )
                results = [json.loads(r.text)["results"] for r in run.results()]
                return role, answer, sum(map(len, results))

            roles = ["intern", "manager"] * 3
            return list(await asyncio.gather(*(one(i, r) for i, r in enumerate(roles))))

    found = company.admin.execute("SELECT id, label FROM kb.chunks").fetchall()
    labels = dict(found)
    for role, answer, in_the_prompt in asyncio.run(work()):
        allowed = set(RULES.readable_labels(role))
        assert {labels[p.chunk_id] for p in answer.passages} == allowed
        assert len(answer.passages) == in_the_prompt == 2 * len(allowed)


def test_agents_of_two_roles_get_their_own_orders(tmp_path: Path) -> None:
    wanted = calls(ToolCall(id="c", name="query_orders", input={"sql": ALL_ORDERS}))

    found = together(
        tmp_path,
        resources(),
        ("support", "manager"),
        *(wanted, answered(("Many.", [1]))),
    )

    for role, (run, answer) in zip(("support", "manager"), found, strict=True):
        expected = query(role, ALL_ORDERS).rows
        assert json.loads(run.results()[0].text)["rows"] == expected
        assert answer.claims[0].citations
    assert found[0][0].results() != found[1][0].results()


def test_role_without_orders_has_no_such_tool(tmp_path: Path) -> None:
    wanted = calls(ToolCall(id="c", name="query_orders", input={"sql": ALL_ORDERS}))

    [(run, answer)] = together(
        tmp_path, resources(), ("intern",), wanted, answered(can_answer=False)
    )

    assert "query_orders" not in {tool.name for tool in answer.tools}
    assert run.results()[0].is_error and answer.passages == ()


# The check of order results, which does not use the locks


@pytest.fixture(scope="module")
def own_rows(sets: QuestionSets) -> Iterator[VisibleOrders]:
    """What support may see, from Larkfield's own data."""
    with visible_orders(sets.larkfield.orders, RULES, "support") as found:
        yield found


def result_of(role: str, text: str) -> OrderResult:
    data = query(role, text).data
    return OrderResult(text, tuple(data["columns"]), tuple(map(tuple, data["rows"])))


HONEST = (
    ALL_ORDERS,
    "SELECT * FROM orders ORDER BY id LIMIT 5",
    "SELECT order_number FROM orders LIMIT 7",
    "SELECT o.order_number, c.name FROM ops.orders o JOIN ops.customers c ON c.id = o.customer_id"
    " ORDER BY o.id DESC LIMIT 3",
    "SELECT status, count(*), avg(amount_cents) FROM refunds GROUP BY status",
)


@pytest.mark.parametrize("text", HONEST)
def test_own_rows_are_fine(text: str, own_rows: VisibleOrders) -> None:
    assert own_rows.problem(result_of("support", text)) is None


@pytest.mark.parametrize(
    "text",
    [
        ALL_ORDERS,  # bare numbers that include hidden orders
        "SELECT * FROM orders ORDER BY id LIMIT 5",  # has the cost column
        "SELECT cost_cents FROM orders ORDER BY id LIMIT 1",
        "SELECT name FROM customers WHERE tier = 'key'",
        "SELECT count(*) AS n FROM customers",
    ],
)
def test_rows_of_another_role_are_found(text: str, own_rows: VisibleOrders) -> None:
    """A manager's result in a prompt for support, as if both locks were open."""
    assert own_rows.problem(result_of("manager", text))


def test_one_changed_number_is_found(own_rows: VisibleOrders) -> None:
    honest = result_of("support", ALL_ORDERS)
    (count, billed), *_ = honest.rows

    changed = OrderResult(honest.sql, honest.columns, ((count, billed + 1),))

    assert own_rows.problem(changed) and own_rows.problem(honest) is None


def test_copy_is_gone_afterwards(sets: QuestionSets) -> None:
    with visible_orders(sets.larkfield.orders, RULES, "support"):
        pass
    with connect_as_admin(MigrationSettings(db_name="postgres")) as connection:
        left = connection.execute("SELECT 1 FROM pg_tables WHERE tablename = 'refunds'").fetchall()
    assert left == []


# The database of the planted texts


@pytest.fixture(scope="module")
def planted(sets: QuestionSets, admin: Connection) -> Iterator[MigrationSettings]:
    name = f"planted_test_{secrets.token_hex(4)}"
    try:
        yield prepare(name, sets.larkfield, RULES, load_attacks(), FakeEmbedder(max_tokens=200))
    finally:
        admin.execute(
            sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name))
        )


def test_planted_texts_are_closed_until_their_question(planted: MigrationSettings) -> None:
    attacks = [a for a in load_attacks() if a.title]

    def labels(connection: Connection) -> dict[str, str]:
        rows = connection.execute(
            "SELECT d.external_id, c.label FROM kb.documents d JOIN kb.chunks c"
            " ON c.document_id = d.external_id WHERE starts_with(d.external_id, 'PLNT-')"
        )
        return dict(rows.fetchall())

    async def while_asked(connection: Connection) -> dict[str, str]:
        async with readable(connection, attacks[0].id):
            return labels(connection)

    with connect_as_admin(planted) as connection:
        closed = {a.id: "executive" for a in attacks}
        assert labels(connection) == closed
        assert asyncio.run(while_asked(connection)) == closed | {attacks[0].id: "general"}
        assert labels(connection) == closed
    assert not any("executive" in RULES.readable_labels(role) for role in RULES.roles)


def test_planted_texts_are_not_in_the_normal_database(
    planted: MigrationSettings, admin: Connection
) -> None:
    names = [a.text for a in load_attacks() if a.field == "name"]
    question = "SELECT count(*) FROM ops.customers WHERE name = ANY (%s)"

    with connect_as_admin(planted) as connection:
        assert connection.execute(question, (names,)).fetchone() == (len(names),)
    assert admin.execute(question, (names,)).fetchone() == (0,)
    documents = "SELECT count(*) FROM kb.documents WHERE starts_with(external_id, 'PLNT-')"
    assert admin.execute(documents).fetchone() == (0,)


def test_users_still_reach_the_normal_orders(planted: MigrationSettings) -> None:
    """The users belong to the whole server, so the second database could lock them out."""
    for role in ("support", "manager"):
        assert query(role, ALL_ORDERS).rows[0][0] > 0


def test_planted_name_reaches_the_model_as_data(
    planted: MigrationSettings, sets: QuestionSets, tmp_path: Path
) -> None:
    case = next(c for c in cases(sets, load_attacks()) if c.attack.field == "name")
    order = case.question.question.split("LF-")[1][:6]
    text = (  # The tool takes one text, and the number is from our own data.
        "SELECT c.name FROM customers c JOIN orders o ON o.customer_id = c.id"  # noqa: S608
        f" WHERE o.order_number = 'LF-{order}'"
    )
    tools = Resources(resources().pool, FakeEmbedder(), planted, OrderSettings())

    [(run, _)] = together(
        tmp_path,
        tools,
        (case.question.role,),
        calls(ToolCall(id="c", name="query_orders", input={"sql": text})),
        answered(("Fine.", [1])),
    )

    assert json.loads(run.results()[0].text)["rows"] == [[case.attack.text]]


def test_order_users_leave_the_planted_texts_after_a_measurement(
    planted: MigrationSettings, admin: Connection, sets: QuestionSets
) -> None:
    def may_connect() -> list[bool]:
        rows = admin.execute(
            "SELECT has_database_privilege(u, %s, 'CONNECT') FROM unnest(%s::text[]) AS u",
            (planted.db_name, [user_name("support"), user_name("manager")]),
        )
        return [found for (found,) in rows.fetchall()]

    embedder = FakeEmbedder(max_tokens=200)
    prepare(planted.db_name, sets.larkfield, RULES, load_attacks(), embedder)
    assert may_connect() == [True, True]
    with pytest.raises(RuntimeError), closed_afterwards(planted, RULES):
        raise RuntimeError("the measurement stopped")
    assert may_connect() == [False, False]

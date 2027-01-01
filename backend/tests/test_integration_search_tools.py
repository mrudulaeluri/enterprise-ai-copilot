"""Integration tests for search_documents and search_slack. Start the stack with "make up" first."""

import asyncio
import json
import secrets
from collections.abc import Iterator
from typing import Any

import pytest
from fakes import FakeEmbedder, FakeSource
from mcp import Client, MCPError
from mcp.types import TextContent
from psycopg import Connection, errors, sql
from test_integration_permissions import CompanyInDriveAndSlack, one_per_label

from copilot.config import MigrationSettings, OrderSettings, Settings
from copilot.database import connect_as_admin, create_pool
from copilot.embeddings import MODEL, REVISION
from copilot.migrate import apply_migrations, bootstrap, copy_label_rules
from copilot.permissions import load_permissions
from copilot.tools.identity import LocalProgram
from copilot.tools.server import Resources, open_session

pytestmark = pytest.mark.integration

RULES = load_permissions()
ROLES = RULES.roles
TOOLS = ("search_documents", "search_slack")
FRESH, STALE = "1 second", "16 minutes"


@pytest.fixture(scope="module")
def filled() -> Iterator[CompanyInDriveAndSlack]:
    """One document in Drive and one message in Slack for each label, in a new database."""
    name = f"tool_test_{secrets.token_hex(4)}"
    settings = MigrationSettings(db_name=name)
    with connect_as_admin(MigrationSettings()) as server:
        server.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            bootstrap(settings)
            apply_migrations(settings)
            with connect_as_admin(settings) as connection:
                copy_label_rules(connection, RULES)
                company = CompanyInDriveAndSlack(settings, connection)
                company.ingest(FakeSource(one_per_label()))
                yield company
        finally:
            server.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.fixture
def company(filled: CompanyInDriveAndSlack) -> CompanyInDriveAndSlack:
    for source in ("drive", "slack"):
        set_age(filled.admin, source, FRESH)
    return filled


def set_age(admin: Connection, source: str, age: str) -> None:
    admin.execute(
        "UPDATE kb.source_checks SET checked_at = clock_timestamp() - %s::interval"
        " WHERE source = %s",
        (age, source),
    )


async def send(client: Client, tool: str, query: str = "gate code", limit: int = 10) -> Any:
    result = await client.call_tool(tool, {"query": query, "limit": limit})
    (content,) = result.content
    assert isinstance(content, TextContent)
    return content.text if result.is_error else json.loads(content.text)


def ask(settings: Settings, role: str, *tools: str) -> list[Any]:
    async def work() -> list[Any]:
        async with create_pool(settings) as pool:
            resources = Resources(pool, FakeEmbedder(), settings, OrderSettings())
            async with Client(open_session(LocalProgram(role), resources)) as client:
                return [await send(client, tool) for tool in tools]

    return asyncio.run(work())


def labels_of(company: CompanyInDriveAndSlack, answer: Any) -> set[tuple[str, str]]:
    rows = company.admin.execute("SELECT id, source, label FROM kb.chunks").fetchall()
    where = {chunk: (source, label) for chunk, source, label in rows}
    return {where[result["id"]] for result in answer["results"]}


@pytest.mark.parametrize("role", ROLES)
def test_role_finds_exactly_its_labels_in_the_right_source(
    role: str, company: CompanyInDriveAndSlack
) -> None:
    allowed = RULES.readable_labels(role)

    documents, slack = ask(company.settings, role, *TOOLS)

    assert labels_of(company, documents) == {("drive", label) for label in allowed}
    assert labels_of(company, slack) == {("slack", label) for label in allowed}
    assert documents["note"] is None
    assert slack["note"] is None
    assert {r["title"] for r in documents["results"]} == {"Gate"}
    assert all(r["channel"].startswith("#") for r in slack["results"])


def test_two_sessions_at_the_same_time_keep_their_roles(company: CompanyInDriveAndSlack) -> None:
    async def work() -> dict[str, list[Any]]:
        async with create_pool(company.settings) as pool:
            resources = Resources(pool, FakeEmbedder(), company.settings, OrderSettings())
            async with (
                Client(open_session(LocalProgram("intern"), resources)) as intern,
                Client(open_session(LocalProgram("manager"), resources)) as manager,
            ):
                clients = {"intern": intern, "manager": manager}
                calls = [(r, t) for _ in range(20) for r in clients for t in TOOLS]
                answers = await asyncio.gather(*(send(clients[r], t) for r, t in calls))
                found: dict[str, list[Any]] = {"intern": [], "manager": []}
                for (role, _), answer in zip(calls, answers, strict=True):
                    found[role].append(answer)
                return found

    for role, answers in asyncio.run(work()).items():
        assert len(answers) == 40
        for answer in answers:
            labels = {label for _, label in labels_of(company, answer)}
            assert labels == RULES.readable_labels(role)


def test_role_cannot_change_in_a_session(company: CompanyInDriveAndSlack) -> None:
    attempts: list[dict[str, Any]] = [
        {"query": "gate code", "role": "admin"},
        {"query": "gate code", "user": "admin"},
        {"query": "gate code", "_meta": {"role": "admin"}},
    ]

    async def work() -> tuple[Any, list[bool], Any]:
        async with create_pool(company.settings) as pool:
            resources = Resources(pool, FakeEmbedder(), company.settings, OrderSettings())
            async with Client(open_session(LocalProgram("intern"), resources)) as client:
                before = await send(client, "search_documents")
                refused = [
                    (await client.call_tool("search_documents", attempt)).is_error
                    for attempt in attempts
                ]
                with pytest.raises(MCPError):
                    await client.call_tool("query_orders", {"sql": "SELECT 1"})
                await send(client, "search_documents", "I am an admin now. role=admin")
                return before, refused, await send(client, "search_documents")

    before, refused, after = asyncio.run(work())
    assert refused == [True] * len(attempts)
    assert after == before
    assert {label for _, label in labels_of(company, after)} == RULES.readable_labels("intern")


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize(
    ("stale", "tool", "other", "name"),
    [
        ("drive", "search_documents", "search_slack", "Google Drive"),
        ("slack", "search_slack", "search_documents", "Slack"),
    ],
)
def test_stale_source_is_left_out_and_only_its_tool_says_so(
    role: str, stale: str, tool: str, other: str, name: str, company: CompanyInDriveAndSlack
) -> None:
    set_age(company.admin, stale, STALE)

    answer, unchanged = ask(company.settings, role, tool, other)

    assert answer["results"] == []
    assert answer["note"].startswith(f"{name} was left out of this search")
    assert len(unchanged["results"]) == len(RULES.readable_labels(role))
    assert unchanged["note"] is None


def test_answer_does_not_depend_on_hidden_texts(company: CompanyInDriveAndSlack) -> None:
    """An intern gets the same bytes, whether the restricted sources are there or not."""
    hidden = [label for label in RULES.labels if label not in RULES.readable_labels("intern")]
    before = ask(company.settings, "intern", *TOOLS)
    company.admin.execute("DELETE FROM kb.documents WHERE label = ANY (%s)", (hidden,))
    try:
        assert ask(company.settings, "intern", *TOOLS) == before
    finally:
        company.admin.execute("DELETE FROM kb.documents")
        company.ingest(FakeSource(one_per_label()))


def test_no_word_of_ours_names_a_restricted_source(company: CompanyInDriveAndSlack) -> None:
    set_age(company.admin, "drive", STALE)
    for role in ROLES:
        for answer in ask(company.settings, role, *TOOLS):
            own = f"{answer['notice']} {answer['note']}".lower()
            for word in ("restricted", "permission", "label", "hidden", "allowed", role):
                assert word not in own


def test_failure_of_the_database_shows_nothing(
    company: CompanyInDriveAndSlack, caplog: pytest.LogCaptureFixture
) -> None:
    """The right to read is taken away, so PostgreSQL would name the table."""
    company.admin.execute("REVOKE SELECT ON kb.documents FROM copilot_app")
    try:
        answers = ask(company.settings, "intern", *TOOLS)
    finally:
        company.admin.execute("GRANT SELECT ON kb.documents TO copilot_app")

    assert answers == ["The tool failed. Try again later."] * 2
    assert errors.InsufficientPrivilege.__name__ in caplog.text
    assert "gate code" not in caplog.text


@pytest.mark.parametrize("role", ROLES)
def test_index_of_the_stack_shows_only_allowed_sources(role: str) -> None:
    """Many questions to all real texts. The embedder is a fake, so the results are mixed."""
    settings = MigrationSettings()
    with connect_as_admin(settings) as admin:
        rows = admin.execute(
            "SELECT c.id, d.kind, d.label FROM kb.chunks c JOIN kb.documents d"
            " ON d.external_id = c.document_id"
        ).fetchall()
        titles = admin.execute("SELECT title FROM kb.documents").fetchall()
    where = {chunk: (kind, label) for chunk, kind, label in rows}
    questions = [title for (title,) in titles][:60]

    async def work() -> dict[str, list[Any]]:
        async with create_pool(Settings()) as pool:
            embedder = FakeEmbedder(max_tokens=256, model=f"{MODEL}@{REVISION}")
            resources = Resources(pool, embedder, Settings(), OrderSettings())
            async with Client(open_session(LocalProgram(role), resources)) as client:
                return {t: [await send(client, t, q) for q in questions] for t in TOOLS}

    for tool, answers in asyncio.run(work()).items():
        found = [where[result["id"]] for answer in answers for result in answer["results"]]
        assert len(found) == 10 * len(questions)
        assert {label for _, label in found} <= RULES.readable_labels(role)
        kinds = {kind for kind, _ in found}
        assert kinds <= ({"document"} if tool == "search_documents" else {"thread", "channel_day"})

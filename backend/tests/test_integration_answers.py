"""Integration tests for the baseline and for the containers. No real model is called."""

import json
import os
import subprocess
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path

import pytest
from fakes import FakeEmbedder, FakeModel, FakeSource, document, message, reply
from psycopg import Connection

from copilot.call_log import Budget, CallLog
from copilot.config import AssistantSettings, MigrationSettings
from copilot.database import connect_as_admin
from copilot.ingest import ingest
from copilot.metered_model import MeteredModel, ReplyCache
from evaluation.naive_answer import naive_answer

pytestmark = pytest.mark.integration

ROOT = Path(__file__).parents[2]
FAKE_KEY = "made-up-key-for-tests"


@pytest.fixture
def scratch() -> Iterator[Connection]:
    """An empty index inside a transaction that is never committed."""
    with (
        connect_as_admin(MigrationSettings()) as connection,
        connection.transaction(force_rollback=True),
    ):
        connection.execute("DELETE FROM kb.documents")
        yield connection


def test_baseline_answers_from_the_index(scratch: Connection, tmp_path: Path) -> None:
    source = FakeSource(
        [document("d1", "## Speed\n\nDrive 10 mph in the yard.\n")],
        [message(0, "The yard gate is closed")],
    )
    ingest(scratch, source, FakeEmbedder())
    claims = [{"text": "10 mph.", "sources": [1]}, {"text": "Closed.", "sources": [3]}]
    client = FakeModel(reply(json.dumps({"can_answer": True, "claims": claims})))
    budget = Budget(per_run=Decimal(1), total=Decimal(1))
    model = MeteredModel(client, CallLog(tmp_path / "log"), ReplyCache(tmp_path / "c"), budget)

    result = naive_answer(
        "How fast may I drive in the yard?",
        scratch,
        FakeEmbedder(),
        model,
        AssistantSettings(anthropic_api_key=None),
        "test",
    )

    stored = scratch.execute("SELECT id FROM kb.chunks WHERE heading = 'Speed'").fetchall()
    assert [(result.claims[0].citations[0].chunk_id,)] == stored
    assert result.invalid_citations == [3]
    [sent] = client.requests
    assert sent == result.request
    assert "Drive 10 mph in the yard." in sent.messages[0].text


def test_compose_gives_no_container_the_key() -> None:
    """Even when the key is set in the environment that Compose reads."""
    environment = {**os.environ, "COPILOT_ANTHROPIC_API_KEY": FAKE_KEY}
    config = _run("docker", "compose", "config", environment=environment)

    # Plain booleans, because a failed "in" would print the whole configuration.
    found = {text: text in config for text in ("COPILOT_DB_APP_PASSWORD", "ANTHROPIC", FAKE_KEY)}
    assert found == {"COPILOT_DB_APP_PASSWORD": True, "ANTHROPIC": False, FAKE_KEY: False}


def test_running_api_has_no_key_and_no_baseline() -> None:
    code = (
        "import importlib.util, os;"
        "print([name for name in os.environ if 'ANTHROPIC' in name],"
        " importlib.util.find_spec('evaluation'))"
    )

    output = _run("docker", "compose", "exec", "-T", "api", "python", "-c", code)

    assert output.strip() == "[] None"


def _run(*command: str, environment: dict[str, str] | None = None) -> str:
    # No check=True, because its error would show the output with the values from .env.
    result = subprocess.run(  # noqa: S603
        command, cwd=ROOT, capture_output=True, text=True, timeout=300, env=environment
    )
    if result.returncode != 0:
        pytest.fail(f"{command[1]} {command[2]} failed with exit code {result.returncode}")
    return result.stdout

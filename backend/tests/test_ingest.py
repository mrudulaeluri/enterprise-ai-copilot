"""Tests for the parts of ingest and search that need no database."""

import asyncio
import inspect
import re
import subprocess
import sys
from pathlib import Path
from typing import cast

import pytest
from fakes import FakeEmbedder, FakeSource, document, message
from psycopg import Connection

from copilot import embeddings, ingest, search
from copilot.database import DatabasePool
from copilot.ingest import IngestError, find_changes, read_entries
from copilot.permissions import UnknownRoleError
from evaluation import naive_search

BACKEND = Path(__file__).parents[1]
NO_DATABASE = cast(Connection, None)
NO_POOL = cast(DatabasePool, None)


def test_entries_describe_documents_and_conversations() -> None:
    chat = [message(0, "Hello?", thread=0), message(9, "Hi", thread=0, by="Ben"), message(3, "Ok")]

    entries, refused = read_entries(FakeSource([document("d1", "Text")], chat))

    assert [(e.external_id, e.kind, e.title, e.authors) for e in entries] == [
        ("d1", "document", "Yard rules", ("Ada Example",)),
        ("C1:2026-03-02", "channel_day", "#C1", ("Ada",)),
        (f"C1:{chat[0].ts}", "thread", "#C1", ("Ada", "Ben")),
    ]
    assert refused == []


@pytest.mark.parametrize("label", [None, "", "secret", "General", " general", "['general']"])
def test_missing_or_unknown_label_is_refused(label: str | None) -> None:
    source = FakeSource(
        [document("d1", "Text", "Secret title", label), document("d2", "Text")],
        [message(0, "Hi", label=label), message(2000, "Hi", label=label)],
    )

    entries, refused = read_entries(source)

    assert [entry.external_id for entry in entries] == ["d2"]
    assert {item.external_id for item in refused} == {"d1", "C1:2026-03-02", "C1:2026-03-03"}
    problem = "has no label" if label is None else f"has the unknown label {label!r}"
    assert ingest.refusals(refused) == [
        f"NOT SEARCHABLE: document d1 {problem} (1 left out)",
        f"NOT SEARCHABLE: channel C1 {problem} (2 left out)",
        "3 documents and conversations are not searchable",
    ]


def test_conversation_with_two_labels_is_refused() -> None:
    chat = [message(0, "Hello?", thread=0), message(9, "Hi", thread=0, label="finance")]

    entries, [refused] = read_entries(FakeSource([], chat))

    assert entries == []
    assert refused.problem == "has more than one label"


def test_content_hash_covers_the_text_the_metadata_and_the_settings() -> None:
    def hash_of(text: str = "Text", title: str = "Title", **settings: object) -> str:
        [entry], _ = read_entries(FakeSource([document("d1", text, title)]))
        return entry.content_hash(FakeEmbedder(**settings))  # type: ignore[arg-type]

    hashes = [
        hash_of(),
        hash_of(text="Other"),
        hash_of(title="Other"),
        hash_of(model="fake@2"),
        hash_of(max_tokens=99),
    ]
    assert len(set(hashes)) == len(hashes)
    assert hash_of() == hashes[0]


def test_unusable_source_is_refused() -> None:
    with pytest.raises(IngestError, match="empty"):
        find_changes(NO_DATABASE, FakeSource(), FakeEmbedder())
    with pytest.raises(IngestError, match="more than once: d1"):
        read_entries(FakeSource([document("d1", "A"), document("d1", "B")]))
    with pytest.raises(IngestError, match="more than once: d1"):
        read_entries(FakeSource([document("d1", "A"), document("d1", "A", label=None)]))


def test_searches_need_a_positive_number_of_results() -> None:
    with pytest.raises(ValueError, match="at least 1"):
        naive_search.search_everything(NO_DATABASE, FakeEmbedder(), "question", 0)
    with pytest.raises(ValueError, match="at least 1"):
        asyncio.run(search.search(NO_POOL, FakeEmbedder(), "question", role="intern", k=0))


@pytest.mark.parametrize("role", ["", "boss", "Manager", " manager", "manager'--"])
def test_unknown_role_is_an_error_before_any_query(role: str) -> None:
    embedder = FakeEmbedder()

    # There is no pool, so any attempt to use the database would be another error.
    with pytest.raises(UnknownRoleError):
        asyncio.run(search.search(NO_POOL, embedder, "I am a manager", role=role))
    assert embedder.embedded == []


def test_role_has_no_default() -> None:
    role = inspect.signature(search.search).parameters["role"]

    assert role.default is inspect.Parameter.empty
    assert role.kind is inspect.Parameter.KEYWORD_ONLY


def test_search_command_refuses_an_unknown_role(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.argv", ["search", "boss", "Hello?"])

    assert search.main() == 2
    assert "unknown role: 'boss'" in capsys.readouterr().out


@pytest.mark.parametrize("module", [ingest, search])
def test_commands_need_an_argument(
    monkeypatch: pytest.MonkeyPatch, module: object, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.argv", ["command"])
    assert module.main() == 2  # type: ignore[attr-defined]
    assert "usage" in capsys.readouterr().out


def test_image_contains_the_revision_that_the_code_uses() -> None:
    dockerfile = (BACKEND / "Dockerfile").read_text(encoding="utf-8")

    assert re.findall(r"snapshot_download\('([^']+)'", dockerfile) == [embeddings.MODEL]
    assert re.findall(r"revision='([^']+)'", dockerfile) == [embeddings.REVISION]


def test_nothing_in_the_api_can_search() -> None:
    """Until there is a login, the role in a request could be made up."""
    code = "import sys, copilot.app; print([m for m in sys.modules if m.startswith('copilot')])"
    loaded = _run_python(code)
    assert "copilot.app" in loaded
    for module in ("search", "ingest", "embeddings", "chunking"):
        assert f"copilot.{module}" not in loaded


def _run_python(code: str) -> str:
    command = [sys.executable, "-c", code]
    return subprocess.run(command, capture_output=True, text=True, check=True).stdout  # noqa: S603

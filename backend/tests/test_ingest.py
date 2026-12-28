"""Tests for the parts of ingest and search that need no database."""

import re
import subprocess
import sys
from pathlib import Path
from typing import cast

import pytest
from fakes import FakeEmbedder, FakeSource, document, message
from psycopg import Connection

from copilot import embeddings, ingest, search
from copilot.ingest import IngestError, find_changes, read_entries

BACKEND = Path(__file__).parents[1]
NO_DATABASE = cast(Connection, None)


def test_entries_describe_documents_and_conversations() -> None:
    chat = [message(0, "Hello?", thread=0), message(9, "Hi", thread=0, by="Ben"), message(3, "Ok")]

    entries = read_entries(FakeSource([document("d1", "Text")], chat))

    assert [(e.external_id, e.kind, e.title, e.authors) for e in entries] == [
        ("d1", "document", "Yard rules", ("Ada Example",)),
        ("C1:2026-03-02", "channel_day", "#C1", ("Ada",)),
        (f"C1:{chat[0].ts}", "thread", "#C1", ("Ada", "Ben")),
    ]


def test_content_hash_covers_the_text_the_metadata_and_the_settings() -> None:
    def hash_of(text: str = "Text", title: str = "Title", **settings: object) -> str:
        [entry] = read_entries(FakeSource([document("d1", text, title)]))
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


def test_search_needs_a_positive_number_of_results() -> None:
    with pytest.raises(ValueError, match="at least 1"):
        search.search(NO_DATABASE, FakeEmbedder(), "question", 0)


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
    """Search ignores the asker's role, so the API must not import it yet."""
    code = "import sys, copilot.app; print([m for m in sys.modules if m.startswith('copilot')])"
    loaded = _run_python(code)
    assert "copilot.app" in loaded
    for module in ("search", "ingest", "embeddings", "chunking"):
        assert f"copilot.{module}" not in loaded


def _run_python(code: str) -> str:
    command = [sys.executable, "-c", code]
    return subprocess.run(command, capture_output=True, text=True, check=True).stdout  # noqa: S603

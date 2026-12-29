"""Tests for the export without the answer key, and for the reader of exported files."""

import json
import re
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from copilot.exported_files import ExportedFiles, SourceError
from larkfield import export as export_module
from larkfield.export import export, external_id
from larkfield.load import Larkfield

MESSAGE = {"type": "message", "channel": "C1", "user": "U1", "text": "Hi", "ts": "1.0"}
ANSWER_KEY_FIELDS = {"facts", "metadata", "state", "section", "superseded_by"}


@pytest.fixture(scope="module")
def folder(larkfield: Larkfield, tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("content")
    export(larkfield, path)  # Files of the readable export must not stay behind.
    export(larkfield, path, for_ingest=True)
    return path


def _write_slack(folder: Path, message: dict[str, str]) -> None:
    for name, items in (("users", []), ("channels", []), ("messages", [message])):
        (folder / "slack" / f"{name}.json").write_text(json.dumps(items), encoding="utf-8")


def _keys(value: Any) -> set[str]:
    if isinstance(value, dict):
        return set(value) | {key for item in value.values() for key in _keys(item)}
    return {key for item in value for key in _keys(item)} if isinstance(value, list) else set()


def test_export_for_ingest_has_no_answer_key(folder: Path, larkfield: Larkfield) -> None:
    secret_ids = {fact.id for fact in larkfield.data.facts}
    secret_ids |= {document.id for document in larkfield.content.documents}
    files = [path for path in folder.rglob("*") if path.is_file()]

    assert len(files) == len(larkfield.content.documents) + 3
    for path in files:
        text = path.read_text(encoding="utf-8")
        assert not secret_ids & set(re.findall(r"\b(?:DOC-)?[A-Z]{3}-\d{3}\b", text)), path
        if path.suffix == ".json":
            assert not ANSWER_KEY_FIELDS & _keys(json.loads(text))
        else:
            head = text.split("---\n")[1]
            names = re.findall(r"^(\w+):", head, re.MULTILINE)
            assert names == [
                "id",
                "title",
                "folder",
                "label",
                "author",
                "created",
                "updated",
                "status",
            ]


def test_reader_returns_everything(folder: Path, larkfield: Larkfield) -> None:
    source, content = ExportedFiles(folder), larkfield.content
    documents = {document.external_id: document for document in source.documents()}
    messages = list(source.messages())

    assert len(documents) == len(content.documents)
    for original in content.documents:
        copy = documents[external_id(original.id)]
        assert (copy.title, copy.container, copy.author) == (
            original.title,
            original.folder,
            original.author,
        )
        assert copy.text == original.body.strip()
        assert copy.label == original.label
        assert copy.updated_at.date() == original.updated
        assert (copy.status == "superseded") == (original.superseded_by is not None)
    assert [(m.author, m.text, m.ts, m.thread_ts) for m in messages] == [
        (m.author, m.content.text, m.ts, m.thread_ts) for m in content.messages
    ]
    labels = {channel.id: channel.label for channel in content.channels}
    assert all(m.label == labels[m.channel_id] for m in messages)
    assert all(m.container.startswith("#") and m.created_at.tzinfo for m in messages)


def test_reader_refuses_the_export_with_the_answer_key(
    larkfield: Larkfield, tmp_path: Path
) -> None:
    export(larkfield, tmp_path)
    source = ExportedFiles(tmp_path)

    with pytest.raises(ValidationError, match="facts"):
        list(source.documents())
    with pytest.raises(ValidationError, match="metadata"):
        list(source.messages())


@pytest.mark.parametrize(
    ("line", "label"),
    [
        ("", None),
        ("label:\n", None),
        ("label: people\n", "people"),
        ("label: 5\n", "5"),
        ("label: [general]\n", "['general']"),
    ],
)
def test_reader_passes_on_unusual_labels(tmp_path: Path, line: str, label: str | None) -> None:
    """Ingest has to see them, because it removes the earlier version of the source."""
    (tmp_path / "documents").mkdir()
    (tmp_path / "slack").mkdir()
    head = "id: d1\ntitle: T\nfolder: F\nauthor: A\ncreated: 2026-01-01\nupdated: 2026-01-01\n"
    text = f"---\n{head}status: active\n{line}---\n\nText\n"
    (tmp_path / "documents" / "d1.md").write_text(text, encoding="utf-8")

    [document] = ExportedFiles(tmp_path).documents()

    assert document.label == label


def test_reader_refuses_a_channel_that_is_listed_twice(tmp_path: Path) -> None:
    """Its two entries could have different labels."""
    (tmp_path / "documents").mkdir()
    channel = {"id": "C1", "name": "a", "is_channel": True, "is_private": False}
    channel |= {"topic": {"value": ""}, "members": [], "num_members": 0}
    (tmp_path / "slack").mkdir()
    _write_slack(tmp_path, MESSAGE)
    channels = [channel | {"label": "finance"}, channel | {"label": "general"}]
    (tmp_path / "slack" / "channels.json").write_text(json.dumps(channels), encoding="utf-8")

    with pytest.raises(SourceError, match="more than once"):
        list(ExportedFiles(tmp_path).messages())


@pytest.mark.parametrize("field", ["label", "metadata"])
def test_reader_refuses_an_unexpected_slack_field(tmp_path: Path, field: str) -> None:
    (tmp_path / "documents").mkdir()
    (tmp_path / "slack").mkdir()
    _write_slack(tmp_path, MESSAGE | {field: "x"})

    with pytest.raises(ValidationError, match=field):
        list(ExportedFiles(tmp_path).messages())


def test_broken_folder_is_refused(tmp_path: Path) -> None:
    with pytest.raises(SourceError, match="no folder named documents"):
        ExportedFiles(tmp_path)
    (tmp_path / "documents").mkdir()
    (tmp_path / "slack").mkdir()
    (tmp_path / "documents" / "a.md").write_text("no front matter", encoding="utf-8")
    with pytest.raises(SourceError, match="front matter"):
        list(ExportedFiles(tmp_path).documents())
    for name, items in (
        ("users", "[]"),
        ("channels", "[]"),
        (
            "messages",
            '[{"type": "message", "channel": "C1", "user": "U1", "text": "x", "ts": "1"}]',
        ),
    ):
        (tmp_path / "slack" / f"{name}.json").write_text(items, encoding="utf-8")
    with pytest.raises(SourceError, match="unknown user"):
        list(ExportedFiles(tmp_path).messages())


@pytest.mark.parametrize("arguments", [[], ["--for-ingest"], ["--ingest", "folder"]])
def test_export_command_refuses_unclear_arguments(
    monkeypatch: pytest.MonkeyPatch, arguments: list[str]
) -> None:
    monkeypatch.setattr("sys.argv", ["export", *arguments])
    assert export_module.main() == 2

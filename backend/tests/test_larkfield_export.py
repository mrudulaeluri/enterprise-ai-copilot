"""Tests for the export of all content and for the check command."""

import json
from pathlib import Path

import pytest

from larkfield import check
from larkfield.export import export
from larkfield.load import Larkfield, load_larkfield


@pytest.fixture(scope="module")
def larkfield() -> Larkfield:
    return load_larkfield()


def test_export_writes_readable_files(larkfield: Larkfield, tmp_path: Path) -> None:
    export(larkfield, tmp_path)
    old = tmp_path / "documents" / "general" / "DOC-GEN-999.md"
    old.write_text("left over from an earlier export", encoding="utf-8")
    export(larkfield, tmp_path)

    files = sorted(tmp_path.glob("documents/*/*.md"))
    assert len(files) == len(larkfield.content.documents)
    policy = (tmp_path / "documents" / "general" / "DOC-GEN-010.md").read_text(encoding="utf-8")
    assert policy.startswith("---\nid: DOC-GEN-010\n")
    assert "- id: GEN-051\n  state: earlier\n" in policy
    # A date that appears twice is written twice, and not as a YAML alias.
    assert not [file.name for file in files if "&id" in file.read_text(encoding="utf-8")]
    messages = json.loads((tmp_path / "slack" / "messages.json").read_text(encoding="utf-8"))
    assert len(messages) == len(larkfield.content.messages)


def test_check_command_reports_the_content(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sys.argv", ["check"])
    assert check.main() == 0
    output = capsys.readouterr().out
    assert "#executive-office" in output
    assert "MOST SIMILAR DOCUMENTS" in output

"""Unit tests for the program that adds missing passwords. They never use the real .env."""

import re
from pathlib import Path

import pytest

from copilot import env_file
from copilot.env_file import NAMES, add_missing

FIRST, SECOND = NAMES


def values(path: Path) -> dict[str, str]:
    lines = [line for line in path.read_text().splitlines() if "=" in line and line[0] != "#"]
    return dict(line.split("=", 1) for line in lines)


def test_empty_and_missing_entries_are_filled(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    path.write_text(f"# A comment with {FIRST}=\nOTHER=a b#c\n{FIRST}=\nLAST=1")

    assert add_missing(path) == [FIRST, SECOND]

    found = values(path)
    assert len({found[FIRST], found[SECOND]}) == 2
    assert all(re.fullmatch(r"[A-Za-z0-9_-]{43}", found[name]) for name in NAMES)
    # Everything else is as before, and the entry was filled where it stood.
    text = path.read_text().replace(found[FIRST], "")
    assert text == (
        f"# A comment with {FIRST}=\nOTHER=a b#c\n{FIRST}=\nLAST=1\n{SECOND}={found[SECOND]}\n"
    )


def test_second_run_changes_nothing(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    path.write_text(f"{FIRST}='mine'\r\nexport {SECOND}=also mine\n")
    before = path.read_bytes()

    assert add_missing(path) == []
    assert path.read_bytes() == before


@pytest.mark.parametrize("empty", ["", '""', "''", "   ", "# later"])
def test_entry_without_a_value_counts_as_missing(tmp_path: Path, empty: str) -> None:
    path = tmp_path / ".env"
    path.write_text(f"{FIRST}={empty}\n{SECOND}=x\n")

    assert add_missing(path) == [FIRST]
    assert len(values(path)[FIRST]) == 43


def test_rights_and_links_stay(tmp_path: Path) -> None:
    real, link = tmp_path / "real", tmp_path / ".env"
    real.write_text("A=1\n")
    real.chmod(0o600)
    link.symlink_to(real)

    add_missing(link)

    assert link.is_symlink()
    assert real.stat().st_mode & 0o777 == 0o600
    assert sorted(path.name for path in tmp_path.iterdir()) == [".env", "real"]


def test_only_names_are_shown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / ".env"
    path.write_text("SECRET=do-not-show\n")
    monkeypatch.setattr("sys.argv", ["env_file", str(path)])

    assert env_file.main() == 0

    shown = capsys.readouterr().out
    assert shown == "".join(f"Added {name} with a random value\n" for name in NAMES)


def test_failed_write_leaves_the_file_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / ".env"
    path.write_text("A=1\n")

    def fail(self: Path, target: Path) -> Path:
        raise OSError("disk full")

    monkeypatch.setattr(Path, "replace", fail)
    with pytest.raises(OSError, match="disk full"):
        add_missing(path)

    assert [p.name for p in tmp_path.iterdir()] == [".env"]
    assert path.read_text() == "A=1\n"

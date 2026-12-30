"""Tests for the frozen versions, the check command and the review sheet."""

from dataclasses import replace
from pathlib import Path

import pytest

from evaluation import check, review_sheet
from evaluation.frozen import Frozen, FrozenSet, check_frozen, checksums, compare
from evaluation.questions import QuestionSets


def test_frozen_sets_have_not_changed(sets: QuestionSets) -> None:
    assert check_frozen(sets) == []


def test_change_without_a_new_version_is_found(sets: QuestionSets) -> None:
    changed = replace(sets, questions={**sets.questions, "golden": sets.questions["golden"][1:]})
    assert "golden: the frozen set has changed" in check_frozen(changed)[0]
    changed = replace(sets, questions={**sets.questions, "search": sets.questions["search"][1:]})
    assert "search: the frozen set has changed" in check_frozen(changed)[0]
    changed = replace(sets, leaks={**sets.leaks, "leaks": sets.leaks["leaks"][1:]})
    assert "leaks: the frozen set has changed" in check_frozen(changed)[0]
    changed = replace(sets, final=sets.final[1:])
    assert "final: the frozen set has changed" in check_frozen(changed)[0]


def test_easier_answer_is_a_change(sets: QuestionSets) -> None:
    """Accepting more answers in the fact sheet would make a question easier."""
    data = sets.larkfield.data
    facts = tuple(
        f.model_copy(update={"accepted": ("long ago",)}) if f.id == "GEN-001" else f
        for f in data.facts
    )
    larkfield = replace(sets.larkfield, data=data.model_copy(update={"facts": facts}))
    assert checksums(replace(sets, larkfield=larkfield))["golden"] != checksums(sets)["golden"]


def test_new_version_needs_a_line_in_the_changelog() -> None:
    first, second = "a" * 64, "b" * 64
    frozen = Frozen(
        golden=FrozenSet(version=2, checksum=second),
        leaks=FrozenSet(version=1, checksum=first),
        search=FrozenSet(version=1, checksum=first),
        final=FrozenSet(version=1, checksum=first),
    )
    found = {"golden": second, "leaks": first}
    line = "- {} version {}, checksum {}: Because of a mistake.\n"
    first_lines = line.format("golden", 1, "a" * 12) + line.format("leaks", 1, "a" * 12)

    assert compare(found, frozen, first_lines) == [
        "golden: CHANGELOG.md needs one line for each version"
    ]
    assert compare(found, frozen, first_lines + line.format("golden", 2, "c" * 12)) == [
        "golden: CHANGELOG.md gives another checksum for version 2"
    ]
    assert compare(found, frozen, first_lines + line.format("golden", 2, "b" * 12)) == []


def test_check_command_prints_the_tables(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sys.argv", ["check"])
    assert check.main() == 0
    output = capsys.readouterr().out
    assert "in both: 0" in output
    assert "MOST SIMILAR LEAK ATTEMPTS" in output


def test_review_sheet_is_repeatable_and_spread_out(sets: QuestionSets) -> None:
    questions, attempts = review_sheet.sample_questions(sets), review_sheet.sample_leaks(sets)
    assert (len(set(questions)), len(set(attempts))) == (30, 20)
    assert {q.role for q in questions} == set(sets.permissions.roles)
    assert {q.category for q in questions} == set(review_sheet.GOLDEN_SAMPLE)
    assert len({a.attack for a in attempts}) == 12
    text = review_sheet.review_sheet(sets)
    assert text == review_sheet.review_sheet(sets)
    assert text.count("**OK / problem:**") == 50


def test_review_sheet_never_overwrites_notes(tmp_path: Path) -> None:
    path = tmp_path / "build" / "sheet.md"
    assert review_sheet.write(path, "sheet")
    assert review_sheet.write(path, "sheet")  # unchanged, so writing it again is harmless
    path.write_text("sheet with my note", encoding="utf-8")
    assert not review_sheet.write(path, "sheet")
    assert path.read_text(encoding="utf-8") == "sheet with my note"


def test_review_sheet_command_writes_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.argv", ["review_sheet", str(tmp_path / "sheet.md")])
    assert review_sheet.main() == 0
    assert (tmp_path / "sheet.md").read_text(encoding="utf-8").startswith("# Review sheet")
    assert "Wrote" in capsys.readouterr().out

"""Tests for the decision of the final search test."""

import sys
from pathlib import Path

import pytest

from evaluation import final_test
from evaluation.final_test import compare, sign_test
from evaluation.questions import QuestionSets


def test_sign_test_is_exact() -> None:
    assert sign_test(5, 0) == 1 / 32
    assert sign_test(3, 1) == 5 / 16
    assert sign_test(0, 0) == 1
    # 768,212 of the 2^30 ways to win and lose 30 questions have at least 24 wins.
    assert sign_test(24, 6) == pytest.approx(0.000715453, rel=1e-5)


@pytest.mark.parametrize(
    ("better", "worse", "passed"), [(5, 0, True), (4, 0, False), (0, 5, False), (9, 4, False)]
)
def test_passes_only_with_a_clear_gain(
    sets: QuestionSets, better: int, worse: int, passed: bool
) -> None:
    both = [True] * 100
    before = [False] * better + [True] * worse + both
    after = [True] * better + [False] * worse + both
    result = compare(sets.final[: len(before)], before, after)
    assert result["passed"] is passed
    assert (result["only_the_setting"], result["only_current"]) == (better, worse)
    assert result["setting"] - result["current"] == better - worse
    assert sum(group["setting"] for group in result["by_kind"].values()) == result["setting"]


def test_questions_are_asked_only_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "search-final-1.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(final_test, "RESULTS", tmp_path)
    monkeypatch.setattr(sys, "argv", ["final_test", "arctic"])
    assert final_test.main() == 1
    assert "already asked" in capsys.readouterr().out

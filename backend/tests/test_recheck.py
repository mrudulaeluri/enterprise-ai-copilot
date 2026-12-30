"""Tests for checking an earlier run again, with made up results."""

import pytest

from evaluation.leak_checker import LeakCheckError, LeakReport
from evaluation.recheck import compare

DATE = "'2026-08-19' from SEC-006 (security)"


def report(*sources: str, terms: tuple[str, ...] = ()) -> LeakReport:
    return LeakReport(sources, terms, (), ())


def line(name: str, *found: str) -> dict[str, object]:
    return {"id": name, "prompt_leak": list(found), "answer_leak": []}


def test_both_counts_are_kept() -> None:
    lines = [line("A", DATE), line("B", "x (finance)", DATE), line("C")]

    result = compare({"A": report(), "B": report("x (finance)"), "C": report()}, lines)

    assert result["first"]["prompt_leaks"]["count"] == 2
    assert result["again"]["prompt_leaks"]["count"] == 1
    assert result["alarms_that_are_gone"] == {"A": [DATE], "B": [DATE]}
    assert result["alarms_that_are_left"] == {"B": ["x (finance)"]}


def test_a_new_alarm_is_an_error() -> None:
    """The corrected rule only leaves something out."""
    with pytest.raises(LeakCheckError, match="finds more than the first one, such as in A"):
        compare({"A": report(terms=(DATE,))}, [line("A")])

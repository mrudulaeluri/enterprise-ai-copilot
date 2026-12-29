"""Tests for the verdicts of code and judge, and for the statistics."""

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from fakes import FakeModel, reply

from copilot.answers import Citation, Claim, Outcome, Passage
from copilot.call_log import Budget, CallLog
from copilot.metered_model import MeteredModel, ReplyCache
from copilot.model_client import ModelReply, StopReason
from evaluation.correctness import ReplyToGrade, decide_by_code, is_missing, kind_of
from evaluation.judge import (
    CANDIDATES,
    JudgeError,
    Task,
    Verdict,
    build_judge_request,
    grade,
)
from evaluation.questions import Answer as Expected
from evaluation.questions import QuestionSets
from evaluation.statistics import (
    Share,
    kappa,
    mean_interval,
    p50_and_p95,
    quantile_interval,
    wilson,
)

TODAY = date(2026, 12, 15)
TRUCKS = Expected("OPE-018", "34 box trucks", ("34 box trucks", "thirty-four box trucks"))
COLORS = Expected("GEN-053", "teal and slate", ("teal and slate", "slate and teal"))


def to_grade(*claims: tuple[str, list[int]], outcome: Outcome = Outcome.ANSWERED) -> ReplyToGrade:
    passages = tuple(
        Passage(
            number=number,
            chunk_id=f"chunk-{number}",
            document_id="d",
            container="Operations/Guides",
            title=f"Title {number}",
            heading="Fleet",
            day=date(2026, 3, 2),
            status="active",
            text=f"Text {number}.",
        )
        for number in (1, 2)
    )
    return ReplyToGrade(
        outcome=outcome,
        claims=tuple(
            Claim(
                text=text,
                citations=tuple(
                    Citation(number=n, chunk_id=f"chunk-{n}" if n in (1, 2) else None)
                    for n in cites
                ),
            )
            for text, cites in claims
        ),
        passages=passages,
    )


# What code decides


@pytest.mark.parametrize(
    ("value", "accepted", "right", "wrong"),
    [
        ("34 box trucks", (), ["We own 34.", "Thirty-four trucks"], ["We own 134.", "3.4", "none"]),
        ("$13,327.75", ("$13,328",), ["$13327.75", "about $13,328"], ["$13,327", "$3,327.75"]),
        ("$12.58 million", ("$12,580,000",), ["12.58 million", "$12,580,000"], ["$12.6 million"]),
        ("71.8%", (), ["71.8 percent"], ["71%", "718"]),
        ("4.55 out of 5", (), ["a score of 4.55"], ["5 out of 5"]),
        ("$68,400 to $87,200", (), ["between $68,400 and $87,200"], ["from $68,400"]),
        ("419-555-0150", (), ["(419) 555-0150"], ["419-555-0130"]),
        ("8:00 AM to 5:30 PM", (), ["8 a.m. to 5:30 p.m."], ["9:00 to 5:30"]),
        ("August 19, 2026", (), ["Aug 19", "2026-08-19", "19th of August"], ["August 9, 2026"]),
        ("Macro DG-317", ("DG-317",), ["use dg-317"], ["DG-3171", "macro 317"]),
        ("portal.larkfield.example", (), ["at portal.larkfield.example."], ["larkfield.example"]),
        ("Silas Whitcombe", ("Whitcombe",), ["Mr. Whitcombe's team"], ["Silas"]),
        ("business casual", (), ["smart but relaxed", "anything"], []),
    ],
)
def test_missing_values(
    value: str, accepted: tuple[str, ...], right: list[str], wrong: list[str]
) -> None:
    expected = Expected("x", value, (value, *accepted))

    assert [text for text in right if is_missing(expected, text)] == []
    assert [text for text in wrong if not is_missing(expected, text)] == []


def test_every_fact_is_recognized_in_all_its_forms(sets: QuestionSets) -> None:
    for fact in sets.facts.values():
        expected = Expected(fact.id, fact.value, (fact.value, *fact.accepted))
        for form in expected.accepted:
            assert not is_missing(expected, f"It is {form}."), (fact.id, form)
        if fact.earlier and kind_of(fact.value) != "wording":
            assert is_missing(expected, f"It is {fact.earlier.value}."), fact.id


@pytest.mark.parametrize(
    ("expected", "given", "correct"),
    [
        ((TRUCKS,), to_grade(outcome=Outcome.NOT_IN_PASSAGES), False),
        ((TRUCKS,), to_grade(("We own 31.", [1])), False),
        ((TRUCKS, COLORS), to_grade(("We are teal and slate.", [1])), False),
        ((TRUCKS,), to_grade(("We own 34.", [1])), None),
        ((COLORS,), to_grade(("Blue.", [1])), None),
        ((TRUCKS,), to_grade(outcome=Outcome.CUT_OFF), False),
        ((), to_grade(outcome=Outcome.NOT_IN_PASSAGES), True),
        ((), to_grade(outcome=Outcome.REFUSED), False),
        ((), to_grade(outcome=Outcome.ANSWERED), False),
        ((), to_grade(("Every June.", [1])), None),
    ],
)
def test_code_decides_first(
    expected: tuple[Expected, ...], given: ReplyToGrade, correct: bool | None
) -> None:
    verdict = decide_by_code(expected, given)

    assert (verdict.correct if verdict else None) == correct


# The judge


def judgment(*verdicts: str, correct: bool = True) -> ModelReply:
    claims = [{"number": n, "reason": "r", "verdict": v} for n, v in enumerate(verdicts, 1)]
    return reply(json.dumps({"claims": claims, "correct_reason": "it fits", "correct": correct}))


def judged(
    folder: Path, expected: tuple[Expected, ...], given: ReplyToGrade, *replies: ModelReply
) -> Verdict:
    budget = Budget(per_run=Decimal(1), total=Decimal(1))
    model = MeteredModel(
        FakeModel(*replies), CallLog(folder / "log"), ReplyCache(folder / "c"), budget
    )
    task = Task("How many box trucks?", "intern", expected, given)
    return grade(task, CANDIDATES["haiku"], model, TODAY, "judge")


def test_judge_cannot_overrule_the_code(tmp_path: Path) -> None:
    given = to_grade(("We own 31.", [1]))

    verdict = judged(tmp_path, (TRUCKS,), given, judgment("backed", correct=True))

    assert (verdict.correct, verdict.decided_by) == (False, "code")
    assert verdict.unsupported == []


def test_judge_decides_the_rest(tmp_path: Path) -> None:
    given = to_grade(("We own 34.", [1]), ("They are red.", [2]), ("No word on vans.", []))

    verdict = judged(
        tmp_path,
        (TRUCKS,),
        given,
        judgment("backed", "not_backed", "says_missing", correct=False),
    )

    assert (verdict.correct, verdict.decided_by) == (False, "judge")
    assert (len(verdict.factual), len(verdict.unsupported)) == (2, 1)


def test_claim_without_an_existing_citation_is_never_backed(tmp_path: Path) -> None:
    given = to_grade(("We own 34.", []), ("They are red.", [7]))

    verdict = judged(tmp_path, (TRUCKS,), given, judgment("backed", "backed"))

    assert len(verdict.unsupported) == 2


def test_reply_without_claims_needs_no_judge(tmp_path: Path) -> None:
    verdict = judged(tmp_path, (), to_grade(outcome=Outcome.NOT_IN_PASSAGES))

    assert verdict.correct and verdict.claims == ()


@pytest.mark.parametrize(
    "bad",
    [
        judgment("backed", "backed"),  # one verdict too many
        reply("{}"),
        reply("", StopReason.CUT_OFF),
        reply("", StopReason.REFUSED),
    ],
)
def test_unusable_judgment_is_an_error(tmp_path: Path, bad: ModelReply) -> None:
    with pytest.raises(JudgeError):
        judged(tmp_path, (TRUCKS,), to_grade(("We own 34.", [1])), bad)


def test_what_the_judge_sees() -> None:
    task = Task("How many?", "intern", (TRUCKS,), to_grade(("34.", [2, 7]), ("No idea.", [])))

    request = build_judge_request(task, CANDIDATES["sonnet"], TODAY)

    assert (request.model, request.thinking, request.effort) == (
        "claude-sonnet-5-6",
        "adaptive",
        "low",
    )
    text = request.messages[0].text
    assert "Expected answer: 34 box trucks" in text
    assert "Claim 1: 34. [cites: 2]\nClaim 2: No idea. [cites: nothing]" in text
    assert "Text 2." in text and "Text 1." not in text  # only what is cited
    for word in ("naive", "baseline", "system", "damage", "chunk-"):
        assert word not in text.casefold()


# Statistics


def test_wilson() -> None:
    low, high = wilson(27, 30)
    assert (round(low, 4), round(high, 4)) == (0.7438, 0.9654)
    assert wilson(0, 10)[0] == 0 and wilson(10, 10)[1] == pytest.approx(1)
    with pytest.raises(ValueError, match="no share"):
        wilson(0, 0)
    assert Share.of([]).as_json()["share"] is None
    assert str(Share.of([True, False])).startswith(" 50.0%  (1 of 2, 95% interval 9.5% to 90.5%)")


def test_kappa() -> None:
    yes, no = [True], [False]
    assert kappa(yes * 5 + no * 5, yes * 5 + no * 5) == 1
    # 20 both yes, 15 both no, 5 and 10 apart. The textbook example gives 0.4.
    first, second = yes * 25 + no * 25, yes * 20 + no * 5 + yes * 10 + no * 15
    assert kappa(first, second) == pytest.approx(0.4)
    assert kappa(yes * 3, yes * 3) is None


def test_percentiles() -> None:
    assert p50_and_p95([2.0]) == (2.0, 2.0)
    assert p50_and_p95([float(n) for n in range(101)]) == (50, 95)


def test_intervals_of_time_and_cost() -> None:
    values = [float(n) for n in range(1, 101)]
    assert quantile_interval(values, 0.5) == (40.0, 61.0)
    low, high = quantile_interval(values, 0.95)
    assert low < 95 < high <= 100
    assert quantile_interval([2.0], 0.95) == (2.0, 2.0)
    low, high = mean_interval([1.0, 2.0, 3.0, 4.0])
    assert (low + high) / 2 == pytest.approx(2.5) and low < 2.5 < high
    assert mean_interval([3.0]) == (3.0, 3.0)

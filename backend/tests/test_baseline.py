"""Tests for the fresh test of the judge: the selection, the page and the comparison."""

import json
import re
from typing import Any

import pytest

from copilot.answers import Outcome
from evaluation.baseline_items import (
    ITEMS,
    SEED,
    BaselineFile,
    BaselineItem,
    can_be_chosen,
    choose,
    has_problem,
)
from evaluation.compare_baseline import compare
from evaluation.correctness import ReplyToGrade
from evaluation.grading_page import BACKED_RULES, CORRECT_RULES, page
from evaluation.human_grades import Grade
from evaluation.judging_items import ItemFile
from evaluation.questions import QuestionSets
from evaluation.recall import RESULTS


def line(
    name: str,
    *backed: bool,
    correct: bool = True,
    decided_by: str = "judge",
    factual: bool = True,
) -> dict[str, Any]:
    claims = [{"factual": factual, "backed": b, "reason": f"because {b}"} for b in backed]
    return {
        "id": name,
        "correct": correct,
        "decided_by": decided_by,
        "reason": "it fits",
        "claims": claims,
    }


def test_only_judged_replies_with_a_factual_claim_are_chosen() -> None:
    assert can_be_chosen(line("a", True))
    assert not can_be_chosen(line("a", True, decided_by="code"))
    assert not can_be_chosen(line("a"))
    assert not can_be_chosen(line("a", False, factual=False))
    assert not can_be_chosen({"id": "a", "correct": None, "reason": "no verdict"})
    assert has_problem(line("a", True, False)) and has_problem(line("a", True, correct=False))
    assert not has_problem(line("a", True)) and not has_problem(line("a", False, factual=False))


@pytest.mark.parametrize(("bad", "good", "expected"), [(40, 40, 15), (4, 60, 4), (60, 6, 24)])
def test_both_groups_are_chosen_and_one_fills_up(bad: int, good: int, expected: int) -> None:
    lines = [line(f"bad-{n}", False) for n in range(bad)]
    lines += [line(f"good-{n}", True) for n in range(good)]

    chosen = choose(lines)

    assert len(set(chosen)) == ITEMS
    assert sum(name.startswith("bad") for name in chosen) == expected
    assert chosen == choose(list(reversed(lines))), "the order of the file does not matter"
    assert chosen != choose(lines, seed=1)


def test_too_few_replies_are_an_error() -> None:
    with pytest.raises(ValueError, match="only 3 replies"):
        choose([line(str(n), True) for n in range(3)])


def test_comparison() -> None:
    lines = [line("a", True), line("b", True, False), line("c", True), line("d", True, False)]
    grades = [
        Grade(number=1, correct=True, backed=True),
        Grade(number=2, correct=False, backed=False),
        Grade(number=3, correct=True, backed=False),
        Grade(number=4, correct=True, backed=True),
    ]

    result = compare(grades, lines)

    assert not result["passes"]  # four items are not thirty
    assert (result["correct"]["agreed"], result["correct"]["too_generous"]) == (3, 1)
    assert (result["supported"]["too_generous"], result["supported"]["too_strict"]) == (1, 1)
    assert result["by_group"]["judge_found_none"]["supported"]["agreed"] == 1
    assert result["by_group"]["judge_found_a_problem"]["supported"]["agreed"] == 1
    assert [(d["item"], d["about"]) for d in result["disagreements"]] == [
        (2, "correct"),
        (3, "supported"),
        (4, "supported"),
    ]
    assert result["disagreements"][2]["judge_reason"] == ["claim 2: because False"]


def test_comparison_passes_with_full_agreement() -> None:
    grades = [Grade(number=n, correct=True, backed=True) for n in range(ITEMS)]
    assert compare(grades, [line(str(n), True) for n in range(ITEMS)])["passes"]


def test_page_has_the_rules_and_separate_progress(sets: QuestionSets) -> None:
    question = sets.questions["golden"][0]
    reply = ReplyToGrade(outcome=Outcome.NOT_IN_PASSAGES, claims=(), passages=())
    item = BaselineItem(number=1, question_id=question.id, reply=reply)
    file = BaselineFile(seed=1, result_file="r.json", items=(item,))

    html, earlier = page(sets, file), page(sets, ItemFile.load())

    assert len(BACKED_RULES) == 5 and len(CORRECT_RULES) == 1
    assert all(rule in html and rule not in earlier for rule in (*BACKED_RULES, *CORRECT_RULES))
    assert question.id not in html and "r.json" not in html
    # The browser keeps the progress under the checksum.
    assert file.checksum in html and file.checksum not in earlier


def test_saved_selection_follows_the_committed_method(sets: QuestionSets) -> None:
    """The messages say nothing about a group, because whoever grades may see them."""
    file = BaselineFile.load()
    result = json.loads((RESULTS / file.result_file).read_text(encoding="utf-8"))

    assert file.seed == SEED, "another seed"
    assert [i.number for i in file.items] == list(range(1, ITEMS + 1)), "wrong numbers"
    same = [i.question_id for i in file.items] == choose(result["questions"])
    assert same, "another selection"
    assert (result["milestone"], result["set"]["name"]) == ("3.6", "golden")
    golden = {q.id for q in sets.questions["golden"]}
    assert all(i.question_id in golden for i in file.items), "not a golden question"


def test_saved_page_gives_nothing_away(sets: QuestionSets) -> None:
    html = page(sets, BaselineFile.load())
    [data] = re.findall(r'<script id="data" type="application/json">(.*?)</script>', html, re.S)
    content = json.loads(data)

    assert set(content) == {"checksum", "correct_rules", "backed_rules", "items"}
    assert {key for item in content["items"] for key in item} == {
        "number",
        "role",
        "question",
        "expected",
        "says_unknown",
        "claims",
    }
    around = html.replace(data, "").casefold()
    hints = ("judge", "verdict", "group", "problem", "decided", "chunk", "eval-golden")
    assert not [word for word in hints if word in around], "the page contains a hint"
    assert not re.findall(r"(?:src|href)=|https?://|@import|fetch\(", html)

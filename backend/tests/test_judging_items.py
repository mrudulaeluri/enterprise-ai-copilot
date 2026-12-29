"""Tests for the 50 items, the page for grading them, the grades and the choice of a judge.

No test names an item, because whoever grades may read this file.
"""

import json
import re
import sys
from collections import Counter
from decimal import Decimal

import pytest

from evaluation import human_grades, judging_items
from evaluation.compare_judges import Agreement, Pair, choose, pairs_of
from evaluation.correctness import decide_by_code
from evaluation.damage import _ADDITIONS, _INVENTIONS
from evaluation.grading_page import page
from evaluation.human_grades import GradesError, HumanGrades, parse
from evaluation.judge import CANDIDATES, CHECKED, CHOSEN, ClaimVerdict, Verdict, settings_of
from evaluation.judging_items import Item, ItemFile, task_of
from evaluation.questions import QuestionSets, data_directory
from larkfield.validation import contains_term


@pytest.fixture(scope="module")
def file() -> ItemFile:
    return ItemFile.load()


def test_items_are_split_as_planned(file: ItemFile) -> None:
    parts = Counter((item.part, item.damage is not None) for item in file.items)

    assert parts == {
        ("adjust", False): 14,
        ("adjust", True): 6,
        ("test", False): 21,
        ("test", True): 9,
    }
    assert [item.number for item in file.items] == list(range(1, 51))
    assert len({item.question_id for item in file.items}) == 50
    for part in ("adjust", "test"):
        kinds = {item.damage for item in file.of(part) if item.damage}
        assert len(kinds) == 5, "every kind of damage is in both parts"


def test_damage_has_the_intended_effect(file: ItemFile, sets: QuestionSets) -> None:
    for item in file.items:
        expected = task_of(sets, item).expected
        decided = decide_by_code(expected, item.reply)
        text = "\n".join(claim.text for claim in item.reply.claims)
        message = "a damaged item is not as intended"
        match item.damage:
            case "wrong_value" | "outdated_value" | "half_answer":
                assert decided is not None and not decided.correct, message
            case "wrong_citation":
                forms = [form for part in expected for form in part.accepted]
                [changed, *_] = [
                    c for c in item.reply.claims if any(contains_term(c.text, f) for f in forms)
                ]
                cited = " ".join(p.text for p in item.reply.cited_by(changed))
                assert decided is None and changed.citations, message
                assert not any(contains_term(cited, form) for form in forms), message
            case "unsupported_claim":
                assert decided is None, message
                assert any(s in text for s in (*_ADDITIONS, *_INVENTIONS.values())), message


def test_made_up_sentences_stand_nowhere_in_the_company_data(sets: QuestionSets) -> None:
    content = sets.larkfield.content
    everything = " ".join(
        [*(d.body for d in content.documents), *(m.content.text for m in content.messages)]
    )
    assert not [s for s in (*_ADDITIONS, *_INVENTIONS.values()) if s in everything]
    topics = {q.topic for q in sets.questions["practice"] if q.topic}
    assert topics == _INVENTIONS.keys()


def test_items_are_never_written_twice(capsys: pytest.CaptureFixture[str]) -> None:
    assert judging_items.main() == 1
    assert "REFUSED" in capsys.readouterr().out


def test_page_gives_nothing_away(file: ItemFile, sets: QuestionSets) -> None:
    html = page(sets, file)
    [data] = re.findall(r'<script id="data" type="application/json">(.*?)</script>', html, re.S)
    items = json.loads(data)["items"]

    assert len(items) == 50
    assert {key for item in items for key in item} == {
        "number",
        "role",
        "question",
        "expected",
        "says_unknown",
        "claims",
    }
    claim_keys = {key for item in items for claim in item["claims"] for key in claim}
    assert claim_keys == {"text", "passages", "missing"}
    # Freight can be damaged too, so the company's own texts do not count as a hint.
    around = html.replace(data, "")
    for word in ("damage", "adjust", "judge", "PRAC-", "chunk"):
        assert word.casefold() not in around.casefold(), "the page contains a hint"
    assert "PRAC-" not in html and "UNA-" not in html and "_value" not in html
    # It works without a network.
    assert not re.findall(r"(?:src|href)=|https?://|@import|fetch\(", html)


def results(file: ItemFile, *notes: str) -> str:
    codes = [f"{i.number:02}y{'y' if i.reply.claims else '-'}" for i in file.items]
    lines = [" ".join(codes[start : start + 10]) for start in range(0, 50, 10)]
    return "\n".join([f"grades {file.checksum[:12]}", *lines, *notes, "end"])


def test_grades_are_read_as_given(file: ItemFile) -> None:
    grades = parse(results(file, "note 03 a bit odd"), file)

    assert len(grades.grades) == 50
    assert grades.grades[2].note == "a bit odd"
    assert all(g.correct for g in grades.grades)
    assert HumanGrades.model_validate_json(grades.model_dump_json()) == grades


def test_incomplete_grades_are_refused(file: ItemFile) -> None:
    good = results(file)
    for bad, message in (
        (good.removesuffix("end"), "not complete"),
        (good.replace("01y", "01?"), "item 01 is not graded"),
        (good.replace(" 02y", " 03y"), "graded twice"),
        (good.replace(file.checksum[:12], "0" * 12), "other items"),
        ("", "not complete"),
    ):
        with pytest.raises(GradesError, match=message):
            parse(bad, file)


def test_saved_grades_are_never_replaced(
    monkeypatch: pytest.MonkeyPatch, tmp_path: object, capsys: pytest.CaptureFixture[str]
) -> None:
    from pathlib import Path

    folder = Path(str(tmp_path)) / "judging"
    folder.mkdir()
    (folder / "grades.json").write_text("mine", encoding="utf-8")
    monkeypatch.setattr(human_grades, "data_directory", lambda: folder.parent)
    monkeypatch.setattr(sys, "argv", ["human_grades"])

    assert human_grades.main() == 1
    assert (folder / "grades.json").read_text(encoding="utf-8") == "mine"
    assert "never replaced" in capsys.readouterr().out


def test_discussed_grades_are_known_and_stay_in_the_result(file: ItemFile) -> None:
    discussed = human_grades.Discussed.load().items
    grades = HumanGrades.load()

    assert set(discussed) <= {grade.number for grade in grades.grades}
    assert grades.items_checksum == file.checksum
    assert len(grades.grades) == 50


def test_corrections_leave_the_original_grades_alone() -> None:
    original, corrections = HumanGrades.load(), human_grades.Corrections.load()

    corrected = corrections.apply(original)

    changed = {
        after.number: after.backed
        for before, after in zip(original.grades, corrected.grades, strict=True)
        if before != after
    }
    assert changed == {13: False, 21: False, 27: True, 34: False, 44: True}
    assert [g.correct for g in corrected.grades] == [g.correct for g in original.grades]
    assert original == HumanGrades.load()
    with pytest.raises(GradesError, match="changes nothing"):
        corrections.apply(corrected)


# The choice


def score(agreed: int, too_generous: int) -> Agreement:
    strict = 30 - agreed - too_generous
    pairs = [Pair(True, True)] * agreed
    pairs += [Pair(False, True)] * too_generous + [Pair(True, False)] * strict
    return Agreement.of(pairs)


def test_rule_for_the_choice() -> None:
    good, limit = score(30, 0), score(27, 1)
    generous, weak = score(28, 2), score(26, 0)
    costs = {"cheap": Decimal(1), "dear": Decimal(2)}

    assert choose({"cheap": (limit, good), "dear": (good, good)}, costs) == "cheap"
    assert choose({"cheap": (good, generous), "dear": (limit, limit)}, costs) == "dear"
    assert choose({"cheap": (weak, good), "dear": (good, weak)}, costs) is None
    # Fewer than 30 items prove nothing.
    assert not Agreement.of([Pair(True, True)] * 29).passes


def test_reply_without_a_verdict_counts_as_no_agreement() -> None:
    counted = Agreement.of([Pair(True, True), Pair(True, None), Pair(False, True)])

    assert (counted.agreed, counted.total, counted.no_verdict) == (1, 3, 1)
    assert (counted.too_generous, counted.too_strict) == (1, 0)


def test_pairs() -> None:
    grade = human_grades.Grade(number=1, correct=True, backed=False)
    refusal = human_grades.Grade(number=2, correct=True, backed=None)
    unsupported = ClaimVerdict(True, False, "r")
    missing = ClaimVerdict(False, False, "r")
    verdicts = [
        Verdict(False, "judge", "r", (unsupported, missing)),
        Verdict(True, "code", "r", ()),
    ]

    correct, supported = pairs_of([grade, refusal], verdicts)

    assert correct == [Pair(True, False), Pair(True, True)]
    assert supported == [Pair(False, False), Pair(True, True)]


def test_a_judge_is_only_used_after_the_comparison(file: ItemFile) -> None:
    results = data_directory().joinpath("..", "results", "judges-test.json")
    if not results.is_file():
        assert CHOSEN is None
    else:
        assert json.loads(results.read_text(encoding="utf-8"))["chosen"] == CHOSEN


def test_what_a_report_says_about_the_judge_is_true() -> None:
    path = data_directory().joinpath("..", "results", "judges-baseline.json")
    fresh = json.loads(path.read_text(encoding="utf-8"))

    assert fresh["passes"], "a judge that failed makes the results provisional"
    assert CHOSEN is not None
    # The prompt that was tested is the one in use.
    assert fresh["judge"] == settings_of(CANDIDATES[CHOSEN])
    assert f"{fresh['correct']['agreed']} of 30 golden replies for correctness" in CHECKED
    assert f"{fresh['supported']['agreed']} of 30 for supported" in CHECKED
    assert fresh["correct"]["too_generous"] == fresh["supported"]["too_generous"] == 0


def test_model_of_an_item_has_no_hint_for_the_judge(file: ItemFile, sets: QuestionSets) -> None:
    item: Item = file.items[0]
    assert set(task_of(sets, item).__slots__) == {"question", "role", "expected", "reply"}

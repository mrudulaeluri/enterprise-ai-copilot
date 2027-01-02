"""The 30 claims for a person, and the text that the page gives back."""

import json
import re

import pytest

from evaluation.claims_to_grade import FOLDER, OF_EACH_KIND, RUNS, Items, choose, page, parse
from evaluation.recall import RESULTS

ITEMS = Items.model_validate_json((FOLDER / "items.json").read_text(encoding="utf-8"))


def text_of(grade: str = "y", **changes: str) -> str:
    codes = [f"{i.number:02}-{changes.get(f'n{i.number}', grade)}" for i in ITEMS.items]
    return "\n".join([f"grades {ITEMS.checksum[:12]}", *codes, "note 03 looks odd", "end"])


def test_half_of_the_claims_are_unsupported_for_the_judge() -> None:
    lines = {
        (run, line["id"]): line
        for run, file in RUNS.items()
        for line in json.loads((RESULTS / file).read_text(encoding="utf-8"))["lines"]
    }
    backed = [
        lines[i.run, i.question_id]["draft"][i.claim_number - 1]["backed"] for i in ITEMS.items
    ]

    assert (len(backed), backed.count(False)) == (2 * OF_EACH_KIND, OF_EACH_KIND)
    assert backed != sorted(backed) and backed != sorted(backed, reverse=True)


def test_page_and_items_do_not_show_what_the_judge_said() -> None:
    shown = page(ITEMS)
    data = json.loads(re.search(r'type="application/json">(.*?)</script>', shown, re.S)[1])  # type: ignore[index]

    assert [len(item["claims"]) for item in data["items"]] == [1] * 30
    fields = {key for item in data["items"] for key in item}
    assert fields == {"number", "role", "question", "expected", "says_unknown", "claims"}
    assert not re.search(r"FINL-\d|verifier-fresh", shown)
    saved = (FOLDER / "items.json").read_text(encoding="utf-8")
    assert not re.search(r'"(backed|judge|verdict|shown|factual)"', saved)


def test_grades_come_back() -> None:
    found = parse(text_of(n2="n"), ITEMS)

    assert [g.backed for g in found.grades[:3]] == [True, False, True]
    assert found.grades[2].note == "looks odd"


@pytest.mark.parametrize(
    "text",
    [text_of(n5="?"), text_of().replace("end", ""), text_of().replace("07-y", ""), "grades 0\nend"],
)
def test_incomplete_grades_are_refused(text: str) -> None:
    with pytest.raises(ValueError):
        parse(text, ITEMS)


def test_choice_is_random_but_fixed() -> None:
    line = {"id": "Q", "draft": [{"factual": True, "backed": n % 2 == 0} for n in range(60)]}
    assert choose([("run", line)]) == choose([("run", line)])

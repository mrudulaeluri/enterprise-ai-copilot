"""30 claims for a person to grade, to test the judge once more.

Run with: make claims-page               writes build/grading-claims.html
          make save-claim-grades         saves the text that the page gives you

About half of the claims are ones that the judge called unsupported. They come from the last
development run and the official run, as the agent wrote them. Neither the page nor the file of the
items says what the judge or the verifier thought. The result files do, so they should stay closed
until the grades are saved.
"""

import hashlib
import json
import random
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from copilot.agent.graph import AgentAnswer
from copilot.answers import Passage
from copilot.config import AssistantSettings
from copilot.verifier.check import cited
from evaluation.recall import RESULTS

FOLDER = Path(__file__).with_name("data") / "judging-claims"
RUNS = {
    "verifier-fresh-development": "verifier-fresh-development-20270102T013937Z.json",
    "verifier-fresh-official": "verifier-fresh-official-20270102T014636Z.json",
}
SEED = 30
OF_EACH_KIND = 15
RULE = (
    "Simple adding or subtracting of numbers from the sources is fine, and several sources can "
    "back one claim together.",
    "Another wording with the same meaning is fine. A detail that no source has means no.",
)
_GRADE = re.compile(r"(\d\d)-([yn?])")
_NOTE = re.compile(r"note (\d\d) (.{1,200})")


class _Strict(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Item(_Strict):
    number: int
    run: str
    question_id: str
    claim_number: int
    role: str
    question: str
    text: str
    passages: tuple[Passage, ...]


class Items(_Strict):
    items: tuple[Item, ...]

    @property
    def checksum(self) -> str:
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()


class Grade(_Strict):
    number: int
    backed: bool
    note: str | None = None


class Grades(_Strict):
    items_checksum: str
    grades: tuple[Grade, ...]


def choose(lines: Sequence[tuple[str, dict[str, Any]]]) -> list[tuple[str, str, int]]:
    """The run, the question and the number of each claim, in random order."""
    draw = random.Random(SEED)  # noqa: S311
    chosen = []
    for backed in (False, True):
        found = [
            (run, line["id"], number)
            for run, line in lines
            for number, claim in enumerate(line["draft"], 1)
            if claim["factual"] and claim["backed"] is backed
        ]
        chosen += draw.sample(found, OF_EACH_KIND)
    draw.shuffle(chosen)
    return chosen


def build(answers: Path) -> Items:
    """Only answers that are saved as they were judged. A few from the development run are not,
    because part of their calls came from the cache."""
    lines: dict[tuple[str, str], dict[str, Any]] = {}
    saved: dict[tuple[str, str], AgentAnswer] = {}
    for run, file in RUNS.items():
        for line in json.loads((RESULTS / file).read_text(encoding="utf-8"))["lines"]:
            text = (answers / run / f"{line['id']}.json").read_text(encoding="utf-8")
            answer = AgentAnswer.model_validate_json(text)
            if [c.text for c in answer.claims] == [c["claim"] for c in line["draft"]]:
                lines[run, line["id"]] = line
                saved[run, line["id"]] = answer
    chosen = choose([(run, line) for (run, _), line in lines.items()])
    items = []
    for number, (run, question_id, claim_number) in enumerate(chosen, 1):
        answer = saved[run, question_id]
        claim = answer.claims[claim_number - 1]
        items.append(
            Item(
                number=number,
                run=run,
                question_id=question_id,
                claim_number=claim_number,
                role=lines[run, question_id]["role"],
                question=answer.question,
                text=claim.text,
                passages=tuple(cited(claim, answer.passages)),
            )
        )
    return Items(items=tuple(items))


def page(items: Items) -> str:
    """The page of evaluation.grading_page with only one question for each claim."""
    data = {
        "checksum": items.checksum,
        "claims_only": True,
        "correct_rules": (),
        "backed_rules": RULE,
        "items": [
            {
                "number": item.number,
                "role": item.role,
                "question": item.question,
                "expected": "",
                "says_unknown": False,
                "claims": [
                    {
                        "text": item.text,
                        "passages": [
                            {
                                **p.model_dump(include={"title", "heading", "author", "text"}),
                                "container": p.container,
                                "date": p.day.isoformat(),
                                "status": p.status,
                            }
                            for p in item.passages
                        ],
                        "missing": [],
                    }
                ],
            }
            for item in items.items
        ],
    }
    text = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    template = Path(__file__).with_name("grading_page.html").read_text(encoding="utf-8")
    return template.replace("__DATA__", text)


def parse(text: str, items: Items) -> Grades:
    lines = [line.strip() for line in text.strip().splitlines() if line.strip()]
    if not lines or lines[-1] != "end":
        raise ValueError("the text is not complete, the last line has to be: end")
    if lines[0] != f"grades {items.checksum[:12]}":
        raise ValueError("these grades belong to other claims")
    notes = {int(m[1]): m[2] for line in lines[1:-1] if (m := _NOTE.fullmatch(line))}
    codes = [line for line in lines[1:-1] if not _NOTE.fullmatch(line)]
    found = [(int(m[1]), m[2]) for m in _GRADE.finditer(" ".join(codes))]
    wanted = [item.number for item in items.items]
    if [number for number, _ in found] != wanted or any(grade == "?" for _, grade in found):
        missing = sorted(set(wanted) - {number for number, grade in found if grade != "?"})
        raise ValueError(f"these claims need one grade each: {missing or 'some appear twice'}")
    return Grades(
        items_checksum=items.checksum,
        grades=tuple(Grade(number=n, backed=g == "y", note=notes.get(n)) for n, g in found),
    )


def main() -> int:
    file, grades = FOLDER / "items.json", FOLDER / "grades.json"
    match sys.argv[1:]:
        case ["items"]:
            if file.exists():
                print(f"REFUSED: {file} exists")
                return 1
            items = build(AssistantSettings().model_calls_folder / "evaluation")
            FOLDER.mkdir(exist_ok=True)
            file.write_text(items.model_dump_json(indent=1) + "\n", encoding="utf-8")
            print(f"Wrote {len(items.items)} claims to {file}")
        case ["page", target]:
            items = Items.model_validate_json(file.read_text(encoding="utf-8"))
            Path(target).parent.mkdir(parents=True, exist_ok=True)
            Path(target).write_text(page(items), encoding="utf-8")
            print(f"Wrote {Path(target).resolve()}")
        case ["save"]:
            if grades.exists():
                print(f"REFUSED: {grades} exists, and grades are never replaced")
                return 1
            items = Items.model_validate_json(file.read_text(encoding="utf-8"))
            try:
                found = parse(sys.stdin.read(), items)
            except ValueError as error:
                print(f"REFUSED: {error}")
                return 1
            grades.write_text(found.model_dump_json(indent=1) + "\n", encoding="utf-8")
            print(f"Saved {len(found.grades)} grades to {grades}")
        case _:
            print("usage: python -m evaluation.claims_to_grade items | page <file> | save")
            return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())

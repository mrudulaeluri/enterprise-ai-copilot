"""30 replies of a golden run that a person grades, as a fresh test of the refined judge.

Run with: python -m evaluation.baseline_items <result file of the golden run>

Nothing is damaged. The seed, the selection and the rule for passing were committed before the
golden run. The file with the items does not say which group a reply comes from, and it is
written only once.
"""

import hashlib
import json
import random
import sys
from collections.abc import Sequence
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import Any, Self

from pydantic import BaseModel, ConfigDict

from copilot.answers import Answer
from copilot.config import AssistantSettings
from evaluation.correctness import ReplyToGrade
from evaluation.questions import data_directory
from evaluation.recall import RESULTS

SEED = 36_001
ITEMS = 30
FOLDER = "judging-baseline"
# The judge passes if it agrees with the person on at least 27 of the 30, both for correctness
# and for supported claims, and is too generous at most once in each. compare_judges.Agreement
# has the same numbers and applies them.


class BaselineItem(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    number: int
    question_id: str
    reply: ReplyToGrade


class BaselineFile(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    seed: int
    result_file: str
    items: tuple[BaselineItem, ...]

    @classmethod
    def load(cls, directory: Traversable | None = None) -> Self:
        root = directory or data_directory().joinpath(FOLDER)
        return cls.model_validate_json(root.joinpath("items.json").read_text(encoding="utf-8"))

    @property
    def checksum(self) -> str:
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()


def can_be_chosen(line: dict[str, Any]) -> bool:
    """The judge decided the correctness, and there is at least one factual claim."""
    return line.get("decided_by") == "judge" and any(c["factual"] for c in line["claims"])


def has_problem(line: dict[str, Any]) -> bool:
    """The judge found the reply wrong, or a claim that is not backed."""
    return not line["correct"] or any(c["factual"] and not c["backed"] for c in line["claims"])


def choose(lines: Sequence[dict[str, Any]], seed: int = SEED, amount: int = ITEMS) -> list[str]:
    """Half with a problem and half without one, in mixed order. If one group is too small, all
    of it is taken and the other one fills up."""
    rng = random.Random(seed)  # noqa: S311
    usable = sorted((line for line in lines if can_be_chosen(line)), key=lambda x: str(x["id"]))
    problem = [str(line["id"]) for line in usable if has_problem(line)]
    fine = [str(line["id"]) for line in usable if not has_problem(line)]
    if len(usable) < amount:
        raise ValueError(f"only {len(usable)} replies can be chosen, not {amount}")
    from_problem = min(len(problem), max(amount // 2, amount - len(fine)))
    chosen = rng.sample(problem, from_problem) + rng.sample(fine, amount - from_problem)
    rng.shuffle(chosen)
    return chosen


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: python -m evaluation.baseline_items <result file>")
        return 2
    path = Path(str(data_directory().joinpath(FOLDER, "items.json")))
    if path.exists():
        print(f"REFUSED: {path} exists. Changing it would make the grades worthless.")
        return 1
    result_file = Path(sys.argv[1]).name
    result = json.loads((RESULTS / result_file).read_text(encoding="utf-8"))
    lines = {line["id"]: line for line in result["questions"]}
    folder = AssistantSettings().model_calls_folder / "evaluation" / "golden-naive"
    items = []
    for number, question_id in enumerate(choose(result["questions"]), 1):
        saved = json.loads((folder / f"{question_id}.json").read_text(encoding="utf-8"))
        reply = ReplyToGrade.of(Answer.model_validate(saved["answer"]))
        if [c.text for c in reply.claims] != [c["claim"] for c in lines[question_id]["reply"]]:
            raise ValueError("a saved reply is not the one that was graded")
        items.append(BaselineItem(number=number, question_id=question_id, reply=reply))
    built = BaselineFile(seed=SEED, result_file=result_file, items=tuple(items))
    path.parent.mkdir(exist_ok=True)
    content = json.dumps(json.loads(built.model_dump_json()), ensure_ascii=False, indent=1)
    path.write_text(content + "\n", encoding="utf-8")
    print(f"Wrote {len(items)} items")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Compare the judge's verdicts in the golden run with the grades of a person, once.

Run with: python -m evaluation.compare_baseline

It makes no model call: the verdicts are those in the saved result of the golden run.
"""

import json
import sys
from collections.abc import Sequence
from typing import Any

from evaluation.baseline_items import FOLDER, BaselineFile, has_problem
from evaluation.compare_judges import Agreement, agreement_as_json, pairs_of, passes
from evaluation.human_grades import Grade, HumanGrades
from evaluation.judge import ClaimVerdict, Verdict
from evaluation.questions import data_directory
from evaluation.recall import RESULTS


def verdict_of(line: dict[str, Any]) -> Verdict:
    return Verdict(
        line["correct"],
        line["decided_by"],
        line["reason"],
        tuple(ClaimVerdict(c["factual"], c["backed"], c["reason"]) for c in line["claims"]),
    )


def compare(grades: Sequence[Grade], lines: Sequence[dict[str, Any]]) -> dict[str, Any]:
    verdicts = [verdict_of(line) for line in lines]
    correct, supported = pairs_of(grades, verdicts)
    everything = Agreement.of(correct), Agreement.of(supported)
    groups = {}
    for name, wanted in (("judge_found_a_problem", True), ("judge_found_none", False)):
        chosen = [i for i, line in enumerate(lines) if has_problem(line) == wanted]
        groups[name] = {
            "correct": agreement_as_json(Agreement.of([correct[i] for i in chosen])),
            "supported": agreement_as_json(Agreement.of([supported[i] for i in chosen])),
        }
    disagreements = []
    for given, line, verdict, c, s in zip(grades, lines, verdicts, correct, supported, strict=True):
        base = {"item": given.number, "question_id": line["id"], "note": given.note}
        if c.person != c.judge:
            disagreements.append(
                {**base, "about": "correct", "person": c.person, "judge_reason": verdict.reason}
            )
        if s.person != s.judge:
            reasons = [
                f"claim {n}: {check.reason}"
                for n, check in enumerate(verdict.claims, 1)
                if s.judge or (check.is_factual and not check.backed)
            ]
            disagreements.append(
                {**base, "about": "supported", "person": s.person, "judge_reason": reasons}
            )
    return {
        "passes": passes(everything),
        "correct": agreement_as_json(everything[0]),
        "supported": agreement_as_json(everything[1]),
        "by_group": groups,
        "disagreements": disagreements,
    }


def main() -> int:
    path = RESULTS / "judges-baseline.json"
    if path.exists():
        print(f"REFUSED: {path} exists. The comparison is made only once.")
        return 1
    file = BaselineFile.load()
    given = HumanGrades.load(data_directory().joinpath(FOLDER))
    if given.items_checksum != file.checksum:
        print("REFUSED: the grades belong to other items")
        return 1
    run = json.loads((RESULTS / file.result_file).read_text(encoding="utf-8"))
    lines = {line["id"]: line for line in run["questions"]}
    result = {
        "result_file": file.result_file,
        "judge": {k: v for k, v in run["judge"].items() if k != "caveat"},
        "items_checksum": file.checksum,
        "note": "Half of the replies were picked because the judge had found a problem, as far as "
        "there were enough. So this is not the agreement over the whole golden set.",
        **compare(given.grades, [lines[item.question_id] for item in file.items]),
    }
    text = json.dumps(result, indent=2, ensure_ascii=False)
    path.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())

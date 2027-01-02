"""Writes the page on which a person grades the 50 replies, or the 30 golden ones.

Run with: python -m evaluation.grading_page <file> [baseline]

The page is one file that needs no network. It contains only what the person should see: not
which replies are damaged, how the items are split, or the IDs that would show it.
"""

import json
import sys
from pathlib import Path
from typing import Any

from copilot.answers import Outcome
from evaluation.baseline_items import BaselineFile
from evaluation.judge import expected_text
from evaluation.judging_items import AnyFile, AnyItem, ItemFile, task_of
from evaluation.questions import QuestionSets, load_question_sets

_TEMPLATE = Path(__file__).with_name("grading_page.html")

# The clarifications of docs/evaluation.md in plain words, for the golden replies.
CORRECT_RULES = (
    "Extra details do not make a reply wrong if it clearly gives the expected answer and "
    "nothing contradicts it. Extras without backing only count in the second question.",
)
BACKED_RULES = (
    "A figure for a certain time, such as a budget, a rate or a result, needs a passage about "
    "that same time.",
    "Several cited passages can back one claim together.",
    "Simple adding or subtracting of numbers from the cited passages is fine.",
    "A lasting fact, such as a name, a place, a phone number or a rule, stays backed by an older "
    "passage, unless another passage shown for this reply says that it changed.",
    "Extra details are fine if their passages back them. An extra without backing means no here, "
    "but it does not make the answer wrong.",
)


def shown(sets: QuestionSets, item: AnyItem) -> dict[str, Any]:
    task, reply = task_of(sets, item), item.reply
    return {
        "number": item.number,
        "role": task.role,
        "question": task.question,
        "expected": expected_text(task.expected),
        "says_unknown": reply.outcome is Outcome.NOT_IN_PASSAGES,
        "claims": [
            {
                "text": claim.text,
                "passages": [
                    {
                        "title": passage.title,
                        "heading": passage.heading,
                        "container": passage.container,
                        "author": passage.author,
                        "date": passage.day.isoformat(),
                        "status": passage.status,
                        "text": passage.text,
                    }
                    for passage in reply.cited_by(claim)
                ],
                "missing": [c.number for c in claim.citations if c.chunk_id is None],
            }
            for claim in reply.claims
        ],
    }


def page(sets: QuestionSets, file: AnyFile) -> str:
    fresh = isinstance(file, BaselineFile)
    data = {
        "checksum": file.checksum,
        "correct_rules": CORRECT_RULES if fresh else (),
        "backed_rules": BACKED_RULES if fresh else (),
        "items": [shown(sets, item) for item in file.items],
    }
    # No text can end the script element that holds the data.
    text = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    return _TEMPLATE.read_text(encoding="utf-8").replace("__DATA__", text)


def main() -> int:
    if len(sys.argv) not in (2, 3) or sys.argv[2:] not in ([], ["baseline"]):
        print("usage: python -m evaluation.grading_page <file> [baseline]")
        return 2
    path = Path(sys.argv[1])
    path.parent.mkdir(parents=True, exist_ok=True)
    file: AnyFile = BaselineFile.load() if sys.argv[2:] else ItemFile.load()
    path.write_text(page(load_question_sets(), file), encoding="utf-8")
    print(f"Wrote {path.resolve()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

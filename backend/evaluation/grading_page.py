"""Writes the page on which a person grades the 50 replies.

Run with: python -m evaluation.grading_page <file>

The page is one file that needs no network. It contains only what the person should see: not
which replies are damaged, how the items are split, or the IDs that would show it.
"""

import json
import sys
from pathlib import Path
from typing import Any

from copilot.answers import Outcome
from evaluation.judge import expected_text
from evaluation.judging_items import Item, ItemFile, task_of
from evaluation.questions import QuestionSets, load_question_sets

_TEMPLATE = Path(__file__).with_name("grading_page.html")


def shown(sets: QuestionSets, item: Item) -> dict[str, Any]:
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


def page(sets: QuestionSets, file: ItemFile) -> str:
    data = {"checksum": file.checksum, "items": [shown(sets, item) for item in file.items]}
    # No text can end the script element that holds the data.
    text = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    return _TEMPLATE.read_text(encoding="utf-8").replace("__DATA__", text)


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: python -m evaluation.grading_page <file>")
        return 2
    path = Path(sys.argv[1])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(page(load_question_sets(), ItemFile.load()), encoding="utf-8")
    print(f"Wrote {path.resolve()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

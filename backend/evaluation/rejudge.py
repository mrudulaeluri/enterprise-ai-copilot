"""Judge the saved answers of the earlier agent again, now with complete sources.

Run with: python -m evaluation.rejudge <folder of saved answers> <name of the result>

A saved source now has its author and the meaning of the columns. The answers are the same as
before, so a verdict changes only because the judge sees more.
"""

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

from copilot.agent.graph import AgentAnswer
from copilot.anthropic_client import AnthropicClient
from copilot.call_log import dollars
from copilot.config import AssistantSettings
from copilot.metered_model import start_run
from evaluation.correctness import ReplyToGrade
from evaluation.judge import CANDIDATES, CHOSEN, Task, Verdict, grade
from evaluation.questions import Question, load_question_sets
from evaluation.recall import RESULTS
from evaluation.run import items_of


def main() -> int:
    folder, name = Path(sys.argv[1]), sys.argv[2]
    settings = AssistantSettings()
    if settings.anthropic_api_key is None or CHOSEN is None:
        print("COPILOT_ANTHROPIC_API_KEY is empty, set it in .env")
        return 1
    sets = load_question_sets()
    items, _ = items_of(sets, "practice")
    model = start_run(AnthropicClient(settings.anthropic_api_key, timeout=60), settings)

    def one(number: int) -> Verdict:
        item = items[number]
        assert isinstance(item.source, Question)  # noqa: S101
        text = (folder / f"{item.id}.json").read_text(encoding="utf-8")
        reply = ReplyToGrade.of(AgentAnswer.model_validate_json(text))
        task = Task(item.text, item.role, sets.answers(item.source), reply)
        judge = CANDIDATES[CHOSEN or ""]
        return grade(task, judge, model, settings.current_date, f"judge {CHOSEN}")

    with ThreadPoolExecutor(8) as pool:
        verdicts = dict(zip([i.id for i in items], pool.map(one, range(len(items))), strict=True))
    factual = [claim for verdict in verdicts.values() for claim in verdict.factual]
    bad = {item_id: verdict.unsupported for item_id, verdict in verdicts.items()}
    report = {
        "correct": sum(verdict.correct for verdict in verdicts.values()),
        "wrong": [item_id for item_id, verdict in verdicts.items() if not verdict.correct],
        "claims": len(factual),
        "unsupported": {
            item_id: [claim.reason for claim in claims] for item_id, claims in bad.items() if claims
        },
    }
    print(json.dumps(report, indent=1, ensure_ascii=False))
    print(f"This run spent {dollars(model.spent())}.")
    path = RESULTS / f"{name}-{datetime.now(UTC):%Y%m%dT%H%M%SZ}.json"
    path.write_text(json.dumps(report, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())

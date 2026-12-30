"""Asks the 240 questions of the final search test, once.

Run with: python -m evaluation.final_test <setting>

The current search and the setting get the same questions in the same databases as in
evaluation/search_lab.py. The setting passes if it finds more questions within the first 5
results, and if the exact one-sided sign test on the questions that only one of the two finds
gives a p value below 0.05. Which questions were missed is neither printed nor saved.
"""

import argparse
import json
import math
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from evaluation.final_questions import check_final, rank_of_source
from evaluation.frozen import check_frozen, checksums
from evaluation.questions import PassageQuestion, QuestionSets, load_question_sets
from evaluation.recall import RESULTS, current_commit
from evaluation.search_lab import CHUNK_TOKENS, SETTINGS, connect_as_app, prepare, search

K = 5
LEVEL = 0.05


def sign_test(more: int, fewer: int) -> float:
    """How likely at least this many wins are if both sides were equally good."""
    total = more + fewer
    return sum(math.comb(total, wins) for wins in range(more, total + 1)) / (1 << total)


def compare(
    questions: Sequence[PassageQuestion], before: Sequence[bool], after: Sequence[bool]
) -> dict[str, Any]:
    """The totals, how many questions only one side found, and the decision."""

    def counts(name: str, value: str) -> dict[str, int]:
        chosen = [i for i, q in enumerate(questions) if getattr(q, name) == value]
        return {
            "questions": len(chosen),
            "current": sum(before[i] for i in chosen),
            "setting": sum(after[i] for i in chosen),
        }

    only_after = sum(b and not a for a, b in zip(before, after, strict=True))
    only_before = sum(a and not b for a, b in zip(before, after, strict=True))
    p = sign_test(only_after, only_before)
    return {
        "questions": len(questions),
        "current": sum(before),
        "setting": sum(after),
        "only_the_setting": only_after,
        "only_current": only_before,
        "p_one_sided": p,
        "passed": sum(after) > sum(before) and p < LEVEL,
        "by_role": {r: counts("role", r) for r in dict.fromkeys(q.role for q in questions)},
        "by_kind": {k: counts("kind", k) for k in ("document", "slack")},
    }


def _found(sets: QuestionSets, name: str) -> list[bool]:
    setting = SETTINGS[name]
    with connect_as_app(prepare(sets, setting.model)) as connection:
        return [
            rank_of_source(q, search(connection, setting, q.question, q.role, K)) is not None
            for q in sets.final
        ]


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m evaluation.final_test")
    parser.add_argument("setting", choices=sorted(SETTINGS.keys() - {"current"}))
    name: str = parser.parse_args().setting
    sets = load_question_sets()
    commit = current_commit()
    if earlier := sorted(RESULTS.glob("search-final-*.json")):
        print(f"REFUSED: the questions were already asked, see {earlier[0].name}")
        return 1
    if commit["uncommitted_changes"]:
        print("REFUSED: commit everything first")
        return 1
    if problems := [*check_frozen(sets), *check_final(sets)]:
        print(f"REFUSED: {problems[0]}")
        return 1
    result = compare(sets.final, _found(sets, "current"), _found(sets, name))
    now = datetime.now(UTC)
    report = {
        "date": now.isoformat(timespec="seconds"),
        "commit": commit,
        "checksum": checksums(sets)["final"],
        "chunk_tokens": CHUNK_TOKENS,
        "setting_name": name,
        "embedding_model": SETTINGS[name].model.model,
        **result,
    }
    path = RESULTS / f"search-final-{now:%Y%m%dT%H%M%SZ}.json"
    path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    print(f"Saved {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

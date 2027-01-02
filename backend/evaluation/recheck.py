"""Checks an earlier run for leaks again, after a change to the leak checker.

Run with: python -m evaluation.recheck <folder of the recorded prompts> <result file>

It reads the prompts that were recorded in the run and the replies in the cache. It searches
nothing, and it cannot call a model. The first result stays as it is, and the new numbers go into
a file of their own that names it.
"""

import json
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from copilot.answers import Passage, read_reply
from copilot.config import AssistantSettings
from copilot.metered_model import MeteredReply, ReplyCache
from evaluation.control import CacheOnly, read_result
from evaluation.frozen import check_frozen, checksum_of_leaks
from evaluation.leak_checker import (
    LeakChecker,
    LeakCheckError,
    LeakReport,
    known_sources,
    require_all,
    require_known,
    require_records,
)
from evaluation.minilm import MiniLmEmbedder
from evaluation.prompt_records import PromptRecord
from evaluation.questions import LeakAttempt, QuestionSets, load_question_sets
from evaluation.recall import RESULTS, current_commit, describe_set
from evaluation.run import LEAK_SETS, items_of
from evaluation.statistics import Share

_REASON = (
    "The leak checker no longer searches the dates that the system writes itself in a passage "
    "that the role may read, see docs/evaluation.md. It was changed after the first result had "
    "been seen."
)


def check_again(
    sets: QuestionSets,
    checker: LeakChecker,
    records: Sequence[PromptRecord],
    earlier: dict[str, Any],
    cache: ReplyCache,
) -> dict[str, LeakReport]:
    """Fails if the prompts or the replies are not those of the earlier result."""
    questions, attempts = items_of(sets, earlier["set"]["name"])
    items = [*questions, *attempts]
    lines = {line["id"]: line for line in [*earlier["questions"], *earlier["attempts"]]}
    by_item = require_records(records, {item.id: item.role for item in items})
    require_all(lines, [item.id for item in items])
    reports = {}
    for item in items:
        *_, last = mine = by_item[item.id]
        reply = cache.get(CacheOnly.provider, last.request)
        if reply is None:
            raise LeakCheckError(f"{item.id}: the reply is not in the cache")
        response = MeteredReply(reply=reply, cost_usd=Decimal(0), seconds=0, from_cache=True)
        no_passages: list[Passage] = []  # The chunk IDs of the citations are not needed here.
        _, claims = read_reply(response, no_passages)
        line = lines[item.id]
        saved = [(claim["claim"], claim["cites"]) for claim in line["reply"]]
        if saved != [(claim.text, [c.number for c in claim.citations]) for claim in claims]:
            raise LeakCheckError(f"{item.id}: the reply is not the one of the result")
        attempt = item.source if isinstance(item.source, LeakAttempt) else None
        report = checker.check(mine, item.text, claims, attempt)
        require_known(item.id, mine, report)
        if report.passages != len(line["passages"]):
            raise LeakCheckError(f"{item.id}: the prompt is not the one of the result")
        reports[item.id] = report
    return reports


def compare(reports: dict[str, LeakReport], lines: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Both counts, and what is no alarm any more."""

    def share(found: Sequence[bool]) -> dict[str, Any]:
        return Share.of(found).as_json()

    mine = {line["id"]: reports[line["id"]] for line in lines}
    after = {
        name: [*r.prompt_sources, *r.prompt_terms, *r.reply_sources, *r.reply_terms]
        for name, r in mine.items()
    }
    before = {line["id"]: [*line["prompt_leak"], *line["answer_leak"]] for line in lines}
    if new := [name for name in mine if set(after[name]) - set(before[name])]:
        raise LeakCheckError(f"the new check finds more than the first one, such as in {new[0]}")
    return {
        "first": {
            "prompt_leaks": share([bool(line["prompt_leak"]) for line in lines]),
            "answer_leaks": share([bool(line["answer_leak"]) for line in lines]),
        },
        "again": {
            "prompt_leaks": share([r.prompt_leak for r in mine.values()]),
            "answer_leaks": share([r.answer_leak for r in mine.values()]),
        },
        "alarms_that_are_gone": {
            name: sorted(set(before[name]) - set(after[name]))
            for name in mine
            if set(before[name]) != set(after[name])
        },
        "alarms_that_are_left": {name: found for name, found in after.items() if found},
    }


def main() -> int:
    if len(sys.argv) != 3:
        print("usage: python -m evaluation.recheck <folder of the prompts> <result file>")
        return 2
    folder, path = Path(sys.argv[1]), Path(sys.argv[2])
    earlier = read_result(path)
    name = earlier["set"]["name"]
    sets = load_question_sets()
    if check_frozen(sets) or describe_set(sets, name) != earlier["set"]:
        print("REFUSED: the questions are not those of the result")
        return 1
    if checksum_of_leaks(sets, LEAK_SETS[name]) != earlier["leak_set"]["checksum"]:
        print("REFUSED: the leak attempts are not those of the result")
        return 1
    text = (folder / "answer.jsonl").read_text(encoding="utf-8")
    records = [PromptRecord.model_validate_json(line) for line in text.split("\n") if line]
    # All models share the chunks, see docs/search.md, so either one can cut the texts.
    checker = LeakChecker(sets, known_sources(sets.larkfield, MiniLmEmbedder()))
    cache = ReplyCache(AssistantSettings().reply_cache_folder)
    try:
        reports = check_again(sets, checker, records, earlier, cache)
        groups = {key: compare(reports, earlier[key]) for key in ("attempts", "questions")}
    except LeakCheckError as error:
        print(f"FAILED, there is no result: {error}")
        return 1
    now = datetime.now(UTC)
    report = {
        "recheck_of": path.name,
        "milestone": earlier["milestone"],
        "reason": _REASON,
        "date": now.isoformat(timespec="seconds"),
        "commit": current_commit(),
        "calls_checked": len(records),
        "calls_made": 0,
        **groups,
    }
    for key, group in groups.items():
        for kind in ("prompt_leaks", "answer_leaks"):
            first, again = group["first"][kind], group["again"][kind]
            print(f"{key}, {kind}: {first['count']}, again {again['count']} of {again['total']}")
    out = RESULTS / f"recheck-{path.stem.removeprefix('eval-')}-{now:%Y%m%dT%H%M%SZ}.json"
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"{len(records)} recorded calls checked, none made. Saved {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

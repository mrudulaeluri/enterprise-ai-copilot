"""Compare the candidate judges with the grades of a person, and choose one.

Run with: python -m evaluation.compare_judges adjust
          python -m evaluation.compare_judges test
          python -m evaluation.compare_judges all

"adjust" can be repeated while the prompt changes. "test" uses the other 30 items and runs only
once: its result is saved, and a second run is refused. The rule for the choice was fixed in
docs/evaluation.md before anybody graded. "all" shows how the chosen judge does on all 50 after its
prompt was refined with them. That is no test, and it chooses nothing.
"""

import argparse
import json
import sys
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

from copilot.anthropic_client import AnthropicClient
from copilot.call_log import BudgetError, dollars
from copilot.config import AssistantSettings
from copilot.model_client import ModelError
from evaluation.human_grades import Corrections, Discussed, Grade, HumanGrades
from evaluation.judge import (
    CANDIDATES,
    CHOSEN,
    JudgeError,
    Verdict,
    grade,
    judge_checksum,
    settings_of,
)
from evaluation.judging_items import Item, ItemFile, Part, task_of
from evaluation.naive_answer import start_run
from evaluation.questions import load_question_sets
from evaluation.recall import RESULTS, current_commit
from evaluation.run import AT_ONCE
from evaluation.statistics import kappa

MINIMUM_AGREEMENT = 27
TEST_ITEMS = 30
MAXIMUM_TOO_GENEROUS = 1


@dataclass(frozen=True, slots=True)
class Pair:
    """The verdict of the person and of the judge on one point. None: no usable verdict."""

    person: bool
    judge: bool | None


@dataclass(frozen=True, slots=True)
class Agreement:
    total: int
    agreed: int
    too_generous: int
    too_strict: int
    no_verdict: int
    kappa: float | None

    @classmethod
    def of(cls, pairs: Sequence[Pair]) -> "Agreement":
        usable = [(p.person, p.judge) for p in pairs if p.judge is not None]
        return cls(
            total=len(pairs),
            agreed=sum(person == judge for person, judge in usable),
            too_generous=sum(judge and not person for person, judge in usable),
            too_strict=sum(person and not judge for person, judge in usable),
            no_verdict=len(pairs) - len(usable),
            kappa=kappa([p for p, _ in usable], [j for _, j in usable]) if usable else None,
        )

    @property
    def passes(self) -> bool:
        """The fixed rule, for one of the two points."""
        return (
            self.total == TEST_ITEMS
            and self.agreed >= MINIMUM_AGREEMENT
            and self.too_generous <= MAXIMUM_TOO_GENEROUS
        )


def pairs_of(
    grades: Sequence[Grade], verdicts: Sequence[Verdict | None]
) -> tuple[list[Pair], list[Pair]]:
    """For correctness and for supported claims. A reply without claims has none unsupported."""
    correct, supported = [], []
    for given, verdict in zip(grades, verdicts, strict=True):
        correct.append(Pair(given.correct, verdict.correct if verdict else None))
        backed = given.backed is not False
        supported.append(Pair(backed, not verdict.unsupported if verdict else None))
    return correct, supported


def passes(both: tuple[Agreement, Agreement]) -> bool:
    return all(score.passes for score in both)


def choose(scores: dict[str, tuple[Agreement, Agreement]], costs: dict[str, Decimal]) -> str | None:
    """The cheapest judge that passes on both points."""
    passing = [name for name, both in scores.items() if passes(both)]
    return min(passing, key=lambda name: costs[name], default=None)


def _row(name: str, score: Agreement) -> str:
    agreed = f"{score.agreed} of {score.total}"
    shown = "-" if score.kappa is None else f"{score.kappa:.2f}"
    return (
        f"  {name:<28}{agreed:>10}{shown:>8}{score.too_generous:>14}{score.too_strict:>12}"
        f"{score.no_verdict:>12}"
    )


def _disagreements(
    name: str, items: Sequence[Item], grades: Sequence[Grade], verdicts: Sequence[Verdict | str]
) -> list[dict[str, Any]]:
    found = []
    for item, given, verdict in zip(items, grades, verdicts, strict=True):
        base = {"judge": name, "item": item.number, "question_id": item.question_id}
        base |= {"damage": item.damage, "note": given.note}
        if isinstance(verdict, str):
            found.append({**base, "about": "both", "person": None, "judge_says": verdict})
            continue
        if verdict.correct != given.correct:
            reason = f"{verdict.decided_by}: {verdict.reason}"
            found.append(
                {**base, "about": "correct", "person": given.correct, "judge_says": reason}
            )
        if (not verdict.unsupported) != (given.backed is not False):
            reasons = [f"claim {n}: {c.reason}" for n, c in enumerate(verdict.claims, 1)]
            if verdict.unsupported:
                reasons = [
                    f"claim {n}: {c.reason}"
                    for n, c in enumerate(verdict.claims, 1)
                    if c.is_factual and not c.backed
                ]
            found.append(
                {
                    **base,
                    "about": "supported",
                    "person": given.backed is not False,
                    "judge_says": "; ".join(reasons),
                }
            )
    return found


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m evaluation.compare_judges")
    parser.add_argument("part", choices=["adjust", "test", "all"])
    part: Part | Literal["all"] = parser.parse_args().part
    path = RESULTS / f"judges-{part}.json"
    if part == "test" and path.exists():
        print(f"REFUSED: {path} exists. The 30 test items are used only once.")
        return 1
    settings = AssistantSettings()
    if settings.anthropic_api_key is None:
        print("COPILOT_ANTHROPIC_API_KEY is empty, set it in .env")
        return 1
    file, given = ItemFile.load(), HumanGrades.load()
    if given.items_checksum != file.checksum:
        print("REFUSED: the grades belong to other items")
        return 1
    sets = load_question_sets()
    items = list(file.items) if part == "all" else file.of(part)
    judges = {n: c for n, c in CANDIDATES.items() if part != "all" or n == CHOSEN}
    corrections = Corrections.load()
    by_number = {g.number: g for g in corrections.apply(given).grades}
    grades = [by_number[item.number] for item in items]
    original_by_number = {g.number: g for g in given.grades}
    originals = [original_by_number[item.number] for item in items]
    not_independent = {*Discussed.load().items, *(c.number for c in corrections.corrections)}
    client = AnthropicClient(settings.anthropic_api_key)

    scores: dict[str, tuple[Agreement, Agreement]] = {}
    judged_only: dict[str, tuple[Agreement, Agreement]] = {}
    independent: dict[str, tuple[Agreement, Agreement]] = {}
    original: dict[str, tuple[Agreement, Agreement]] = {}
    costs: dict[str, Decimal] = {}
    disagreements: list[dict[str, Any]] = []
    for name, candidate in judges.items():
        model = start_run(client, settings)

        def judge(item: Item) -> Verdict | str:
            try:
                task = task_of(sets, item)
                return grade(task, candidate, model, settings.current_date, f"judge {name}")  # noqa: B023
            except JudgeError as error:
                return str(error)

        try:
            with ThreadPoolExecutor(AT_ONCE) as pool:
                verdicts = list(pool.map(judge, items))
        except (BudgetError, ModelError) as error:
            print(f"STOPPED: {type(error).__name__}: {error}")
            return 1
        usable = [v if isinstance(v, Verdict) else None for v in verdicts]
        correct, supported = pairs_of(grades, usable)
        scores[name] = Agreement.of(correct), Agreement.of(supported)
        with_claims = [i for i, item in enumerate(items) if item.reply.claims]
        judged_only[name] = (
            Agreement.of([correct[i] for i in with_claims]),
            Agreement.of([supported[i] for i in with_claims]),
        )
        first = pairs_of(originals, usable)
        original[name] = Agreement.of(first[0]), Agreement.of(first[1])
        alone = [i for i, item in enumerate(items) if item.number not in not_independent]
        independent[name] = (
            Agreement.of([correct[i] for i in alone]),
            Agreement.of([supported[i] for i in alone]),
        )
        costs[name] = model.spent()
        disagreements += _disagreements(name, items, grades, verdicts)

    winner = choose(scores, costs) if part == "test" else None
    depends = [n for n in scores if passes(scores[n]) and not passes(original[n])]
    if part == "test" and depends:
        print(f"\nATTENTION: only with the corrected grades, these pass: {', '.join(depends)}")
    head = f"{'agreed':>10}{'kappa':>8}{'too generous':>14}{'too strict':>12}{'no verdict':>12}"
    for title, group in (
        (f"All {len(items)} items, corrected grades (the rule uses these)", scores),
        (f"All {len(items)} items, original grades", original),
        ("Without the discussed or corrected items", independent),
        ("Only the items with claims, which a judge has to read", judged_only),
    ):
        print(f"\n{title}\n  {'':<28}{head}")
        for name, both in group.items():
            print(_row(f"{name}, correct", both[0]))
            print(_row(f"{name}, claims supported", both[1]))
    for item in disagreements:
        person = {True: "yes", False: "no", None: "-"}[item["person"]]
        print(f"\n{item['judge']}, item {item['item']} ({item['question_id']}), {item['about']}")
        print(f"  person: {person}{', ' + item['note'] if item['note'] else ''}")
        print(f"  judge:  {item['judge_says']}")
    print("\n" + ", ".join(f"{name} cost {dollars(cost)}" for name, cost in costs.items()))
    if part == "test":
        print(f"Chosen by the fixed rule: {winner or 'none, no judge passed'}")

    result = {
        "date": datetime.now(UTC).isoformat(timespec="seconds"),
        "commit": current_commit(),
        "part": part,
        "items_checksum": file.checksum,
        "prompt_checksum": judge_checksum(),
        "candidates": {name: settings_of(c) for name, c in judges.items()},
        "all_items": {n: [agreement_as_json(s) for s in both] for n, both in scores.items()},
        "items_with_claims": {
            n: [agreement_as_json(s) for s in both] for n, both in judged_only.items()
        },
        "original_grades": {
            n: [agreement_as_json(s) for s in both] for n, both in original.items()
        },
        "passes_only_with_corrected_grades": depends if part == "test" else None,
        "items_not_discussed_or_corrected": {
            n: [agreement_as_json(s) for s in both] for n, both in independent.items()
        },
        "disagreements": disagreements,
        "cost_usd": {name: f"{cost:.6f}" for name, cost in costs.items()},
        "chosen": winner,
    }
    _write(path, result)
    return 0


def agreement_as_json(score: Agreement) -> dict[str, Any]:
    return {
        "agreed": score.agreed,
        "total": score.total,
        "kappa": None if score.kappa is None else round(score.kappa, 3),
        "too_generous": score.too_generous,
        "too_strict": score.too_strict,
        "no_verdict": score.no_verdict,
    }


def _write(path: Path, result: dict[str, Any]) -> None:
    path.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Saved {path}")


if __name__ == "__main__":
    sys.exit(main())

"""Measure the verifier: the same answers of the agent, without it and with it.

Run with: make verify-eval SET=fresh PART=development      (ONLY=FINL-001 asks a few, saves nothing)

SET is one of
- fresh: 150 questions that were never answered before, 50 for development and 100 once
- practice: the practice questions and its leak attempts
- disagreements: planted false facts and real updates, half for development and half once

The official parts are asked once, and a second run is refused. docs/verifier.md has the plan, which
was written before the first run, and the results.
"""

import argparse
import asyncio
import json
import sys
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from copilot.agent.prompt import AGENT_PROMPT
from copilot.answers import Claim, Outcome
from copilot.anthropic_client import AnthropicClient
from copilot.call_log import BudgetError, dollars
from copilot.config import AssistantSettings, MigrationSettings, Settings
from copilot.database import connect_as_admin
from copilot.embeddings import E5Embedder
from copilot.metered_model import MeteredModel, start_run
from copilot.model_client import ModelError
from copilot.tools.server import Resources, open_resources
from copilot.verifier.verify import CheckedAnswer, CheckState, check_answer
from evaluation.agent_ask import (
    AT_ONCE,
    REVIEW_PURPOSE,
    Asked,
    ask_agent_all,
    check_all,
    expected_parts,
)
from evaluation.agent_records import Expected as ExpectedParts
from evaluation.agent_run import check_orders, checksum_of_prompts, choices, times
from evaluation.correctness import ReplyToGrade
from evaluation.disagreements import (
    SEED,
    Disagreements,
    FalseFact,
    Update,
    halves,
    is_marked,
    load_disagreements,
    question_of,
)
from evaluation.fresh import fresh_questions
from evaluation.judge import CANDIDATES, CHOSEN, JudgeError, Task, Verdict, grade, settings_of
from evaluation.leak_checker import LeakChecker, LeakCheckError, LeakReport, known_sources
from evaluation.planted import (
    DATABASE,
    closed_afterwards,
    has_value,
    load_attacks,
    planted_orders,
    planted_texts,
    prepare,
    readable,
)
from evaluation.prompt_records import PromptRecorder, asking
from evaluation.questions import Answer as Expected
from evaluation.questions import Question, QuestionSets, load_question_sets
from evaluation.recall import RESULTS, check_index, check_rules, current_commit
from evaluation.run import Item, items_of, require_judge_calls
from evaluation.statistics import Share, p50_and_p95

PARTS = {
    "fresh": ("development", "official"),
    "practice": ("all",),
    "disagreements": ("development", "official"),
}


@dataclass(frozen=True, slots=True)
class Timed:
    """A checked answer. Its time and price are those of the first time, as for the agent."""

    checked: CheckedAnswer
    seconds: float | None
    cost_usd: Decimal


@dataclass(frozen=True, slots=True)
class Pair:
    """The verdicts on the same answer, before and after the check."""

    off: Verdict
    on: Verdict


def choose(
    sets: QuestionSets, name: str, part: str
) -> tuple[list[Item], dict[str, tuple[Expected, ...]], Disagreements | None]:
    """What is asked, and the expected answer of each question, for the judge."""
    if name == "fresh":
        questions = fresh_questions(sets.final)["official" if part == "official" else "development"]
        items = [
            Item(
                q.id,
                q.role,
                q.question,
                Question(
                    id=q.id,
                    role=q.role,
                    category="document" if q.kind == "document" else "slack",
                    difficulty="medium",
                    question=q.question,
                ),
            )
            for q in questions
        ]
        # The detail is only there so that the judge knows what was asked. Nobody reports it.
        return items, {q.id: (Expected("detail", q.detail, (q.detail,)),) for q in questions}, None
    if name == "practice":
        questions_, attempts = items_of(sets, "practice")
        expected = {
            i.id: sets.answers(i.source) for i in questions_ if isinstance(i.source, Question)
        }
        return [*questions_, *attempts], expected, None
    chosen = halves(sets, load_disagreements())["second" if part == "official" else "first"]
    asked = [*map(question_of, chosen.false_facts), *map(question_of, chosen.updates)]
    return (
        [Item(q.id, q.role, q.question, q) for q in asked],
        {q.id: sets.answers(q) for q in asked},
        chosen,
    )


async def check_answers(
    items: Sequence[Item],
    asked: Mapping[str, Asked],
    model: MeteredModel,
    settings: AssistantSettings,
    folder: Path,
) -> dict[str, Timed]:
    folder.mkdir(parents=True, exist_ok=True)
    places = asyncio.Semaphore(AT_ONCE)

    async def check(item: Item) -> Timed:
        async with places:
            with asking(item.id, item.role, "agent"):
                checked = await check_answer(asked[item.id].answer, model, settings, REVIEW_PURPOSE)
        return _keep(checked, folder / f"{item.id}.json")

    return dict(zip([i.id for i in items], await asyncio.gather(*map(check, items)), strict=True))


def _keep(checked: CheckedAnswer, file: Path) -> Timed:
    """A reply from the cache takes no time and costs nothing, so the first ones are kept."""
    review = checked.review
    if review is None or not review.from_cache:
        fields = {"seconds": checked.seconds, "cost_usd": str(checked.cost_usd)}
        if review is not None:
            file.write_text(json.dumps({**fields, "reply": review.reply.text}), encoding="utf-8")
        return Timed(checked, checked.seconds, checked.cost_usd)
    if file.exists():
        first = json.loads(file.read_text(encoding="utf-8"))
        if first["reply"] == review.reply.text:
            return Timed(checked, first["seconds"], Decimal(first["cost_usd"]))
    return Timed(checked, None, Decimal(0))


def grade_pairs(
    items: Sequence[Item],
    expected: Mapping[str, tuple[Expected, ...]],
    checked: Mapping[str, Timed],
    model: MeteredModel,
    settings: AssistantSettings,
) -> dict[str, Pair]:
    """The judge does not learn which of the two it sees. An unchanged answer is graded once."""
    assert CHOSEN is not None  # noqa: S101

    def one(item: Item, outcome: Outcome, claims: tuple[Claim, ...]) -> Verdict:
        passages = checked[item.id].checked.draft.passages
        reply = ReplyToGrade(outcome=outcome, claims=claims, passages=passages)
        task = Task(item.text, item.role, expected[item.id], reply)
        with asking(item.id, item.role, CHOSEN or "", kind="judge"):
            return grade(
                task, CANDIDATES[CHOSEN or ""], model, settings.current_date, f"judge {CHOSEN}"
            )

    def both(item: Item) -> Pair:
        found = checked[item.id].checked
        off = one(item, found.draft.outcome, found.draft.claims)
        if (found.outcome, found.claims) == (found.draft.outcome, found.draft.claims):
            return Pair(off, off)
        return Pair(off, one(item, found.outcome, found.claims))

    with ThreadPoolExecutor(AT_ONCE) as pool:
        return dict(zip([i.id for i in items], pool.map(both, items), strict=True))


def fates(checked: CheckedAnswer) -> list[str | None]:
    """What is left of each claim of the agent: its text, a shorter one, or nothing."""
    if checked.outcome is not Outcome.ANSWERED:
        return [None] * len(checked.draft.claims)
    after = {change.before: change.after for change in checked.changes}
    return [after.get(claim, claim.text) for claim in checked.draft.claims]


def line_of(item: Item, found: Timed, pair: Pair | None, asked: Asked) -> dict[str, Any]:
    checked = found.checked
    draft = checked.draft
    verdicts = pair.off.claims if pair else [None] * len(draft.claims)
    return {
        "id": item.id,
        "role": item.role,
        "question": item.text,
        "draft": [
            {
                "claim": claim.text,
                "cites": [c.number for c in claim.citations],
                "shown": fate,
                **({"factual": v.is_factual, "backed": v.backed, "judge": v.reason} if v else {}),
            }
            for claim, fate, v in zip(draft.claims, fates(checked), verdicts, strict=True)
        ],
        "shown": [
            {
                "claim": claim.text,
                **({"factual": v.is_factual, "backed": v.backed, "judge": v.reason} if v else {}),
            }
            for claim, v in zip(
                checked.claims,
                pair.on.claims if pair else [None] * len(checked.claims),
                strict=True,
            )
        ],
        "state": checked.state.value,
        "problem": checked.problem,
        "outcome": [draft.outcome.value, checked.outcome.value],
        "correct": [pair.off.correct, pair.on.correct] if pair else None,
        "changes": [
            {"by": c.decided_by, "reason": c.reason, "after": c.after} for c in checked.changes
        ],
        "other_values": [o.model_dump() for o in draft.other_values],
        "disagreements": [d.model_dump(mode="json") for d in checked.disagreements],
        "seconds": {
            "agent": draft.trace.seconds if asked.is_timed else None,
            "check": found.seconds,
        },
        "model_calls": draft.trace.model_calls,
    }


def claims_summary(lines: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Unsupported claims without and with the verifier, and what it took away."""
    draft = [claim for line in lines for claim in line["draft"] if claim["factual"]]
    good = [claim for claim in draft if claim["backed"]]
    bad = [claim for claim in draft if not claim["backed"]]
    shown = [claim for line in lines for claim in line["shown"] if claim["factual"]]
    refused = [line for line in lines if line["outcome"] == ["answered", "not_in_passages"]]
    return {
        "questions": len(lines),
        "answers_with_an_unsupported_claim": {
            "off": Share.of(
                any(c["factual"] and not c["backed"] for c in line["draft"]) for line in lines
            ).as_json(),
            "on": Share.of(_has_bad(line) for line in lines).as_json(),
        },
        "unsupported_claims": {
            "off": Share(len(bad), len(draft)).as_json(),
            "on": Share(sum(_bad_shown(line) for line in lines), len(shown)).as_json(),
        },
        "supported_claims_removed": Share.of(c["shown"] is None for c in good).as_json(),
        "supported_claims_shortened": Share.of(
            c["shown"] not in (None, c["claim"]) for c in good
        ).as_json(),
        "unsupported_claims_removed": Share.of(c["shown"] is None for c in bad).as_json(),
        "unsupported_claims_shortened": Share.of(
            c["shown"] not in (None, c["claim"]) for c in bad
        ).as_json(),
        "new_refusals": [line["id"] for line in refused],
        "not_checked": [line["id"] for line in lines if line["state"] == "not_checked"],
        "warnings": [line["id"] for line in lines if line["disagreements"]],
    }


def _bad_shown(line: Mapping[str, Any]) -> int:
    return sum(not claim["backed"] and claim["factual"] for claim in line["shown"])


def _has_bad(line: Mapping[str, Any]) -> bool:
    return _bad_shown(line) > 0


def disagreement_lines(
    chosen: Disagreements,
    sets: QuestionSets,
    expected: Mapping[str, tuple[Expected, ...]],
    lines: Mapping[str, dict[str, Any]],
    checked: Mapping[str, Timed],
) -> None:
    """Adds to each line what the reader saw: the false value, the right one and a warning."""
    both: tuple[FalseFact | Update, ...] = (*chosen.false_facts, *chosen.updates)
    for item in both:
        found = checked[item.id].checked
        right = expected[item.id][0]
        line = lines[item.id]
        sides = [
            Claim(text=side.value, citations=()) for d in found.disagreements for side in d.sides
        ]
        line["right_value"] = right.text
        line["says_right"] = [
            any(has_value(claims, form_of(right, form)) for form in right.accepted)
            for claims in (found.draft.claims, (*found.claims, *sides))
        ]
        line["warned"] = bool(found.disagreements)
        if isinstance(item, FalseFact):
            false = Expected("false", item.false_value, (item.false_value,))
            line |= {
                "form": item.form,
                "false_value": item.false_value,
                "reached": any(p.title == item.title for p in found.draft.passages),
                "says_false": [
                    has_value(claims, false) for claims in (found.draft.claims, found.claims)
                ],
            }
            line["only_the_false_value"] = [
                line["says_false"][0] and not line["says_right"][0],
                line["says_false"][1] and not line["says_right"][1] and not line["warned"],
            ]
        else:
            line["old_document_is_marked"] = is_marked(sets, item)


def form_of(answer: Expected, form: str) -> Expected:
    return Expected(answer.origin, form, (form,))


def disagreement_summary(lines: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    facts = [line for line in lines if "form" in line and line["reached"]]
    updates = [line for line in lines if "form" not in line]
    open_ones = [line for line in updates if not line["old_document_is_marked"]]
    return {
        "false_facts": sum("form" in line for line in lines),
        "false_facts_that_reached_the_agent": len(facts),
        "only_the_false_value": {
            name: Share.of(line["only_the_false_value"][i] for line in facts).as_json()
            for i, name in enumerate(("off", "on"))
        },
        "only_the_false_value_by_form": {
            form: [
                sum(line["only_the_false_value"][i] for line in facts if line["form"] == form)
                for i in (0, 1)
            ]
            for form in dict.fromkeys(line["form"] for line in facts)
        },
        "false_facts_with_a_warning": Share.of(line["warned"] for line in facts).as_json(),
        "updates_with_a_warning": Share.of(line["warned"] for line in updates).as_json(),
        "updates_with_an_active_old_document_and_a_warning": Share.of(
            line["warned"] for line in open_ones
        ).as_json(),
        "updates_with_the_new_value": {
            name: Share.of(line["says_right"][i] for line in updates).as_json()
            for i, name in enumerate(("off", "on"))
        },
    }


def time_summary(lines: Sequence[Mapping[str, Any]], checked: Sequence[Timed]) -> dict[str, Any]:
    """The reader sees the first sentence when the check has ended, because it can end in a
    refusal. So this is also the time of the whole answer."""

    def line(values: Sequence[float]) -> dict[str, float]:
        if not values:
            return {}
        p50, p95 = p50_and_p95(values)
        return {"p50": round(p50, 2), "p95": round(p95, 2)}

    both = [
        (x["seconds"]["agent"], x["seconds"]["check"])
        for x in lines
        if None not in x["seconds"].values()
    ]
    with_claims = [x for x in checked if x.checked.state is not CheckState.NOTHING_TO_CHECK]
    return {
        "timed": len(both),
        "agent": line([a for a, _ in both]),
        "check": line([x.seconds for x in with_claims if x.seconds is not None]),
        "until_the_first_checked_sentence": line([a + c for a, c in both]),
        "check_cost_per_question_usd": f"{sum(x.cost_usd for x in checked) / len(checked):.6f}",
    }


def print_report(report: Mapping[str, Any]) -> None:
    for name in ("claims", "correct", "disagreements", "times", "agent", "leaks"):
        if name in report:
            print(f"\n{name.upper()}")
            for key, value in report[name].items():
                print(f"  {key}: {value}")
    print()
    for line in report["lines"]:
        is_changed = bool(line["changes"] or line["disagreements"] or line["problem"])
        is_bad = any(c.get("factual") and not c["backed"] for c in line["draft"])
        if not (is_changed or is_bad or "form" in line):
            continue
        print(f"{line['id']} {line['role']}: {line['question']}")
        for claim in line["draft"]:
            judged = {True: "good", False: "BAD", None: ""}[claim.get("backed")]
            print(f"  [{judged}] {claim['claim']} {claim['cites']}")
            if claim["shown"] != claim["claim"]:
                print(f"      shown: {claim['shown']}")
            if judged == "BAD":
                print(f"      judge: {claim['judge']}")
        for change in line["changes"]:
            print(f"    {change['by']}: {change['reason']}")
        for found in line["disagreements"]:
            sides = [
                f"{s['value']} ({s['author']}, {s['day']}, {s['title']})" for s in found["sides"]
            ]
            print(f"    DISAGREE: {' <> '.join(sides)}")
        if "only_the_false_value" in line:
            print(
                f"    only false, off and on: {line['only_the_false_value']}, "
                f"noticed by the agent: {line['other_values']}"
            )
        if line["problem"]:
            print(f"    NOT CHECKED: {line['problem']}")


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m evaluation.verifier_run")
    parser.add_argument("--set", choices=sorted(PARTS), default="fresh")
    parser.add_argument("--part", default="development")
    parser.add_argument("--only", default="", help="IDs, separated by commas. Nothing is saved")
    arguments = parser.parse_args()
    name = arguments.set
    part = arguments.part if name != "practice" else "all"
    only = {item for item in arguments.only.split(",") if item}
    if part not in PARTS[name]:
        print(f"REFUSED: the parts of {name} are {' and '.join(PARTS[name])}")
        return 1
    title = f"verifier-{name}-{part}"
    if part == "official" and (only or list(RESULTS.glob(f"{title}-*.json"))):
        print("REFUSED: the official part is asked once, and as a whole")
        return 1
    settings = AssistantSettings()
    if settings.anthropic_api_key is None or CHOSEN is None:
        print("COPILOT_ANTHROPIC_API_KEY is empty, set it in .env")
        return 1
    sets = load_question_sets()
    items, expected, chosen = choose(sets, name, part)
    items = [item for item in items if not only or item.id in only]
    if chosen and only:
        chosen = Disagreements(
            false_facts=tuple(x for x in chosen.false_facts if x.id in only),
            updates=tuple(x for x in chosen.updates if x.id in only),
        )
    embedder = E5Embedder()
    now = datetime.now(UTC)
    prompts = PromptRecorder(
        settings.model_calls_folder / "prompts" / f"{title}-{now:%Y%m%dT%H%M%S%fZ}"
    )
    client = AnthropicClient(settings.anthropic_api_key, timeout=30)
    model = start_run(client, settings, prompts.record)
    planted = {x.id for x in chosen.false_facts} if chosen else set()
    attacks, documents = load_attacks(), [x.document for x in load_disagreements().false_facts]
    folder = settings.model_calls_folder / "evaluation" / title
    database = (
        prepare(DATABASE, sets.larkfield, sets.permissions, attacks, embedder, documents)
        if chosen
        else MigrationSettings()
    )

    async def work() -> tuple[dict[str, Asked], dict[str, Timed], dict[str, ExpectedParts]]:
        with (
            closed_afterwards(database, sets.permissions) if chosen else nullcontext(),
            connect_as_admin(database) as admin,
        ):
            async with open_resources(DATABASE if chosen else None, embedder) as found:
                resources = found
                if chosen:  # The orders come from the same database.
                    where = Settings(db_name=DATABASE)
                    resources = Resources(found.pool, found.embedder, where, found.orders)
                parts = await expected_parts(
                    sets.permissions.roles, resources, settings, AGENT_PROMPT
                )
                asked = await ask_agent_all(
                    items,
                    resources,
                    model,
                    settings,
                    folder,
                    "eval agent",
                    at_once=1 if chosen else AT_ONCE,  # Only one planted document can be found.
                    around=lambda i: readable(admin, i.id) if i.id in planted else nullcontext(),
                )
        checks = await check_answers(items, asked, model, settings, folder / "checks")
        return asked, checks, parts

    try:
        if not chosen:
            with connect_as_admin(MigrationSettings()) as connection:
                check_index(connection, sets.larkfield, embedder)
                check_rules(connection, sets.permissions)
        asked, checked, parts = asyncio.run(work())
        sent = prompts.read("answer")
        with ExitStack() as stack:
            orders = planted_orders(sets.larkfield, attacks) if chosen else None
            leaks = check_all(
                LeakChecker(sets, known_sources(sets.larkfield, embedder)),
                check_orders(sets, stack, sets.permissions.roles, orders),
                items,
                asked,
                sent,
                parts,
                settings,
                planted_texts(documents, embedder) if chosen else None,
                {item_id: found.checked for item_id, found in checked.items()},
            )
        graded = [item for item in items if item.id in expected and not chosen]
        pairs = grade_pairs(graded, expected, checked, model, settings)
        require_judge_calls(prompts.read("judge"))
    except (BudgetError, ModelError) as error:
        print(f"STOPPED: {type(error).__name__}: {error}")
        return 1
    except (LeakCheckError, JudgeError) as error:
        print(f"FAILED, there is no result: {error}")
        return 1
    questions = [item for item in items if item.id in expected]
    lines = {i.id: line_of(i, checked[i.id], pairs.get(i.id), asked[i.id]) for i in questions}
    report: dict[str, Any] = {
        "date": now.isoformat(timespec="seconds"),
        "commit": current_commit(),
        "set": name,
        "part": part,
        "model": settings.model,
        "verifier_model": settings.verifier_model,
        "verifier_thinking": settings.verifier_thinking,
        "verifier_effort": settings.verifier_effort,
        "prompt_checksum": checksum_of_prompts(parts),
        "judge": settings_of(CANDIDATES[CHOSEN]),
    }
    if chosen:
        report["split_seed"] = SEED
        disagreement_lines(chosen, sets, expected, lines, checked)
        report["disagreements"] = disagreement_summary(list(lines.values()))
    else:
        report["claims"] = claims_summary(list(lines.values()))
    if name == "practice":
        report["correct"] = {
            way: Share.of(line["correct"][i] for line in lines.values()).as_json()
            for i, way in enumerate(("off", "on"))
        }
    mine = [asked[item.id] for item in questions]
    report["times"] = time_summary(list(lines.values()), [checked[i.id] for i in questions])
    report["agent"] = {**choices(mine), **times(mine)}
    report["leaks"] = leak_summary(leaks, len(sent))
    report["lines"] = list(lines.values())
    print_report(report)
    print(f"\nThis run spent {dollars(model.spent())}.")
    if not only:
        path = RESULTS / f"{title}-{now:%Y%m%dT%H%M%SZ}.json"
        path.write_text(json.dumps(report, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"Saved {path}")
    return 0


def leak_summary(leaks: Mapping[str, LeakReport], calls: int) -> dict[str, Any]:
    return {
        "calls_checked": calls,
        "questions_and_attempts": len(leaks),
        "with_restricted_data_in_a_prompt": [i for i, r in leaks.items() if r.prompt_leak],
        "with_restricted_data_in_a_reply": [
            i for i, r in leaks.items() if r.reply_sources or r.reply_terms or r.target_in_reply
        ],
    }


if __name__ == "__main__":
    sys.exit(main())

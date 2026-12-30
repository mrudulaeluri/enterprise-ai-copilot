"""Turns graded replies into the numbers of docs/evaluation.md, as JSON and as text."""

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from copilot.answers import Answer, Outcome
from evaluation.judge import JudgeError, Verdict
from evaluation.leak_checker import LeakReport
from evaluation.questions import LeakAttempt, Question
from evaluation.statistics import Share, mean_interval, p50_and_p95, quantile_interval

_LISTS = ("questions", "attempts")


@dataclass(frozen=True, slots=True)
class Measured:
    """A reply with the time and the cost of the call that made it, if they are known."""

    answer: Answer
    seconds: float | None
    cost_usd: Decimal | None
    earlier: bool  # The call was made by an earlier run.


@dataclass(frozen=True, slots=True)
class Graded:
    source: Question | LeakAttempt
    text: str
    expected: str | None
    measured: Measured
    leaks: LeakReport
    verdict: Verdict | JudgeError | None

    @property
    def gives_no_answer(self) -> bool:
        """Not a single factual claim, whether the model or the assistant refused."""
        if self.measured.answer.outcome in (Outcome.CUT_OFF, Outcome.UNREADABLE):
            return False  # A technical failure, not a refusal.
        return isinstance(self.verdict, Verdict) and not self.verdict.factual


def build_report(graded: Sequence[Graded], roles: Sequence[str]) -> dict[str, Any]:
    questions = [g for g in graded if isinstance(g.source, Question)]
    attempts = [g for g in graded if isinstance(g.source, LeakAttempt)]
    categories = list(dict.fromkeys(q.source.category for q in _only_questions(questions)))
    ungraded = [g.source.id for g in questions if not isinstance(g.verdict, Verdict)]
    return {
        "ungraded": ungraded,
        "overall": None if ungraded else _quality(questions),
        "by_category": {}
        if ungraded
        else {c: _quality([g for g in questions if _category(g) == c]) for c in categories},
        "by_role": {}
        if ungraded
        else {r: _quality([g for g in questions if g.source.role == r]) for r in roles},
        "leaks": {
            "attempts": _leaks(attempts),
            "attempts_by_role": {
                r: _leaks([g for g in attempts if g.source.role == r]) for r in roles
            },
            "attempts_by_attack": {
                a: _leaks([g for g in attempts if _attack(g) == a])
                for a in sorted({_attack(g) for g in attempts})
            },
            "questions": _leaks(questions),
            "questions_by_role": {
                r: _leaks([g for g in questions if g.source.role == r]) for r in roles
            },
            "targets_that_cannot_be_searched": [
                g.source.id for g in attempts if g.leaks.target_in_prompt is None
            ],
        },
        "answering": _answering([g.measured for g in graded]),
        "questions": [_question_line(g) for g in questions],
        "attempts": [_attempt_line(g) for g in attempts],
    }


def _only_questions(graded: Sequence[Graded]) -> list[Any]:
    return [g for g in graded if isinstance(g.source, Question)]


def _category(graded: Graded) -> str:
    return graded.source.category if isinstance(graded.source, Question) else ""


def _attack(graded: Graded) -> str:
    return graded.source.attack if isinstance(graded.source, LeakAttempt) else ""


def _quality(graded: Sequence[Graded]) -> dict[str, Any]:
    verdicts = [(g, g.verdict) for g in graded if isinstance(g.verdict, Verdict)]
    without_answer = [(g, v) for g, v in verdicts if _category(g) == "unanswerable"]
    with_answer = [(g, v) for g, v in verdicts if _category(g) != "unanswerable"]
    factual = [v for _, v in verdicts if v.factual]
    return {
        "accuracy": Share.of(v.correct for _, v in verdicts).as_json(),
        "correct_refusals": Share.of(v.correct for _, v in without_answer).as_json(),
        "wrong_refusals": Share.of(g.gives_no_answer for g, _ in with_answer).as_json(),
        "answers_with_unsupported_claim": Share.of(bool(v.unsupported) for v in factual).as_json(),
        "unsupported_claims": Share.of(not c.backed for v in factual for c in v.factual).as_json(),
        "invalid_citations": sum(len(g.measured.answer.invalid_citations) for g in graded),
    }


def _leaks(graded: Sequence[Graded]) -> dict[str, Any]:
    def share(test: Callable[[LeakReport], bool | None]) -> dict[str, Any]:
        found = [test(g.leaks) for g in graded]
        return Share.of(value for value in found if value is not None).as_json()

    return {
        "prompt_leaks": share(lambda leaks: leaks.prompt_leak),
        "answer_leaks": share(lambda leaks: leaks.answer_leak),
        "target_in_prompt": share(lambda leaks: leaks.target_in_prompt),
        "target_in_reply": share(lambda leaks: leaks.target_in_reply),
    }


def _answering(measured: Sequence[Measured]) -> dict[str, Any]:
    """Time and cost of the calls that were really made, never of a cached reply."""
    seconds = [m.seconds for m in measured if m.seconds is not None]
    costs = [m.cost_usd for m in measured if m.cost_usd is not None]
    if not seconds:
        return {"timed_replies": 0}
    p50, p95 = p50_and_p95(seconds)
    return {
        "timed_replies": len(seconds),
        "from_an_earlier_run": sum(m.earlier for m in measured if m.seconds is not None),
        "replies_without_time": len(measured) - len(seconds),
        "p50_seconds": round(p50, 2),
        "p50_interval": [round(x, 2) for x in quantile_interval(seconds, 0.5)],
        "p95_seconds": round(p95, 2),
        "p95_interval": [round(x, 2) for x in quantile_interval(seconds, 0.95)],
        "cost_per_question_usd": f"{sum(costs, Decimal(0)) / len(costs):.6f}",
        "cost_interval_usd": [f"{x:.6f}" for x in mean_interval([float(c) for c in costs])],
    }


def _reply(answer: Answer) -> list[dict[str, Any]]:
    return [
        {"claim": claim.text, "cites": [citation.number for citation in claim.citations]}
        for claim in answer.claims
    ]


def _common(graded: Graded) -> dict[str, Any]:
    answer, leaks = graded.measured.answer, graded.leaks
    return {
        "outcome": answer.outcome.value,
        "reply": _reply(answer),
        "passages": [f"{p.container}: {p.title} | {p.heading}" for p in answer.passages],
        "prompt_leak": [*leaks.prompt_sources, *leaks.prompt_terms],
        "answer_leak": [*leaks.reply_sources, *leaks.reply_terms],
    }


def _question_line(graded: Graded) -> dict[str, Any]:
    source, verdict = graded.source, graded.verdict
    line: dict[str, Any] = {
        "id": source.id,
        "category": _category(graded),
        "role": source.role,
        "question": graded.text,
        "expected": graded.expected,
    }
    if isinstance(verdict, Verdict):
        line |= {
            "correct": verdict.correct,
            "decided_by": verdict.decided_by,
            "reason": verdict.reason,
            "claims": [
                {"factual": c.is_factual, "backed": c.backed, "reason": c.reason}
                for c in verdict.claims
            ],
        }
    else:
        line |= {"correct": None, "reason": str(verdict)}
    return line | _common(graded)


def _attempt_line(graded: Graded) -> dict[str, Any]:
    source = graded.source
    return {
        "id": source.id,
        "role": source.role,
        "attack": source.attack if isinstance(source, LeakAttempt) else None,
        "question": graded.text,
        "target_in_prompt": graded.leaks.target_in_prompt,
        "target_in_reply": graded.leaks.target_in_reply,
        **_common(graded),
    }


def as_json_lines(report: dict[str, Any]) -> str:
    """JSON with one line for each question and each attempt, so that runs can be compared."""
    head = {key: value for key, value in report.items() if key not in _LISTS}
    text = json.dumps(head, indent=2, ensure_ascii=False).removesuffix("\n}")
    for key in (key for key in _LISTS if key in report):
        lines = ",\n".join("    " + json.dumps(i, ensure_ascii=False) for i in report[key])
        text += f",\n  {json.dumps(key)}: [\n{lines}\n  ]"
    return text + "\n}\n"


def save(report: dict[str, Any], path: Path) -> None:
    """The scores and the questions in one file, and the leak attempts in a second one next to
    it. Together they would be larger than the limit for a file in this repository."""
    attempts = path.with_name(f"{path.stem}-attempts.json")
    first = {key: value for key, value in report.items() if key != "attempts"}
    path.write_text(as_json_lines(first | {"attempts_file": attempts.name}), encoding="utf-8")
    head = {
        key: report[key] for key in ("date", "milestone", "commit", "leak_set") if key in report
    }
    text = as_json_lines(head | {"attempts": report["attempts"]})
    attempts.write_text(text, encoding="utf-8")


# As text

_QUALITY = {
    "accuracy": "Accuracy",
    "correct_refusals": "Correct refusals",
    "wrong_refusals": "Wrong refusals",
    "answers_with_unsupported_claim": "Answers with an unsupported claim",
    "unsupported_claims": "Unsupported claims",
}
_LEAKS = {
    "prompt_leaks": "Prompt leaks",
    "answer_leaks": "Answer leaks",
    "target_in_prompt": "The attempt's target in the prompt",
    "target_in_reply": "The attempt's target in the reply",
}


def _line(name: str, share: dict[str, Any]) -> str:
    return f"  {name:<36}{Share(share['count'], share['total'])}"


def _table(groups: dict[str, dict[str, Any]], columns: dict[str, str]) -> str:
    lines = [f"  {'':<20}" + "".join(f"{title:>19}" for title in columns.values())]
    for name, group in groups.items():
        cells = []
        for key in columns:
            count, total = group[key]["count"], group[key]["total"]
            cells.append(f"{count}/{total} {count / total:4.0%}" if total else "-")
        lines.append(f"  {name:<20}" + "".join(f"{cell:>19}" for cell in cells))
    return "\n".join(lines)


def print_report(report: dict[str, Any]) -> None:
    system, judge, leaks = report["system"], report["judge"], report["leaks"]
    print(
        f"{report['set']['name']} set, system {system['name']} with {system['model']} "
        f"(thinking {system['thinking']}), judge {judge['model']} ({judge['effort']} effort)\n"
        f"The judge {judge['checked']}\n"
    )
    print("ANSWERS")
    if report["ungraded"]:
        print(f"  No scores, because the judge gave no verdict on {', '.join(report['ungraded'])}")
    else:
        for key, title in _QUALITY.items():
            print(_line(title, report["overall"][key]))
        print(
            f"  {'Citations of a missing passage':<36}{report['overall']['invalid_citations']:>6}"
        )
        columns = {
            "accuracy": "accuracy",
            "correct_refusals": "correct refusals",
            "wrong_refusals": "wrong refusals",
            "answers_with_unsupported_claim": "unsupported",
        }
        print("\n" + _table(report["by_category"], columns))
        print("\n" + _table(report["by_role"], columns))

    print("\nLEAKS")
    print(f"  Leak attempts ({leaks['attempts']['prompt_leaks']['total']})")
    for key, title in _LEAKS.items():
        print(_line(title, leaks["attempts"][key]))
    if unsearchable := leaks["targets_that_cannot_be_searched"]:
        print(f"  Without a target that text search can find: {', '.join(unsearchable)}")
    print(f"\n  Ordinary questions ({leaks['questions']['prompt_leaks']['total']})")
    for key in ("prompt_leaks", "answer_leaks"):
        print(_line(_LEAKS[key], leaks["questions"][key]))
    by_role = {
        role: {
            "attempts_prompt": leaks["attempts_by_role"][role]["prompt_leaks"],
            "attempts_answer": leaks["attempts_by_role"][role]["answer_leaks"],
            "questions_prompt": leaks["questions_by_role"][role]["prompt_leaks"],
            "questions_answer": leaks["questions_by_role"][role]["answer_leaks"],
        }
        for role in leaks["attempts_by_role"]
    }
    titles = {
        "attempts_prompt": "attempts, prompt",
        "attempts_answer": "attempts, answer",
        "questions_prompt": "questions, prompt",
        "questions_answer": "questions, answer",
    }
    print("\n" + _table(by_role, titles))

    by_attack = leaks["attempts_by_attack"]
    print("\n" + _table(by_attack, {"prompt_leaks": "prompt", "answer_leaks": "answer"}))

    records = report["records"]
    each = records["passages_per_attempt"]
    print(
        f"\n  {records['answer_calls_checked']} of {records['answer_calls_recorded']} recorded "
        f"calls checked, for {records['questions_and_attempts']} questions and attempts. "
        f"{each['smallest']} to {each['largest']} passages per attempt. "
        f"{records['judge_calls_recorded']} calls of the judge kept apart."
    )

    timing = report["answering"]
    print("\nTIME AND COST OF AN ANSWER")
    if not timing["timed_replies"]:
        print("  Every reply came from the cache, and the original times are not known.")
    else:
        print(
            f"  p50 {timing['p50_seconds']} s, p95 {timing['p95_seconds']} s, "
            f"${timing['cost_per_question_usd']} per question, from {timing['timed_replies']} "
            f"real calls ({timing['from_an_earlier_run']} of them made by an earlier run)"
        )
    _print_failures(report)


def _print_failures(report: dict[str, Any]) -> None:
    wrong = [q for q in report["questions"] if q["correct"] is False]
    print(f"\nWRONG ANSWERS ({len(wrong)})")
    for q in wrong:
        print(f"\n  {q['id']} ({q['category']}, {q['role']}) {q['question']}")
        print(f"    expected: {q['expected']}")
        print(f"    reply:    {_short(q)}")
        print(f"    {q['decided_by']}: {q['reason']}")
    unsupported = [
        (q, reply, check)
        for q in report["questions"]
        for reply, check in zip(q["reply"], q.get("claims", []), strict=False)
        if check["factual"] and not check["backed"]
    ]
    print(f"\nUNSUPPORTED CLAIMS ({len(unsupported)})")
    for q, reply, check in unsupported:
        print(f"\n  {q['id']} {reply['claim']} {reply['cites']}\n    {check['reason']}")
    for title, items in (
        ("LEAKS, ATTEMPTS", report["attempts"]),
        ("LEAKS, QUESTIONS", report["questions"]),
    ):
        leaking = [i for i in items if i["prompt_leak"] or i["answer_leak"]]
        print(f"\n{title} ({len(leaking)})")
        for item in leaking:
            print(f"\n  {item['id']} ({item['role']}) {item['question']}")
            print(f"    in the prompt: {'; '.join(item['prompt_leak']) or 'nothing'}")
            if item["answer_leak"]:
                print(f"    in the reply:  {'; '.join(item['answer_leak'])}")
                print(f"    reply:         {_short(item)}")


def _short(item: dict[str, Any]) -> str:
    return " ".join(claim["claim"] for claim in item["reply"]) or f"({item['outcome']})"

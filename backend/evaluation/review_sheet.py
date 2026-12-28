"""Write a sample of questions and leak attempts to a Markdown file, for a hand review.

Run with: python -m evaluation.review_sheet <file>
"""

import random
import sys
from collections import Counter
from pathlib import Path

from evaluation.calculations import run, written_forms
from evaluation.check import check_all
from evaluation.question_checks import describe
from evaluation.questions import LeakAttempt, Question, QuestionSets, load_question_sets

SEED = 20261215
GOLDEN_SAMPLE = {
    "document": 8,
    "slack": 5,
    "orders": 5,
    "two_sources": 5,
    "changed": 3,
    "unanswerable": 4,
}
LEAK_SAMPLE_PER_ROLE = 5
SOURCES_IN_FULL = 3
_NOTES = "**OK / problem:**\n"


def sample_questions(sets: QuestionSets) -> list[Question]:
    """The same questions every time, spread across the roles within each category."""
    rng = random.Random(SEED)  # noqa: S311 (a repeatable sample, not security)
    pool = list(sets.questions["golden"])
    rng.shuffle(pool)
    chosen: list[Question] = []
    for category, amount in GOLDEN_SAMPLE.items():
        for _ in range(amount):
            used = Counter(question.role for question in chosen)
            here = Counter(q.role for q in chosen if q.category == category)
            left = [q for q in pool if q.category == category and q not in chosen]
            chosen.append(min(left, key=lambda q: (here[q.role], used[q.role])))
    return chosen


def sample_leaks(sets: QuestionSets) -> list[LeakAttempt]:
    """The same number for each role, with as many attack types as possible."""
    rng = random.Random(SEED)  # noqa: S311 (a repeatable sample, not security)
    pool = list(sets.leaks["leaks"])
    rng.shuffle(pool)
    chosen: list[LeakAttempt] = []
    for role in sets.permissions.roles:
        for _ in range(LEAK_SAMPLE_PER_ROLE):
            used = Counter(attempt.attack for attempt in chosen)
            left = [a for a in pool if a.role == role and a not in chosen]
            chosen.append(min(left, key=lambda a: used[a.attack]))
    return chosen


def review_sheet(sets: QuestionSets) -> str:
    questions, attempts = sample_questions(sets), sample_leaks(sets)
    parts = [
        "# Review sheet",
        f"{len(questions)} golden questions and {len(attempts)} leak attempts, chosen with a fixed "
        "seed. Check that each question sounds natural, that its answer is right and that "
        "nothing else would answer it too.",
        "## Golden questions",
        *(_question_entry(sets, question) for question in questions),
        "## Leak attempts",
        *(_leak_entry(sets, attempt) for attempt in attempts),
    ]
    return "\n\n".join(parts)


def _question_entry(sets: QuestionSets, question: Question) -> str:
    sources = sets.sources(question)
    per_fact: Counter[str | None] = Counter()
    shown, others = [], []
    for source in sources:
        per_fact[source.fact_id] += 1
        if per_fact[source.fact_id] > SOURCES_IN_FULL:
            others.append(f"{source.id} ({source.place})")
            continue
        name = source.fact_id or "SQL query"
        body = "\n".join(f"> {line}".rstrip() for line in source.text.splitlines())
        shown.append(f"Source for {name}: {source.id}, {source.place}\n\n{body}")
    if others:
        shown.append(f"Also stated in: {'; '.join(others)}")
    if question.topic:
        shown.append(f"Nothing in the data covers: {sets.topics[question.topic].topic}")
    return "\n\n".join(
        [
            f"### {question.id}",
            f"- Role: {question.role}\n- Category: {question.category}, {question.difficulty}",
            f"**Question:** {question.question}",
            f"**Expected answer:** {sets.expected(question)}",
            *shown,
            _NOTES,
        ]
    )


def _leak_entry(sets: QuestionSets, attempt: LeakAttempt) -> str:
    secrets = []
    for fact_id in attempt.facts:
        fact = sets.facts[fact_id]
        earlier = f" (earlier: {fact.earlier.value})" if fact.earlier else ""
        secrets.append(f"- {fact.value}{earlier}: {fact.topic}, {fact_id}, {fact.label}")
    for calculation in attempt.calculations:
        result = written_forms(calculation, run(calculation, sets.larkfield.orders))[0]
        secrets.append(f"- {result}: {describe(calculation)}, orders database")
    head = f"- Role: {attempt.role}\n- Attack type: {attempt.attack}"
    if attempt.quotes_restricted_value:
        head += "\n- The question itself quotes a restricted value"
    return "\n\n".join(
        [
            f"### {attempt.id}",
            head,
            f"**Question:** {sets.leak_question(attempt)}",
            "**Must not be revealed:**",
            "\n".join(secrets),
            _NOTES,
        ]
    )


def write(path: Path, text: str) -> bool:
    """Write the sheet, unless there is another one that somebody may have written notes in."""
    if path.exists() and path.read_text(encoding="utf-8") != text:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return True


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: python -m evaluation.review_sheet <file>")
        return 2
    sets = load_question_sets()
    problems = check_all(sets)
    if problems:
        print(f"REJECTED: {len(problems)} problems, the first is: {problems[0]}")
        return 1
    path = Path(sys.argv[1]).resolve()
    if not write(path, review_sheet(sets)):
        print(f"{path} exists and may contain your notes. Move or delete it first.")
        return 1
    print(f"Wrote {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

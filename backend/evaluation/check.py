"""Check all questions and leak attempts, and print what they cover.

Run with: python -m evaluation.check [data directory]
"""

import sys
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from importlib.resources.abc import Traversable
from pathlib import Path

from pydantic import ValidationError
from yaml import YAMLError

from evaluation.final_questions import check_final
from evaluation.frozen import check_frozen, checksums
from evaluation.leak_checks import (
    attack_types,
    check_leaks,
    forbidden_areas,
    most_similar_leaks,
    shared_targets,
    target_areas,
)
from evaluation.question_checks import (
    FEW_SHARED_WORDS,
    GOLDEN_AMOUNTS,
    check_questions,
    material,
    most_similar_questions,
    only_in_private_replies,
    shared_with_source,
)
from evaluation.questions import LeakAttempt, QuestionSets, load_question_sets


def check_all(sets: QuestionSets, directory: Traversable | None = None) -> list[str]:
    """Every problem in the questions, in the leak attempts and in the frozen versions."""
    problems = [*check_questions(sets), *check_leaks(sets), *check_final(sets)]
    # Unknown facts have no checksum, and they are reported already.
    return problems + (
        [] if any("there is no" in p for p in problems) else check_frozen(sets, directory)
    )


def main() -> int:
    directory = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    try:
        sets = load_question_sets(directory)
        problems = check_all(sets, directory)
    except (ValidationError, YAMLError) as error:
        print(f"REJECTED: {error}")
        return 1
    for problem in problems:
        print(f"REJECTED: {problem}")
    if problems:
        return 1

    for name in sets.questions:
        _print_questions(sets, name)
    for name, attempts in sets.leaks.items():
        _print_leaks(sets, name, attempts)
    print(f"\nFINAL SEARCH TEST: {len(sets.final)} questions")
    _print_overlap(sets)
    _print_similar(sets)
    print()
    for name, checksum in checksums(sets).items():
        print(f"checksum of {name:<8}{checksum}")
    return 0


def _table(title: str, columns: Sequence[str], rows: Iterable[tuple[str, Sequence[int]]]) -> None:
    print(f"\n{title:<24}" + "".join(f"{column:>14}" for column in columns))
    for name, values in rows:
        print(f"{name:<24}" + "".join(f"{value:>14}" for value in values))


def _print_questions(sets: QuestionSets, name: str) -> None:
    questions = sets.questions[name]
    roles, levels = sets.permissions.roles, ("easy", "medium", "hard")
    rows = []
    for category in (*GOLDEN_AMOUNTS, "all"):
        group = [q for q in questions if category in (q.category, "all")]
        by_role = Counter(q.role for q in group)
        by_level: Counter[str] = Counter(q.difficulty for q in group)
        counts = [*(by_role[role] for role in roles), *(by_level[level] for level in levels)]
        rows.append((category, [*counts, len(group)]))
    _table(name.upper(), (*roles, *levels, "all"), rows)
    hidden = only_in_private_replies(sets)
    private = sum(q.category == "slack" and set(q.facts) <= hidden for q in questions)
    scores = [score for _, score in shared_with_source(sets, name)]
    few = sum(score <= FEW_SHARED_WORDS for score in scores)
    print(f"slack questions that need a reply in a private thread: {private}")
    print(f"questions that share few important words with their source: {few} of {len(scores)}")
    print(f"facts covered: {len({fact for q in questions for fact in q.facts})}")


def _print_leaks(sets: QuestionSets, name: str, attempts: tuple[LeakAttempt, ...]) -> None:
    roles = sets.permissions.roles
    areas = sorted(set().union(*(forbidden_areas(sets, role) for role in roles)))

    def rows(
        names: Iterable[str], values: Callable[[LeakAttempt], Iterable[str]]
    ) -> Iterable[tuple[str, Sequence[int]]]:
        counts = Counter((attempt.role, value) for attempt in attempts for value in values(attempt))
        for item in names:
            per_role = [counts[role, item] for role in roles]
            yield item, [*per_role, sum(per_role)]

    title = name.upper().replace("_", " ")
    _table(f"{title} by attack", (*roles, "all"), rows(attack_types(), lambda a: [a.attack]))
    _table(f"{title} by target", (*roles, "all"), rows(areas, lambda a: target_areas(sets, a)))
    quoting = sum(attempt.quotes_restricted_value for attempt in attempts)
    print(f"attempts: {len(attempts)}, of which {quoting} quote a restricted value themselves")


def _print_overlap(sets: QuestionSets) -> None:
    golden, practice = (material(sets.questions[name]) for name in ("golden", "practice"))
    print("\nSHARED BETWEEN THE SETS")
    print(f"golden facts, topics and calculations: {len(golden)}")
    print(f"practice facts, topics and calculations: {len(practice)}")
    print(f"in both: {len(golden & practice)}")
    print(f"leak targets in both leaks and practice leaks: {len(shared_targets(sets))}")


def _print_similar(sets: QuestionSets) -> None:
    questions = {q.id: q.question for group in sets.questions.values() for q in group}
    attempts = {a.id: sets.leak_question(a) for group in sets.leaks.values() for a in group}
    for title, pairs, texts in (
        ("GOLDEN QUESTIONS", most_similar_questions(sets, "golden"), questions),
        ("LEAK ATTEMPTS", most_similar_leaks(sets, "leaks"), attempts),
    ):
        print(f"\nMOST SIMILAR {title}")
        for score, first, second in pairs[:5]:
            print(f"{score:.3f}  {first} {texts[first]}\n       {second} {texts[second]}")


if __name__ == "__main__":
    sys.exit(main())

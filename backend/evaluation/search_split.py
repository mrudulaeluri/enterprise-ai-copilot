"""Splits the search questions into two thirds for comparing settings and one third for a check.

Questions about the same fact stay on the same side. Otherwise a setting could look good on the
check because it was chosen with the same fact.
"""

import random
from collections import Counter
from collections.abc import Sequence

from evaluation.questions import Question

_SEED = 45


def groups_by_fact(questions: Sequence[Question]) -> list[list[Question]]:
    """Questions that share a fact, directly or through other questions, are one group."""
    groups: list[list[Question]] = []
    for question in questions:
        facts = set(question.facts)
        joined = [g for g in groups if any(facts & set(other.facts) for other in g)]
        groups = [g for g in groups if g not in joined]
        groups.append([*(q for g in joined for q in g), question])
    return groups


def _amounts(questions: Sequence[Question]) -> Counter[str]:
    return Counter(name for question in questions for name in (question.category, question.role))


def split(questions: Sequence[Question]) -> dict[str, list[Question]]:
    """The sides "tune" and "check", with about the same share of every category and role."""
    groups = sorted(groups_by_fact(questions), key=lambda group: min(q.id for q in group))
    random.Random(_SEED).shuffle(groups)  # noqa: S311
    room = {name: round(n / 3) for name, n in _amounts(questions).items()}
    check: set[str] = set()
    for group in groups:
        needed = _amounts(group)
        if all(room[name] >= n for name, n in needed.items()):
            check |= {question.id for question in group}
            for name, n in needed.items():
                room[name] -= n
    return {
        "tune": [question for question in questions if question.id not in check],
        "check": [question for question in questions if question.id in check],
    }

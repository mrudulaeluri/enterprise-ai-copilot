"""150 questions that no step has answered yet, for measuring the verifier.

They are drawn from the 240 questions of the final search test, where only the search was measured.
Each has one detail of its passage, which is enough for the judge to know what was asked.
docs/verifier.md has the plan.
"""

import random
from collections import defaultdict
from collections.abc import Sequence
from typing import Literal

from evaluation.questions import PassageQuestion

SEED = 150  # fixed before the first run
DEVELOPMENT, OFFICIAL = 50, 100

type Part = Literal["development", "official"]


def fresh_questions(final: Sequence[PassageQuestion]) -> dict[Part, tuple[PassageQuestion, ...]]:
    """The same share of every role and kind, then split at random."""
    draw = random.Random(SEED)  # noqa: S311
    groups: dict[tuple[str, str], list[PassageQuestion]] = defaultdict(list)
    for question in final:
        groups[question.role, question.kind].append(question)
    total = DEVELOPMENT + OFFICIAL
    chosen: list[PassageQuestion] = []
    spare: list[PassageQuestion] = []
    for group in groups.values():
        drawn = draw.sample(group, len(group))
        size = len(group) * total // len(final)
        chosen += drawn[:size]
        spare += drawn[size : size + 1]
    chosen += draw.sample(spare, total - len(chosen))
    draw.shuffle(chosen)
    return {
        "development": tuple(sorted(chosen[:DEVELOPMENT], key=lambda q: q.id)),
        "official": tuple(sorted(chosen[DEVELOPMENT:], key=lambda q: q.id)),
    }

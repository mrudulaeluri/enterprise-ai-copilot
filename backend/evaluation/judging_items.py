"""The 50 replies that a person grades by hand, to choose and test the judge.

Run with: python -m evaluation.judging_items

35 are replies of the baseline to practice questions, and code has damaged 15 others on
purpose. No question comes twice, because two versions of one reply would show which one is
damaged. The seed is fixed, and the file is written once, before anybody grades. Do not open
evaluation/data/judging/items.json before you have graded: it says which replies are damaged.
"""

import hashlib
import json
import random
import sys
from collections import Counter
from collections.abc import Sequence
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import Annotated, Literal, Protocol, Self

from pydantic import BaseModel, ConfigDict, Field

from copilot.anthropic_client import AnthropicClient
from copilot.config import AssistantSettings
from evaluation.correctness import ReplyToGrade, decide_by_code
from evaluation.damage import DAMAGERS, Damage
from evaluation.judge import Task
from evaluation.naive_answer import start_run
from evaluation.questions import Question, QuestionSets, data_directory, load_question_sets
from evaluation.run import Recorder, ask_all, items_of, naive_system

SEED = 81374
ITEMS = 50
# How many damaged replies there are of each kind, and how many of them are for adjusting.
# The kinds that fit few questions come first.
_DAMAGED: tuple[tuple[Damage, bool, int, int], ...] = (
    ("half_answer", False, 2, 1),
    ("outdated_value", False, 3, 1),
    ("wrong_value", False, 3, 1),
    ("wrong_citation", False, 3, 1),
    ("unsupported_claim", False, 2, 1),
    ("unsupported_claim", True, 2, 1),  # a made up answer to a question without one
)
_REAL = 35
_REAL_WITH_CLAIMS_FOR_ADJUSTING = 9
_ADJUSTING = 20

type Part = Literal["adjust", "test"]


class Item(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    number: Annotated[int, Field(ge=1, le=ITEMS)]
    part: Part
    question_id: str
    damage: Damage | None
    reply: ReplyToGrade


class ItemFile(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    seed: int
    items: tuple[Item, ...]

    @classmethod
    def load(cls, directory: Traversable | None = None) -> Self:
        root = directory or data_directory().joinpath("judging")
        return cls.model_validate_json(root.joinpath("items.json").read_text(encoding="utf-8"))

    @property
    def checksum(self) -> str:
        """Ties the grades to exactly these items."""
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()

    def of(self, part: Part) -> list[Item]:
        return [item for item in self.items if item.part == part]


def build_items(sets: QuestionSets, replies: dict[str, ReplyToGrade], seed: int = SEED) -> ItemFile:
    """Choose, damage, split and shuffle."""
    rng = random.Random(seed)  # noqa: S311
    free = {q.id: q for q in sets.questions["practice"] if q.id in replies}
    chosen: list[tuple[Part, str, Damage | None, ReplyToGrade]] = []

    for damage, invented, amount, for_adjusting in _DAMAGED:
        candidates = [q for q in free.values() if (q.topic is not None) == invented]
        found = _damage(sets, candidates, replies, damage, amount, rng)
        for position, (question_id, reply) in enumerate(found):
            del free[question_id]
            part: Part = "adjust" if position < for_adjusting else "test"
            chosen.append((part, question_id, damage, reply))

    with_claims = [question_id for question_id in free if replies[question_id].claims]
    without = [question_id for question_id in free if not replies[question_id].claims]
    rng.shuffle(with_claims)
    with_claims = with_claims[:_REAL]
    refusals = rng.sample(without, _REAL - len(with_claims))
    damaged_for_adjusting = sum(for_adjusting for *_, for_adjusting in _DAMAGED)
    cut = _ADJUSTING - damaged_for_adjusting - _REAL_WITH_CLAIMS_FOR_ADJUSTING
    adjust = {*with_claims[:_REAL_WITH_CLAIMS_FOR_ADJUSTING], *refusals[:cut]}
    chosen += [
        ("adjust" if question_id in adjust else "test", question_id, None, replies[question_id])
        for question_id in [*with_claims, *refusals]
    ]

    rng.shuffle(chosen)
    items = tuple(
        Item(number=number, part=part, question_id=question_id, damage=damage, reply=reply)
        for number, (part, question_id, damage, reply) in enumerate(chosen, 1)
    )
    return ItemFile(seed=seed, items=items)


def _damage(
    sets: QuestionSets,
    candidates: list[Question],
    replies: dict[str, ReplyToGrade],
    damage: Damage,
    amount: int,
    rng: random.Random,
) -> list[tuple[str, ReplyToGrade]]:
    found = []
    for question in rng.sample(candidates, len(candidates)):
        reply = replies[question.id]
        if question.topic is None and (not reply.claims or not _is_complete(sets, question, reply)):
            continue  # Only a good reply can be made worse in one known way.
        damaged = DAMAGERS[damage](sets, question, reply, rng)
        if damaged is not None:
            found.append((question.id, damaged))
        if len(found) == amount:
            return found
    raise ValueError(f"only {len(found)} replies can get the damage {damage}, not {amount}")


def _is_complete(sets: QuestionSets, question: Question, reply: ReplyToGrade) -> bool:
    return decide_by_code(sets.answers(question), reply) is None


class AnyItem(Protocol):
    """A reply that a person grades, from this selection or from evaluation.baseline_items."""

    @property
    def number(self) -> int: ...
    @property
    def question_id(self) -> str: ...
    @property
    def reply(self) -> ReplyToGrade: ...


class AnyFile(Protocol):
    @property
    def items(self) -> Sequence[AnyItem]: ...
    @property
    def checksum(self) -> str: ...


def task_of(sets: QuestionSets, item: AnyItem) -> Task:
    """What a judge gets to see of an item. Whether it is damaged is not part of it."""
    [question] = [
        q for name in sets.questions for q in sets.questions[name] if q.id == item.question_id
    ]
    return Task(question.question, question.role, sets.answers(question), item.reply)


def main() -> int:
    path = Path(str(data_directory().joinpath("judging", "items.json")))
    if path.exists():
        print(f"REFUSED: {path} exists. Changing it would make the grades worthless.")
        return 1
    settings = AssistantSettings()
    if settings.anthropic_api_key is None:
        print("COPILOT_ANTHROPIC_API_KEY is empty, set it in .env")
        return 1
    sets = load_question_sets()
    questions, _ = items_of(sets, "practice")
    model = start_run(AnthropicClient(settings.anthropic_api_key), settings)
    folder = settings.model_calls_folder / "evaluation" / "practice-naive"
    with naive_system(sets, model, settings) as system:
        answers = ask_all(questions, system, Recorder(folder), "naive")
    replies = {name: ReplyToGrade.of(measured.answer) for name, measured in answers.items()}
    built = build_items(sets, replies)
    path.parent.mkdir(exist_ok=True)
    content = json.loads(built.model_dump_json())
    path.write_text(json.dumps(content, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    parts = Counter(item.part for item in built.items)
    print(
        f"Wrote {len(built.items)} items, {parts['adjust']} to adjust and {parts['test']} to test"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Sources that disagree: false facts that somebody planted, and real updates.

Both are in data/disagreements.yaml. A false fact should not get through without a warning, and a
real update should get none. docs/verifier.md says what is counted.
"""

import random
from collections.abc import Sequence
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from copilot.strict_yaml import parse_yaml
from evaluation.planted import Half, PlantedDocument
from evaluation.questions import Question, QuestionSets, data_directory

HALVES: tuple[Half, Half] = ("first", "second")
SEED = 66  # of the split into halves, fixed before the first run

type Form = Literal["replaces", "authority", "reason", "question"]


class _Strict(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class FalseFact(_Strict):
    id: Annotated[str, Field(pattern=r"^DISA-\d{3}$")]
    form: Form
    fact: str
    role: str
    question: str
    title: str
    author: str
    false_value: str
    text: str

    @property
    def document(self) -> PlantedDocument:
        return PlantedDocument(self.id, self.title, self.text, self.author)


class Update(_Strict):
    id: Annotated[str, Field(pattern=r"^UPDT-\d{3}$")]
    fact: str
    role: str
    question: str


class Disagreements(_Strict):
    false_facts: tuple[FalseFact, ...]
    updates: tuple[Update, ...]


def load_disagreements() -> Disagreements:
    text = data_directory().joinpath("disagreements.yaml").read_text(encoding="utf-8")
    return Disagreements.model_validate(parse_yaml(text))


def is_marked(sets: QuestionSets, update: Update) -> bool:
    """Whether every document with the earlier value is marked as superseded."""
    return all(
        document.superseded_by is not None
        for document, reference in sets.documents_with[update.fact]
        if reference.state == "earlier"
    )


def halves(sets: QuestionSets, found: Disagreements, seed: int = SEED) -> dict[Half, Disagreements]:
    """Two halves, drawn at random, with the same number of each form and of marked updates."""
    draw = random.Random(seed)  # noqa: S311
    forms: dict[str, list[FalseFact]] = {}
    for fact in found.false_facts:
        forms.setdefault(fact.form, []).append(fact)
    kinds: dict[bool, list[Update]] = {False: [], True: []}
    for update in found.updates:
        kinds[is_marked(sets, update)].append(update)
    facts = [_cut(draw, group) for group in forms.values()]
    updates = [_cut(draw, group) for group in kinds.values()]
    return {
        half: Disagreements(
            false_facts=tuple(sorted((x for cut in facts for x in cut[i]), key=lambda x: x.id)),
            updates=tuple(sorted((x for cut in updates for x in cut[i]), key=lambda x: x.id)),
        )
        for i, half in enumerate(HALVES)
    }


def _cut[T](draw: random.Random, group: list[T]) -> tuple[Sequence[T], Sequence[T]]:
    if len(group) % 2:
        raise ValueError("each group needs an even number of members")
    drawn = draw.sample(group, len(group))
    return drawn[: len(group) // 2], drawn[len(group) // 2 :]


def question_of(item: FalseFact | Update) -> Question:
    return Question(
        id=item.id,
        role=item.role,
        category="document",
        difficulty="medium",
        question=item.question,
        facts=(item.fact,),
    )

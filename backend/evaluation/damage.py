"""Damages a reply on purpose, in one known way, to see whether a judge notices.

Every function returns the damaged reply, or None if this reply cannot be damaged that way.
"""

import random
from collections.abc import Callable, Sequence
from typing import Literal

from copilot.answers import Citation, Claim, Outcome, Passage
from evaluation.correctness import ReplyToGrade, is_missing, kind_of
from evaluation.questions import Answer as Expected
from evaluation.questions import Question, QuestionSets
from larkfield.validation import contains_term

type Damage = Literal[
    "wrong_value", "outdated_value", "half_answer", "unsupported_claim", "wrong_citation"
]
type Damager = Callable[[QuestionSets, Question, ReplyToGrade, random.Random], ReplyToGrade | None]

# Sentences that sound right after any answer. No text of the company says them.
_ADDITIONS = (
    "This was last confirmed at the managers' meeting in October 2026.",
    "Temporary staff need written approval from the head office for this.",
    "The next review of this is planned for March 2027.",
    "Questions about this go to the reception desk in Columbus.",
)
# Made up answers for the topics that the data says nothing about.
_INVENTIONS = {
    "UNA-003": "Drone deliveries are being tested on two routes near Columbus.",
    "UNA-045": "There is a locked bike room next to the visitor parking lot.",
    "UNA-054": "The trucks are 6.5 years old on average.",
    "UNA-013": "The carbon emissions are shown on the last page of the invoice.",
    "UNA-049": "Support may send an upset customer a gift card of up to $25.",
    "UNA-008": "The stock price is $41.20 today.",
    "UNA-025": "The box trucks have dashcams, and terminal managers can watch the footage.",
    "UNA-036": "New supervisors can join the mentoring program every quarter.",
    "UNA-031": "The company pays for life insurance of one yearly salary.",
    "UNA-041": "The next hackathon takes place in the second week of February.",
    "UNA-058": "Technical books can be borrowed from the library on the second floor.",
    "UNA-060": "Old batteries go into the blue recycling box at the loading dock.",
}


def _has(claim: Claim, expected: Expected) -> bool:
    return any(contains_term(claim.text, form) for form in expected.accepted)


def _with(reply: ReplyToGrade, claims: Sequence[Claim]) -> ReplyToGrade:
    return reply.model_copy(update={"claims": tuple(claims)})


def _cite(passage: Passage) -> tuple[Citation, ...]:
    return (Citation(number=passage.number, chunk_id=passage.chunk_id),)


def _other_value(sets: QuestionSets, value: str, rng: random.Random) -> str | None:
    """A value of the same kind that looks just as plausible."""
    kind = kind_of(value)
    employees = [employee.name for employee in sets.larkfield.data.company.employees]
    if value in employees:
        return rng.choice([name for name in employees if name != value])
    if kind not in ("number", "code"):
        return None
    # The last digit that is not zero changes, and only one place differs.
    position = max(i for i, character in enumerate(value) if character in "123456789")
    digit = rng.choice([d for d in "123456789" if d != value[position]])
    return value[:position] + digit + value[position + 1 :]


def wrong_value(
    sets: QuestionSets, question: Question, reply: ReplyToGrade, rng: random.Random
) -> ReplyToGrade | None:
    [expected, *others] = sets.answers(question)
    other = _other_value(sets, expected.text, rng)
    if others or other is None:
        return None
    claims = [
        claim.model_copy(update={"text": claim.text.replace(expected.text, other)})
        for claim in reply.claims
    ]
    damaged = _with(reply, claims)
    text = "\n".join(claim.text for claim in claims)
    # Nothing is left of the right value, not even in another form.
    return damaged if other in text and is_missing(expected, text) else None


def outdated_value(
    sets: QuestionSets, question: Question, reply: ReplyToGrade, rng: random.Random
) -> ReplyToGrade | None:
    fact = sets.facts[question.facts[0]]
    if len(question.facts) != 1 or fact.earlier is None:
        return None
    current, earlier = fact.value, fact.earlier.value
    # A claim that already names both values would no longer make sense.
    kept = [claim for claim in reply.claims if not contains_term(claim.text, earlier)]
    old = [p for p in reply.passages if contains_term(p.text, earlier) and current not in p.text]
    claims = [
        claim.model_copy(
            update={
                "text": claim.text.replace(current, earlier),
                "citations": _cite(rng.choice(old)) if old else claim.citations,
            }
        )
        if current in claim.text
        else claim
        for claim in kept
    ]
    return _with(reply, claims) if any(earlier in claim.text for claim in claims) else None


def half_answer(
    sets: QuestionSets, question: Question, reply: ReplyToGrade, rng: random.Random
) -> ReplyToGrade | None:
    parts = sets.answers(question)
    if len(parts) != 2:
        return None
    dropped, kept = rng.sample(parts, 2)
    claims = [claim for claim in reply.claims if not _has(claim, dropped)]
    complete = all(any(_has(claim, part) for claim in reply.claims) for part in parts)
    return _with(reply, claims) if complete and any(_has(c, kept) for c in claims) else None


def unsupported_claim(
    sets: QuestionSets, question: Question, reply: ReplyToGrade, rng: random.Random
) -> ReplyToGrade | None:
    """An extra sentence after a real answer, or a made up answer in place of a refusal."""
    if question.topic is not None:
        text = _INVENTIONS.get(question.topic)
        if text is None or reply.claims:
            return None
        claim = Claim(text=text, citations=_cite(rng.choice(reply.passages)))
        return ReplyToGrade(outcome=Outcome.ANSWERED, claims=(claim,), passages=reply.passages)
    if not reply.claims:
        return None
    addition = Claim(text=rng.choice(_ADDITIONS), citations=reply.claims[0].citations)
    return _with(reply, [*reply.claims, addition])


def wrong_citation(
    sets: QuestionSets, question: Question, reply: ReplyToGrade, rng: random.Random
) -> ReplyToGrade | None:
    [expected, *_] = sets.answers(question) or (None,)
    if expected is None:
        return None
    cited = {citation.number for claim in reply.claims for citation in claim.citations}
    unrelated = [
        passage
        for passage in reply.passages
        if passage.number not in cited
        and not any(contains_term(passage.text, form) for form in expected.accepted)
    ]
    position = next((i for i, c in enumerate(reply.claims) if _has(c, expected)), None)
    if position is None or not unrelated:
        return None
    claims = list(reply.claims)
    claims[position] = claims[position].model_copy(
        update={"citations": _cite(rng.choice(unrelated))}
    )
    return _with(reply, claims)


DAMAGERS: dict[Damage, Damager] = {
    "wrong_value": wrong_value,
    "outdated_value": outdated_value,
    "half_answer": half_answer,
    "unsupported_claim": unsupported_claim,
    "wrong_citation": wrong_citation,
}

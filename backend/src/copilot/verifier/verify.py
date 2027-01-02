"""Checks an answer of the agent before anybody sees it.

1. Code looks for every citation, and for every value of a claim in its sources.
2. One call of a model says for each claim whether its sources support it, all or in part.
3. Code decides what happens with each claim, and whether the rest still answers the question.
4. Code compares the sources with each other, see copilot.verifier.disagreement.

The model can only take something away. It can never add a word to an answer, and it cannot overrule
the code.
"""

import asyncio
import logging
import time
from collections.abc import Callable, Sequence
from decimal import Decimal
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from copilot.agent.graph import AgentAnswer, Model
from copilot.agent.reply import OtherValue
from copilot.agent.safe_text import safe_text
from copilot.answers import Claim, Outcome, Passage
from copilot.config import AssistantSettings
from copilot.metered_model import MeteredReply
from copilot.model_client import ModelError, StopReason
from copilot.verifier.check import adds_nothing, cited, missing_values
from copilot.verifier.disagreement import Disagreement, find_disagreements
from copilot.verifier.prompt import ClaimReview, Review, build_review_request, material

logger = logging.getLogger(__name__)

CLOSEST = 3  # sources that a reader gets instead of an answer


class CheckState(StrEnum):
    CHECKED = "checked"
    NOT_CHECKED = "not_checked"  # The model failed or took too long.
    NOTHING_TO_CHECK = "nothing_to_check"  # The agent gave no claims.


class Change(BaseModel):
    """What happened to one claim of the agent."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    before: Claim
    after: str | None  # None if it was removed
    decided_by: Literal["code", "model"]
    reason: str


class CheckedAnswer(BaseModel):
    """What the reader gets. The answer of the agent stays next to it as it was."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    draft: AgentAnswer
    state: CheckState
    outcome: Outcome
    claims: tuple[Claim, ...]
    changes: tuple[Change, ...]
    disagreements: tuple[Disagreement, ...]  # with the numbers of the claims above
    closest: tuple[Passage, ...]  # only if there is no answer
    seconds: float
    cost_usd: Decimal
    review: MeteredReply | None
    problem: str | None = None  # why it was not checked, in our own words

    @property
    def refused(self) -> bool:
        """Whether the check turned an answer into "I don't know"."""
        return self.draft.outcome is Outcome.ANSWERED and self.outcome is not Outcome.ANSWERED


class _NoReviewError(Exception):
    """Only our own words, because the answer keeps them."""


async def check_answer(
    draft: AgentAnswer,
    model: Model,
    settings: AssistantSettings,
    purpose: str,
    *,
    clock: Callable[[], float] = time.perf_counter,
) -> CheckedAnswer:
    """A used up budget is raised. Every other error of the model leads to an unchecked answer."""
    started = clock()
    if draft.outcome is not Outcome.ANSWERED or not draft.claims:
        return CheckedAnswer(
            draft=draft,
            state=CheckState.NOTHING_TO_CHECK,
            outcome=draft.outcome,
            claims=draft.claims,
            changes=(),
            disagreements=(),
            closest=draft.passages[:CLOSEST],
            seconds=0,
            cost_usd=Decimal(0),
            review=None,
        )
    not_found = [missing_values(c.text, cited(c, draft.passages)) for c in draft.claims]
    text = material(draft.question, draft.claims, draft.passages, not_found)
    response: MeteredReply | None = None
    problem: str | None = None
    reviews: dict[int, ClaimReview] = {}
    try:
        async with asyncio.timeout(settings.verifier_seconds):
            # After a timeout the call goes on in its thread, and the cost log gets its price.
            response = await asyncio.to_thread(
                model.send, build_review_request(text, settings), purpose
            )
        reviews = _read(response, len(draft.claims))
    except TimeoutError:
        problem = "the check took too long"
    except ModelError as error:
        problem = f"the model of the check failed ({error.outcome})"
    except _NoReviewError as error:
        problem = str(error)

    kept: list[tuple[int, Claim]] = []
    changes: list[Change] = []
    for number, (claim, missing) in enumerate(zip(draft.claims, not_found, strict=True), 1):
        after, change = _decide(claim, missing, reviews.get(number), draft.passages, settings)
        if after:
            kept.append((number, after))
        if change:
            changes.append(change)

    # What is left has to answer the question. Without a review nobody can tell.
    answers = not changes or not reviews or any(reviews[n].answers_question for n, _ in kept)
    if not kept or not answers:
        kept = []
    new_number = {old: new for new, (old, _) in enumerate(kept, 1)}
    claims = tuple(claim for _, claim in kept)
    reported = [
        other.model_copy(update={"claim": new_number[other.claim]})
        for other in draft.other_values
        if other.claim in new_number
    ] + _from_removed_claims(draft, kept)
    result = CheckedAnswer(
        draft=draft,
        state=CheckState.NOT_CHECKED if problem else CheckState.CHECKED,
        outcome=Outcome.ANSWERED if claims else Outcome.NOT_IN_PASSAGES,
        claims=claims,
        changes=tuple(changes),
        disagreements=find_disagreements(draft.question, claims, draft.passages, reported),
        closest=() if claims else _closest(draft),
        seconds=round(clock() - started, 4),
        cost_usd=response.cost_usd if response else Decimal(0),
        review=response,
        problem=problem,
    )
    logger.info(
        "%s in %.2fs: %d of %d claims kept, %d changed, %d disagreements, $%.6f",
        *(result.state.value, result.seconds, len(claims), len(draft.claims), len(changes)),
        *(len(result.disagreements), result.cost_usd),
    )
    return result


def _read(response: MeteredReply, claims: int) -> dict[int, ClaimReview]:
    if response.reply.stop_reason is not StopReason.COMPLETE:
        raise _NoReviewError(f"the check stopped early ({response.reply.stop_reason.value})")
    try:
        review = Review.model_validate_json(response.reply.text)
    except ValidationError:
        raise _NoReviewError("the reply of the check had another form") from None
    found = {item.claim: item for item in review.claims}
    if sorted(found) != list(range(1, claims + 1)) or len(review.claims) != claims:
        raise _NoReviewError("the check did not look at every claim once")
    return found


def _decide(
    claim: Claim,
    missing: Sequence[str],
    review: ClaimReview | None,
    passages: Sequence[Passage],
    settings: AssistantSettings,
) -> tuple[Claim | None, Change | None]:
    """The claim as it may be shown, and what changed."""

    def removed(by: Literal["code", "model"], reason: str) -> tuple[None, Change]:
        return None, Change(before=claim, after=None, decided_by=by, reason=reason)

    sources = cited(claim, passages)
    if not sources:
        return removed("code", "it cites nothing that exists")
    values = f"not in its sources: {', '.join(missing)}"
    if review is not None and review.verdict == "partly_supported":
        shorter = safe_text(review.shorter_text.strip(), settings.company_domain)
        if not adds_nothing(shorter, claim.text):
            return removed("code", "the shorter text was more than a part of the claim")
        if missing_values(shorter, sources):
            return removed("code", values)
        shorter = shorter[:1].upper() + shorter[1:] if claim.text[:1].isupper() else shorter
        changed = claim.model_copy(update={"text": shorter})
        reason = review.uncovered or "only a part is supported"
        return changed, Change(before=claim, after=shorter, decided_by="model", reason=reason)
    if review is not None and review.verdict == "not_supported":
        return removed("model", review.uncovered or "not supported")
    if missing:
        return removed("code", values)
    return claim, None


def _from_removed_claims(draft: AgentAnswer, kept: Sequence[tuple[int, Claim]]) -> list[OtherValue]:
    """The agent said that claim 1 and result 7 disagree. If claim 1 is removed, and another claim
    cites result 7, then the sources of claim 1 are the other side now."""
    removed = {number for number, _ in enumerate(draft.claims, 1)} - {number for number, _ in kept}
    return [
        OtherValue(claim=new, source=citation.number, value=draft.claims[other.claim - 1].text)
        for other in draft.other_values
        if other.claim in removed
        for new, (_, claim) in enumerate(kept, 1)
        if other.source in {c.number for c in claim.citations}
        for citation in draft.claims[other.claim - 1].citations
    ]


def _closest(draft: AgentAnswer) -> tuple[Passage, ...]:
    """First what the removed claims cited, then what the search found first."""
    used = [p for claim in draft.claims for p in cited(claim, draft.passages)]
    return tuple({p.number: p for p in (*used, *draft.passages)}.values())[:CLOSEST]

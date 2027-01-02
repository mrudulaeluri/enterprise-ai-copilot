"""The form in which the agent gives its answer.

It is the form of copilot.answers with one more field: results that state another value than a
claim. The model only points at them. Code decides what it means, see copilot.verifier.
"""

from collections.abc import Sequence

from pydantic import BaseModel, ConfigDict, ValidationError

from copilot.answers import Claim, Outcome, Passage, read_reply
from copilot.metered_model import MeteredReply


class _Strict(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class OtherValue(_Strict):
    claim: int  # from 1, as the model wrote them
    source: int
    value: str


class _DraftClaim(_Strict):
    text: str
    sources: list[int]


class _Draft(_Strict):
    can_answer: bool
    claims: list[_DraftClaim]
    other_values: list[OtherValue]


AGENT_SCHEMA = _Draft.model_json_schema()


def gives_up(text: str) -> bool:
    """Whether the reply has the right form and says that the results have no answer."""
    try:
        return not _Draft.model_validate_json(text).can_answer
    except ValidationError:
        return False


def read_agent_reply(
    response: MeteredReply, passages: Sequence[Passage]
) -> tuple[Outcome, tuple[Claim, ...], tuple[OtherValue, ...]]:
    """As read_reply, and the other values next to it."""
    try:
        draft = _Draft.model_validate_json(response.reply.text)
    except ValidationError:
        # Also every reply that stopped early. read_reply knows what each of them means.
        outcome, _ = read_reply(response, passages)
        return (Outcome.UNREADABLE if outcome is Outcome.ANSWERED else outcome), (), ()
    plain = draft.model_dump_json(exclude={"other_values"})
    reply = response.reply.model_copy(update={"text": plain})
    outcome, claims = read_reply(response.model_copy(update={"reply": reply}), passages)
    return outcome, claims, tuple(draft.other_values) if claims else ()

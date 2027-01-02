"""Answer a question from numbered passages, and check the citations.

The caller chooses the passages, and is responsible for what the asker may see.
"""

from collections.abc import Sequence
from datetime import date
from enum import StrEnum
from typing import Any

from pydantic import (
    BaseModel,
    ConfigDict,
    SerializerFunctionWrapHandler,
    ValidationError,
    model_serializer,
)

from copilot.config import AssistantSettings
from copilot.metered_model import MeteredModel, MeteredReply
from copilot.model_client import Message, ModelRequest, StopReason

SYSTEM_PROMPT = """\
You answer questions from employees of Larkfield Logistics. Today is {today}.

You get numbered passages from the company's documents and Slack messages.
- Answer only with what the passages say.
- Write the answer as a list of short claims. Cite the numbers of the passages that support \
each claim.
- If the passages do not contain the answer, set can_answer to false and leave the claims empty.
- If passages disagree, use the current value. A superseded passage is out of date."""


class _Strict(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class _DraftClaim(_Strict):
    text: str
    sources: list[int]


class _Draft(_Strict):
    can_answer: bool
    claims: list[_DraftClaim]


ANSWER_SCHEMA = _Draft.model_json_schema()


class Passage(_Strict):
    number: int
    chunk_id: str
    # Where the passage comes from. The model does not see these two.
    document_id: str
    container: str
    title: str
    heading: str
    day: date
    status: str
    text: str
    # None if the model did not see it, as in the prompt below and in results from before step 6.6.
    author: str | None = None

    @model_serializer(mode="wrap")
    def _as_before(self, write: SerializerFunctionWrapHandler) -> dict[str, Any]:
        """Without an author a passage is written as it always was, so old checksums still fit."""
        fields: dict[str, Any] = write(self)
        if self.author is None:
            fields.pop("author", None)
        return fields


class Citation(_Strict):
    number: int
    # None if the model cited a passage that it did not get.
    chunk_id: str | None


class Claim(_Strict):
    text: str
    citations: tuple[Citation, ...]


class Outcome(StrEnum):
    ANSWERED = "answered"
    NOT_IN_PASSAGES = "not_in_passages"
    REFUSED = "refused"
    CUT_OFF = "cut_off"
    UNREADABLE = "unreadable"  # The reply does not follow the schema.


class Answer(_Strict):
    question: str
    outcome: Outcome
    claims: tuple[Claim, ...]
    passages: tuple[Passage, ...]
    # Exactly what the model was sent, with the model name and the thinking setting.
    request: ModelRequest
    response: MeteredReply

    @property
    def invalid_citations(self) -> list[int]:
        """The cited numbers that no passage has."""
        return [c.number for claim in self.claims for c in claim.citations if c.chunk_id is None]


def _show(passage: Passage) -> str:
    return (
        f'<passage number="{passage.number}">\n'
        f"Title: {passage.title}\n"
        f"Heading: {passage.heading}\n"
        f"Date: {passage.day}\n"
        f"Status: {passage.status}\n\n"
        f"{passage.text}\n"
        "</passage>"
    )


def build_request(
    question: str, passages: Sequence[Passage], settings: AssistantSettings
) -> ModelRequest:
    today = settings.current_date
    shown = "\n\n".join(_show(passage) for passage in passages)
    return ModelRequest(
        model=settings.model,
        thinking=settings.thinking,
        max_output_tokens=settings.max_output_tokens,
        system=SYSTEM_PROMPT.format(today=f"{today:%B} {today.day}, {today.year}"),
        messages=(Message(role="user", text=f"{shown}\n\nQuestion: {question}"),),
        output_schema=ANSWER_SCHEMA,
    )


def answer(
    question: str,
    passages: Sequence[Passage],
    model: MeteredModel,
    settings: AssistantSettings,
    purpose: str,
) -> Answer:
    """Ask the model, and match its citations to the passages."""
    request = build_request(question, passages, settings)
    response = model.send(request, purpose)
    outcome, claims = read_reply(response, passages)
    return Answer(
        question=question,
        outcome=outcome,
        claims=claims,
        passages=tuple(passages),
        request=request,
        response=response,
    )


def read_reply(
    response: MeteredReply, passages: Sequence[Passage]
) -> tuple[Outcome, tuple[Claim, ...]]:
    """The claims of a reply that follows ANSWER_SCHEMA, each citation matched to a passage."""
    match response.reply.stop_reason:
        case StopReason.REFUSED:
            return Outcome.REFUSED, ()
        case StopReason.CUT_OFF:
            return Outcome.CUT_OFF, ()
        case StopReason.SCHEMA_FAILED | StopReason.TOOL_CALLS | StopReason.OTHER:
            return Outcome.UNREADABLE, ()
    try:
        draft = _Draft.model_validate_json(response.reply.text)
    except ValidationError:
        return Outcome.UNREADABLE, ()
    chunk_ids = {passage.number: passage.chunk_id for passage in passages}
    claims = tuple(
        Claim(
            text=claim.text,
            citations=tuple(
                Citation(number=number, chunk_id=chunk_ids.get(number)) for number in claim.sources
            ),
        )
        for claim in draft.claims
    )
    return (Outcome.ANSWERED if draft.can_answer else Outcome.NOT_IN_PASSAGES), claims

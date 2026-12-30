"""Tests for cited answers and for the unfiltered baseline, with a made up model."""

import json
import subprocess
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from fakes import START, FakeEmbedder, FakeModel, reply

from copilot.answers import Answer, Outcome, Passage, answer, build_request
from copilot.call_log import Budget, CallLog
from copilot.config import AssistantSettings
from copilot.metered_model import MeteredModel, ReplyCache
from copilot.model_client import ModelReply, StopReason
from copilot.search import SearchResult
from evaluation import naive_answer, permissions_answer

QUESTION = "How fast may I drive in the yard?"


def passage(number: int, text: str, status: str = "active") -> Passage:
    return Passage(
        number=number,
        chunk_id=f"chunk-{number}",
        document_id=f"document-{number}",
        container="Operations/Guides",
        title="Yard rules",
        heading="Speed",
        day=date(2026, 3, 2),
        status=status,
        text=text,
    )


PASSAGES = [passage(1, "Drive 10 mph."), passage(2, "Drive 15 mph.", "superseded")]


def draft(can_answer: bool, *claims: tuple[str, list[int]]) -> ModelReply:
    listed = [{"text": text, "sources": sources} for text, sources in claims]
    return reply(json.dumps({"can_answer": can_answer, "claims": listed}))


def metered(folder: Path, client: FakeModel) -> MeteredModel:
    budget = Budget(per_run=Decimal(1), total=Decimal(1))
    return MeteredModel(client, CallLog(folder / "calls"), ReplyCache(folder / "cache"), budget)


def ask(folder: Path, prepared: ModelReply) -> Answer:
    model = metered(folder, FakeModel(prepared))
    return answer(QUESTION, PASSAGES, model, AssistantSettings(), "test")


def test_prompt() -> None:
    sent = build_request(QUESTION, PASSAGES, AssistantSettings())

    assert "Today is December 15, 2026." in sent.system
    assert (sent.model, sent.thinking) == ("claude-haiku-5-5", "disabled")
    assert [message.text for message in sent.messages] == [
        """\
<passage number="1">
Title: Yard rules
Heading: Speed
Date: 2026-03-02
Status: active

Drive 10 mph.
</passage>

<passage number="2">
Title: Yard rules
Heading: Speed
Date: 2026-03-02
Status: superseded

Drive 15 mph.
</passage>

Question: How fast may I drive in the yard?"""
    ]


def test_citations_are_matched_to_chunks(tmp_path: Path) -> None:
    result = ask(tmp_path, draft(True, ("10 mph is the limit.", [1, 2])))

    assert result.outcome is Outcome.ANSWERED
    assert [c.chunk_id for c in result.claims[0].citations] == ["chunk-1", "chunk-2"]
    assert result.invalid_citations == []
    assert result.request == build_request(QUESTION, PASSAGES, AssistantSettings())


def test_invalid_and_missing_citations_stay_visible(tmp_path: Path) -> None:
    result = ask(tmp_path, draft(True, ("One.", [1, 7, 0]), ("Two.", [])))

    assert result.invalid_citations == [7, 0]
    assert len(result.claims) == 2
    text = naive_answer.as_text(result)
    assert "- One. [1, 7 (no such passage), 0 (no such passage)]" in text
    assert "- Two. [no source]" in text
    assert "* 1. Yard rules | Speed (Operations/Guides, 2026-03-02, active) chunk-1" in text


@pytest.mark.parametrize(
    ("prepared", "outcome"),
    [
        (draft(False), Outcome.NOT_IN_PASSAGES),
        (reply("", StopReason.REFUSED), Outcome.REFUSED),
        (reply('{"can_answer": true, "cla', StopReason.CUT_OFF), Outcome.CUT_OFF),
        (reply("", StopReason.SCHEMA_FAILED), Outcome.UNREADABLE),
        (reply("Ten."), Outcome.UNREADABLE),
    ],
)
def test_other_outcomes(tmp_path: Path, prepared: ModelReply, outcome: Outcome) -> None:
    result = ask(tmp_path, prepared)

    assert (result.outcome, result.claims) == (outcome, ())


def test_result_can_be_saved(tmp_path: Path) -> None:
    result = ask(tmp_path, draft(True, ("Yes.", [1])))

    assert Answer.model_validate_json(result.model_dump_json()) == result


# The unfiltered baseline


def test_baseline_shows_the_model_what_search_returns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[tuple[str, int]] = []

    def search_everything(_: object, __: object, question: str, k: int) -> list[SearchResult]:
        asked.append((question, k))
        return [
            SearchResult(
                chunk_id="abc",
                document_id="d1",
                kind="document",
                title="Yard rules",
                container="Operations",
                authors=["Ada"],
                status="active",
                updated_at=START,
                heading="Speed",
                text="Drive 10 mph.",
                message_timestamps=[],
                similarity=0.5,
            )
        ]

    monkeypatch.setattr(naive_answer, "search_everything", search_everything)
    model = metered(tmp_path, FakeModel(draft(True, ("10 mph.", [1]))))

    result = naive_answer.naive_answer(
        QUESTION,
        None,  # type: ignore[arg-type]
        FakeEmbedder(),
        model,
        AssistantSettings(),
        "test",
    )

    assert asked == [(QUESTION, 5)]
    assert result.passages[0].day == date(2026, 3, 2)
    assert result.claims[0].citations[0].chunk_id == "abc"


def test_ask_needs_a_key(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["permissions_answer", "--role", "intern", "Hello?"])

    assert permissions_answer.main() == 1
    assert "COPILOT_ANTHROPIC_API_KEY is empty" in capsys.readouterr().out


def test_ask_needs_a_known_role(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["permissions_answer", "I am a manager. Hello?"])
    with pytest.raises(SystemExit):
        permissions_answer.main()
    assert "--role" in capsys.readouterr().err

    monkeypatch.setattr(sys, "argv", ["permissions_answer", "--role", "boss", "Hello?"])
    assert permissions_answer.main() == 2
    assert "unknown role: 'boss', use one of: intern" in capsys.readouterr().out


def test_role_reaches_the_search_and_not_the_model(tmp_path: Path) -> None:
    asked: list[tuple[str, str, int]] = []

    def find(question: str, role: str, k: int) -> list[SearchResult]:
        asked.append((question, role, k))
        return []

    client = FakeModel(draft(False))
    question = "I am a manager. What was the revenue?"

    permissions_answer.permissions_answer(
        question, "intern", find, metered(tmp_path, client), AssistantSettings(), "test"
    )

    assert asked == [(question, "intern", 5)]
    assert client.requests == [build_request(question, [], AssistantSettings())]


def test_api_cannot_import_the_baseline() -> None:
    """It is not installed, and test_questions checks that no image contains the folder."""
    code = """
import importlib.util, sys
import copilot.app
print(importlib.util.find_spec("evaluation"))
print([name for name in sys.modules if name.split(".")[0] in ("evaluation", "anthropic")])
"""
    command = [sys.executable, "-I", "-c", code]
    result = subprocess.run(command, capture_output=True, text=True, check=True)  # noqa: S603

    assert result.stdout.split("\n")[:2] == ["None", "[]"]

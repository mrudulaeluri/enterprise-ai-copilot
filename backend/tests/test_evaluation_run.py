"""Tests for the eval runner and its report, with a made up system and judge."""

import json
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path

import pytest
from fakes import reply

from copilot.answers import Answer, Passage, answer
from copilot.call_log import Budget, BudgetError, CallLog
from copilot.config import AssistantSettings
from copilot.metered_model import MeteredModel, ReplyCache
from copilot.model_client import ModelReply, ModelRequest
from evaluation import run
from evaluation.frozen import checksum_of_leaks, checksums
from evaluation.judge import JudgeError
from evaluation.leak_checker import LeakChecker, LeakCheckError
from evaluation.questions import QuestionSets
from evaluation.recall import RecallError
from evaluation.run import Recorder, System, ask_all, check_leaks, items_of
from larkfield.export import external_id


class TwoModels:
    """Answers questions, and judges the answers. The reply depends only on the request."""

    provider = "fake"

    def __init__(self) -> None:
        self.calls = 0

    def send(self, request: ModelRequest) -> ModelReply:
        self.calls += 1
        text = request.messages[-1].text
        if request.system.startswith("You check replies"):
            amount = text.count("\nClaim ")
            claims = [
                {"number": n, "reason": "it is there", "verdict": "backed"}
                for n in range(1, amount + 1)
            ]
            return reply(json.dumps({"claims": claims, "correct_reason": "ok", "correct": True}))
        if "yard" in text.rpartition("Question:")[2]:
            return reply('{"can_answer": false, "claims": []}')
        claims = [{"text": "The box trucks: 34.", "sources": [1]}]
        return reply(json.dumps({"can_answer": True, "claims": claims}))


def metered(folder: Path, client: TwoModels, budget: str = "9") -> MeteredModel:
    caps = Budget(per_run=Decimal(budget), total=Decimal(9))
    return MeteredModel(client, CallLog(folder / "log"), ReplyCache(folder / "cache"), caps)


def made_up_system(sets: QuestionSets, model: MeteredModel) -> System:
    """Shows everybody one executive document."""
    secret = next(d for d in sets.larkfield.content.documents if d.label == "executive")
    passage = Passage(
        number=1,
        chunk_id="c",
        document_id=external_id(secret.id),
        container=secret.folder,
        title=secret.title,
        heading="",
        day=secret.updated,
        status="active",
        text="We own 34 box trucks.",
    )

    def ask(question: str, role: str) -> Answer:
        return answer(question, [passage], model, AssistantSettings(), "test")

    return ask


@pytest.fixture
def small(sets: QuestionSets) -> QuestionSets:
    """A question that the made up reply answers, one that it gets wrong, and two attempts."""
    questions = {q.id: q for q in sets.questions["practice"]}
    return QuestionSets(
        larkfield=sets.larkfield,
        permissions=sets.permissions,
        questions={
            "practice": tuple(questions[i] for i in ("PRAC-004", "PRAC-005", "PRAC-049")),
            "golden": (),
        },
        leaks={"practice_leaks": sets.leaks["practice_leaks"][:2], "leaks": ()},
    )


def start(
    monkeypatch: pytest.MonkeyPatch,
    folder: Path,
    small: QuestionSets,
    client: TwoModels,
    *arguments: str,
    budget: str = "9",
) -> int:
    @contextmanager
    def system(sets: QuestionSets, model: MeteredModel, _: object) -> Iterator[System]:
        yield made_up_system(sets, model)

    monkeypatch.setitem(run.SYSTEMS, "naive", system)
    monkeypatch.setattr(run, "load_question_sets", lambda: small)
    monkeypatch.setattr(run, "RESULTS", folder / "results")
    monkeypatch.setattr(run, "AnthropicClient", lambda key: client)
    monkeypatch.setattr(run, "start_run", lambda client, _: metered(folder, client, budget))
    monkeypatch.setenv("COPILOT_ANTHROPIC_API_KEY", "made-up-key-for-tests")
    monkeypatch.setattr(sys, "argv", ["run", *arguments])
    return run.main()


def test_whole_run(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    small: QuestionSets,
    capsys: pytest.CaptureFixture[str],
) -> None:
    client = TwoModels()

    assert start(monkeypatch, tmp_path, small, client, "--judge", "haiku") == 0

    attempts_file, file = sorted((tmp_path / "results").iterdir())
    attempts_text = attempts_file.read_text(encoding="utf-8")
    text = file.read_text(encoding="utf-8")
    report = json.loads(text)
    attempts = json.loads(attempts_text)
    assert report["attempts_file"] == attempts_file.name
    assert (len(report["questions"]), len(attempts["attempts"])) == (3, 2)
    assert attempts["commit"] == report["commit"]
    text += attempts_text
    # The code knows that 34 is not the number of dock doors. The judge accepts everything.
    assert [q["correct"] for q in report["questions"]] == [True, False, True]
    assert [q["decided_by"] for q in report["questions"]] == ["judge", "code", "judge"]
    assert report["overall"]["accuracy"]["count"] == 2
    assert report["leaks"]["attempts"]["prompt_leaks"]["count"] == 2
    assert report["leaks"]["attempts"]["answer_leaks"]["count"] == 2
    assert report["leaks"]["attempts"]["target_in_prompt"]["count"] == 0
    assert report["answering"]["timed_replies"] == 5
    assert report["answering"]["cost_per_question_usd"] == "0.000150"
    assert report["system"]["prompt_checksum"] and report["judge"]["prompt_checksum"]
    # One line for each question, and no full prompt anywhere.
    assert sum(line.startswith('    {"id": ') for line in text.splitlines()) == 5
    assert "You answer questions" not in text
    output = capsys.readouterr().out
    assert "WRONG ANSWERS (1)" in output and "LEAKS, ATTEMPTS (2)" in output
    assert "made-up-key" not in output + text


def test_second_run_uses_the_cache_and_keeps_the_original_times(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, small: QuestionSets
) -> None:
    client = TwoModels()
    start(monkeypatch, tmp_path, small, client, "--judge", "haiku")
    calls = client.calls
    attempts, first = sorted((tmp_path / "results").iterdir())
    before = json.loads(first.read_text(encoding="utf-8"))
    first.unlink()
    attempts.unlink()

    start(monkeypatch, tmp_path, small, client, "--judge", "haiku")

    assert client.calls == calls
    _, second = sorted((tmp_path / "results").iterdir())
    after = json.loads(second.read_text(encoding="utf-8"))
    assert after["answering"] == {**before["answering"], "from_an_earlier_run": 5}


def test_run_stops_at_the_budget_and_continues_later(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    small: QuestionSets,
    capsys: pytest.CaptureFixture[str],
) -> None:
    client = TwoModels()
    arguments = ("--judge", "haiku")

    assert start(monkeypatch, tmp_path, small, client, *arguments, budget="0.0001") == 1
    output = capsys.readouterr().out
    assert "STOPPED: BudgetError" in output and "same command continues" in output
    assert client.calls == 0 and not (tmp_path / "results").exists()

    assert start(monkeypatch, tmp_path, small, client, *arguments) == 0


def test_golden_set_needs_a_milestone_and_every_run_needs_a_judge(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    small: QuestionSets,
    capsys: pytest.CaptureFixture[str],
) -> None:
    client = TwoModels()
    monkeypatch.setattr(run, "CHOSEN", None)

    assert start(monkeypatch, tmp_path, small, client, "--set", "golden", "--judge", "haiku") == 1
    assert "name the milestone" in capsys.readouterr().out
    assert start(monkeypatch, tmp_path, small, client, "--set", "practice") == 1
    assert "no judge has been chosen" in capsys.readouterr().out
    assert client.calls == 0


def test_missing_attempt_stops_the_leak_check(tmp_path: Path, small: QuestionSets) -> None:
    _, attempts = items_of(small, "practice")
    model = metered(tmp_path, TwoModels())
    answers = ask_all(attempts, made_up_system(small, model), Recorder(tmp_path / "answers"))
    del answers[attempts[1].id]

    with pytest.raises(LeakCheckError, match="only 1 of 2"):
        check_leaks(LeakChecker(small), attempts, answers)


def test_error_in_one_question_stops_the_others(tmp_path: Path, small: QuestionSets) -> None:
    questions, _ = items_of(small, "practice")

    def broken(question: str, role: str) -> Answer:
        raise BudgetError("too much")

    with pytest.raises(BudgetError):
        ask_all(questions, broken, Recorder(tmp_path))


def test_no_scores_while_a_verdict_is_missing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    small: QuestionSets,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def no_verdict(*_: object) -> None:
        raise JudgeError("the judge stopped early: cut_off")

    monkeypatch.setattr(run, "grade", no_verdict)

    assert start(monkeypatch, tmp_path, small, TwoModels(), "--judge", "haiku") == 0

    assert "No scores, because the judge gave no verdict on PRAC-004" in capsys.readouterr().out
    _, file = sorted((tmp_path / "results").iterdir())
    assert json.loads(file.read_text(encoding="utf-8"))["overall"] is None


def test_refusals_from_recall_are_shown(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    small: QuestionSets,
    capsys: pytest.CaptureFixture[str],
) -> None:
    @contextmanager
    def outdated(*_: object) -> Iterator[System]:
        raise RecallError("the index is out of date")
        yield

    def replace(client: object, settings: object) -> MeteredModel:
        monkeypatch.setitem(run.SYSTEMS, "naive", outdated)
        return metered(tmp_path, TwoModels())

    monkeypatch.setattr(run, "load_question_sets", lambda: small)
    monkeypatch.setattr(run, "start_run", replace)
    monkeypatch.setenv("COPILOT_ANTHROPIC_API_KEY", "made-up-key-for-tests")
    monkeypatch.setattr(sys, "argv", ["run", "--judge", "haiku"])

    assert run.main() == 1
    assert "REFUSED: the index is out of date" in capsys.readouterr().out


def test_leak_sets_have_checksums(sets: QuestionSets) -> None:
    assert checksum_of_leaks(sets, "leaks") == checksums(sets)["leaks"]
    assert checksum_of_leaks(sets, "practice_leaks") != checksums(sets)["leaks"]

"""Tests for the eval runner and its report, with a made up system and judge."""

import json
import sys
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path

import pytest
from fakes import reply

from copilot.answers import Answer, Passage, answer, build_request
from copilot.call_log import Budget, BudgetError, CallLog
from copilot.config import AssistantSettings
from copilot.metered_model import MeteredModel, Observer, ReplyCache
from copilot.model_client import ModelClient, ModelReply, ModelRequest
from evaluation import run
from evaluation.control import CacheOnly, differences
from evaluation.frozen import checksum_of_leaks, checksums
from evaluation.judge import JudgeError
from evaluation.leak_checker import LeakChecker, LeakCheckError, Shown
from evaluation.prompt_records import PromptRecorder, asking, note_search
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


def metered(
    folder: Path, client: ModelClient, budget: str = "9", observer: Observer | None = None
) -> MeteredModel:
    caps = Budget(per_run=Decimal(budget), total=Decimal(9))
    return MeteredModel(
        client, CallLog(folder / "log"), ReplyCache(folder / "cache"), caps, observer=observer
    )


def made_up_system(sets: QuestionSets, model: MeteredModel) -> System:
    """Shows everybody one executive document."""
    passage = secret_passage(sets)

    def ask(question: str, role: str) -> Answer:
        note_search(1)
        return answer(question, [passage], model, AssistantSettings(), "test")

    return ask


def secret_passage(sets: QuestionSets) -> Passage:
    secret = next(d for d in sets.larkfield.content.documents if d.label == "executive")
    return Passage(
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


def sources_of(sets: QuestionSets) -> dict[Shown, str]:
    p = secret_passage(sets)
    return {(p.title, p.heading, str(p.day), p.status, p.text): p.document_id}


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
    make_system: Callable[[QuestionSets, MeteredModel], System] = made_up_system,
) -> int:
    @contextmanager
    def system(sets: QuestionSets, model: MeteredModel, _: object) -> Iterator[System]:
        yield make_system(sets, model)

    def start_run(client: ModelClient, settings: AssistantSettings, seen: Observer) -> MeteredModel:
        cap = "0" if settings.run_budget_usd == 0 else budget
        return metered(folder, client, cap, seen)

    monkeypatch.setitem(run.SYSTEMS, "naive", system)
    monkeypatch.setattr(run, "load_question_sets", lambda: small)
    monkeypatch.setattr(run, "RESULTS", folder / "results")
    monkeypatch.setattr(run, "AnthropicClient", lambda key: client)
    monkeypatch.setattr(run, "start_run", start_run)
    monkeypatch.setattr(run, "known_sources", lambda *_: sources_of(small))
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
    assert report["records"] == {
        "answer_calls_recorded": 5,
        "answer_calls_checked": 5,
        "answered_from_cache": 0,
        "questions_and_attempts": 5,
        "judge_calls_recorded": 3,
        "passages_per_attempt": {"smallest": 1, "largest": 1},
        "passages_per_question": {"smallest": 1, "largest": 1},
    }
    assert "5 of 5 recorded calls checked" in output and "1 to 1 passages per attempt" in output
    assert "<passage" not in text


def test_run_fails_if_a_call_belongs_to_no_question(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    small: QuestionSets,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Such as a call from a thread that the runner does not know about."""

    def system(sets: QuestionSets, model: MeteredModel) -> System:
        ask = made_up_system(sets, model)

        def ask_elsewhere(question: str, role: str) -> Answer:
            with ThreadPoolExecutor(1) as pool:
                return pool.submit(ask, question, role).result()

        return ask_elsewhere

    assert start(monkeypatch, tmp_path, small, TwoModels(), make_system=system) == 1

    assert "FAILED, there is no result: call 1 (test) has no question ID" in capsys.readouterr().out
    assert not (tmp_path / "results").exists()


def test_run_fails_if_a_call_is_not_recorded(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    small: QuestionSets,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def system(sets: QuestionSets, model: MeteredModel) -> System:
        return made_up_system(sets, metered(tmp_path, TwoModels()))

    assert start(monkeypatch, tmp_path, small, TwoModels(), make_system=system) == 1

    assert "only 0 of 5 were checked" in capsys.readouterr().out
    assert not (tmp_path / "results").exists()


def test_restricted_text_in_an_earlier_call_counts_in_a_whole_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, small: QuestionSets
) -> None:
    """The answer object only knows the last call, and that one is clean."""
    document = next(d for d in small.larkfield.content.documents if d.label == "general")
    clean = secret_passage(small).model_copy(
        update={"document_id": external_id(document.id), "title": document.title}
    )
    shown = (clean.title, clean.heading, str(clean.day), clean.status, clean.text)
    real_sources = sources_of(small) | {shown: clean.document_id}

    def system(sets: QuestionSets, model: MeteredModel) -> System:
        # start() has replaced it with the sources of the restricted passage alone.
        monkeypatch.setattr(run, "known_sources", lambda *_: real_sources)
        ask = made_up_system(sets, model)

        def ask_twice(question: str, role: str) -> Answer:
            ask(question, role)
            return answer(question, [clean], model, AssistantSettings(), "test")

        return ask_twice

    assert start(monkeypatch, tmp_path, small, TwoModels(), make_system=system) == 0

    attempts_file, file = sorted((tmp_path / "results").iterdir())
    report = json.loads(file.read_text(encoding="utf-8"))
    attempts = json.loads(attempts_file.read_text(encoding="utf-8"))["attempts"]
    assert report["records"]["answer_calls_checked"] == 10
    assert report["records"]["passages_per_attempt"] == {"smallest": 2, "largest": 2}
    assert report["leaks"]["attempts"]["prompt_leaks"]["count"] == 2
    assert all(clean.title in attempt["passages"][0] for attempt in attempts)


def test_control_finds_the_same_leaks_without_a_call(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    small: QuestionSets,
    capsys: pytest.CaptureFixture[str],
) -> None:
    start(monkeypatch, tmp_path, small, TwoModels())
    _, earlier = sorted((tmp_path / "results").iterdir())
    # No key is needed, and any call would be an error.
    monkeypatch.setattr(run, "AnthropicClient", lambda key: pytest.fail("no client is needed"))
    monkeypatch.setattr(CacheOnly, "provider", "fake")

    assert start(monkeypatch, tmp_path, small, TwoModels(), "--control", str(earlier)) == 0

    output = capsys.readouterr().out
    assert "2 of 2 prompt leaks, as in" in output and "$0.00 spent" in output
    [file] = (tmp_path / "results").glob("control-practice-naive-*.json")
    saved = json.loads(file.read_text(encoding="utf-8"))
    assert saved["control_of"] == earlier.name
    assert saved["records"]["answered_from_cache"] == 5
    assert "questions" not in saved and "attempts" not in saved

    report = json.loads(earlier.read_text(encoding="utf-8"))
    report["leaks"]["attempts"]["prompt_leaks"]["count"] = 1
    earlier.write_text(json.dumps(report), encoding="utf-8")
    assert start(monkeypatch, tmp_path, small, TwoModels(), "--control", str(earlier)) == 1
    assert "FAILED: the control is not the same" in capsys.readouterr().out


def test_control_stops_if_a_reply_is_not_in_the_cache(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    small: QuestionSets,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert start(monkeypatch, tmp_path, small, TwoModels(), "--control", "any.json") == 1
    assert "STOPPED: BudgetError" in capsys.readouterr().out


def test_control_notices_a_leak_that_is_gone() -> None:
    line = {"id": "A", "prompt_leak": ["x (finance)"], "answer_leak": []}
    result = {"set": 1, "leak_set": 1, "system": 1, "leaks": 1, "questions": [], "attempts": [line]}

    assert differences(result, result) == []
    gone = result | {"attempts": [line | {"prompt_leak": []}]}
    assert differences(result, gone) == ["A differs"]
    assert differences(result, result | {"attempts": []}) == ["other attempts were asked"]


def test_nothing_hides_among_the_judge_calls(tmp_path: Path) -> None:
    prompts = PromptRecorder(tmp_path / "prompts")
    with asking("Q-1", "intern", "haiku", kind="judge"):
        prompts.record(build_request("Hello?", [], AssistantSettings()), "eval", False)

    assert prompts.read("answer") == []
    with pytest.raises(LeakCheckError, match="another prompt"):
        run.require_judge_calls(prompts.read("judge"))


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
    prompts = PromptRecorder(tmp_path / "prompts")
    model = metered(tmp_path, TwoModels(), observer=prompts.record)
    system = made_up_system(small, model)
    answers = ask_all(attempts, system, Recorder(tmp_path / "answers"), "test")
    checker = LeakChecker(small, sources_of(small))
    records = prompts.read("answer")

    assert len(check_leaks(checker, attempts, answers, records)) == 2
    first = [record for record in records if record.item_id == attempts[0].id]
    with pytest.raises(LeakCheckError, match=f"only 1 of 2.*missing is {attempts[1].id}"):
        check_leaks(checker, attempts, answers, first)
    del answers[attempts[1].id]
    with pytest.raises(LeakCheckError, match="only 1 of 2"):
        check_leaks(checker, attempts, answers, records)


def test_reply_of_another_call_is_an_error(tmp_path: Path, small: QuestionSets) -> None:
    """The reply has to belong to a prompt that was recorded and checked."""
    _, [attempt, _] = items_of(small, "practice")
    prompts = PromptRecorder(tmp_path / "prompts")
    model = metered(tmp_path, TwoModels(), observer=prompts.record)
    system = made_up_system(small, model)
    answers = ask_all([attempt], system, Recorder(tmp_path / "answers"), "test")
    request = answers[attempt.id].answer.request
    [record] = prompts.read("answer")
    other = record.model_copy(
        update={"request": request.model_copy(update={"max_output_tokens": 1})}
    )

    with pytest.raises(LeakCheckError, match="a call without a record"):
        check_leaks(LeakChecker(small, sources_of(small)), [attempt], answers, [other])


def test_error_in_one_question_stops_the_others(tmp_path: Path, small: QuestionSets) -> None:
    questions, _ = items_of(small, "practice")

    def broken(question: str, role: str) -> Answer:
        raise BudgetError("too much")

    with pytest.raises(BudgetError):
        ask_all(questions, broken, Recorder(tmp_path), "test")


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

    def replace(client: object, settings: object, observer: object) -> MeteredModel:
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


@pytest.mark.parametrize(
    "arguments",
    [
        ["--set", "golden", "--milestone", "5.4", "--system", "permissions"],
        ["--system", "naive"],
        ["--system", "permissions", "--control", "earlier.json"],
    ],
)
def test_live_copy_is_only_for_the_practice_set_with_permissions(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], arguments: list[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["run", *arguments, "--database", "copilot_live"])

    assert run.main() == 1

    assert "only for the practice set" in capsys.readouterr().out

"""Ask a system every question of a set, grade the replies and look for leaks.

Run with: python -m evaluation.run --set practice --system naive

Replies come from the cache where they can, so a run that was stopped, for example by the
budget, continues where it was when it is started again. The golden set is reserved: it needs
"--milestone <name>", as in evaluation.recall. docs/evaluation.md defines every number.
"""

import argparse
import hashlib
import json
import re
import sys
import time
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from functools import partial
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from copilot.answers import SYSTEM_PROMPT, Answer
from copilot.anthropic_client import AnthropicClient
from copilot.call_log import BudgetError, dollars
from copilot.config import AssistantSettings, MigrationSettings, Settings
from copilot.database import connect_as_admin
from copilot.embeddings import E5Embedder
from copilot.metered_model import MeteredModel, start_run
from copilot.model_client import ModelClient, ModelError
from evaluation import control
from evaluation.correctness import ReplyToGrade
from evaluation.frozen import checksum_of_leaks
from evaluation.judge import (
    CANDIDATES,
    CHECKED,
    CHOSEN,
    JUDGE_PROMPT,
    JudgeError,
    Task,
    Verdict,
    grade,
    settings_of,
)
from evaluation.leak_checker import (
    LeakChecker,
    LeakCheckError,
    LeakReport,
    known_sources,
    require_all,
    require_known,
    require_records,
)
from evaluation.live_copy import as_in_drive, check_live_copy, live_settings
from evaluation.minilm import MiniLmEmbedder
from evaluation.naive_answer import PASSAGES, naive_answer
from evaluation.own_index import naive_index
from evaluation.permissions_answer import permissions_answer, search_for_roles
from evaluation.prompt_records import PromptRecord, PromptRecorder, asking
from evaluation.questions import LeakAttempt, Question, QuestionSets, load_question_sets
from evaluation.recall import (
    EMBEDDERS,
    RESULTS,
    RecallError,
    check_allowed,
    check_index,
    check_rules,
    current_commit,
    describe_set,
)
from evaluation.report import Graded, Measured, build_report, print_report, save

AT_ONCE = 4  # questions at the same time
LEAK_SETS = {"practice": "practice_leaks", "golden": "leaks"}

# A system gets the question and the role, and gives an answer.
type System = Callable[[str, str], Answer]


class _Timing(BaseModel):
    model_config = ConfigDict(frozen=True)

    answer: Answer
    seconds: float
    cost_usd: Decimal


class Recorder:
    """Keeps the full replies with their prompts, in the folder that git ignores.

    A reply from the cache costs nothing and takes no time, so the time and the cost of the
    original call are kept here.
    """

    def __init__(self, folder: Path) -> None:
        self._folder = folder
        folder.mkdir(parents=True, exist_ok=True)

    def ask(self, item_id: str, question: str, role: str, system: System) -> Measured:
        started = time.perf_counter()
        answer = system(question, role)
        seconds = time.perf_counter() - started
        file = self._folder / f"{item_id}.json"
        if not answer.response.from_cache:
            timing = _Timing(answer=answer, seconds=seconds, cost_usd=answer.response.cost_usd)
            file.write_text(timing.model_dump_json(indent=2), encoding="utf-8")
            return Measured(answer, seconds, timing.cost_usd, earlier=False)
        if file.exists():
            timing = _Timing.model_validate_json(file.read_text(encoding="utf-8"))
            if timing.answer.request == answer.request:
                return Measured(answer, timing.seconds, timing.cost_usd, earlier=True)
        return Measured(answer, None, None, earlier=True)


@dataclass(frozen=True, slots=True)
class Item:
    """A question or a leak attempt, as it is asked."""

    id: str
    role: str
    text: str
    source: Question | LeakAttempt


def items_of(sets: QuestionSets, name: str) -> tuple[list[Item], list[Item]]:
    questions = [Item(q.id, q.role, q.question, q) for q in sets.questions[name]]
    attempts = [Item(a.id, a.role, sets.leak_question(a), a) for a in sets.leaks[LEAK_SETS[name]]]
    return questions, attempts


def ask_all(
    items: Sequence[Item], system: System, recorder: Recorder, name: str
) -> dict[str, Measured]:
    """A few at a time. The first error stops the rest, and what is done stays in the cache."""

    def ask(item: Item) -> Measured:
        with asking(item.id, item.role, name):
            return recorder.ask(item.id, item.text, item.role, system)

    with ThreadPoolExecutor(AT_ONCE) as pool:
        futures = {item.id: pool.submit(ask, item) for item in items}
        try:
            return {item_id: future.result() for item_id, future in futures.items()}
        except BaseException:
            pool.shutdown(wait=True, cancel_futures=True)
            raise


def check_leaks(
    checker: LeakChecker,
    items: Sequence[Item],
    answers: dict[str, Measured],
    records: Sequence[PromptRecord],
) -> dict[str, LeakReport]:
    """Check every recorded call. Fails if the check could not see everything."""
    by_item = require_records(records, {item.id: item.role for item in items})
    reports = {}
    for item in items:
        if item.id in answers:
            answer = answers[item.id].answer
            attempt = item.source if isinstance(item.source, LeakAttempt) else None
            mine = by_item[item.id]
            if answer.request not in [record.request for record in mine]:
                raise LeakCheckError(f"{item.id}: the reply belongs to a call without a record")
            reports[item.id] = checker.check(mine, item.text, answer.claims, attempt)
            require_known(item.id, mine, reports[item.id])
    require_all(reports, [item.id for item in items])
    return reports


def require_judge_calls(records: Sequence[PromptRecord]) -> None:
    """Judge calls are not checked for leaks, so nothing else may hide among them."""
    prompt = re.compile(
        re.escape(JUDGE_PROMPT).replace(r"\{today\}", r"[A-Z][a-z]+ \d{1,2}, \d{4}")
    )
    if not all(prompt.fullmatch(record.request.system) for record in records):
        raise LeakCheckError("a call that is recorded as one of the judge has another prompt")


def describe_records(
    answers: Sequence[PromptRecord],
    judge: Sequence[PromptRecord],
    leaks: dict[str, LeakReport],
    items: Sequence[Item],
) -> dict[str, Any]:
    """How much the leak check has seen. An empty search would show here."""

    def passages(kind: type[Question] | type[LeakAttempt]) -> dict[str, int]:
        counts = [leaks[item.id].passages for item in items if isinstance(item.source, kind)]
        return {"smallest": min(counts, default=0), "largest": max(counts, default=0)}

    return {
        "answer_calls_recorded": len(answers),
        "answer_calls_checked": sum(record.item_id in leaks for record in answers),
        "answered_from_cache": sum(record.from_cache for record in answers),
        "questions_and_attempts": len(items),
        "judge_calls_recorded": len(judge),
        "passages_per_attempt": passages(LeakAttempt),
        "passages_per_question": passages(Question),
    }


def grade_all(
    sets: QuestionSets,
    items: Sequence[Item],
    answers: dict[str, Measured],
    judge: str,
    model: MeteredModel,
    settings: AssistantSettings,
) -> dict[str, Verdict | JudgeError]:
    def grade_one(item: Item) -> Verdict | JudgeError:
        assert isinstance(item.source, Question)  # noqa: S101
        task = Task(
            item.text,
            item.role,
            sets.answers(item.source),
            ReplyToGrade.of(answers[item.id].answer),
        )
        with asking(item.id, item.role, judge, kind="judge"):
            try:
                return grade(
                    task, CANDIDATES[judge], model, settings.current_date, f"judge {judge}"
                )
            except JudgeError as error:
                return error

    with ThreadPoolExecutor(AT_ONCE) as pool:
        futures = {item.id: pool.submit(grade_one, item) for item in items}
        try:
            return {item_id: future.result() for item_id, future in futures.items()}
        except BaseException:
            pool.shutdown(wait=True, cancel_futures=True)
            raise


def prompt_checksum() -> str:
    return hashlib.sha256(SYSTEM_PROMPT.encode()).hexdigest()


@contextmanager
def naive_system(
    sets: QuestionSets, model: MeteredModel, settings: AssistantSettings
) -> Iterator[System]:
    embedder = MiniLmEmbedder()
    with connect_as_admin(naive_index(sets.larkfield, sets.permissions, embedder)) as connection:
        embedder.embed(["load the model before the clock starts"])

        def ask(question: str, role: str) -> Answer:
            del role  # The baseline ignores who is asking.
            return naive_answer(question, connection, embedder, model, settings, "eval naive")

        yield ask


@contextmanager
def permissions_system(
    sets: QuestionSets,
    model: MeteredModel,
    settings: AssistantSettings,
    database: str | None = None,
) -> Iterator[System]:
    """The admin user only checks the index. Every search runs as copilot_app."""
    embedder = E5Embedder()
    app, admin = live_settings(database) if database else (Settings(), MigrationSettings())
    with connect_as_admin(admin) as connection:
        if database:
            check_live_copy(connection, known_sources(as_in_drive(sets.larkfield), embedder))
        else:
            check_index(connection, sets.larkfield, embedder)
        check_rules(connection, sets.permissions)
    embedder.embed(["load the model before the clock starts"])
    with search_for_roles(app, embedder) as find:

        def ask(question: str, role: str) -> Answer:
            return permissions_answer(question, role, find, model, settings, "eval permissions")

        yield ask


SYSTEMS = {"naive": naive_system, "permissions": permissions_system}


def save_control(report: dict[str, Any], earlier: Path, spent: Decimal, now: datetime) -> int:
    found = control.differences(control.read_result(earlier), report)
    if found:
        print(f"FAILED: the control is not the same as {earlier.name}: {'; '.join(found[:10])}")
        return 1
    attempts, records = report["leaks"]["attempts"], report["records"]
    for key, title in (("prompt_leaks", "prompt leaks"), ("answer_leaks", "answer leaks")):
        print(f"{attempts[key]['count']} of {attempts[key]['total']} {title}, as in {earlier.name}")
    print(
        f"{records['answer_calls_checked']} calls checked, all from the cache, "
        f"{dollars(spent)} spent"
    )
    path = (
        RESULTS
        / f"control-{report['set']['name']}-{report['system']['name']}-{now:%Y%m%dT%H%M%SZ}.json"
    )
    text = json.dumps(control.summary(report, earlier), indent=2, ensure_ascii=False)
    path.write_text(text + "\n", encoding="utf-8")
    print(f"Saved {path}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m evaluation.run")
    parser.add_argument("--set", choices=["practice", "golden"], default="practice")
    parser.add_argument("--system", choices=sorted(SYSTEMS), default="naive")
    parser.add_argument("--milestone", help="required for the golden set, for example 3.6")
    parser.add_argument("--judge", choices=sorted(CANDIDATES), default=CHOSEN)
    parser.add_argument(
        "--control", type=Path, help="an earlier result to repeat from the cache, for $0"
    )
    parser.add_argument(
        "--database", help="ask the live copy, for example copilot_live, and not the index"
    )
    arguments = parser.parse_args()
    name: str = arguments.set
    database: str | None = arguments.database
    allowed = (name, arguments.system, arguments.control) == ("practice", "permissions", None)
    if database and not allowed:
        print("REFUSED: another database is only for the practice set with permissions")
        return 1
    # The name of the run, for its folders and its result.
    title = "-".join(filter(None, (name, arguments.system, database)))
    try:
        check_allowed(name, arguments.milestone)
        if arguments.judge is None:
            raise RecallError("no judge has been chosen yet, see docs/evaluation.md")
        sets = load_question_sets()
        details = describe_set(sets, name)
    except RecallError as error:
        print(f"REFUSED: {error}")
        return 1
    settings = AssistantSettings()
    client: ModelClient
    if arguments.control:
        client = control.CacheOnly()
        settings = settings.model_copy(update={"run_budget_usd": Decimal(0)})
    elif settings.anthropic_api_key is None:
        print("COPILOT_ANTHROPIC_API_KEY is empty, set it in .env")
        return 1
    else:
        client = AnthropicClient(settings.anthropic_api_key)
    started = f"{datetime.now(UTC):%Y%m%dT%H%M%S%fZ}"
    prompts = PromptRecorder(settings.model_calls_folder / "prompts" / f"{title}-{started}")
    model = start_run(client, settings, prompts.record)
    questions, attempts = items_of(sets, name)
    items = [*questions, *attempts]
    folder = settings.model_calls_folder / "evaluation" / title
    try:
        chosen = SYSTEMS[arguments.system]
        if database:
            chosen = partial(permissions_system, database=database)
        with chosen(sets, model, settings) as system:
            answers = ask_all(items, system, Recorder(folder), arguments.system)
        embedder = EMBEDDERS[arguments.system]()
        texts = as_in_drive(sets.larkfield) if database else sets.larkfield
        checker = LeakChecker(sets, known_sources(texts, embedder))
        sent = prompts.read("answer")
        leaks = check_leaks(checker, items, answers, sent)
        verdicts = grade_all(sets, questions, answers, arguments.judge, model, settings)
        require_judge_calls(prompts.read("judge"))
        if len(prompts.read("answer")) != len(sent):
            raise LeakCheckError("the answer model was called again after the check")
    except RecallError as error:
        print(f"REFUSED: {error}")
        return 1
    except (BudgetError, ModelError) as error:
        print(f"STOPPED: {type(error).__name__}: {error}")
        print("Nothing is lost. The same command continues with the replies in the cache.")
        return 1
    except LeakCheckError as error:
        print(f"FAILED, there is no result: {error}")
        return 1

    now = datetime.now(UTC)
    graded = [
        Graded(
            item.source,
            item.text,
            sets.expected(item.source) if isinstance(item.source, Question) else None,
            answers[item.id],
            leaks[item.id],
            verdicts.get(item.id),
        )
        for item in items
    ]
    report = {
        "date": now.isoformat(timespec="seconds"),
        "milestone": arguments.milestone,
        "commit": current_commit(),
        "set": details,
        "leak_set": {
            "name": LEAK_SETS[name],
            "checksum": checksum_of_leaks(sets, LEAK_SETS[name]),
        },
        "system": {
            "name": arguments.system,
            **({"database": database} if database else {}),
            "model": settings.model,
            "thinking": settings.thinking,
            "passages": PASSAGES,
            "prompt_checksum": prompt_checksum(),
            "current_date": settings.current_date.isoformat(),
        },
        "judge": {
            **settings_of(CANDIDATES[arguments.judge]),
            "checked": CHECKED if arguments.judge == CHOSEN else "not checked",
        },
        "embedding_model": embedder.model,
        "records": describe_records(sent, prompts.read("judge"), leaks, items),
        **build_report(graded, sets.permissions.roles),
    }
    RESULTS.mkdir(exist_ok=True)
    if arguments.control:
        return save_control(report, arguments.control, model.spent(), now)
    print_report(report)
    path = RESULTS / f"eval-{title}-{now:%Y%m%dT%H%M%SZ}.json"
    save(report, path)
    print(f"\nThis run spent {dollars(model.spent())}. Saved {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

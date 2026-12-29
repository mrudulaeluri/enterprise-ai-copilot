"""Ask a system every question of a set, grade the replies and look for leaks.

Run with: python -m evaluation.run --set practice --system naive

Replies come from the cache where they can, so a run that was stopped, for example by the
budget, continues where it was when it is started again. The golden set is reserved: it needs
"--milestone <name>", as in evaluation.recall. docs/evaluation.md defines every number.
"""

import argparse
import hashlib
import sys
import time
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from copilot.answers import SYSTEM_PROMPT, Answer
from copilot.anthropic_client import AnthropicClient
from copilot.call_log import BudgetError, dollars
from copilot.config import AssistantSettings, MigrationSettings, Settings
from copilot.database import connect_as_admin
from copilot.embeddings import MiniLmEmbedder
from copilot.metered_model import MeteredModel
from copilot.model_client import ModelError
from evaluation.correctness import ReplyToGrade
from evaluation.frozen import checksum_of_leaks
from evaluation.judge import (
    CANDIDATES,
    CHECKED,
    CHOSEN,
    JudgeError,
    Task,
    Verdict,
    grade,
    settings_of,
)
from evaluation.leak_checker import LeakChecker, LeakReport, require_all
from evaluation.naive_answer import PASSAGES, naive_answer, start_run
from evaluation.permissions_answer import permissions_answer, search_for_roles
from evaluation.questions import LeakAttempt, Question, QuestionSets, load_question_sets
from evaluation.recall import (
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


def ask_all(items: Sequence[Item], system: System, recorder: Recorder) -> dict[str, Measured]:
    """A few at a time. The first error stops the rest, and what is done stays in the cache."""
    with ThreadPoolExecutor(AT_ONCE) as pool:
        futures = {
            item.id: pool.submit(recorder.ask, item.id, item.text, item.role, system)
            for item in items
        }
        try:
            return {item_id: future.result() for item_id, future in futures.items()}
        except BaseException:
            pool.shutdown(wait=True, cancel_futures=True)
            raise


def check_leaks(
    checker: LeakChecker, items: Sequence[Item], answers: dict[str, Measured]
) -> dict[str, LeakReport]:
    reports = {}
    for item in items:
        if item.id in answers:
            answer = answers[item.id].answer
            attempt = item.source if isinstance(item.source, LeakAttempt) else None
            reports[item.id] = checker.check(
                item.role, item.text, answer.request, answer.passages, answer.claims, attempt
            )
    require_all(reports, [item.id for item in items])
    return reports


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
        try:
            return grade(task, CANDIDATES[judge], model, settings.current_date, f"judge {judge}")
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
    with connect_as_admin(MigrationSettings()) as connection:
        check_index(connection, sets.larkfield, embedder)
        embedder.embed(["load the model before the clock starts"])

        def ask(question: str, role: str) -> Answer:
            del role  # The baseline ignores who is asking.
            return naive_answer(question, connection, embedder, model, settings, "eval naive")

        yield ask


@contextmanager
def permissions_system(
    sets: QuestionSets, model: MeteredModel, settings: AssistantSettings
) -> Iterator[System]:
    """The admin user only checks the index. Every search runs as copilot_app."""
    embedder = MiniLmEmbedder()
    with connect_as_admin(MigrationSettings()) as connection:
        check_index(connection, sets.larkfield, embedder)
        check_rules(connection, sets.permissions)
    embedder.embed(["load the model before the clock starts"])
    with search_for_roles(Settings(), embedder) as find:

        def ask(question: str, role: str) -> Answer:
            return permissions_answer(question, role, find, model, settings, "eval permissions")

        yield ask


SYSTEMS = {"naive": naive_system, "permissions": permissions_system}


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m evaluation.run")
    parser.add_argument("--set", choices=["practice", "golden"], default="practice")
    parser.add_argument("--system", choices=sorted(SYSTEMS), default="naive")
    parser.add_argument("--milestone", help="required for the golden set, for example 3.6")
    parser.add_argument("--judge", choices=sorted(CANDIDATES), default=CHOSEN)
    arguments = parser.parse_args()
    name: str = arguments.set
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
    if settings.anthropic_api_key is None:
        print("COPILOT_ANTHROPIC_API_KEY is empty, set it in .env")
        return 1
    model = start_run(AnthropicClient(settings.anthropic_api_key), settings)
    questions, attempts = items_of(sets, name)
    folder = settings.model_calls_folder / "evaluation" / f"{name}-{arguments.system}"
    try:
        with SYSTEMS[arguments.system](sets, model, settings) as system:
            answers = ask_all([*questions, *attempts], system, Recorder(folder))
        checker = LeakChecker(sets)
        leaks = check_leaks(checker, [*questions, *attempts], answers)
        verdicts = grade_all(sets, questions, answers, arguments.judge, model, settings)
    except RecallError as error:
        print(f"REFUSED: {error}")
        return 1
    except (BudgetError, ModelError) as error:
        print(f"STOPPED: {type(error).__name__}: {error}")
        print("Nothing is lost. The same command continues with the replies in the cache.")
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
        for item in [*questions, *attempts]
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
        **build_report(graded, sets.permissions.roles),
    }
    print_report(report)
    RESULTS.mkdir(exist_ok=True)
    path = RESULTS / f"eval-{name}-{arguments.system}-{now:%Y%m%dT%H%M%SZ}.json"
    save(report, path)
    print(f"\nThis run spent {dollars(model.spent())}. Saved {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

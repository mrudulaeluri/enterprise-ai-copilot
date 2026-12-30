"""Tests for the recall script, with made up search results."""

import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from copilot.search import SearchResult
from evaluation import recall
from evaluation.questions import Question, QuestionSets, Source
from evaluation.recall import (
    RecallError,
    as_report,
    check_allowed,
    counted_questions,
    measure,
    states_fact,
)
from larkfield.export import external_id


def result_for(source: Source, text: str | None = None) -> SearchResult:
    """The chunk that search would return for this source."""
    is_message = source.kind == "message"
    return SearchResult(
        chunk_id="x",
        document_id="C1:1" if is_message else external_id(source.id),
        kind="thread" if is_message else "document",
        title="A title",
        container=source.place.split(" ")[0] if is_message else "A folder",
        authors=["Ada"],
        status="active",
        updated_at=datetime(2026, 3, 2, tzinfo=UTC),
        heading="March 2, 2026" if is_message else source.place,
        text=text or source.text,
        message_timestamps=[source.id] if is_message else [],
        similarity=0.5,
    )


def test_only_questions_that_need_a_text_are_counted(sets: QuestionSets) -> None:
    counted = counted_questions(sets, "practice")

    assert {q.category for q in counted} == {"document", "slack", "two_sources", "changed"}
    assert len(counted) == 40


def test_every_correct_source_can_be_recognized(sets: QuestionSets) -> None:
    """Otherwise a good search result would be counted as a miss."""
    for question in counted_questions(sets, "practice"):
        for source in sets.sources(question):
            if source.fact_id is None:
                continue
            fact = sets.facts[source.fact_id]
            forms = (fact.value, *fact.accepted, *fact.search_terms)
            assert states_fact(result_for(source), source, forms), (question.id, source.place)


def test_chunk_without_the_fact_does_not_count(sets: QuestionSets) -> None:
    """Such as the other half of a long section, or another section or channel."""
    source = Source("document", "DOC-GEN-001", "Gate", "GEN-001", "Since 2009.")
    result = result_for(source)

    assert states_fact(result, source, ["2009"])
    assert not states_fact(result_for(source, "The other half."), source, ["2009"])
    assert not states_fact(result, Source("document", "DOC-GEN-002", "Gate", "", ""), ["2009"])
    assert not states_fact(result, Source("document", "DOC-GEN-001", "Docks", "", ""), ["2009"])
    message = Source("message", "1.5", "#general (public), message by Ada", "GEN-001", "2009")
    other = Source("message", "1.5", "#general-2 (public), message by Ada", "GEN-001", "2009")
    assert states_fact(result_for(message), message, [])
    assert not states_fact(result_for(message), other, [])


def test_question_counts_only_with_all_its_facts(sets: QuestionSets) -> None:
    def find_first_fact_late(text: str, role: str, k: int) -> list[SearchResult]:
        question = questions[text]
        assert role == question.role
        sources = [s for s in sets.sources(question) if s.fact_id == question.facts[0]]
        filler = Source("document", "DOC-NONE", "Nothing", None, "nothing")
        return [*[result_for(filler)] * 6, result_for(sources[0])][:k]

    questions: dict[str, Question] = {q.question: q for q in counted_questions(sets, "practice")}
    outcomes = measure(sets, "practice", find_first_fact_late)
    report = as_report(sets, "practice", outcomes)

    needs_two = sum(len(question.facts) > 1 for question in questions.values())
    assert needs_two > 0
    assert report["overall"]["recall@5"] == 0
    assert report["overall"]["recall@10"] == round((40 - needs_two) / 40, 4)
    assert report["questions_left_out"] == 20
    assert len(report["misses"]) == 40
    assert sum(miss["missed_at"] == [5, 10] for miss in report["misses"]) == needs_two


def test_golden_set_needs_a_milestone(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.argv", ["recall", "--set", "golden"])
    monkeypatch.setattr(recall, "load_question_sets", lambda: pytest.fail("already too late"))

    assert recall.main() == 1
    assert "REFUSED: the golden set is reserved" in capsys.readouterr().out
    check_allowed("golden", "3.6")
    check_allowed("practice", None)
    with pytest.raises(RecallError, match="only for the golden set"):
        check_allowed("practice", "3.6")


def test_percentiles_are_in_milliseconds() -> None:
    assert recall.percentiles([n / 1000 for n in range(1, 102)]) == {"p50": 51.0, "p95": 96.0}


def test_only_saved_results_do_not_count_as_uncommitted_changes(tmp_path: Path) -> None:
    folder = tmp_path / "backend" / "evaluation"
    (folder / "results").mkdir(parents=True)
    code = tmp_path / "backend" / "search.py"

    def git(*arguments: str) -> None:
        identity = ("-c", "user.name=Test", "-c", "user.email=test@example.com")
        command = ["git", *identity, "-c", "commit.gpgsign=false", *arguments]
        subprocess.run(command, cwd=tmp_path, check=True, capture_output=True)  # noqa: S603

    def is_changed() -> bool:
        return bool(recall.current_commit(folder)["uncommitted_changes"])

    git("init")
    code.write_text("one", encoding="utf-8")
    (folder / "run.py").write_text("one", encoding="utf-8")
    git("add", ".")
    git("commit", "--message", "First")
    assert not is_changed()

    (folder / "results" / "new.json").write_text("{}", encoding="utf-8")
    assert not is_changed()

    for changed in (code, folder / "run.py", tmp_path / "docs.md", folder / "results.py"):
        before = changed.read_text(encoding="utf-8") if changed.exists() else None
        changed.write_text("two", encoding="utf-8")
        assert is_changed(), changed
        if before is None:
            changed.unlink()
        else:
            changed.write_text(before, encoding="utf-8")
    assert not is_changed()

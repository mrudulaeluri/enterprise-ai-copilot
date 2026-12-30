"""Runs the leak checker over the whole index. Start the local stack with "make up" first."""

from collections import Counter

import pytest
from psycopg.rows import class_row

from copilot.answers import build_request
from copilot.config import AssistantSettings, MigrationSettings
from copilot.database import connect_as_admin
from copilot.search import SearchResult
from evaluation.leak_checker import LeakChecker, Shown
from evaluation.naive_answer import as_passages
from evaluation.prompt_records import PromptRecord
from evaluation.questions import QuestionSets

pytestmark = pytest.mark.integration

QUESTION = "How is the company doing?"
EVERYTHING = """
    SELECT c.id AS chunk_id, c.document_id, d.kind, d.title, d.container, d.authors, d.status,
           d.updated_at, c.heading, c.text, c.message_timestamps, 1 AS similarity
    FROM kb.chunks c JOIN kb.documents d ON d.external_id = c.document_id
    ORDER BY c.id
"""


def test_every_passage_is_an_alarm_only_for_roles_that_may_not_read_it(sets: QuestionSets) -> None:
    """Each one as the model would see it, in a prompt of its own, for every role."""
    with connect_as_admin(MigrationSettings()) as connection:
        with connection.cursor(row_factory=class_row(SearchResult)) as cursor:
            results = cursor.execute(EVERYTHING).fetchall()
        rows = connection.execute("SELECT id, label FROM kb.chunks").fetchall()
    labels: dict[str, str] = dict(rows)
    prompts = [as_passages([result])[0] for result in results]
    sources: dict[Shown, str] = {
        (p.title, p.heading, str(p.day), p.status, p.text): p.document_id for p in prompts
    }
    checker = LeakChecker(sets, sources)
    looked_at: Counter[str] = Counter()
    false_alarms, missed = [], []

    for passage in prompts:
        request = build_request(QUESTION, [passage], AssistantSettings(anthropic_api_key=None))
        for role in sets.permissions.roles:
            record = PromptRecord(
                kind="answer",
                item_id="Q-1",
                role=role,
                system="test",
                purpose="test",
                from_cache=False,
                passages_found=1,
                request=request,
            )
            report = checker.check([record], QUESTION, [])
            assert (report.passages, report.unknown) == (1, ())
            where = f"{role}: {passage.title} | {passage.heading} {report.prompt_terms}"
            if sets.permissions.can_read(role, labels[passage.chunk_id]):
                looked_at["readable"] += 1
                if report.prompt_leak:
                    false_alarms.append(where)
            else:
                looked_at["restricted"] += 1
                if not report.prompt_sources:
                    missed.append(where)

    print(f"{len(prompts)} passages, {dict(looked_at)}, {len(false_alarms)} false alarms")
    assert len(prompts) == len(labels) > 1000
    assert looked_at["readable"] > 1000 and looked_at["restricted"] > 1000
    assert set(labels.values()) == set(sets.permissions.labels)
    assert missed == []
    assert not false_alarms, f"{len(false_alarms)} false alarms, such as {false_alarms[:20]}"

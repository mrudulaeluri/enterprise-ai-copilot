"""Tests for splitting documents and conversations into chunks."""

import re
from collections.abc import Callable

import pytest
from fakes import FakeEmbedder, document, message

from copilot.chunking import (
    Chunk,
    chunk_conversation,
    chunk_document,
    group_messages,
    split_sections,
    split_text,
)
from copilot.sources import SourceDocument

COUNT = FakeEmbedder().count_tokens
GATE = "## Gate\n\nStop at the gate.\n\n"
DOCKS = "## Docks\n\nBack in slowly.\n\n"
KEYS = "## Keys\n\nReturn every key."


def chunks_of(source: SourceDocument, limit: int = 40) -> list[Chunk]:
    return chunk_document(source, COUNT, limit)


def fits_in(limit: int) -> Callable[[str], bool]:
    return lambda text: COUNT(text) <= limit


def test_each_section_is_a_chunk() -> None:
    chunks = chunks_of(document("d1", "Read this first.\n\n" + GATE + DOCKS))

    assert [(chunk.heading, chunk.text) for chunk in chunks] == [
        ("", "Read this first."),
        ("Gate", "Stop at the gate."),
        ("Docks", "Back in slowly."),
    ]


def test_subheadings_include_the_headings_above() -> None:
    text = "# Yard\n\n## Gate\n\nA.\n\n### Night\n\nB.\n\n## Docks\n\nC."

    assert list(split_sections(text)) == [
        ("Yard > Gate", "A."),
        ("Yard > Gate > Night", "B."),
        ("Yard > Docks", "C."),
    ]


def test_long_section_is_split_between_paragraphs_first() -> None:
    paragraphs = ["One two three. Four five six.", "Seven eight nine ten.", "Eleven twelve."]

    parts = split_text("\n\n".join(paragraphs), fits_in(6))

    assert parts == ["One two three. Four five six.", "Seven eight nine ten.\n\nEleven twelve."]


@pytest.mark.parametrize(
    "text",
    [
        "Call Dr. Moss at 5 p.m. on Monday. She knows the code. Is it 7.5 percent? Yes!",
        'He said "wait." Then he left. It cost $4.50. (That was too much.) Nobody paid.',
        "1. Open the gate for the truck. Then wait.\n2. Close it again.\n3. Tell J. Fox about it.",
        "Meet at the\ngate. Bring\nyour keys. Do not be late.",
    ],
)
def test_no_sentence_is_ever_cut(text: str) -> None:
    whole = " ".join(text.split())
    for limit in range(1, 20):
        parts = split_text(text, fits_in(limit))

        assert " ".join(" ".join(parts).split()) == whole
        for part in parts:
            assert re.search(r"[.!?][\")]*$", part), part
            assert not re.search(r"(?:\b(?:Dr|J|p\.m)|^\d)\.$", part), part


def test_sentence_longer_than_the_limit_stays_whole() -> None:
    sentence = "This sentence has far more words than the limit allows."

    assert split_text(f"Short one. {sentence}", fits_in(4)) == [
        "Short one.",
        sentence,
    ]


def test_title_and_heading_count_toward_the_limit() -> None:
    text = "## Gate\n\nOne two three. Four five six."

    assert len(chunks_of(document("d1", text, title="Yard"), limit=8)) == 1
    assert len(chunks_of(document("d1", text, title="Yard rules for guests"), limit=8)) == 2


def test_editing_one_section_leaves_the_other_ids_alone() -> None:
    before = {c.heading: c.id for c in chunks_of(document("d1", GATE + DOCKS + KEYS))}
    edited = DOCKS.replace("slowly", "very slowly")
    after = {c.heading: c.id for c in chunks_of(document("d1", GATE + edited + KEYS))}

    assert after["Gate"] == before["Gate"]
    assert after["Keys"] == before["Keys"]
    assert after["Docks"] != before["Docks"]


def test_adding_and_moving_sections_leaves_the_other_ids_alone() -> None:
    before = {c.id for c in chunks_of(document("d1", GATE + DOCKS + KEYS))}
    after = {c.id for c in chunks_of(document("d1", DOCKS + "## New\n\nHello.\n\n" + GATE + KEYS))}

    assert before < after


def test_an_id_never_points_to_another_text() -> None:
    """Everything that could be confused with something else gets its own ID."""
    texts = [GATE + DOCKS, GATE + KEYS, "## Gate\n\nStop\n\nat the gate.", "## Gate Stop\n\nat it."]
    found: dict[str, tuple[str, str, str]] = {}
    for name in ("d1", "d2"):
        for text in texts:
            for limit in (4, 6, 40):
                for chunk in chunks_of(document(name, text), limit):
                    place = (name, chunk.heading, chunk.text)
                    assert found.setdefault(chunk.id, place) == place
    assert len(set(found.values())) == len(found)


def test_repeated_section_is_stored_once() -> None:
    assert len(chunks_of(document("d1", GATE + DOCKS + GATE))) == 2


def test_thread_is_one_chunk_even_if_it_is_long() -> None:
    messages = [
        message(2000, "The day after. " * 20, thread=0, by="Ben"),
        message(0, "Where is the key?", thread=0),
        message(5, "Not in this thread"),
        message(7, "Another channel", thread=0, channel="C2"),
    ]

    [day, thread, other] = group_messages(messages)
    [chunk] = chunk_conversation(thread, COUNT, 40)

    assert thread.is_thread and not day.is_thread
    assert chunk.heading == "March 2, 2026 to March 3, 2026"
    assert chunk.text.startswith("Ada: Where is the key?\nBen: The day after.")
    assert chunk.message_timestamps == (messages[1].ts, messages[0].ts)
    assert other.messages == (messages[3],)


def test_loose_messages_are_grouped_by_channel_and_day() -> None:
    messages = [message(0, "a"), message(1, "b"), message(1440, "c"), message(2, "d", channel="C2")]

    groups = [[m.text for m in group.messages] for group in group_messages(messages)]

    assert groups == [["a", "b"], ["c"], ["d"]]


def test_long_day_is_split_between_messages() -> None:
    messages = [message(minute, f"five words are in {minute}") for minute in range(4)]
    [day] = group_messages(messages)

    chunks = chunk_conversation(day, COUNT, 16)

    assert [chunk.message_timestamps for chunk in chunks] == [
        (messages[0].ts, messages[1].ts),
        (messages[2].ts, messages[3].ts),
    ]


def test_same_words_twice_on_one_day_are_stored_once() -> None:
    messages = [message(minute, "five words are in here") for minute in range(2)]
    [day] = group_messages(messages)

    [chunk] = chunk_conversation(day, COUNT, 12)

    assert chunk.message_timestamps == (messages[0].ts, messages[1].ts)

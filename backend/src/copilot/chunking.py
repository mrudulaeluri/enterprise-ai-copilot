"""Splits documents and Slack conversations into the pieces that search returns.

A section of a document is one chunk. If it is too long for the embedding model, it is
split between paragraphs, then between list items and last between sentences. A sentence
is never cut. A Slack thread is one chunk, and so is one day of a channel's messages
outside of threads, unless that day is too long.
"""

import hashlib
import json
import re
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from itertools import groupby

from copilot.sources import SourceDocument, SourceMessage

# Raise this when a change to the rules below should rebuild every chunk.
CHUNKING_VERSION = 1

_HEADING = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t]*$", re.MULTILINE)
_PARAGRAPH = re.compile(r"\n[ \t]*\n\s*")
_LIST_ITEM = re.compile(r"\n(?=[ \t]*(?:[-*+]|\d+\.)[ \t]|\|)")
_SENTENCE_END = re.compile(r"[.!?][\"')\]*_]*(\s+)(?=[\"'(\[*_$]*[A-Z0-9])")
# A period after one of these, after an initial or after the number of a list item does
# not end a sentence.
_ABBREVIATION = re.compile(
    r"(?:\b(?:Mr|Mrs|Ms|Dr|St|No|Nos|vs|Inc|Co|Jr|Sr|e\.g|i\.e|etc|approx|a\.m|p\.m|[A-Z])"
    r"|^[ \t]*\d+)\.$",
    re.MULTILINE | re.IGNORECASE,
)

type CountTokens = Callable[[str], int]
type _Fits = Callable[[str], bool]


@dataclass(frozen=True, slots=True)
class Chunk:
    id: str
    heading: str
    text: str
    # The timestamps of the Slack messages in this chunk. Empty for a document.
    message_timestamps: tuple[str, ...] = ()


def chunk_id(external_id: str, heading: str, text: str) -> str:
    """The same place and text always give the same ID, and another text another ID."""
    content = json.dumps([external_id, heading, text], ensure_ascii=False)
    return hashlib.sha256(content.encode()).hexdigest()


def embedding_text(title: str, heading: str, text: str) -> str:
    """What the model reads. The title and the heading say what a short text is about."""
    return "\n".join(part for part in (title, heading, text) if part)


def chunk_document(
    document: SourceDocument, count_tokens: CountTokens, max_tokens: int
) -> list[Chunk]:
    # A repeated text under the same heading has the same ID, and one copy is enough.
    chunks: dict[str, Chunk] = {}
    for heading, section in split_sections(document.text):

        def fits(text: str, heading: str = heading) -> bool:
            return count_tokens(embedding_text(document.title, heading, text)) <= max_tokens

        for text in split_text(section, fits):
            key = chunk_id(document.external_id, heading, text)
            chunks.setdefault(key, Chunk(key, heading, text))
    return list(chunks.values())


def split_sections(text: str) -> Iterator[tuple[str, str]]:
    """Each heading with the text below it. Subheadings include the headings above them."""
    path: list[tuple[int, str]] = []
    start = 0
    for match in _HEADING.finditer(text):
        yield from _section(path, text[start : match.start()])
        level = len(match[1])
        path = [*((above, name) for above, name in path if above < level), (level, match[2])]
        start = match.end()
    yield from _section(path, text[start:])


def _section(path: list[tuple[int, str]], text: str) -> Iterator[tuple[str, str]]:
    if text.strip():
        yield " > ".join(name for _, name in path), text.strip()


def split_text(text: str, fits: _Fits) -> list[str]:
    """The text in as few pieces as possible, cut at the largest boundary that helps."""
    if fits(text):
        return [text]
    for boundaries in (_paragraphs, _list_items, _sentences):
        cuts = boundaries(text)
        if cuts:
            return [part for piece in _join(text, cuts, fits) for part in split_text(piece, fits)]
    return [text]  # A single sentence. It stays whole, even if it is too long.


def _paragraphs(text: str) -> list[tuple[int, int]]:
    return [match.span() for match in _PARAGRAPH.finditer(text)]


def _list_items(text: str) -> list[tuple[int, int]]:
    return [match.span() for match in _LIST_ITEM.finditer(text)]


def _sentences(text: str) -> list[tuple[int, int]]:
    return [
        match.span(1)
        for match in _SENTENCE_END.finditer(text)
        if not _ABBREVIATION.search(text, max(match.start() - 12, 0), match.start() + 1)
    ]


def _join(text: str, cuts: list[tuple[int, int]], fits: _Fits) -> Iterator[str]:
    """Cut the text, and put neighbors back together for as long as they fit."""
    starts = [0, *(end for _, end in cuts)]
    ends = [*(start for start, _ in cuts), len(text)]
    first, last = starts[0], ends[0]
    for start, end in zip(starts[1:], ends[1:], strict=True):
        if fits(text[first:end]):
            last = end
        else:
            yield text[first:last]
            first, last = start, end
    yield text[first:last]


@dataclass(frozen=True, slots=True)
class Conversation:
    """A Slack thread, or what was said in a channel on one day outside of threads."""

    external_id: str
    is_thread: bool
    messages: tuple[SourceMessage, ...]


def group_messages(messages: Iterable[SourceMessage]) -> list[Conversation]:
    """Days are counted in UTC."""

    def key(message: SourceMessage) -> tuple[str, bool, str]:
        day = message.created_at.date().isoformat()
        return message.channel_id, message.thread_ts is not None, message.thread_ts or day

    ordered = sorted(messages, key=lambda message: (key(message), float(message.ts)))
    return [
        Conversation(f"{channel_id}:{name}", is_thread, tuple(group))
        for (channel_id, is_thread, name), group in groupby(ordered, key)
    ]


def chunk_conversation(
    conversation: Conversation, count_tokens: CountTokens, max_tokens: int
) -> list[Chunk]:
    title = conversation.messages[0].title
    parts: list[list[SourceMessage]] = [[]]
    for message in conversation.messages:
        longer = [*parts[-1], message]
        size = count_tokens(embedding_text(title, _dates(longer), _transcript(longer)))
        if parts[-1] and size > max_tokens and not conversation.is_thread:
            parts.append([message])
        else:
            parts[-1] = longer
    chunks: dict[str, Chunk] = {}
    for part in parts:
        heading, text = _dates(part), _transcript(part)
        key = chunk_id(conversation.external_id, heading, text)
        # The same words twice on one day are one chunk with the timestamps of both.
        earlier = chunks[key].message_timestamps if key in chunks else ()
        timestamps = (*earlier, *(message.ts for message in part))
        chunks[key] = Chunk(key, heading, text, timestamps)
    return list(chunks.values())


def _transcript(messages: Sequence[SourceMessage]) -> str:
    return "\n".join(f"{message.author}: {message.text}" for message in messages)


def _dates(messages: Sequence[SourceMessage]) -> str:
    first, last = (_date(messages[i].created_at) for i in (0, -1))
    return first if first == last else f"{first} to {last}"


def _date(moment: datetime) -> str:
    return f"{moment:%B} {moment.day}, {moment.year}"

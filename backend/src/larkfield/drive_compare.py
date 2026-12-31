"""Compare the documents in Google Drive with the originals, chunk by chunk.

Run with: make drive-compare

It reads Drive as the reader does. The report names every difference and contains text of the
documents, so it is written to a file and never to a log.
"""

import difflib
import logging
import sys
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from datetime import time as day_time
from pathlib import Path

from copilot.chunking import CountTokens, chunk_document
from copilot.config import DriveSettings
from copilot.drive.api import DriveError
from copilot.drive.markdown import join_wrapped_lines
from copilot.drive.source import DriveSource, http_client, open_reader
from copilot.drive.tokens import SignInError
from copilot.embeddings import E5Embedder
from copilot.log_ids import log_without_ids
from copilot.sources import SourceDocument
from larkfield.content import Document
from larkfield.load import load_larkfield

_METADATA = ("container", "author", "created_at", "updated_at", "status", "label")


@dataclass(slots=True)
class Comparison:
    """identical counts equal texts, and joined those that only differ in wrapped lines."""

    identical: int = 0
    joined: int = 0
    different: int = 0
    chunks: int = 0
    equal_chunks: int = 0
    differences: list[str] = field(default_factory=list)


def original(document: Document) -> SourceDocument:
    return SourceDocument(
        external_id="same",
        title=document.title,
        container=document.folder,
        author=document.author,
        created_at=datetime.combine(document.created, day_time(), UTC),
        updated_at=datetime.combine(document.updated, day_time(), UTC),
        status="superseded" if document.superseded_by else "active",
        text=document.body.strip(),
        label=document.label,
    )


def compare(
    originals: Iterable[Document],
    found: Iterable[SourceDocument],
    count_tokens: CountTokens,
    max_tokens: int,
) -> Comparison:
    """The titles are unique, so they show which documents belong together."""
    result = Comparison()
    in_drive = list(found)
    counts = Counter(document.title for document in in_drive)
    by_title = {document.title: replace(document, external_id="same") for document in in_drive}
    for source in map(original, originals):
        other = by_title.pop(source.title, None)
        if other is None or counts[source.title] > 1:
            result.different += 1
            result.differences.append(f"{source.title}: found {counts[source.title]} times")
            continue
        notes = [
            f"{source.title}: {name} is {getattr(other, name)}, not {getattr(source, name)}"
            for name in _METADATA
            if getattr(other, name) != getattr(source, name)
        ]
        joined = replace(source, text=join_wrapped_lines(source.text))
        expected = {c.id: c for c in chunk_document(joined, count_tokens, max_tokens)}
        actual = {c.id: c for c in chunk_document(other, count_tokens, max_tokens)}
        result.chunks += len(expected)
        result.equal_chunks += len(expected.keys() & actual.keys())
        if list(expected) != list(actual) or joined.text != other.text:
            lines = difflib.unified_diff(
                joined.text.splitlines(), other.text.splitlines(), "original", "drive", "", "", 0
            )
            notes.append("\n".join([f"{source.title}: the text differs", *lines]))
        if notes:
            result.different += 1
            result.differences += notes
        elif other.text == source.text:
            result.identical += 1
        else:
            result.joined += 1
    result.differences += [f"{title}: only in Drive" for title in by_title]
    return result


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: python -m larkfield.drive_compare <report file>")
        return 2
    log_without_ids(logging.WARNING, "%(levelname)s %(message)s")
    embedder = E5Embedder()
    try:
        with http_client() as http:
            source = DriveSource(*open_reader(DriveSettings(), http))
            result = compare(
                load_larkfield().content.documents,
                source.documents(),
                embedder.count_tokens,
                embedder.max_tokens,
            )
    except (DriveError, SignInError, ValueError) as error:
        print(f"Stopped: {error}")
        return 1
    report = Path(sys.argv[1])
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text("\n\n".join(result.differences) + "\n", encoding="utf-8")
    print(f"{result.identical} documents are identical")
    print(f"{result.joined} are identical except that wrapped lines are joined")
    print(f"{result.different} are different, {len(result.differences)} differences in {report}")
    print(f"{result.equal_chunks} of {result.chunks} chunks are equal")
    return 0


if __name__ == "__main__":
    sys.exit(main())

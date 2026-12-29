"""Write Larkfield's documents and Slack data to a folder.

Run with: python -m larkfield.export [--for-ingest] <folder>

The normal export is for people. It shows the recorded facts of each text, which are the
answer key for measuring the assistant. --for-ingest leaves them out and writes only what
Google Drive and Slack would know. That includes the access label of each document and channel,
which stands for its sharing settings.
"""

import hashlib
import json
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

from copilot.permissions import load_permissions
from larkfield.content import Document
from larkfield.load import Larkfield, check_larkfield_content, load_larkfield
from larkfield.slack import to_slack_export


def document_as_markdown(document: Document) -> str:
    """The document with its metadata and the facts it contains as front matter."""
    head = {
        "id": document.id,
        "title": document.title,
        "type": document.type,
        "folder": document.folder,
        "label": document.label,
        "author": document.author,
        "created": document.created.isoformat(),
        "updated": document.updated.isoformat(),
        "status": "superseded" if document.superseded_by else "active",
        **({"superseded_by": document.superseded_by} if document.superseded_by else {}),
        "facts": [
            {"id": fact.fact_id, "state": fact.state, "section": fact.section}
            for fact in document.content.facts
        ],
    }
    front_matter = yaml.safe_dump(head, sort_keys=False, allow_unicode=True, width=100)
    return f"---\n{front_matter}---\n\n# {document.title}\n\n{document.body}"


def external_id(document_id: str) -> str:
    """An ID like Google Drive's, which says nothing about the document.

    Larkfield's own IDs contain the access label, as in DOC-PEO-001.
    """
    return "drive-" + hashlib.sha256(document_id.encode()).hexdigest()[:24]


def document_for_ingest(document: Document) -> str:
    """The document with only the metadata that a file in Google Drive has, and its label."""
    head = {
        "id": external_id(document.id),
        "title": document.title,
        "folder": document.folder,
        "label": document.label,
        "author": document.author,
        "created": document.created.isoformat(),
        "updated": document.updated.isoformat(),
        "status": "superseded" if document.superseded_by else "active",
    }
    front_matter = yaml.safe_dump(head, sort_keys=False, allow_unicode=True, width=100)
    return f"---\n{front_matter}---\n\n{document.body}"


def slack_for_ingest(slack: Mapping[str, Any]) -> dict[str, Any]:
    """The Slack data without the recorded facts, which to_slack_export keeps in metadata."""
    return {
        name: [{k: v for k, v in item.items() if k != "metadata"} for item in items]
        for name, items in slack.items()
    }


def export(larkfield: Larkfield, folder: Path, *, for_ingest: bool = False) -> None:
    """Write one Markdown file per document and one JSON file per kind of Slack object.

    Files of an earlier export are replaced. Nothing else in the folder is touched.
    """
    for pattern in ("*/DOC-*.md", "drive-*.md"):
        for old in (folder / "documents").glob(pattern):
            old.unlink()
    for document in larkfield.content.documents:
        if for_ingest:
            path = folder / "documents" / f"{external_id(document.id)}.md"
            text = document_for_ingest(document)
        else:
            path = folder / "documents" / document.label / f"{document.id}.md"
            text = document_as_markdown(document)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    slack = to_slack_export(larkfield.data, larkfield.content.channels, larkfield.content.messages)
    if for_ingest:
        slack = slack_for_ingest(slack)
    (folder / "slack").mkdir(parents=True, exist_ok=True)
    for name, items in slack.items():
        text = json.dumps(items, indent=2, ensure_ascii=False)
        (folder / "slack" / f"{name}.json").write_text(text + "\n", encoding="utf-8")


def main() -> int:
    arguments = sys.argv[1:]
    for_ingest = arguments[:1] == ["--for-ingest"]
    if len(arguments) != 1 + for_ingest or arguments[-1].startswith("-"):
        print("usage: python -m larkfield.export [--for-ingest] <folder>")
        return 2
    larkfield = load_larkfield()
    problems = check_larkfield_content(larkfield, load_permissions())
    if problems:
        print(f"REJECTED: {len(problems)} problems, the first is: {problems[0]}")
        return 1
    folder = Path(arguments[-1])
    export(larkfield, folder, for_ingest=for_ingest)
    content = larkfield.content
    print(
        f"Wrote {len(content.documents)} documents and {len(content.messages)} messages "
        f"to {folder.resolve()}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

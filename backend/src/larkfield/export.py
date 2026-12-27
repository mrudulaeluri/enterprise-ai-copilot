"""Write Larkfield's documents and Slack data to a folder, to read them.

Run with: python -m larkfield.export <folder>
"""

import json
import sys
from pathlib import Path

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


def export(larkfield: Larkfield, folder: Path) -> None:
    """Write one Markdown file per document and one JSON file per kind of Slack object.

    Files of an earlier export are replaced. Nothing else in the folder is touched.
    """
    for old in (folder / "documents").glob("*/DOC-*.md"):
        old.unlink()
    for document in larkfield.content.documents:
        path = folder / "documents" / document.label / f"{document.id}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(document_as_markdown(document), encoding="utf-8")
    slack = to_slack_export(larkfield.data, larkfield.content.channels, larkfield.content.messages)
    (folder / "slack").mkdir(parents=True, exist_ok=True)
    for name, items in slack.items():
        text = json.dumps(items, indent=2, ensure_ascii=False)
        (folder / "slack" / f"{name}.json").write_text(text + "\n", encoding="utf-8")


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: python -m larkfield.export <folder>")
        return 2
    larkfield = load_larkfield()
    problems = check_larkfield_content(larkfield, load_permissions())
    if problems:
        print(f"REJECTED: {len(problems)} problems, the first is: {problems[0]}")
        return 1
    folder = Path(sys.argv[1])
    export(larkfield, folder)
    content = larkfield.content
    print(
        f"Wrote {len(content.documents)} documents and {len(content.messages)} messages "
        f"to {folder.resolve()}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

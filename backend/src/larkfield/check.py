"""Check Larkfield's data files and print how much they contain.

Run with: python -m larkfield.check [data directory]
"""

import sys
from collections import Counter
from pathlib import Path

from pydantic import ValidationError
from yaml import YAMLError

from copilot.permissions import Permissions, load_permissions
from larkfield.content import Content, ContentError
from larkfield.content_checks import (
    document_counts,
    older_documents,
    similar_documents,
    word_count,
)
from larkfield.load import Larkfield, check_larkfield_content, checksum, load_larkfield
from larkfield.slack_checks import slack_counts
from larkfield.validation import check_all


def main() -> int:
    permissions = load_permissions()
    try:
        larkfield = load_larkfield(Path(sys.argv[1]) if len(sys.argv) > 1 else None)
    except (ValidationError, YAMLError, ContentError) as error:
        print(f"REJECTED: {error}")
        return 1

    problems = check_all(larkfield.data, permissions)
    problems += check_larkfield_content(larkfield, permissions)
    for problem in problems:
        print(f"REJECTED: {problem}")
    if problems:
        return 1

    _print_facts(larkfield, permissions)
    _print_documents(larkfield.content, permissions)
    _print_channels(larkfield.content)
    _print_amounts(larkfield, permissions)
    print(f"\nchecksum of all content  {checksum(larkfield.content)}")
    return 0


def _print_facts(larkfield: Larkfield, permissions: Permissions) -> None:
    facts = larkfield.data.facts
    counts = Counter(fact.label for fact in facts)
    print("FACTS")
    for label in permissions.labels:
        print(f"{label:<28}{counts[label]:>6}")
    print(f"{'all facts':<28}{len(facts):>6}")
    print(f"{'with an earlier value':<28}{sum(f.earlier is not None for f in facts):>6}")
    print(f"{'unanswerable topics':<28}{len(larkfield.data.unanswerable):>6}")


def _print_documents(content: Content, permissions: Permissions) -> None:
    print(f"\n{'DOCUMENTS':<28}{'number':>8}{'words':>9}{'average':>9}")
    words = {document.id: word_count(document.body) for document in content.documents}
    for label in (*permissions.labels, "all"):
        group = [words[d.id] for d in content.documents if label in (d.label, "all")]
        average = round(sum(group) / max(len(group), 1))
        print(f"{label:<28}{len(group):>8}{sum(group):>9,}{average:>9}")


def _print_channels(content: Content) -> None:
    print(
        f"\n{'SLACK CHANNELS':<22}{'label':<12}{'':<9}{'members':>7}{'messages':>10}{'threads':>9}"
    )
    for channel in content.channels:
        messages = [m for m in content.messages if m.channel_id == channel.id]
        threads = len({m.thread_ts for m in messages if m.is_reply})
        kind = "private" if channel.is_private else "public"
        print(
            f"{'#' + channel.name:<22}{channel.label:<12}{kind:<9}"
            f"{len(channel.members):>7}{len(messages):>10}{threads:>9}"
        )


def _print_amounts(larkfield: Larkfield, permissions: Permissions) -> None:
    content = larkfield.content
    print("\nAMOUNTS")
    amounts = document_counts(content) | slack_counts(content, larkfield.data, permissions)
    marked = sum(document.superseded_by is not None for document in older_documents(content))
    amounts["earlier values in documents marked as superseded"] = marked
    amounts["earlier values in documents without a mark"] = len(older_documents(content)) - marked
    for name, amount in amounts.items():
        print(f"{name:<62}{amount:>6,}")
    print("\nMOST SIMILAR DOCUMENTS")
    for score, first, second in similar_documents(content)[:5]:
        print(f"{score:.3f}  {first.id} {first.title}  |  {second.id} {second.title}")


if __name__ == "__main__":
    sys.exit(main())

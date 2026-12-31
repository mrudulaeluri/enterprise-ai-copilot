"""Lets a run ask its questions to the live copy of Drive and Slack, copilot_live.

The questions, the prompt, the judge and the leak checker stay the same. The leak checker needs to
know every text that a prompt can contain, and it knows them from our own files. So the live copy
is refused if it holds anything else: a message of somebody else, an edit, or a missing text.
"""

from dataclasses import replace

from psycopg import Connection

from copilot.config import DriveSettings, MigrationSettings, Settings
from copilot.drive.markdown import join_wrapped_lines
from evaluation.leak_checker import Sources
from evaluation.recall import RecallError
from larkfield.load import Larkfield


def live_settings(name: str) -> tuple[Settings, MigrationSettings]:
    """For the user of the API and for the admin user."""
    if name != DriveSettings().live_db_name:
        raise RecallError(f"{name} is not the live copy")
    return Settings(db_name=name), MigrationSettings(db_name=name)


def as_in_drive(larkfield: Larkfield) -> Larkfield:
    """The same texts without the line breaks that a Google Doc cannot keep."""
    documents = tuple(
        replace(document, content=replace(document.content, text=join_wrapped_lines(document.body)))
        for document in larkfield.content.documents
    )
    return replace(larkfield, content=replace(larkfield.content, documents=documents))


def check_live_copy(connection: Connection, sources: Sources) -> None:
    """Both sources have been compared completely, and every text is one of ours."""
    compared = connection.execute("SELECT source FROM sync.comparisons").fetchall()
    if {source for (source,) in compared} != {"drive", "slack"}:
        raise RecallError("the live copy has not been compared with both sources yet")
    rows = connection.execute(
        "SELECT d.title, c.heading, d.updated_at, d.status, c.text"
        " FROM kb.chunks c JOIN kb.documents d ON d.external_id = c.document_id"
    ).fetchall()
    stored = {
        (title, heading, str(updated_at.date()), status, text)
        for title, heading, updated_at, status, text in rows
    }
    unknown, missing = len(stored - sources.keys()), len(sources.keys() - stored)
    if unknown or missing or len(rows) != len(sources):
        raise RecallError(
            f"the live copy differs from our texts: {unknown} are unknown and {missing} missing"
        )

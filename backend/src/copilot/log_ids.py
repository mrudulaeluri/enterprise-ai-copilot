"""Keep the IDs of Google Drive and Slack out of the log.

Each one is replaced by a short code when a line is written, so this also covers the text of errors.
The same ID always gets the same code. docs/drive.md shows how to find the row for a code.
"""

import hashlib
import logging
import re

# A file or folder of Drive, or a user, app or channel of Slack, with what follows it in the name of
# a conversation. Rather a long word too many than an ID too few.
_IDS = re.compile(
    r"(?<![A-Za-z0-9_-])"
    r"(?:[A-Za-z0-9_-]{25,}|[A-Z][A-Z0-9]{8,}(?::[0-9][0-9.-]*[0-9])?)"
    r"(?![A-Za-z0-9_-])"
)
_WORDS = {"SEARCHABLE"}


def code(external_id: str) -> str:
    return hashlib.sha256(external_id.encode()).hexdigest()[:8]


def hide_ids(line: str) -> str:
    return _IDS.sub(lambda m: m[0] if m[0] in _WORDS else f"#{code(m[0])}", line)


class HidingFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return hide_ids(super().format(record))


def log_without_ids(level: int, layout: str) -> None:
    """Set up the log of a program that works with the real Drive or Slack."""
    handler = logging.StreamHandler()
    handler.setFormatter(HidingFormatter(layout))
    logging.basicConfig(level=level, handlers=[handler])

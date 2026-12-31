import io
import logging
from pathlib import Path

import pytest

from copilot.log_ids import HidingFormatter, code, hide_ids

FILE = "1" + "aB3_-xYz" * 5  # Made up, like all IDs here.
CHANNEL = "C0" + "MADEUP00"


@pytest.mark.parametrize(
    "external_id",
    [FILE, CHANNEL, "CMADEUPXYZ", f"{CHANNEL}:2026-03-04", f"{CHANNEL}:1767225600.000100"],
)
@pytest.mark.parametrize(
    "line", ["File {}: added", "NOT SEARCHABLE: {} is closed", "at {}.", "({})"]
)
def test_an_id_becomes_its_code(external_id: str, line: str) -> None:
    assert hide_ids(line.format(external_id)) == line.format(f"#{code(external_id)}")


@pytest.mark.parametrize(
    "line",
    [
        "2026-12-30 19:49:49,308 WARNING NOT SEARCHABLE: file is in the trash",
        "CRITICAL THE SYNC OF DRIVE HAS STOPPED: ReadTimeout at follow:12",
        "INFO Compared everything in Slack in 186 seconds",
        "conversations.replies failed: ratelimited, next try in 10 seconds",
        "label general to withheld, a application/vnd.google-apps.shortcut",
    ],
)
def test_other_words_stay(line: str) -> None:
    assert hide_ids(line) == line


def test_the_text_of_an_error_is_covered() -> None:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(HidingFormatter("%(levelname)s %(message)s"))
    logger = logging.Logger("made-up")
    logger.addHandler(handler)
    try:
        raise ValueError(f"no file {FILE}")
    except ValueError as error:
        logger.exception("File %s failed: %s", FILE, error)
    assert FILE not in stream.getvalue() and stream.getvalue().count(code(FILE)) == 3


def test_every_program_with_real_sources_hides_ids() -> None:
    root = Path(__file__).parents[1]
    for name in (
        *("src/copilot/sync.py", "src/larkfield/drive_seed.py", "src/larkfield/slack_seed.py"),
        *("src/larkfield/drive_compare.py", "src/larkfield/slack_compare.py"),
        "evaluation/sync_timing.py",
    ):
        text = (root / name).read_text()
        assert "log_without_ids(" in text and "basicConfig" not in text, name

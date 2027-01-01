"""Keep the live copy of Google Drive and Slack up to date, until it is stopped.

Run with: make sync

Each source has its own thread and its own connection to the database. If one of them fails, the
other goes on. Ctrl+C and SIGTERM both stop the program between two steps, and the next start
continues there.
"""

import logging
import signal
import sys
import threading
import time
from collections.abc import Callable, Sequence
from types import FrameType

import httpx2
from psycopg import Connection

from copilot.config import DriveSettings, MigrationSettings, SlackSettings
from copilot.database import connect_as_admin
from copilot.drive import sync as drive_sync
from copilot.drive.folders import FolderError
from copilot.drive.source import http_client
from copilot.drive.tokens import SignInError
from copilot.embeddings import E5Embedder, Embedder
from copilot.live import AccessLostError, AlreadyRunningError, StoppedError, prepare_database
from copilot.log_ids import log_without_ids
from copilot.slack import sync as slack_sync
from copilot.slack.api import SlackError
from copilot.slack.channels import ChannelError

logger = logging.getLogger(__name__)

RESTART_SECONDS = 60.0
REMINDER_SECONDS = 300.0

# Somebody has to look at these. Trying again would not help.
_NEEDS_HELP = (AccessLostError, AlreadyRunningError, ChannelError, FolderError)

type Wait = Callable[[float], None]
type Follow = Callable[[Connection, httpx2.Client, Embedder, Wait], None]


class SharedEmbedder:
    """One model for both threads. Its tokenizer must not be used twice at the same time."""

    def __init__(self, embedder: Embedder) -> None:
        self._embedder = embedder
        self._lock = threading.Lock()
        self.model = embedder.model
        self.max_tokens = embedder.max_tokens

    def count_tokens(self, text: str) -> int:
        with self._lock:
            return self._embedder.count_tokens(text)

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        with self._lock:
            return self._embedder.embed(texts)

    def embed_question(self, question: str) -> list[float]:
        with self._lock:
            return self._embedder.embed_question(question)


class Runner:
    """Follows several sources at once."""

    def __init__(
        self,
        settings: MigrationSettings,
        embedder: Embedder,
        sources: dict[str, Follow],
        restart_seconds: float = RESTART_SECONDS,
        reminder_seconds: float = REMINDER_SECONDS,
    ) -> None:
        self._settings = settings
        self._embedder = SharedEmbedder(embedder)
        self._sources = sources
        self._restart_seconds = restart_seconds
        self._reminder_seconds = reminder_seconds
        self._stop = threading.Event()
        self.failed: set[str] = set()

    def stop(self) -> None:
        self._stop.set()

    def wait(self, seconds: float) -> None:
        if self._stop.wait(seconds) if seconds > 0 else self._stop.is_set():
            raise StoppedError

    def run(self) -> int:
        """Returns 0 if it was asked to stop, and 1 if a source has failed for good."""
        threads = [
            threading.Thread(target=self._keep_following, args=item, name=item[0])
            for item in self._sources.items()
        ]
        for thread in threads:
            thread.start()
        reminded = time.monotonic()
        while any(thread.is_alive() for thread in threads):
            # A short wait, so that Python can handle a signal in between.
            for thread in threads:
                thread.join(timeout=0.2)
            if self.failed and time.monotonic() - reminded > self._reminder_seconds:
                reminded = time.monotonic()
                names = " and ".join(sorted(self.failed))
                logger.critical("STILL NOT RUNNING: the sync of %s, see above", names)
        return 1 if self.failed else 0

    def _keep_following(self, name: str, follow: Follow) -> None:
        while True:
            try:
                with connect_as_admin(self._settings) as connection, http_client() as http:
                    follow(connection, http, self._embedder, self.wait)
            except StoppedError:
                logger.info("Stopped %s. The next start continues here", name)
                return
            except _NEEDS_HELP as error:
                logger.critical("THE SYNC OF %s HAS STOPPED: %s", name.upper(), error)
                logger.critical("The other source goes on. Correct the problem and start again")
                self.failed.add(name)
                return
            except (SignInError, SlackError) as error:
                logger.critical("The sync of %s failed: %s", name, error)
            except Exception as error:
                # Only the kind and the place, because the text could quote a row.
                logger.critical("The sync of %s failed: %s", name, describe(error))
            try:
                self.wait(self._restart_seconds)
            except StoppedError:
                logger.info("Stopped %s. The next start continues here", name)
                return


def describe(error: BaseException) -> str:
    trace = error.__traceback__
    while trace is not None and trace.tb_next is not None:
        trace = trace.tb_next
    place = f" at {trace.tb_frame.f_code.co_name}:{trace.tb_lineno}" if trace else ""
    return f"{type(error).__name__}{place}"


def main() -> int:
    log_without_ids(logging.INFO, "%(asctime)s %(levelname)s %(message)s")
    # These would log addresses, which contain IDs, or in the case of Slack a secret.
    for name in ("httpx2", "httpcore2", "websockets", "alembic", "sentence_transformers"):
        logging.getLogger(name).setLevel(logging.WARNING)
    drive, slack = DriveSettings(), SlackSettings()
    embedder = E5Embedder()
    embedder.embed(["warm up"])  # Loading the model takes some seconds.
    settings = prepare_database(drive.live_db_name)
    runner = Runner(
        settings,
        embedder,
        {
            "drive": lambda connection, http, model, wait: drive_sync.follow(
                connection, http, drive, model, wait
            ),
            "slack": lambda connection, http, model, wait: slack_sync.follow(
                connection, http, slack, model, wait
            ),
        },
    )

    def stop(number: int, frame: FrameType | None) -> None:
        runner.stop()

    # Set here and not left to Python, because a program in the background ignores Ctrl+C.
    for number in (signal.SIGINT, signal.SIGTERM):
        signal.signal(number, stop)
    logger.info("Syncing into %s, stop with Ctrl+C", settings.db_name)
    return runner.run()


if __name__ == "__main__":
    sys.exit(main())

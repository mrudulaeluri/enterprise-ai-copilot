"""Receives events from Slack through Socket Mode, in a thread of its own.

Every event is acknowledged at once and put into a queue. Nothing is lost by that: after a crash
or a lost connection, the sync compares everything.

The address of the socket works like a password. It is never logged, and neither is an event.
"""

import json
import logging
import queue
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

from websockets.exceptions import WebSocketException
from websockets.sync.client import connect as connect_websocket

from copilot.slack.api import SlackError

logger = logging.getLogger(__name__)

_LONGEST_WAIT = 60.0


class Socket(Protocol):
    """The part of a WebSocket connection that is needed here."""

    def recv(self, timeout: float | None = None) -> str | bytes: ...

    def send(self, message: str) -> None: ...

    def close(self) -> None: ...


@dataclass(frozen=True, slots=True)
class Received:
    """An event of Slack, or None if a connection has just been made.

    Events can have been missed before a new connection.
    """

    event: Mapping[str, Any] | None
    at: datetime


def connect(address: str) -> Socket:
    return connect_websocket(address, open_timeout=20, close_timeout=2)


class Feed:
    def __init__(
        self, open_address: Callable[[], str], connect: Callable[[str], Socket] = connect
    ) -> None:
        self._open_address = open_address
        self._connect = connect
        self._received: queue.SimpleQueue[Received] = queue.SimpleQueue()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._work, name="slack-socket", daemon=True)

    def __enter__(self) -> "Feed":
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._stop.set()
        self._thread.join(timeout=5)

    def next(self, timeout: float) -> Received | None:
        """The next event, or None if there is none within this time."""
        try:
            return self._received.get(timeout=timeout) if timeout > 0 else self._received.get(False)
        except queue.Empty:
            return None

    def _work(self) -> None:
        failures = 0
        while not self._stop.is_set():
            problem = ""
            try:
                socket = self._connect(self._open_address())
                try:
                    if self._listen(socket):
                        failures = 0
                    else:
                        problem = "closed at once"
                finally:
                    socket.close()
            except SlackError as error:
                problem = str(error)
            except (OSError, EOFError, ValueError, WebSocketException) as error:
                # Only the kind of error, because its text can contain the address.
                problem = type(error).__name__
            if problem and not self._stop.is_set():
                failures += 1
                wait = min(2.0 ** (failures - 1), _LONGEST_WAIT)
                level = logging.ERROR if failures > 3 else logging.WARNING
                logger.log(level, "No events from Slack (%s), next try in %.0f s", problem, wait)
                self._stop.wait(wait)

    def _listen(self, socket: Socket) -> bool:
        """Pass on events until Slack ends the connection. Returns whether there was one."""
        greeted = False
        while not self._stop.is_set():
            try:
                message = json.loads(socket.recv(timeout=1.0))
            except TimeoutError:
                continue
            if not isinstance(message, dict):
                continue
            if message.get("type") == "hello":
                greeted = True
                self._received.put(Received(None, datetime.now(UTC)))
            elif message.get("type") == "disconnect":
                # Slack renews every connection after some time. A new one is made at once.
                logger.info("Slack renews the connection")
                return greeted
            if envelope := message.get("envelope_id"):
                socket.send(json.dumps({"envelope_id": envelope}))
                payload = message.get("payload")
                event = payload.get("event") if isinstance(payload, dict) else None
                if isinstance(event, dict):
                    self._received.put(Received(event, datetime.now(UTC)))
        return greeted

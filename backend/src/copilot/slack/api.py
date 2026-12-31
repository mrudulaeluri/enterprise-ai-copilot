"""A small client for the parts of the Slack API that this project needs.

Every list is complete or an error. A page that is missing never looks like a shorter list.

An error has the name of the method and Slack's code for the problem. It never quotes a token, an
answer, a name or a text.
"""

import json
import logging
import random
import re
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any

import httpx2

logger = logging.getLogger(__name__)

_API = "https://slack.com/api/"
_PAGE = 200  # Slack recommends no more.
_TRIES = 6
_LONGEST_WAIT = 64.0

# The token itself is no longer accepted, or it may no longer do what it did.
_NO_ACCESS = {
    "account_inactive",
    "invalid_auth",
    "missing_scope",
    "not_authed",
    "team_access_not_granted",
    "token_expired",
    "token_revoked",
}
_RATE_LIMITS = {"rate_limited", "ratelimited"}
# Slack says for these that a part of the request may have been done.
_UNCLEAR = {"fatal_error", "internal_error", "request_timeout", "service_unavailable"}
_CHANNEL_GONE = {"channel_not_found", "not_in_channel"}


class SlackError(Exception):
    """A request failed."""

    def __init__(
        self, method: str, reason: str, status: int | None = 200, retry_after: float = 0
    ) -> None:
        super().__init__(f"{method} failed: {reason}")
        self.method = method
        self.reason = reason
        self.status = status
        self.retry_after = retry_after

    @property
    def is_rate_limit(self) -> bool:
        return self.status == 429 or self.reason in _RATE_LIMITS

    @property
    def may_have_worked(self) -> bool:
        """Without a clear answer, Slack may have done what was asked."""
        unclear = self.status is None or self.status >= 500 or self.reason in _UNCLEAR
        return unclear and not self.is_rate_limit

    @property
    def is_temporary(self) -> bool:
        return self.is_rate_limit or self.may_have_worked

    @property
    def means_no_access(self) -> bool:
        """The token shows nothing at all any more."""
        return self.reason in _NO_ACCESS

    @property
    def means_channel_gone(self) -> bool:
        return self.reason in _CHANNEL_GONE


@dataclass(frozen=True, slots=True, kw_only=True)
class Identity:
    team_id: str
    team: str
    user_id: str
    bot_id: str


@dataclass(frozen=True, slots=True, kw_only=True)
class ChannelInfo:
    id: str
    name: str
    is_private: bool
    is_member: bool
    is_shared: bool  # with another organization or workspace, or about to be
    is_direct: bool
    is_archived: bool
    creator: str
    topic: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Posted:
    """A message as Slack returns it. Attachments, files and blocks are left out on purpose.

    They can carry the text of a message from another channel.
    """

    ts: str
    thread_ts: str | None
    reply_count: int
    subtype: str
    user: str
    bot_id: str
    text: str
    edited: str | None
    metadata: Mapping[str, Any] = field(default_factory=dict)

    @property
    def is_reply(self) -> bool:
        return self.thread_ts is not None and self.thread_ts != self.ts


@dataclass(frozen=True, slots=True)
class History:
    """Every message of a channel outside of its threads, the oldest first."""

    messages: tuple[Posted, ...]
    # Whether the free plan hides older messages.
    is_limited: bool


class Slack:
    def __init__(
        self,
        http: httpx2.Client,
        token: str,
        sleep: Callable[[float], None] = time.sleep,
        tries: int = _TRIES,
    ) -> None:
        self._http = http
        self._token = token
        self._sleep = sleep
        self._tries = tries

    def impatient(self) -> "Slack":
        """The same access, but a problem is reported at once and not waited out."""
        return Slack(self._http, self._token, self._sleep, tries=1)

    # Reading

    def identity(self) -> Identity:
        answer = self.call("auth.test")
        return Identity(
            team_id=_text(answer, "team_id", "auth.test"),
            team=_text(answer, "team", "auth.test"),
            user_id=_text(answer, "user_id", "auth.test"),
            bot_id=_text(answer, "bot_id", "auth.test"),
        )

    def channels(self) -> list[ChannelInfo]:
        """Every channel that this bot can see. Direct messages are not asked for."""
        params = {"types": "public_channel,private_channel", "limit": str(_PAGE)}
        return [
            _channel(item)
            for page in self._pages("conversations.list", params)
            for item in _items(page, "channels", "conversations.list")
        ]

    def channel(self, channel_id: str) -> ChannelInfo | None:
        """The channel as it is now. None if it does not exist or is hidden from this bot."""
        try:
            answer = self.call("conversations.info", {"channel": channel_id})
        except SlackError as error:
            if error.means_channel_gone:
                return None
            raise
        return _channel(answer.get("channel"))

    def history(
        self, channel_id: str, oldest: str | None = None, latest: str | None = None
    ) -> History:
        """All messages outside of threads, or those between two times, which count too."""
        method = "conversations.history"
        params = {"channel": channel_id, "limit": str(_PAGE), "include_all_metadata": "true"}
        if oldest is not None and latest is not None:
            params |= {"oldest": oldest, "latest": latest, "inclusive": "true"}
        found: dict[str, Posted] = {}
        limited = False
        for page in self._pages(method, params):
            limited = limited or page.get("is_limited") is True
            found |= {m.ts: m for m in map(_posted, _items(page, "messages", method))}
        return History(tuple(sorted(found.values(), key=_by_time)), limited)

    def thread(self, channel_id: str, root: str) -> tuple[Posted, ...] | None:
        """The first message with its replies, the oldest first. None if there is no such one.

        A message without replies comes back alone.
        """
        method = "conversations.replies"
        params = {
            "channel": channel_id,
            "ts": root,
            "limit": str(_PAGE),
            "include_all_metadata": "true",
        }
        found: dict[str, Posted] = {}
        try:
            for page in self._pages(method, params):
                found |= {m.ts: m for m in map(_posted, _items(page, "messages", method))}
        except SlackError as error:
            if error.reason == "thread_not_found":
                return None
            raise
        return tuple(sorted(found.values(), key=_by_time))

    def user_name(self, user_id: str) -> str:
        """The full name, or an empty text if Slack does not know the user."""
        try:
            user = self.call("users.info", {"user": user_id}).get("user")
        except SlackError as error:
            if error.reason in ("user_not_found", "user_not_visible"):
                return ""
            raise
        if not isinstance(user, dict):
            raise SlackError("users.info", "unreadable_answer")
        return str(user.get("real_name") or user.get("name") or "")

    def app_name(self, bot_id: str) -> str:
        """The name of the app that has written a message, or an empty text.

        A message can carry another name, which the app has chosen. That one proves nothing.
        """
        try:
            bot = self.call("bots.info", {"bot": bot_id}).get("bot")
        except SlackError as error:
            if error.reason == "bot_not_found":
                return ""
            raise
        if not isinstance(bot, dict):
            raise SlackError("bots.info", "unreadable_answer")
        return str(bot.get("name") or "")

    def open_socket(self) -> str:
        """An address for Socket Mode. It works like a password, so never log it."""
        return _text(self.call("apps.connections.open", post=True), "url", "apps.connections.open")

    # Writing, which only the seeder may do

    def create_channel(self, name: str, *, private: bool) -> ChannelInfo:
        answer = self.call("conversations.create", {"name": name, "is_private": private}, post=True)
        return _channel(answer.get("channel"))

    def join(self, channel_id: str) -> None:
        self.call("conversations.join", {"channel": channel_id}, post=True)

    def invite(self, channel_id: str, user_id: str) -> None:
        try:
            self.call("conversations.invite", {"channel": channel_id, "users": user_id}, post=True)
        except SlackError as error:
            if error.reason != "already_in_channel":
                raise

    def set_topic(self, channel_id: str, topic: str) -> None:
        self.call("conversations.setTopic", {"channel": channel_id, "topic": topic}, post=True)

    def post(
        self,
        channel_id: str,
        text: str,
        *,
        author: str,
        thread_ts: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        previews: bool = False,
    ) -> str:
        """Post a message under a name and return its time, which is its ID in the channel.

        If there is no clear answer it is not repeated, because that could post it twice.
        """
        body: dict[str, Any] = {
            "channel": channel_id,
            "text": text,
            "username": author,
            "unfurl_links": previews,
            "unfurl_media": previews,
        }
        if thread_ts is not None:
            body["thread_ts"] = thread_ts
        if metadata is not None:
            body["metadata"] = dict(metadata)
        answer = self.call("chat.postMessage", body, post=True, repeat=False)
        return _text(answer, "ts", "chat.postMessage")

    # Requests

    def _pages(self, method: str, params: dict[str, str]) -> Iterator[dict[str, Any]]:
        while True:
            page = self.call(method, params)
            yield page
            following = (page.get("response_metadata") or {}).get("next_cursor")
            if not following:
                if page.get("has_more") is True:
                    raise SlackError(method, "a_page_is_missing")
                return
            params = {**params, "cursor": following}

    def call(
        self,
        method: str,
        values: Mapping[str, Any] | None = None,
        *,
        post: bool = False,
        repeat: bool = True,
    ) -> dict[str, Any]:
        """Repeats a request that hit a rate limit or a problem on the way, with growing waits.

        repeat=False is for requests that must not happen twice. They are only repeated after
        an answer that says that nothing was done.
        """
        for attempt in range(1, self._tries + 1):
            try:
                return self._send(method, post, values or {})
            except SlackError as problem:
                error = problem
            if not error.is_temporary or attempt == self._tries:
                raise error
            if error.may_have_worked and not repeat:
                raise error
            wait = min(2.0 ** (attempt - 1), _LONGEST_WAIT) + random.random()  # noqa: S311
            # Slack says how long, and a shorter wait would only extend the limit.
            wait = error.retry_after + random.random() if error.retry_after else wait  # noqa: S311
            logger.warning("%s, next try in %.0f seconds", error, wait)
            self._sleep(wait)
        raise error

    def _send(self, method: str, post: bool, values: Mapping[str, Any]) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {self._token}"}
        try:
            if post:
                headers["Content-Type"] = "application/json; charset=utf-8"
                response = self._http.post(
                    _API + method, headers=headers, content=json.dumps(dict(values)).encode()
                )
            else:
                response = self._http.get(_API + method, headers=headers, params=dict(values))
        except httpx2.TransportError as problem:
            raise SlackError(method, type(problem).__name__, None) from None
        after = response.headers.get("Retry-After", "")
        try:
            answer = response.json()
        except ValueError:
            answer = None
        if not isinstance(answer, dict) or not isinstance(answer.get("ok"), bool):
            answer = {"ok": False, "error": "unreadable_answer"}
        if answer["ok"] and response.is_success:
            return answer
        raise SlackError(
            method,
            _code(answer.get("error")) or f"status_{response.status_code}",
            response.status_code,
            float(after) if after.isdigit() else 0.0,
        )


def _by_time(message: Posted) -> float:
    return float(message.ts)


def _code(value: object) -> str:
    """Slack's name for a problem. Anything else could quote what was sent."""
    return value if isinstance(value, str) and re.fullmatch(r"[a-z_]{1,60}", value) else ""


def _items(page: dict[str, Any], name: str, method: str) -> list[dict[str, Any]]:
    """The entries of a page. A page without the field is not an empty one."""
    items = page.get(name)
    if not isinstance(items, list):
        raise SlackError(method, "unreadable_answer")
    return items


def _text(answer: dict[str, Any], name: str, method: str) -> str:
    value = answer.get(name)
    if not isinstance(value, str) or not value:
        raise SlackError(method, "unreadable_answer")
    return value


def _channel(item: Any) -> ChannelInfo:
    try:
        direct = bool(item.get("is_im") or item.get("is_mpim"))
        shared = (
            *("is_shared", "is_ext_shared", "is_org_shared"),
            *("is_pending_ext_shared", "is_ext_ws_shared"),
        )
        return ChannelInfo(
            id=item["id"],
            name="" if direct else item["name"],
            # A missing field must not make a channel look more open than it is.
            is_private=item["is_private"],
            is_member=item.get("is_member") is True,
            is_shared=any(item.get(name) for name in shared),
            is_direct=direct,
            is_archived=item.get("is_archived") is True,
            creator=item.get("creator", ""),
            topic=(item.get("topic") or {}).get("value", ""),
        )
    except (KeyError, TypeError, AttributeError):
        raise SlackError("reading a channel", "unreadable_answer") from None


def _posted(item: Any) -> Posted:
    try:
        float(item["ts"])
        return Posted(
            ts=item["ts"],
            thread_ts=item.get("thread_ts"),
            reply_count=int(item.get("reply_count", 0)),
            subtype=item.get("subtype", ""),
            user=item.get("user") or "",
            bot_id=item.get("bot_id") or "",
            text=item.get("text") or "",
            edited=(item.get("edited") or {}).get("ts"),
            metadata=item.get("metadata") or {},
        )
    except (KeyError, TypeError, ValueError, AttributeError):
        raise SlackError("reading a message", "unreadable_answer") from None

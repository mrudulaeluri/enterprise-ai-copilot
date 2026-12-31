"""A small Slack workspace that lives in memory and answers HTTP requests without a network.

It behaves like the real one where the seeder and the sync depend on it: pages, threads, the
place of a deleted message, markup in texts, previews and events. docs/slack.md lists what was
learned from the real one. It can also misbehave on request. FakeSocket stands for the WebSocket
connection.
"""

import json
import queue
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs

import httpx2

from copilot.slack.api import Slack

TEAM = "TWORKSPACE"
SEEDER, READER, PERSON, OTHER_APP = "USEEDER", "UREADER", "UPERSON", "UOTHER"
BOTS = {SEEDER: "BSEEDER", READER: "BREADER", OTHER_APP: "BOTHER"}
TOKENS = {"seeder-token": SEEDER, "reader-token": READER}
APP_TOKEN = "app-token"  # noqa: S105
SECRET_ADDRESS = "wss://socket.example/link/?ticket=secret-ticket"  # noqa: S105

type Answer = httpx2.Response | Exception
type Fault = Callable[[httpx2.Request, dict[str, Any]], Answer | None]


@dataclass
class Channel:
    id: str
    name: str
    private: bool = False
    members: set[str] = field(default_factory=set)
    topic: str = ""
    creator: str = PERSON
    more: dict[str, Any] = field(default_factory=dict)
    messages: dict[str, dict[str, Any]] = field(default_factory=dict)


def refused(code: str, status: int = 200, **headers: str) -> httpx2.Response:
    body = {"ok": False, "error": code, "detail": "secret-detail"}
    return httpx2.Response(
        status, json=body, headers={name.replace("_", "-"): v for name, v in headers.items()}
    )


RATE_LIMIT = refused("ratelimited", 429, Retry_After="7")


class FakeSlack:
    def __init__(self) -> None:
        self.channels: dict[str, Channel] = {}
        self.now = 1_800_000_000.0
        self.requests: list[tuple[str, dict[str, Any]]] = []
        self.faults: list[Fault] = []
        self.page_size = 1000
        self.team = "Larkfield Logistics"
        self.teams: dict[str, str] = {}  # another workspace for one of the bots
        self.names = {PERSON: "Pia Person", OTHER_APP: "Other App", SEEDER: "Seeder App"}
        self.revoked: dict[str, str] = {}
        # Messages before this moment are hidden, as in the free plan.
        self.hidden_before = 0.0
        # How many more reads of a channel still show the state before the last change.
        self.lag = 0
        self._before: dict[str, dict[str, Any]] = {}
        self.events: list[dict[str, Any]] = []
        self.sockets: list[FakeSocket] = []

    def client(self) -> httpx2.Client:
        return httpx2.Client(transport=httpx2.MockTransport(self.answer))

    def slack(self, token: str = "reader-token", tries: int = 6) -> Slack:  # noqa: S107
        self.waits: list[float] = []
        return Slack(self.client(), token, self.waits.append, tries)

    # What people do in Slack

    def tick(self) -> str:
        self.now += 1
        return f"{self.now:.6f}"

    def add_channel(self, channel_id: str, name: str, private: bool = False, **more: Any) -> str:
        members = more.pop("members", {SEEDER, READER})
        self.channels[channel_id] = Channel(channel_id, name, private, members, more=more)
        return channel_id

    def say(
        self,
        channel_id: str,
        text: str,
        thread: str | None = None,
        user: str = PERSON,
        broadcast: bool = False,
        **more: Any,
    ) -> str:
        ts = self.tick()
        message = {"type": "message", "user": user, "text": as_slack_writes(text), "ts": ts}
        if user in BOTS:
            message["bot_id"] = BOTS[user]
            if "username" in more:
                del message["user"]  # An app that chooses a name gives no user.
        if thread is not None:
            message["thread_ts"] = thread
            if broadcast:
                message["subtype"] = "thread_broadcast"
        message |= more
        self._remember()
        self.channels[channel_id].messages[ts] = message
        self._event({**message, "channel": channel_id, "event_ts": ts})
        return ts

    def edit(self, channel_id: str, ts: str, text: str) -> None:
        self._remember()
        when = self.tick()
        message = self.channels[channel_id].messages[ts]
        previous = dict(message)
        message |= {
            "text": as_slack_writes(text),
            "edited": {"user": message.get("user"), "ts": when},
        }
        self._changed(channel_id, message, previous, when)

    def change_quietly(self, channel_id: str, ts: str, **more: Any) -> None:
        """Slack adds something on its own, for example a preview."""
        message = self.channels[channel_id].messages[ts]
        previous = dict(message)
        message |= more
        self._changed(channel_id, message, previous, self.tick())

    def _changed(
        self, channel_id: str, message: dict[str, Any], previous: dict[str, Any], when: str
    ) -> None:
        self._event(
            {
                "type": "message",
                "subtype": "message_changed",
                "channel": channel_id,
                "ts": when,
                "event_ts": when,
                "message": dict(message),
                "previous_message": previous,
            }
        )

    def delete(self, channel_id: str, ts: str) -> None:
        """The first message of a thread leaves its place behind, as long as there are replies."""
        self._remember()
        messages = self.channels[channel_id].messages
        previous = messages[ts]
        when = self.tick()
        if self._replies(channel_id, ts):
            messages[ts] = {
                "type": "message",
                "subtype": "tombstone",
                "user": "USLACKBOT",
                "text": "This message was deleted.",
                "ts": ts,
                "thread_ts": ts,
                "hidden": True,
            }
            # The real Slack reports this as a change and not as a deletion.
            self._changed(channel_id, messages[ts], previous, when)
            return
        del messages[ts]
        self._event(
            {
                "type": "message",
                "subtype": "message_deleted",
                "channel": channel_id,
                "ts": when,
                "event_ts": when,
                "deleted_ts": ts,
                "previous_message": previous,
            }
        )
        root = previous.get("thread_ts", ts)
        if root != ts and root in messages:
            # The first message has one reply less. An empty place of a deleted one goes too.
            if messages[root].get("subtype") == "tombstone" and not self._replies(channel_id, root):
                self.delete(channel_id, root)
            else:
                self._changed(channel_id, messages[root], dict(messages[root]), when)

    def tell(self, kind: str, channel_id: str) -> None:
        """An event about a channel."""
        self._event({"type": kind, "channel": channel_id, "event_ts": self.tick()})

    def _remember(self) -> None:
        self._before = {
            name: {ts: dict(m) for ts, m in channel.messages.items()}
            for name, channel in self.channels.items()
        }

    def _event(self, event: dict[str, Any]) -> None:
        self.events.append(event)
        for socket in self.sockets:
            socket.push(event)

    # What misbehaves

    def fail(
        self, method: str, answer: Answer, times: int = 1, skip: int = 0, **having: Any
    ) -> None:
        """Answer the next requests of this method, and with these values, with something else."""
        left = [skip, times]

        def fault(request: httpx2.Request, values: dict[str, Any]) -> Answer | None:
            if method not in str(request.url) or left[1] == 0:
                return None
            if any(values.get(name) != value for name, value in having.items()):
                return None
            if left[0]:
                left[0] -= 1
                return None
            left[1] -= 1
            return answer

        self.faults.append(fault)

    def count(self, method: str) -> int:
        return sum(name == method for name, _ in self.requests)

    # What Slack answers

    def answer(self, request: httpx2.Request) -> httpx2.Response:
        method = request.url.path.removeprefix("/api/")
        if request.method == "POST":
            values = json.loads(request.content or b"{}")
        else:
            values = {k: v[0] for k, v in parse_qs(request.url.query.decode()).items()}
        self.requests.append((method, values))
        for fault in self.faults:
            answer = fault(request, values)
            if isinstance(answer, Exception):
                raise answer
            if answer is not None:
                return answer
        token = request.headers["Authorization"].removeprefix("Bearer ")
        if token in self.revoked:
            return refused(self.revoked[token])
        if method == "apps.connections.open":
            assert token == APP_TOKEN
            return httpx2.Response(200, json={"ok": True, "url": SECRET_ADDRESS})
        me = TOKENS[token]
        reading = method in ("conversations.history", "conversations.replies")
        if "channel" in values:
            channel = self.channels.get(values["channel"])
            if channel is None or (channel.private and me not in channel.members):
                return refused("channel_not_found")
            if me not in channel.members and (reading or method == "chat.postMessage"):
                return refused("not_in_channel")
        handler = getattr(self, "_" + method.replace(".", "_"))
        result = handler(me, values)
        if isinstance(result, str):
            return refused(result)
        return httpx2.Response(200, json={"ok": True, **result})

    def _auth_test(self, me: str, values: dict[str, Any]) -> dict[str, Any]:
        team = self.teams.get(me, TEAM)
        return {"team_id": team, "team": self.team, "user_id": me, "bot_id": BOTS[me]}

    def _users_info(self, me: str, values: dict[str, Any]) -> dict[str, Any] | str:
        name = self.names.get(values["user"])
        return {"user": {"id": values["user"], "real_name": name}} if name else "user_not_found"

    def _bots_info(self, me: str, values: dict[str, Any]) -> dict[str, Any] | str:
        users = {bot: user for user, bot in BOTS.items()}
        user = users.get(values["bot"])
        return {"bot": {"id": values["bot"], "name": self.names[user]}} if user else "bot_not_found"

    def _conversations_list(self, me: str, values: dict[str, Any]) -> dict[str, Any]:
        seen = [c for c in self.channels.values() if not c.private or me in c.members]
        return self._page([self._info(c, me) for c in seen], values, "channels")

    def _conversations_info(self, me: str, values: dict[str, Any]) -> dict[str, Any]:
        return {"channel": self._info(self.channels[values["channel"]], me)}

    def _info(self, channel: Channel, me: str) -> dict[str, Any]:
        return {
            "id": channel.id,
            "name": channel.name,
            "is_channel": True,
            "is_private": channel.private,
            "is_member": me in channel.members,
            "is_shared": False,
            "is_im": False,
            "is_mpim": False,
            "creator": channel.creator,
            "topic": {"value": as_slack_writes(channel.topic)},
            **channel.more,
        }

    def _conversations_history(self, me: str, values: dict[str, Any]) -> dict[str, Any]:
        found = self._messages(values["channel"])
        shown = [m for m in found if not _is_reply(m) or m.get("subtype") == "thread_broadcast"]
        if "oldest" in values:
            assert values["inclusive"] == "true"
            oldest, latest = float(values["oldest"]), float(values["latest"])
            shown = [m for m in shown if oldest <= float(m["ts"]) <= latest]
        page = self._page(shown[::-1], values, "messages")  # the newest first
        if any(float(ts) < self.hidden_before for ts in self.channels[values["channel"]].messages):
            page["is_limited"] = True
        return page

    def _conversations_replies(self, me: str, values: dict[str, Any]) -> dict[str, Any] | str:
        found = self._messages(values["channel"])
        thread = [m for m in found if values["ts"] in (m["ts"], m.get("thread_ts"))]
        if not any(m["ts"] == values["ts"] for m in thread):
            return "thread_not_found"
        return self._page(thread, values, "messages")

    def _messages(self, channel_id: str) -> list[dict[str, Any]]:
        messages = self.channels[channel_id].messages
        if self.lag:
            self.lag -= 1
            messages = self._before[channel_id]
        found = []
        for ts, message in sorted(messages.items(), key=lambda item: float(item[0])):
            if float(ts) < self.hidden_before:
                continue
            replies = [m for m in messages.values() if _is_reply(m) and m["thread_ts"] == ts]
            more = {"reply_count": len(replies), "thread_ts": ts} if replies else {}
            found.append({**message, **more})
        return found

    def _replies(self, channel_id: str, ts: str) -> list[dict[str, Any]]:
        messages = self.channels[channel_id].messages.values()
        return [m for m in messages if _is_reply(m) and m["thread_ts"] == ts]

    def _page(self, items: list[Any], values: dict[str, Any], name: str) -> dict[str, Any]:
        size = min(self.page_size, int(values["limit"]))
        start = int(values.get("cursor", "0"))
        page: dict[str, Any] = {name: items[start : start + size]}
        more = start + size < len(items)
        if name == "messages":
            page["has_more"] = more
        page["response_metadata"] = {"next_cursor": str(start + size) if more else ""}
        return page

    def _conversations_create(self, me: str, values: dict[str, Any]) -> dict[str, Any] | str:
        if any(c.name == values["name"] for c in self.channels.values()):
            return "name_taken"
        channel_id = f"CNEW{len(self.channels):03}"
        self.add_channel(channel_id, values["name"], values["is_private"], members={me})
        self.channels[channel_id].creator = me
        return {"channel": self._info(self.channels[channel_id], me)}

    def _conversations_join(self, me: str, values: dict[str, Any]) -> dict[str, Any]:
        self._arrive(values["channel"], me)
        return {}

    def _conversations_invite(self, me: str, values: dict[str, Any]) -> dict[str, Any] | str:
        if values["users"] in self.channels[values["channel"]].members:
            return "already_in_channel"
        self._arrive(values["channel"], values["users"])
        return {}

    def _arrive(self, channel_id: str, user: str) -> None:
        if user not in self.channels[channel_id].members:
            self.channels[channel_id].members.add(user)
            self.say(channel_id, "has joined the channel", user=user, subtype="channel_join")

    def _conversations_setTopic(self, me: str, values: dict[str, Any]) -> dict[str, Any]:
        self.channels[values["channel"]].topic = values["topic"]
        return {}

    def _chat_postMessage(self, me: str, values: dict[str, Any]) -> dict[str, Any]:
        more = {"subtype": "bot_message", "username": values["username"]}
        if "metadata" in values:
            more["metadata"] = values["metadata"]
        text = values["text"].replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
        ts = self.say(values["channel"], text, values.get("thread_ts"), me, **more)
        return {"channel": values["channel"], "ts": ts}


def _is_reply(message: dict[str, Any]) -> bool:
    return bool(message.get("thread_ts", message["ts"]) != message["ts"])


def as_slack_writes(text: str) -> str:
    """The markup that Slack adds to a text that somebody typed."""
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    text = re.sub(r"https?://\S+", r"<\g<0>>", text)
    return re.sub(r"(?<![\w/.<@-])(?:[\w-]+\.)+(?:com|org)\b", r"<http://\g<0>|\g<0>>", text)


class FakeSocket:
    """One connection. It greets like the real one and gives out what is pushed."""

    def __init__(self) -> None:
        self.waiting: queue.SimpleQueue[str | Exception] = queue.SimpleQueue()
        self.sent: list[dict[str, Any]] = []
        self.closed = False
        self.waiting.put(json.dumps({"type": "hello", "num_connections": 1}))

    def push(self, event: dict[str, Any]) -> None:
        number = f"envelope-{id(event)}"
        payload = {"type": "event_callback", "event": event}
        self.waiting.put(
            json.dumps({"type": "events_api", "envelope_id": number, "payload": payload})
        )

    def end(self, reason: str = "refresh_requested") -> None:
        self.waiting.put(json.dumps({"type": "disconnect", "reason": reason}))

    def recv(self, timeout: float | None = None) -> str | bytes:
        try:
            message = self.waiting.get(timeout=0.01)
        except queue.Empty:
            raise TimeoutError from None
        if isinstance(message, Exception):
            raise message
        return message

    def send(self, message: str) -> None:
        self.sent.append(json.loads(message))

    def close(self) -> None:
        self.closed = True

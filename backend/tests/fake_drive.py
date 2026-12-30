"""A small Google Drive that lives in memory and answers HTTP requests without a network.

It behaves like the real one where the sync depends on it: versions that rise, a list of changes
with pages, folders that pass the trash on to what is in them, and lost access as a 404. It
can also misbehave on request.
"""

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs

import httpx2

from copilot.drive.api import DOCUMENT, FOLDER, Drive
from copilot.drive.folders import TopFolders
from copilot.drive.tokens import TOKEN_URL
from copilot.permissions import load_permissions

ROOT = "root-folder"
LABELS = load_permissions().labels

type Answer = httpx2.Response | Exception
type Fault = Callable[[httpx2.Request], Answer | None]


def top(label: str) -> str:
    """The ID of the top folder with this label. The name of the folder does not matter."""
    return f"top-{label}"


FOLDERS = TopFolders(ROOT, {top(label): label for label in LABELS})


class FixedTokens:
    def __init__(self) -> None:
        self.renewed = 0

    def current(self) -> str:
        return f"token-{self.renewed}"

    def renew(self) -> None:
        self.renewed += 1


@dataclass
class Item:
    id: str
    name: str
    mime_type: str
    parent: str | None
    text: str = ""
    trashed: bool = False
    shared: bool = True
    version: int = 1
    created: datetime = datetime(2026, 1, 5, tzinfo=UTC)
    modified: datetime = datetime(2026, 1, 6, tzinfo=UTC)
    properties: dict[str, str] = field(default_factory=dict)


def error(status: int, reason: str = "", **headers: str) -> httpx2.Response:
    body = {"error": {"code": status, "errors": [{"reason": reason}], "message": "secret-message"}}
    return httpx2.Response(status, json=body, headers=headers)


class FakeDrive:
    def __init__(self) -> None:
        self.items: dict[str, Item] = {}
        self.log: list[tuple[str, datetime]] = []
        self.now = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
        self.requests: list[httpx2.Request] = []
        self.faults: list[Fault] = []
        self.page_size = 1000
        self.first_position = 100
        self.permissions: dict[str, list[dict[str, str]]] = {}
        # Whether a change of a folder also reports what is in it. The real one does it for a
        # folder in the trash and for lost access, but not for a move. Google promises nothing.
        self.reports_contents = False
        self.accepted_token: str | None = None
        # How many times the date of a file is overwritten after it was set. The real one does
        # this for some files, because it is still busy with the conversion.
        self.overwrites_dates = 0
        # The real one did this once, with a folder that held nothing but the app's own files.
        self.refuses_to_share = False
        # The real one passes the trash on to the files of a folder some time later. Until then
        # they still show the old state, which is kept here.
        self.trash_is_late = False
        self._late: dict[str, bool] = {}
        self.add_folder(ROOT, "Larkfield Logistics", None)
        for label in LABELS:
            self.add_folder(top(label), label.title(), ROOT)

    def client(self) -> httpx2.Client:
        return httpx2.Client(transport=httpx2.MockTransport(self.answer))

    def drive(self, tokens: FixedTokens | None = None) -> Drive:
        self.waits: list[float] = []
        return Drive(self.client(), tokens or FixedTokens(), self.waits.append)

    # What people do in Drive

    def add_folder(self, file_id: str, name: str, parent: str | None) -> str:
        return self._add(Item(file_id, name, FOLDER, parent))

    def add(
        self, file_id: str, parent: str | None, text: str, name: str = "Gate", **more: Any
    ) -> str:
        return self._add(Item(file_id, name, DOCUMENT, parent, text, **more))

    def _add(self, item: Item) -> str:
        self.items[item.id] = item
        self._changed(item)
        return item.id

    def edit(self, file_id: str, text: str) -> None:
        self.items[file_id].text = text
        self.items[file_id].modified = self.tick()
        self._changed(self.items[file_id])

    def rename(self, file_id: str, name: str) -> None:
        self.items[file_id].name = name
        self.items[file_id].modified = self.tick()
        self._changed(self.items[file_id])

    def move(self, file_id: str, parent: str | None) -> None:
        """Like the real one, a move does not count as an edit."""
        self.items[file_id].parent = parent
        self._changed(self.items[file_id])

    def trash(self, file_id: str, trashed: bool = True) -> None:
        if self.trash_is_late:
            for name in self.contents(file_id):
                self._late[name] = self._trashed(self.items[name])
        self.items[file_id].trashed = trashed
        self._changed(self.items[file_id])

    def pass_the_trash_on(self) -> None:
        """The files catch up with their folders, and now they are reported too."""
        late = list(self._late)
        self._late.clear()
        for name in late:
            self._changed(self.items[name])

    def touch(self, file_id: str) -> None:
        """Google changes something about a file on its own, and only the version shows it."""
        self._changed(self.items[file_id])

    def delete(self, file_id: str) -> None:
        gone = [file_id, *self.contents(file_id)]
        for name in gone:
            del self.items[name]
        for name in gone if self.reports_contents else [file_id]:
            self.log.append((name, self.tick()))

    def share(self, file_id: str, shared: bool) -> None:
        self.items[file_id].shared = shared
        self._changed(self.items[file_id])

    def contents(self, file_id: str) -> list[str]:
        below = [item.id for item in self.items.values() if item.parent == file_id]
        return below + [name for child in below for name in self.contents(child)]

    def tick(self) -> datetime:
        self.now += timedelta(seconds=1)
        return self.now

    def _changed(self, item: Item) -> None:
        item.version += 1
        self.log.append((item.id, self.tick()))
        if self.reports_contents:
            self.log += [(name, self.now) for name in self.contents(item.id)]

    # What misbehaves

    def fail(self, part: str, answer: Answer, times: int = 1, skip: int = 0) -> None:
        """Answer the next requests whose address contains the part with something else."""
        left = [skip, times]

        def fault(request: httpx2.Request) -> Answer | None:
            if part not in f"{request.method} {request.url}" or left[1] == 0:
                return None
            if left[0]:
                left[0] -= 1
                return None
            left[1] -= 1
            return answer

        self.faults.append(fault)

    def count(self, part: str) -> int:
        return sum(part in f"{request.method} {request.url}" for request in self.requests)

    # What Drive answers

    def answer(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        for fault in self.faults:
            answer = fault(request)
            if isinstance(answer, Exception):
                raise answer
            if answer is not None:
                return answer
        if str(request.url) == TOKEN_URL:
            return httpx2.Response(200, json={"access_token": "token-0", "expires_in": 3600})
        sent = request.headers["Authorization"].removeprefix("Bearer ")
        if self.accepted_token is not None and sent != self.accepted_token:
            return error(401, "authError")
        path = request.url.path.removeprefix("/upload").removeprefix("/drive/v3")
        params = {name: values[0] for name, values in parse_qs(request.url.query.decode()).items()}
        if path == "/changes/startPageToken":
            position = str(self.first_position + len(self.log))
            return httpx2.Response(200, json={"startPageToken": position})
        if path == "/changes":
            return self._change_page(int(params["pageToken"]))
        if path == "/files":
            return self._list(params) if request.method == "GET" else self._create(request)
        found = re.fullmatch(r"/files/([^/]+)(/export|/permissions)?", path)
        assert found, path
        item = self.items.get(found[1])
        if item is None or not self._visible(item):
            return error(404, "notFound")
        if found[2] == "/permissions":
            return self._permissions(item, request)
        if found[2] == "/export":
            assert params["mimeType"] == "text/markdown"
            if item.mime_type != DOCUMENT:
                return error(403, "fileNotExportable")
            return httpx2.Response(200, content=as_google_writes(item.text).encode())
        if request.method == "PATCH":
            return self._update(item, request, params)
        return httpx2.Response(200, json=self._json(item))

    def _visible(self, item: Item) -> bool:
        above = self.items.get(item.parent) if item.parent else None
        return item.shared and (above is None or self._visible(above))

    def _trashed(self, item: Item) -> bool:
        if item.id in self._late:
            return self._late[item.id]
        above = self.items.get(item.parent) if item.parent else None
        return item.trashed or (above is not None and self._trashed(above))

    def _json(self, item: Item) -> dict[str, Any]:
        return {
            "id": item.id,
            "name": item.name,
            "mimeType": item.mime_type,
            **({"parents": [item.parent]} if item.parent else {}),
            "trashed": self._trashed(item),
            "version": str(item.version),
            "createdTime": item.created.isoformat().replace("+00:00", "Z"),
            "modifiedTime": item.modified.isoformat().replace("+00:00", "Z"),
            "properties": item.properties,
            "owners": [{"displayName": "Test Owner"}],
        }

    def _list(self, params: dict[str, str]) -> httpx2.Response:
        assert params.get("q") in (None, "trashed = false")
        items = [item for item in self.items.values() if self._visible(item)]
        if "q" in params:
            items = [item for item in items if not self._trashed(item)]
        start = int(params.get("pageToken", "0"))
        page = {
            "files": [self._json(item) for item in items[start : start + self.page_size]],
            "incompleteSearch": False,
        }
        if start + self.page_size < len(items):
            page["nextPageToken"] = str(start + self.page_size)
        return httpx2.Response(200, json=page)

    def _change_page(self, position: int) -> httpx2.Response:
        start = position - self.first_position
        if start < 0:
            return error(400, "invalid")
        changes = []
        for file_id, when in self.log[start : start + self.page_size]:
            item = self.items.get(file_id)
            change = {"changeType": "file", "fileId": file_id, "time": when.isoformat()}
            if item is None or not self._visible(item):
                changes.append({**change, "removed": True})
            else:
                changes.append({**change, "removed": False, "file": self._json(item)})
        page: dict[str, Any] = {"changes": changes}
        if start + self.page_size < len(self.log):
            page["nextPageToken"] = str(position + self.page_size)
        else:
            page["newStartPageToken"] = str(self.first_position + len(self.log))
        return httpx2.Response(200, json=page)

    def _create(self, request: httpx2.Request) -> httpx2.Response:
        metadata, text = _sent(request)
        item = Item(
            id=f"file-{len(self.items)}",
            name=metadata["name"],
            mime_type=metadata["mimeType"],
            parent=metadata.get("parents", [None])[0],
            text=text,
            properties=metadata.get("properties", {}),
            modified=self.now,
        )
        if "createdTime" in metadata:
            item.created = datetime.fromisoformat(metadata["createdTime"])
        # The real one ignores the date of the last change when it converts a text.
        if "modifiedTime" in metadata and not text:
            item.modified = datetime.fromisoformat(metadata["modifiedTime"])
        self._add(item)
        return httpx2.Response(200, json=self._json(item))

    def _update(
        self, item: Item, request: httpx2.Request, params: dict[str, str]
    ) -> httpx2.Response:
        metadata, text = _sent(request)
        if "addParents" in params:
            assert params["removeParents"] == item.parent
            self.move(item.id, params["addParents"])
        if "name" in metadata:
            self.rename(item.id, metadata["name"])
        if text:
            self.edit(item.id, text)
        if "modifiedTime" in metadata:
            item.modified = datetime.fromisoformat(metadata["modifiedTime"])
            if self.overwrites_dates:
                self.overwrites_dates -= 1
                item.modified = self.tick()
        if "properties" in metadata:
            merged = {**item.properties, **metadata["properties"]}
            item.properties = {k: v for k, v in merged.items() if v is not None}
            self._changed(item)
        if "trashed" in metadata:
            self.trash(item.id, metadata["trashed"])
        return httpx2.Response(200, json=self._json(item))

    def _permissions(self, item: Item, request: httpx2.Request) -> httpx2.Response:
        shared = self.permissions.setdefault(item.id, [])
        if request.method == "GET":
            return httpx2.Response(200, json={"permissions": shared})
        assert request.url.params["sendNotificationEmail"] == "false"
        if self.refuses_to_share:
            return error(403, "appNotAuthorizedToChild")
        shared.append(json.loads(request.content))
        return httpx2.Response(200, json={"id": "1"})


def _sent(request: httpx2.Request) -> tuple[dict[str, Any], str]:
    """The metadata and the text of a request that writes."""
    kind = request.headers["Content-Type"]
    if kind == "application/json":
        return json.loads(request.content), ""
    boundary = kind.partition("boundary=")[2]
    _, metadata, text, end = request.content.decode().split(f"--{boundary}")
    assert end == "--\r\n"
    return (
        json.loads(metadata.partition("\r\n\r\n")[2]),
        text.partition("\r\n\r\n")[2].removesuffix("\r\n"),
    )


def _as_link(address: re.Match[str]) -> str:
    return f"[{address[0].replace('.', chr(92) + '.', 1)}](http://{address[0]})"


def as_google_writes(markdown: str) -> str:
    """The same text the way the real export wrote it: no line end at the end, and all of this."""
    lines: list[str] = []
    number = 0
    for original in markdown.strip("\n").split("\n"):
        line = original.replace("$", "\\$")
        if line.startswith("1. "):
            number += 1
            line = f"{number}. {line[3:]}"
        elif line:
            number = 0
        if re.fullmatch(r"\|(?: --- \|)+", line):
            line = line.replace(" --- ", " :---- ")
        line = re.sub(r"\bwww\.[\w.]+\w", _as_link, line)
        # Two spaces at the end of each list item that another one follows.
        if lines and _is_item(line) and _is_item(lines[-1]):
            lines[-1] += "  "
        lines.append(line)
    return "\n".join(lines)


def _is_item(line: str) -> bool:
    return re.match(r"- |\d+\. ", line) is not None

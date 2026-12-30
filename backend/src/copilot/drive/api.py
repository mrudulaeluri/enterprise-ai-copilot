"""A small client for the parts of the Google Drive API that this project needs.

There is no method that deletes a file or empties the trash, on purpose.

Every list is complete or an error. A page that is missing, or a search that Google calls
incomplete, never looks like a shorter list.
"""

import json
import logging
import random
import secrets
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import httpx2

from copilot.drive.tokens import Tokens

logger = logging.getLogger(__name__)

FOLDER = "application/vnd.google-apps.folder"
DOCUMENT = "application/vnd.google-apps.document"
SHORTCUT = "application/vnd.google-apps.shortcut"
MARKDOWN = "text/markdown"

_FILES = "https://www.googleapis.com/drive/v3/files"
_CHANGES = "https://www.googleapis.com/drive/v3/changes"
_UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"

_FIELDS = (
    "id,name,mimeType,parents,trashed,version,createdTime,modifiedTime,properties,"
    "owners(displayName)"
)
_RATE_LIMITS = {"rateLimitExceeded", "userRateLimitExceeded", "sharingRateLimitExceeded"}
_TRIES = 7
_LONGEST_WAIT = 64.0


class DriveError(Exception):
    """A request failed. The text has the status and Google's reason, and never an answer."""

    def __init__(self, action: str, status: int | None, reason: str) -> None:
        super().__init__(f"{action} failed: {status or 'no answer'} {reason}".strip())
        self.status = status
        self.reason = reason

    @property
    def may_have_worked(self) -> bool:
        """Without a clear answer, Drive may have done what was asked."""
        return self.status is None or self.status >= 500

    @property
    def is_temporary(self) -> bool:
        return self.may_have_worked or self.status in (401, 429) or self.reason in _RATE_LIMITS


@dataclass(frozen=True, slots=True, kw_only=True)
class DriveFile:
    """A file or a folder, without its text."""

    id: str
    name: str
    mime_type: str
    parents: tuple[str, ...]
    trashed: bool
    # Rises with every change to the file, also with a move.
    version: int
    created: datetime
    modified: datetime
    properties: Mapping[str, str] = field(default_factory=dict)
    owner: str = ""

    @property
    def is_folder(self) -> bool:
        return self.mime_type == FOLDER

    @property
    def is_document(self) -> bool:
        return self.mime_type == DOCUMENT


@dataclass(frozen=True, slots=True, kw_only=True)
class Change:
    file_id: str
    time: datetime
    # The state of the file, or None if it was deleted or is no longer shared.
    file: DriveFile | None


class Drive:
    def __init__(
        self, http: httpx2.Client, tokens: Tokens, sleep: Callable[[float], None] = time.sleep
    ) -> None:
        self._http = http
        self._tokens = tokens
        self._sleep = sleep

    # Reading

    def get(self, file_id: str) -> DriveFile | None:
        """The file as it is now. None if it does not exist or is not shared with us."""
        try:
            answer = self._json("GET", f"{_FILES}/{file_id}", "get", params={"fields": _FIELDS})
        except DriveError as error:
            if error.status == 404:
                return None
            raise
        return _file(answer)

    def list_files(self, query: str = "") -> list[DriveFile]:
        """Every file and folder that this identity can see."""
        params = {
            "corpora": "user",
            "spaces": "drive",
            "pageSize": "1000",
            "fields": f"nextPageToken,incompleteSearch,files({_FIELDS})",
            **({"q": query} if query else {}),
        }
        files: dict[str, DriveFile] = {}
        for page in self._pages(_FILES, "list", params):
            if page.get("incompleteSearch"):
                raise DriveError("list", 200, "incompleteSearch")
            files |= {item["id"]: _file(item) for item in _items(page, "files", "list")}
        return list(files.values())

    def start_position(self) -> str:
        """Where the list of changes ends now."""
        answer = self._json("GET", f"{_CHANGES}/startPageToken", "start position")
        return _text(answer, "startPageToken", "start position")

    def changes(self, position: str) -> tuple[list[Change], str]:
        """Everything that has changed since the position, the oldest first, and the new one."""
        params = {
            "pageToken": position,
            "spaces": "drive",
            "pageSize": "1000",
            "includeRemoved": "true",
            # The files belong to the uploader, so they are not in the reader's own Drive.
            "restrictToMyDrive": "false",
            "fields": "nextPageToken,newStartPageToken,"
            f"changes(changeType,fileId,removed,time,file({_FIELDS}))",
        }
        changes = []
        page: dict[str, Any] = {}
        for page in self._pages(_CHANGES, "changes", params):
            for item in _items(page, "changes", "changes"):
                if item.get("changeType", "file") == "file":
                    gone = item.get("removed", False) or "file" not in item
                    changes.append(
                        Change(
                            file_id=item["fileId"],
                            time=datetime.fromisoformat(item["time"]),
                            file=None if gone else _file(item["file"]),
                        )
                    )
        # Google only sends this with the last page.
        return changes, _text(page, "newStartPageToken", "changes")

    def export_markdown(self, file_id: str, tries: int = _TRIES) -> str:
        """The text of a Google Doc."""
        params = {"mimeType": MARKDOWN}
        url = f"{_FILES}/{file_id}/export"
        return self._request("GET", url, "export", tries=tries, params=params).content.decode()

    # Writing, which only the uploader may do

    def create(self, metadata: Mapping[str, Any], markdown: str | None = None) -> DriveFile:
        """Create a folder, or a Google Doc from Markdown.

        If there is no clear answer it is not repeated, because that could create a second file.
        """
        return self._write("POST", "", "create", metadata, markdown, {})

    def update(
        self,
        file_id: str,
        metadata: Mapping[str, Any],
        markdown: str | None = None,
        *,
        move: tuple[str, str] | None = None,
    ) -> DriveFile:
        """Change a file. move is the ID of the old folder and of the new one.

        New metadata alone can be sent twice without harm, so it is repeated after a problem.
        """
        params = {"removeParents": move[0], "addParents": move[1]} if move else {}
        repeat = markdown is None and move is None
        return self._write("PATCH", f"/{file_id}", "update", metadata, markdown, params, repeat)

    def readers(self, file_id: str) -> set[str]:
        """The addresses that the file itself is shared with as a viewer."""
        params = {"fields": "nextPageToken,permissions(type,role,emailAddress)", "pageSize": "100"}
        return {
            str(item.get("emailAddress", "")).casefold()
            for page in self._pages(f"{_FILES}/{file_id}/permissions", "permissions", params)
            for item in _items(page, "permissions", "permissions")
            if item.get("type") == "user" and item.get("role") == "reader"
        }

    def share_with_reader(self, file_id: str, address: str) -> None:
        """Without an email. A repeated request changes nothing."""
        self._request(
            "POST",
            f"{_FILES}/{file_id}/permissions",
            "share",
            params={"sendNotificationEmail": "false", "fields": "id"},
            json={"type": "user", "role": "reader", "emailAddress": address},
        )

    def _write(
        self,
        method: str,
        path: str,
        action: str,
        metadata: Mapping[str, Any],
        markdown: str | None,
        params: Mapping[str, str],
        repeat: bool = False,
    ) -> DriveFile:
        params = {**params, "fields": _FIELDS}
        if markdown is None:
            answer = self._json(
                method, _FILES + path, action, repeat=repeat, params=params, json=dict(metadata)
            )
            return _file(answer)
        boundary = secrets.token_hex(16)
        body = (
            f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n"
            f"{json.dumps(dict(metadata))}\r\n"
            f"--{boundary}\r\nContent-Type: {MARKDOWN}; charset=UTF-8\r\n\r\n"
            f"{markdown}\r\n--{boundary}--\r\n"
        )
        answer = self._json(
            method,
            _UPLOAD + path,
            action,
            repeat=False,
            params={**params, "uploadType": "multipart"},
            content=body.encode(),
            headers={"Content-Type": f"multipart/related; boundary={boundary}"},
        )
        return _file(answer)

    # Requests

    def _pages(self, url: str, action: str, params: dict[str, str]) -> Iterator[dict[str, Any]]:
        while True:
            page = self._json("GET", url, action, params=params)
            yield page
            if not page.get("nextPageToken"):
                return
            params = {**params, "pageToken": page["nextPageToken"]}

    def _json(self, method: str, url: str, action: str, **options: Any) -> dict[str, Any]:
        response = self._request(method, url, action, **options)
        try:
            answer = response.json()
        except ValueError:
            answer = None
        if not isinstance(answer, dict):
            raise DriveError(action, response.status_code, "unreadableAnswer")
        return answer

    def _request(
        self,
        method: str,
        url: str,
        action: str,
        *,
        repeat: bool = True,
        tries: int = _TRIES,
        headers: Mapping[str, str] | None = None,
        **options: Any,
    ) -> httpx2.Response:
        """Repeats a request that hit a rate limit or a problem on the way, with growing waits.

        repeat=False is for requests that must not happen twice. They are only repeated after
        an answer that says that nothing was done.
        """
        renewed = False
        for attempt in range(1, tries + 1):
            sent = {**(headers or {}), "Authorization": f"Bearer {self._tokens.current()}"}
            asked_wait = 0.0
            try:
                response = self._http.request(method, url, headers=sent, **options)
            except httpx2.TransportError as problem:
                error = DriveError(action, None, type(problem).__name__)
            else:
                if response.is_success:
                    return response
                error = DriveError(action, response.status_code, _reason(response))
                if error.status == 401 and not renewed:
                    renewed = True
                    self._tokens.renew()
                    continue
                asked_wait = _retry_after(response)
            if not error.is_temporary or error.status == 401 or attempt == tries:
                raise error
            if error.may_have_worked and not repeat:
                raise error
            wait = min(2.0 ** (attempt - 1), _LONGEST_WAIT) + random.random()  # noqa: S311
            wait = max(wait, min(asked_wait, _LONGEST_WAIT))
            logger.warning("%s, next try in %.0f seconds", error, wait)
            self._sleep(wait)
        raise error


def _reason(response: httpx2.Response) -> str:
    """Google's code for the problem. The message next to it may contain a file ID."""
    try:
        reason = response.json()["error"]["errors"][0]["reason"]
    except (ValueError, KeyError, IndexError, TypeError):
        return ""
    return reason if isinstance(reason, str) and reason.isalnum() else ""


def _retry_after(response: httpx2.Response) -> float:
    value = response.headers.get("Retry-After", "")
    return float(value) if value.isdigit() else 0.0


def _items(page: dict[str, Any], name: str, action: str) -> list[dict[str, Any]]:
    """The entries of a page. A page without the field is not an empty one."""
    items = page.get(name)
    if not isinstance(items, list):
        raise DriveError(action, 200, "unreadableAnswer")
    return items


def _text(answer: dict[str, Any], name: str, action: str) -> str:
    value = answer.get(name)
    if not isinstance(value, str) or not value:
        raise DriveError(action, 200, "unreadableAnswer")
    return value


def _file(item: dict[str, Any]) -> DriveFile:
    try:
        return DriveFile(
            id=item["id"],
            name=item["name"],
            mime_type=item["mimeType"],
            parents=tuple(item.get("parents", ())),
            trashed=item["trashed"],
            version=int(item["version"]),
            created=datetime.fromisoformat(item["createdTime"]),
            modified=datetime.fromisoformat(item["modifiedTime"]),
            properties=item.get("properties", {}),
            owner=(item.get("owners") or [{}])[0].get("displayName", ""),
        )
    except (KeyError, ValueError, TypeError, AttributeError):
        raise DriveError("reading a file", 200, "unreadableAnswer") from None

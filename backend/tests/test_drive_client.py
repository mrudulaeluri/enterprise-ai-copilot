"""Tests for the Drive client, the sign-in, labels and Markdown. Nothing reaches a network."""

import base64
import contextlib
import hashlib
import json
import logging
import stat
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from urllib.request import urlopen

import httpx2
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fake_drive import FOLDERS, ROOT, FakeDrive, FixedTokens, error, top
from google.auth import jwt

from copilot.config import DriveSettings
from copilot.drive import login, tokens
from copilot.drive.api import Drive, DriveError
from copilot.drive.folders import (
    FolderError,
    Place,
    find_place,
    load_top_folders,
    save_top_folders,
)
from copilot.drive.markdown import from_google, join_wrapped_lines
from copilot.drive.tokens import ServiceAccountTokens, SignInError, UploaderTokens


def key_pair() -> tuple[str, str]:
    """A new key for each run, so that no key is ever in the repository."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    public = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return private.decode(), public.decode()


@pytest.fixture
def settings(tmp_path: Path) -> DriveSettings:
    settings = DriveSettings(drive_folder=tmp_path / "drive")
    settings.uploader_file.parent.mkdir()
    client = {"installed": {"client_id": "client-1", "client_secret": "hush-client"}}
    settings.uploader_file.write_text(json.dumps(client), encoding="utf-8")
    return settings


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(time, "sleep", lambda seconds: None)


def answering(*answers: httpx2.Response | Exception) -> tuple[httpx2.Client, list[httpx2.Request]]:
    """A client that gives these answers one after the other."""
    left, requests = list(answers), []

    def answer(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        result = left.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    return httpx2.Client(transport=httpx2.MockTransport(answer)), requests


def token(name: str = "access", expires_in: int = 3600) -> httpx2.Response:
    return httpx2.Response(200, json={"access_token": name, "expires_in": expires_in})


# Tokens


def test_reader_signs_a_request_for_read_access_only(settings: DriveSettings) -> None:
    private, public = key_pair()
    # A changed address in the file must not redirect the signed statement.
    info = {
        "client_email": "reader@example.com",
        "private_key": private,
        "private_key_id": "1",
        "token_uri": "https://evil.example/token",
    }
    settings.reader_file.write_text(json.dumps(info), encoding="utf-8")
    http, requests = answering(token("a", 3600), token("b", 60), token("c"))
    reader = ServiceAccountTokens(http, settings.reader_file)

    assert [reader.current(), reader.current()] == ["a", "a"]
    [request] = requests
    assert str(request.url) == "https://oauth2.googleapis.com/token"
    sent = parse_qs(request.content.decode())
    claims = jwt.decode(sent["assertion"][0], certs=public, audience=tokens.TOKEN_URL)  # type: ignore[no-untyped-call]
    assert claims["scope"] == "https://www.googleapis.com/auth/drive.readonly"
    assert claims["exp"] - claims["iat"] == 3600

    reader.renew()
    assert reader.current() == "b"
    assert reader.current() == "c"  # The last one was about to expire.


def test_uploader_uses_the_stored_refresh_token(settings: DriveSettings) -> None:
    http, requests = answering(httpx2.ConnectError("down"), error(503), token())
    with pytest.raises(SignInError, match="make drive-login"):
        UploaderTokens(http, settings.uploader_file, settings.uploader_token_file)
    tokens.write_private(settings.uploader_token_file, {"refresh_token": "hush-refresh"})

    uploader = UploaderTokens(http, settings.uploader_file, settings.uploader_token_file)

    assert uploader.current() == "access"
    assert len(requests) == 3
    assert parse_qs(requests[-1].content.decode())["refresh_token"] == ["hush-refresh"]


@pytest.mark.parametrize(
    ("answer", "text"),
    [
        (httpx2.Response(400, json={"error": "invalid_grant"}), "run: make drive-login"),
        (httpx2.Response(401, json={"error": "hush-answer"}), "status 401"),
        (httpx2.Response(200, json={"hush-answer": 1}), "unexpected answer"),
    ],
)
def test_refused_sign_in_quotes_nothing(
    settings: DriveSettings, answer: httpx2.Response, text: str
) -> None:
    tokens.write_private(settings.uploader_token_file, {"refresh_token": "hush-refresh"})
    http, _ = answering(answer)
    uploader = UploaderTokens(http, settings.uploader_file, settings.uploader_token_file)

    with pytest.raises(SignInError, match=text) as problem:
        uploader.current()

    assert "hush" not in str(problem.value)


@pytest.mark.parametrize(
    "content",
    [
        "hush, no JSON",
        "[]",
        '{"client_email": "hush"}',
        '{"client_email":"a","private_key":"hush"}',
    ],
)
def test_broken_credential_file_is_not_quoted(settings: DriveSettings, content: str) -> None:
    settings.reader_file.write_text(content, encoding="utf-8")

    with pytest.raises(SignInError, match=r"drive-reader\.json") as problem:
        ServiceAccountTokens(answering()[0], settings.reader_file)

    assert "hush" not in str(problem.value)


# Sign-in


def sign_in(
    settings: DriveSettings, visit: Callable[[str, dict[str, str]], None], *answers: httpx2.Response
) -> tuple[list[str], list[httpx2.Request]]:
    """Run the sign-in, and visit its address as the browser would."""
    http, requests = answering(*answers)
    shown: list[str] = []

    def show(text: str) -> None:
        shown.append(text)
        if "https://" in text:
            address = next(line for line in text.splitlines() if line.startswith("https://"))
            query = {k: v[0] for k, v in parse_qs(urlsplit(address).query).items()}
            threading.Thread(target=visit, args=(query["redirect_uri"], query)).start()

    login.sign_in(settings, http, show, patience=60)
    return shown, requests


def open_page(address: str) -> None:
    assert address.startswith("http://127.0.0.1:")
    with contextlib.suppress(OSError):
        urlopen(address, timeout=60).close()  # noqa: S310


GRANTED = {
    "access_token": "hush-access",
    "expires_in": 3600,
    "refresh_token": "hush-refresh",
    "scope": tokens.UPLOAD_SCOPE,
}


def test_login_stores_the_token_for_its_owner_only(settings: DriveSettings) -> None:
    seen: dict[str, str] = {}

    def visit(address: str, query: dict[str, str]) -> None:
        seen.update(query)
        open_page(f"{address}/favicon.ico")
        open_page(f"{address}/?code=forged&state=wrong")
        open_page(f"{address}/?code=right&state={query['state']}")

    shown, [request] = sign_in(settings, visit, httpx2.Response(200, json=GRANTED))

    assert seen["scope"] == "https://www.googleapis.com/auth/drive.file"
    sent = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
    assert sent["code"] == "right"
    digest = hashlib.sha256(sent["code_verifier"].encode()).digest()
    assert base64.urlsafe_b64encode(digest).decode().rstrip("=") == seen["code_challenge"]
    path = settings.uploader_token_file
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert json.loads(path.read_text(encoding="utf-8"))["refresh_token"] == GRANTED["refresh_token"]
    assert "hush" not in "".join(shown)
    assert sorted(p.name for p in path.parent.iterdir()) == [
        "drive-token.json",
        "drive-uploader.json",
    ]


@pytest.mark.parametrize(
    "answer", [{**GRANTED, "scope": "openid"}, {**GRANTED, "refresh_token": None}]
)
def test_login_without_the_permission_stores_nothing(
    settings: DriveSettings, answer: dict[str, object]
) -> None:
    def visit(address: str, query: dict[str, str]) -> None:
        open_page(f"{address}/?code=c&state={query['state']}")

    with pytest.raises(SignInError, match="run the command again"):
        sign_in(settings, visit, httpx2.Response(200, json=answer))

    assert not settings.uploader_token_file.exists()


def test_cancelled_login(settings: DriveSettings) -> None:
    def visit(address: str, query: dict[str, str]) -> None:
        open_page(f"{address}/?error=access_denied&state={query['state']}")

    with pytest.raises(SignInError, match="cancelled"):
        sign_in(settings, visit)


# Requests


def test_error_shows_the_reason_and_nothing_else(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    google = FakeDrive()
    google.fail("/files/x", error(403, "insufficientFilePermissions"))

    with pytest.raises(DriveError) as problem:
        google.drive().get("x")

    assert str(problem.value) == "get failed: 403 insufficientFilePermissions"
    assert not problem.value.is_temporary
    assert "secret-message" not in caplog.text and "token-" not in caplog.text


def test_waits_grow_and_end() -> None:
    google = FakeDrive()
    google.fail("/files/x", error(429), times=100)

    with pytest.raises(DriveError):
        google.drive().get("x")

    assert [int(wait) for wait in google.waits] == [1, 2, 4, 8, 16, 32]


def test_second_refusal_of_a_token_is_an_error() -> None:
    google = FakeDrive()
    google.accepted_token = "never"  # noqa: S105
    given = FixedTokens()

    with pytest.raises(DriveError, match="401"):
        google.drive(given).get(ROOT)

    assert given.renewed == 1


def test_missing_file_is_none_but_an_error_is_not() -> None:
    google = FakeDrive()
    assert google.drive().get("unknown") is None
    google.fail("/files/unknown", error(500), times=100)

    with pytest.raises(DriveError):
        google.drive().get("unknown")


def test_client_cannot_delete() -> None:
    names = [name for name in dir(Drive) if "delete" in name.lower() or "empty" in name.lower()]

    assert names == []


# Labels


def place(google: FakeDrive, file_id: str) -> Place:
    drive = google.drive()
    file = drive.get(file_id)
    assert file is not None
    return find_place(file, FOLDERS, drive.get)


def test_label_comes_from_the_top_folder_at_any_depth() -> None:
    google = FakeDrive()
    google.add_folder("a", "General", top("finance"))
    google.add_folder("b", "general", "a")
    google.add("d1", "b", "", properties={"label": "general"})

    assert place(google, "d1") == Place("finance", "Finance/General/general")


@pytest.mark.parametrize(
    ("parent", "problem"),
    [
        (None, "outside"),
        (ROOT, "directly in the root"),
        ("unlabeled", "without a label"),
        ("alone", "outside"),
        ("missing", "unknown folder"),
        ("loop-a", "unknown folder"),
        ("document", "unknown folder"),
        ("trashed", "trash"),
    ],
)
def test_file_without_a_clear_place_has_no_label(parent: str | None, problem: str) -> None:
    google = FakeDrive()
    google.add_folder("unlabeled", "Finance", ROOT)
    google.add_folder("alone", "Finance", None)
    google.add_folder("trashed", "Plans", top("finance"))
    google.trash("trashed")
    google.add("document", top("finance"), "")
    google.add("d1", None, "")
    drive = google.drive()
    known = {name: drive.get(name) for name in google.items}
    file, folder = known["d1"], known["alone"]
    assert file and folder
    known["loop-a"] = replace(folder, id="loop-a", parents=("loop-b",))
    known["loop-b"] = replace(folder, id="loop-b", parents=("loop-a",))

    found = find_place(replace(file, parents=(parent,) if parent else ()), FOLDERS, known.get)

    assert found.label is None
    assert problem in found.problem


def test_nothing_has_a_label_without_the_root() -> None:
    google = FakeDrive()
    google.add("d1", top("general"), "")
    drive = google.drive()
    file = drive.get("d1")
    assert file is not None

    found = find_place(file, FOLDERS, lambda name: None if name == ROOT else drive.get(name))

    assert found.label is None


def test_folder_file_needs_one_folder_for_every_label(tmp_path: Path) -> None:
    path = tmp_path / "drive-folders.json"
    with pytest.raises(FolderError, match="make drive-seed"):
        load_top_folders(path)

    save_top_folders(path, FOLDERS)
    assert load_top_folders(path) == FOLDERS
    assert stat.S_IMODE(path.stat().st_mode) == 0o600

    saved = json.loads(path.read_text(encoding="utf-8"))
    first, second = saved["folders"][:2]
    broken = [
        [first],
        [*saved["folders"], {"id": "extra", "label": "general"}],
        [*saved["folders"][1:], {**second, "label": first["label"]}],
        [*saved["folders"][1:], {"id": ROOT, "label": first["label"]}],
        [*saved["folders"][1:], {"id": "x", "label": "General"}],
        ["text"],
    ]
    for folders in broken:
        path.write_text(json.dumps({"root": ROOT, "folders": folders}), encoding="utf-8")
        with pytest.raises(FolderError):
            load_top_folders(path)


# Markdown


@pytest.mark.parametrize(
    ("google", "ours"),
    [
        ("\ufeff## Pay {#pay}\r\n\r\nText.  \r\n", "## Pay\n\nText."),
        ("* One\n* Two", "- One\n- Two"),
        (
            "1. One\n2. Two\n3. Three\n\nText\n\n1. New",
            "1. One\n1. Two\n1. Three\n\nText\n\n1. New",
        ),
        ("5\\. May was \\$5\\-6 \\& more", "5. May was $5-6 & more"),
        ("[a@b.example](mailto:a@b.example) helps", "a@b.example helps"),
        ("See [www.b.example](http://www.b.example).", "See www.b.example."),
        (r"See [www\.b.example](http://www.b.example).", "See www.b.example."),
        ("See [https://b.example/a](https://b.example/a).", "See https://b.example/a."),
        ("| A  | B |\n| :---- | ----: |\n| 1 |  |", "| A | B |\n| --- | --- |\n| 1 |  |"),
        ("One\n\n\n\nTwo", "One\n\nTwo"),
    ],
)
def test_habits_of_google_are_undone(google: str, ours: str) -> None:
    assert from_google(google) == ours


@pytest.mark.parametrize(
    "text",
    [
        "**Bold** and *more*, a * b",
        "[Portal](https://portal.example)",
        "[www.b.example](http://www.other.example)",
        "[a@b.example](mailto:other@b.example)",
        "3. Three\n4. Four",
        "A back\\\\slash is a word",
        "Call 614-555-0117 #1",
    ],
)
def test_real_differences_stay(text: str) -> None:
    assert from_google(text) == text.replace("\\\\", "\\")


def test_wrapped_lines_are_joined_and_blocks_are_not() -> None:
    text = "## Pay\n\nWe paid for\n23. More\nfollows.\n\n- One\n  goes on\n- Two\n\n1. A\n1. B"
    table = "\n\n| A |\n| --- |\n| 1 |"

    assert join_wrapped_lines(text + table) == (
        "## Pay\n\nWe paid for 23. More follows.\n\n- One goes on\n- Two\n\n1. A\n1. B" + table
    )

"""Shows that the secret scan finds the credentials of Google and Slack.

It needs Docker, like the scan itself. The credentials are made up while the test runs, so none
is in the repository.
"""

import json
import re
import secrets
import shutil
import string
import subprocess
from pathlib import Path

import pytest
from test_drive_client import key_pair

pytestmark = pytest.mark.integration

ROOT = Path(__file__).parents[2]


def scan(folder: Path, by_file: bool = False) -> list[str]:
    """The rules that find something in the history, or the files with it.

    It uses the same image as make scan-secrets.
    """
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    [image] = re.findall(r"^GITLEAKS_IMAGE := (\S+)$", makefile, re.MULTILINE)
    shutil.copy(ROOT / ".gitleaks.toml", folder)
    for command in (
        ["git", "init", "--quiet"],
        ["git", "add", "."],
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "Test"],
    ):
        subprocess.run(command, cwd=folder, check=True)  # noqa: S603
    owner = f"{folder.stat().st_uid}:{folder.stat().st_gid}"
    result = subprocess.run(  # noqa: S603
        f"docker run --rm --network none --user {owner} --volume {folder}:/repo:ro {image}"
        " git /repo --redact --verbose --no-banner --no-color".split(),
        capture_output=True,
        text=True,
        timeout=300,  # against a hang. The first run may have to load the image.
    )
    output = result.stdout + result.stderr
    assert "1 commits scanned" in output
    name = "File" if by_file else "RuleID"
    found = re.findall(rf"^{name}:\s+(\S+)$", output, re.MULTILINE)
    assert result.returncode == (1 if found else 0)
    return found


def test_made_up_credentials_are_found(tmp_path: Path) -> None:
    key_id = secrets.token_hex(20)
    reader = {
        "type": "service_account",
        "private_key_id": key_id,
        "private_key": key_pair()[0],
        "client_email": "reader@example.com",
    }
    secret = "GOC" + "SPX-" + secrets.token_urlsafe(21)
    uploader = {"installed": {"client_id": "1.example", "client_secret": secret}}
    files = {
        "reader.json": json.dumps(reader, indent=2),
        "key-id-only.json": json.dumps({"private_key_id": key_id}),
        "uploader.json": json.dumps(uploader),
        "notes.md": f"The secret is {secret}, do not lose it.",
        "refresh.txt": "1/" + "/0" + secrets.token_urlsafe(40),
        "access.txt": "ya" + "29." + secrets.token_urlsafe(60),
    }
    for name, text in files.items():
        (tmp_path / name).write_text(text + "\n", encoding="utf-8")

    found = scan(tmp_path)

    assert {
        "google-oauth-client-secret",
        "google-oauth-client-file",
        "google-service-account-key-id",
        "google-service-account-private-key",
        "google-refresh-token",
        "google-access-token",
    } <= set(found)


def numbers(count: int) -> str:
    return "".join(secrets.choice(string.digits) for _ in range(count))


def letters(count: int) -> str:
    return "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(count))


def slack_secrets() -> dict[str, str]:
    """One of every kind that Slack gives out, in the form that it has today."""
    x = "xo" + "x"
    ids = f"{numbers(13)}-{numbers(13)}"
    return {
        "bot": f"{x}b-{ids}-{letters(24)}",
        "user": f"{x}p-{ids}-{numbers(13)}-{secrets.token_hex(16)}",
        "app": "xa" + f"pp-1-A{letters(10).upper()}-{numbers(13)}-{secrets.token_hex(32)}",
        "rotating-bot": f"{x}e.{x}b-1-{letters(166).upper()}",
        "rotating-user": f"{x}e.{x}p-1-{letters(166).upper()}",
        "refresh": f"{x}e-1-{letters(146).upper()}",
        "legacy-workspace": f"{x}a-2-{ids}-{letters(32)}",
        "legacy": f"{x}s-{ids}-{numbers(13)}-{secrets.token_hex(5)}",
        "webhook": f"https://hooks.slack.com/services/T{letters(10).upper()}/B{letters(10).upper()}"
        f"/{letters(24)}",
        "socket": f"wss://wss-primary.slack.com/link/?ticket={secrets.token_hex(16)}&app_id=A1",
    }


def test_every_kind_of_slack_token_is_found(tmp_path: Path) -> None:
    kinds = slack_secrets()
    for kind, secret in kinds.items():
        (tmp_path / f"{kind}.txt").write_text(f"The value is {secret} here\n", encoding="utf-8")
    fields = {"reader_app_token": kinds["app"], "reader_bot_token": kinds["bot"]}
    (tmp_path / "slack.json").write_text(json.dumps(fields), encoding="utf-8")

    found = scan(tmp_path, by_file=True)

    assert set(found) == {*(f"{kind}.txt" for kind in kinds), "slack.json"}


def test_harmless_text_is_not_found(tmp_path: Path) -> None:
    text = "client_secret and private_key are names of fields, and GOCSPX- is a prefix.\n"
    text += "The tokens begin with xoxb- and xapp-, and reader_bot_token is a field.\n"
    (tmp_path / "notes.md").write_text(text, encoding="utf-8")

    assert scan(tmp_path) == []

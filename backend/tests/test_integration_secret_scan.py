"""Shows that the secret scan finds the credentials of Google. Needs Docker, like the scan.

The credentials are made up while the test runs, so none is in the repository.
"""

import json
import re
import secrets
import shutil
import subprocess
from pathlib import Path

import pytest
from test_drive_client import key_pair

pytestmark = pytest.mark.integration

ROOT = Path(__file__).parents[2]


def scan(folder: Path) -> list[str]:
    """The rules that find something in the history, with the same image as make scan-secrets."""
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
        timeout=60,
    )
    output = result.stdout + result.stderr
    assert "1 commits scanned" in output
    found = re.findall(r"^RuleID:\s+(\S+)$", output, re.MULTILINE)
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


def test_harmless_text_is_not_found(tmp_path: Path) -> None:
    text = "client_secret and private_key are names of fields, and GOCSPX- is a prefix.\n"
    (tmp_path / "notes.md").write_text(text, encoding="utf-8")

    assert scan(tmp_path) == []

"""Access tokens for the two identities that use Google Drive.

The reader is a service account, which signs a short statement with its key. The uploader is
a person, whose sign-in left a refresh token. Both exchange that for an access token, which is
valid for about an hour and is only kept in memory.

An error never quotes a file, a key, a token or an answer of the sign-in server.
"""

import json
import os
import secrets
import time
from pathlib import Path
from typing import Any, Protocol

import httpx2
from google.auth import crypt, jwt

READ_SCOPE = "https://www.googleapis.com/auth/drive.readonly"
# Only files that this app has created itself.
UPLOAD_SCOPE = "https://www.googleapis.com/auth/drive.file"

# Fixed here and not read from the credential files, so a changed file cannot redirect a key.
TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105

_EARLY = 120  # seconds before a token expires when it is replaced


class SignInError(Exception):
    """Google did not give out an access token, or a credential file cannot be used."""


class Tokens(Protocol):
    def current(self) -> str:
        """A valid access token."""

    def renew(self) -> None:
        """Forget the token, because Drive has refused it."""


class _ExchangedToken:
    """Keeps an access token until shortly before it expires."""

    def __init__(self, http: httpx2.Client) -> None:
        self._http = http
        self._token = ""
        self._valid_until = 0.0

    def current(self) -> str:
        if not self._token or time.monotonic() > self._valid_until:
            answer = exchange(self._http, self._grant())
            self._token = str(answer["access_token"])
            self._valid_until = time.monotonic() + float(answer["expires_in"]) - _EARLY
        return self._token

    def renew(self) -> None:
        self._token = ""

    def _grant(self) -> dict[str, str]:
        raise NotImplementedError


class ServiceAccountTokens(_ExchangedToken):
    """The reader."""

    def __init__(self, http: httpx2.Client, key_file: Path) -> None:
        super().__init__(http)
        info = read_json(key_file)
        self._email = text_field(info, "client_email", key_file)
        text_field(info, "private_key", key_file)
        try:
            self._signer = crypt.RSASigner.from_service_account_info(info)  # type: ignore[no-untyped-call]
        except Exception:
            raise SignInError(f"{key_file.name} has no usable private key") from None

    def _grant(self) -> dict[str, str]:
        now = int(time.time())
        claims = {
            "iss": self._email,
            "scope": READ_SCOPE,
            "aud": TOKEN_URL,
            "iat": now,
            "exp": now + 3600,
        }
        assertion: bytes = jwt.encode(self._signer, claims)  # type: ignore[no-untyped-call]
        return {
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
            "assertion": assertion.decode(),
        }


class UploaderTokens(_ExchangedToken):
    """The person who has signed in with make drive-login."""

    def __init__(self, http: httpx2.Client, client_file: Path, token_file: Path) -> None:
        super().__init__(http)
        if not token_file.exists():
            raise SignInError("nobody has signed in yet, run: make drive-login")
        client_id, client_secret = read_client(client_file)
        self._values = {
            "grant_type": "refresh_token",
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": text_field(read_json(token_file), "refresh_token", token_file),
        }

    def _grant(self) -> dict[str, str]:
        return self._values


def exchange(http: httpx2.Client, grant: dict[str, str]) -> dict[str, Any]:
    """Send a grant to Google and return the answer, which contains the access token."""
    for wait in (1, 4, 16, None):
        try:
            response = http.post(TOKEN_URL, data=grant)
        except httpx2.TransportError as error:
            problem = f"the sign-in server cannot be reached ({type(error).__name__})"
        else:
            if response.status_code == 200:
                answer = response.json()
                if isinstance(answer, dict) and {"access_token", "expires_in"} <= answer.keys():
                    return answer
                raise SignInError("the sign-in server gave an unexpected answer")
            problem = f"the sign-in was refused with status {response.status_code}"
            if _error_code(response) == "invalid_grant":
                raise SignInError(
                    f"{problem}, invalid_grant: the sign-in has expired or was withdrawn. "
                    "For the uploader, run: make drive-login"
                )
            if response.status_code < 500 and response.status_code != 429:
                raise SignInError(problem)
        if wait is not None:
            time.sleep(wait)
    raise SignInError(problem)


def _error_code(response: httpx2.Response) -> str:
    try:
        return str(response.json()["error"])
    except (ValueError, KeyError, TypeError):
        return ""


def read_client(client_file: Path) -> tuple[str, str]:
    """The ID and the secret of the OAuth client for a desktop app."""
    client = read_json(client_file).get("installed")
    if not isinstance(client, dict):
        raise SignInError(f"{client_file.name} is not the client of a desktop app")
    return (
        text_field(client, "client_id", client_file),
        text_field(client, "client_secret", client_file),
    )


def read_json(path: Path) -> dict[str, Any]:
    try:
        content = json.loads(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise SignInError(f"{path.name} cannot be read: {error.strerror}") from None
    except ValueError:  # The message of the parser quotes the file.
        content = None
    if not isinstance(content, dict):
        raise SignInError(f"{path.name} is not a JSON object")
    return content


def text_field(content: dict[str, Any], name: str, path: Path) -> str:
    value = content.get(name)
    if not isinstance(value, str) or not value:
        raise SignInError(f"{path.name} has no {name}")
    return value


def write_private(path: Path, content: dict[str, Any]) -> None:
    """Replace the file in one step. Only its owner may read it, from the first moment on."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(4)}")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            json.dump(content, file, indent=2)
            file.write("\n")
        temporary.replace(path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise

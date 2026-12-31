"""Sign the uploader in, in a browser.

Run with: make drive-login

Google sends the browser back to an address on this computer, where this program waits. The
code in that address is worth nothing without the verifier, which never leaves the program.
"""

import base64
import hashlib
import hmac
import logging
import secrets
import sys
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx2

from copilot.config import DriveSettings
from copilot.drive.source import http_client
from copilot.drive.tokens import (
    UPLOAD_SCOPE,
    SignInError,
    exchange,
    read_client,
    write_private,
)

_SIGN_IN = "https://accounts.google.com/o/oauth2/v2/auth"
_PATIENCE = 600  # seconds


class _Waiting(HTTPServer):
    """Waits for one answer that carries the right state, and ignores everything else."""

    def __init__(self, state: str) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.timeout = 1
        self.state = state
        self.code: str | None = None
        self.refusal: str | None = None

    @property
    def address(self) -> str:
        return f"http://127.0.0.1:{self.server_port}"


class _Handler(BaseHTTPRequestHandler):
    server: _Waiting

    def do_GET(self) -> None:
        values = parse_qs(urlsplit(self.path).query)
        state = values.get("state", [""])[0]
        if not hmac.compare_digest(state.encode(), self.server.state.encode()):
            self._answer(404, "This address is only for the sign-in.")
        elif "code" in values:
            self.server.code = values["code"][0]
            self._answer(200, "Google has answered. Look at the terminal for the result.")
        else:
            self.server.refusal = "the sign-in was cancelled or refused"
            self._answer(200, "The sign-in was not completed. You can close this page.")

    def _answer(self, status: int, text: str) -> None:
        body = text.encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        """Nothing, because the address contains the code."""


def sign_in(
    settings: DriveSettings,
    http: httpx2.Client,
    show: Callable[[str], None] = print,
    patience: float = _PATIENCE,
) -> None:
    client_id, client_secret = read_client(settings.uploader_file)
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
    state = secrets.token_urlsafe(32)
    with _Waiting(state) as server:
        query = {
            "client_id": client_id,
            "redirect_uri": server.address,
            "response_type": "code",
            "scope": UPLOAD_SCOPE,
            "code_challenge": challenge.decode().rstrip("="),
            "code_challenge_method": "S256",
            "state": state,
            # Google only sends a refresh token again if the person is asked again.
            "access_type": "offline",
            "prompt": "consent",
        }
        show(f"Open this address in your browser and sign in:\n\n{_SIGN_IN}?{urlencode(query)}\n")
        show(f"Waiting for the answer on {server.address} ...")
        deadline = time.monotonic() + patience
        while server.code is None and server.refusal is None:
            if time.monotonic() > deadline:
                raise SignInError("nobody signed in, run the command again")
            server.handle_request()
        if server.code is None:
            raise SignInError(str(server.refusal))
        answer = exchange(
            http,
            {
                "grant_type": "authorization_code",
                "client_id": client_id,
                "client_secret": client_secret,
                "code": server.code,
                "code_verifier": verifier,
                "redirect_uri": server.address,
            },
        )
    if str(answer.get("scope", "")).split() != [UPLOAD_SCOPE]:
        raise SignInError("the permission for Drive files was not given, run the command again")
    if not isinstance(answer.get("refresh_token"), str):
        raise SignInError("Google sent no refresh token, run the command again")
    write_private(
        settings.uploader_token_file,
        {"refresh_token": answer["refresh_token"], "scope": UPLOAD_SCOPE},
    )
    show("Signed in. The token is stored next to the credentials, and only you can read it.")


def main() -> int:
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    try:
        with http_client() as http:
            sign_in(DriveSettings(), http)
    except SignInError as error:
        print(f"Not signed in: {error}")
        return 1
    except KeyboardInterrupt:
        print("Stopped")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Browser and pasted-code login. The access token is not stored."""

from __future__ import annotations

import hmac
import socket
import sys
import time
import urllib.parse
import webbrowser
from datetime import UTC, datetime
from getpass import getpass
from http.server import BaseHTTPRequestHandler, HTTPServer

from coco import authapi, creds, pkce
from coco.config import Exit

_PAGE = "<!doctype html><p>Signed in. You can close this tab.</p>"


def device_name() -> str:
    label = socket.gethostname().split(".")[0]
    return f"CLI on {label}"[:60]


def _authorize_url(
    app: str,
    code_challenge: str,
    state: str,
    name: str,
    port: int | None,
) -> str:
    params: dict[str, str] = {
        "challenge": code_challenge,
        "state": state,
        "name": name,
    }
    if port is not None:
        params["port"] = str(port)
    query = urllib.parse.urlencode(params)
    return f"{app}/cli/authorize?{query}"


class _Server(HTTPServer):
    def __init__(self, expected_state: str) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.expected_state = expected_state
        self.code: str | None = None


class _Handler(BaseHTTPRequestHandler):
    server: _Server

    def do_GET(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path != "/callback":
            self._send(404, "not found", "text/plain; charset=utf-8")
            return
        query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        codes = query.get("code", [])
        states = query.get("state", [])
        if len(codes) != 1 or len(states) != 1 or codes[0] == "":
            self._send(404, "not found", "text/plain; charset=utf-8")
            return
        try:
            matched = hmac.compare_digest(states[0], self.server.expected_state)
        except (TypeError, ValueError):
            matched = False
        if not matched:
            self._send(404, "not found", "text/plain; charset=utf-8")
            return
        self._send(200, _PAGE, "text/html; charset=utf-8")
        self.server.code = codes[0]

    def _not_found(self) -> None:
        self._send(404, "not found", "text/plain; charset=utf-8")

    do_POST = do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = _not_found

    def _send(self, status: int, body: str, content_type: str) -> None:
        payload = body.encode("utf-8")
        self.close_connection = True
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, fmt: str, *args: object) -> None:
        return


def _browser_code(
    app: str,
    code_challenge: str,
    state: str,
    name: str,
    timeout: float,
    opener,
    out,
) -> str | Exit:
    server = _Server(state)
    try:
        port = int(server.server_address[1])
        url = _authorize_url(app, code_challenge, state, name, port)
        if opener(url) is False:
            out(url)
        deadline = time.monotonic() + timeout
        while server.code is None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                print("login timed out", file=sys.stderr)
                return Exit.TIMEOUT
            server.timeout = remaining
            server.handle_request()
        return server.code
    finally:
        server.server_close()


def _paste_code(app: str, code_challenge: str, state: str, name: str, prompt, out) -> str | None:
    out(_authorize_url(app, code_challenge, state, name, None))
    pasted = prompt("Paste code: ")
    if not isinstance(pasted, str) or pasted.strip() == "":
        print("missing code", file=sys.stderr)
        return None
    return pasted.strip()


def _save_login(app: str, auth_code: str, verifier: str, name: str, out) -> int:
    try:
        issued = authapi.exchange(app, auth_code, verifier)
    except authapi.AuthError as exc:
        print(authapi.mask(str(exc)), file=sys.stderr)
        return Exit.AUTH
    except authapi.ApiError as exc:
        print(authapi.mask(str(exc)), file=sys.stderr)
        return Exit.BACKEND
    refresh_token = issued.get("refreshToken")
    if not isinstance(refresh_token, str) or refresh_token == "":
        print("invalid response", file=sys.stderr)
        return Exit.BACKEND
    entry: dict = {
        "refreshToken": refresh_token,
        "name": name,
        "createdAt": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    if issued.get("loginId") is not None:
        entry["loginId"] = issued["loginId"]
    creds.save(app, entry)
    out(f"Signed in to {app}")
    return Exit.OK


def login(
    app: str,
    *,
    no_browser: bool = False,
    timeout: float = 300.0,
    name: str | None = None,
    opener=webbrowser.open,
    prompt=getpass,
    out=print,
) -> int:
    verifier = pkce.new_verifier()
    code_challenge = pkce.challenge(verifier)
    state = pkce.new_state()
    chosen = device_name() if name is None else name
    if no_browser:
        auth_code = _paste_code(app, code_challenge, state, chosen, prompt, out)
        if auth_code is None:
            return Exit.CONFIG
    else:
        waited = _browser_code(app, code_challenge, state, chosen, timeout, opener, out)
        if not isinstance(waited, str):
            return waited
        auth_code = waited
    return _save_login(app, auth_code, verifier, chosen, out)

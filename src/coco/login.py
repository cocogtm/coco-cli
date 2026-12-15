"""Browser and pasted-code login. The access token is not stored."""

from __future__ import annotations

import getpass
import hmac
import socket
import time
import urllib.parse
import warnings
import webbrowser
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer

from coco import authapi, creds, pkce
from coco.config import ConfigError, Exit
from coco.output import err, out

_PAGE = "<!doctype html><p>Signed in. You can close this tab.</p>"
_WAITING = "Waiting for the browser. If it does not come back here, open the link again."
_STOPPED = "stopped waiting; you are not signed in. Run `coco login` again."
_SIGINT = 130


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
    timeout = 10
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
) -> str | Exit | None:
    try:
        server = _Server(state)
    except OSError:
        return None
    try:
        port = int(server.server_address[1])
        url = _authorize_url(app, code_challenge, state, name, port)
        out(url)
        try:
            opened = opener(url)
        except (webbrowser.Error, OSError):
            return None
        if opened is False:
            return None
        err(_WAITING)
        deadline = time.monotonic() + timeout
        while server.code is None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                err("login timed out")
                return Exit.TIMEOUT
            server.timeout = remaining
            server.handle_request()
        return server.code
    finally:
        server.server_close()


def _paste_code(
    app: str, code_challenge: str, state: str, name: str, prompt
) -> str | Exit | None:
    out(_authorize_url(app, code_challenge, state, name, None))
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            pasted = prompt("Paste code: ")
    except getpass.GetPassWarning:
        err("cannot read the code without echo; use a terminal")
        return Exit.CONFIG
    if not isinstance(pasted, str) or pasted.strip() == "":
        err("missing code")
        return None
    return pasted.strip()


def _code_from_paste(
    app: str, code_challenge: str, state: str, name: str, prompt
) -> str | Exit:
    pasted = _paste_code(app, code_challenge, state, name, prompt)
    if pasted is None:
        return Exit.CONFIG
    return pasted


def _save_login(app: str, auth_code: str, verifier: str, name: str) -> int:
    try:
        issued = authapi.exchange(app, auth_code, verifier)
    except authapi.ApiTimeout as exc:
        err(str(exc))
        return Exit.TIMEOUT
    except authapi.AuthError as exc:
        err(str(exc))
        return Exit.AUTH
    except authapi.ApiError as exc:
        err(str(exc))
        return Exit.BACKEND
    refresh_token = issued.get("refreshToken")
    if not isinstance(refresh_token, str) or refresh_token == "":
        err("invalid response")
        return Exit.BACKEND
    login_id = issued.get("loginId")
    if not isinstance(login_id, str) or login_id == "":
        err("invalid response")
        return Exit.PROTOCOL
    entry = {
        "refreshToken": refresh_token,
        "loginId": login_id,
        "name": name,
        "createdAt": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    try:
        creds.save(app, entry)
    except ConfigError as exc:
        err(str(exc))
        return Exit.CONFIG
    out(f"Signed in to {app}")
    return Exit.OK


def login(
    app: str,
    *,
    no_browser: bool = False,
    timeout: float = 300.0,
    name: str | None = None,
    opener=webbrowser.open,
    prompt=getpass.getpass,
) -> int:
    verifier = pkce.new_verifier()
    code_challenge = pkce.challenge(verifier)
    state = pkce.new_state()
    chosen = device_name() if name is None else name
    try:
        if no_browser:
            auth_code = _code_from_paste(app, code_challenge, state, chosen, prompt)
        else:
            waited = _browser_code(app, code_challenge, state, chosen, timeout, opener)
            if waited is None:
                auth_code = _code_from_paste(app, code_challenge, state, chosen, prompt)
            else:
                auth_code = waited
    except KeyboardInterrupt:  # one line, as `coco integrations connect`; nothing was saved
        err(_STOPPED)
        return _SIGINT
    if not isinstance(auth_code, str):
        return auth_code
    return _save_login(app, auth_code, verifier, chosen)

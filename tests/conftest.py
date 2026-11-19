"""Fixtures for the local auth API and config directory."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest


class _Api:
    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.handlers: dict = {}
        self.url = ""


def _revoke_key(path: str) -> str | None:
    marker = "/api/auth/cli/logins/"
    if path.startswith(marker) and path.endswith("/revoke"):
        return marker + "{login_id}/revoke"
    return None


class _Handler(BaseHTTPRequestHandler):
    def _handle(self) -> None:
        api: _Api = self.server.api  # type: ignore[attr-defined]
        length = int(self.headers.get("Content-Length", "0") or 0)
        raw = self.rfile.read(length) if length else b""
        body = None
        if raw:
            try:
                body = json.loads(raw)
            except json.JSONDecodeError:
                body = None
        item = {
            "method": self.command,
            "path": self.path,
            "headers": {key: value for key, value in self.headers.items()},
            "body": body,
        }
        api.requests.append(item)
        handler = api.handlers.get(self.path)
        if handler is None:
            handler = api.handlers.get(_revoke_key(self.path) or "")
        if handler is None:
            status, payload = 404, {"error": "not found"}
        else:
            status, payload = handler(item)
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = _handle  # type: ignore[assignment]

    def log_message(self, fmt: str, *args: object) -> None:
        return


class _Server(ThreadingHTTPServer):
    def __init__(self, api: _Api) -> None:
        self.api = api
        super().__init__(("127.0.0.1", 0), _Handler)


@pytest.fixture
def fake_api():
    api = _Api()
    api.handlers["/api/auth/cli/token"] = lambda _req: (
        200,
        {"refreshToken": "rt1", "token": "jwt1", "expiresIn": 900, "loginId": "L1"},
    )
    api.handlers["/api/auth/cli/refresh"] = lambda _req: (
        200,
        {"token": "jwt2", "expiresIn": 900},
    )
    api.handlers["/api/auth/cli/logins/{login_id}/revoke"] = lambda _req: (200, {})
    server = _Server(api)
    host, port = server.server_address
    api.url = f"http://{host}:{port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield api
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


@pytest.fixture
def cfg_home(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    return tmp_path

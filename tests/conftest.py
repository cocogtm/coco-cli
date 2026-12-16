"""Fixtures for the local auth API and config directory."""

from __future__ import annotations

import json
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import GeneratorType

import pytest


@pytest.fixture(autouse=True)
def no_herdr(monkeypatch):
    """No test reports to the developer's own herdr pane: without these, herdr.report and release do nothing.

    tests/test_herdr.py sets them again, with a fake `herdr` first on PATH.
    """
    monkeypatch.delenv("HERDR_ENV", raising=False)
    monkeypatch.delenv("HERDR_PANE_ID", raising=False)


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
            "raw": raw,
        }
        api.requests.append(item)
        handler = api.handlers.get(self.path)
        if handler is None:
            handler = api.handlers.get(self.path.split("?")[0])
        if handler is None:
            handler = api.handlers.get(_revoke_key(self.path) or "")
        extra: dict = {}
        if handler is None:
            status, payload = 404, {"error": "not found"}
        else:
            result = handler(item)
            if len(result) == 3:
                status, payload, extra = result
            else:
                status, payload = result
        is_file = isinstance(payload, tuple | GeneratorType)  # its parts; the length is in `extra`
        parts = payload if is_file else (json.dumps(payload).encode("utf-8"),)
        self.send_response(status)
        if not is_file:
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(parts[0])))
        for key, value in extra.items():
            self.send_header(str(key), str(value))
        self.end_headers()
        try:
            for part in parts:
                self.wfile.write(part)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            return  # the client timed out and left; that is expected

    do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = _handle  # type: ignore[assignment]

    def log_message(self, fmt: str, *args: object) -> None:
        return


class _Server(ThreadingHTTPServer):
    daemon_threads = False
    block_on_close = True

    def __init__(self, api: _Api) -> None:
        self.api = api
        super().__init__(("127.0.0.1", 0), _Handler)


@contextmanager
def serve_fake_api():
    """Run the fake API; on exit stop the server and wait for its threads."""
    api = _Api()
    api.handlers["/api/auth/cli/token"] = lambda _req: (
        200,
        {"refreshToken": "rt1", "token": "jwt1", "expiresIn": 900, "loginId": "L1"},
    )
    api.handlers["/api/auth/cli/refresh"] = lambda _req: (
        200,
        {"token": "jwt2.payload.sig", "expiresIn": 900},
    )
    api.handlers["/api/auth/cli/logins/{login_id}/revoke"] = lambda _req: (200, {})
    # C9 is the chat that tests open when they do not care about its history
    api.handlers["/api/sessions/C9/messages"] = lambda _req: (200, {"messages": []})
    api.handlers["/api/conversations/C9/autonomy"] = lambda req: (
        200, {"autonomyMode": "autonomous", **(req["body"] or {})}
    )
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
def fake_api():
    with serve_fake_api() as api:
        yield api


@pytest.fixture
def cfg_home(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    return tmp_path


class _FakeWs:
    def __init__(self) -> None:
        self.url = ""
        self.conns: list[dict] = []
        self.valid_tokens = None
        self.on_chat = None
        self.on_resume = None
        self.on_frame = None
        self.on_cancel = None
        self.on_session = None  # replaces the `session` reply to session_ready
        self.expire_resume = False
        self.close_code = 4401
        self.close_reason = ""  # a legacy server closes 4401 with no reason
        self.fail_connects = 0


@pytest.fixture
def fake_ws():
    import asyncio
    import json
    import logging
    import threading

    from websockets.asyncio.server import serve
    from websockets.exceptions import ConnectionClosed
    from websockets.headers import parse_subprotocol

    api = _FakeWs()
    loop = asyncio.new_event_loop()
    ready = threading.Event()
    stop = asyncio.Event()
    live: set = set()

    def bearer(items: list[str]) -> str | None:
        prefix = "coco.token."
        for item in items:
            if item.startswith(prefix):
                return item[len(prefix) :]
        return None

    def select_subprotocol(_connection, subprotocols):
        token = bearer([str(item) for item in subprotocols])
        allowed = api.valid_tokens
        if allowed is not None and token not in allowed:
            return "coco.v1"
        if "coco.v1" in subprotocols:
            return "coco.v1"
        return subprotocols[0] if subprotocols else None

    async def handler(ws) -> None:
        live.add(ws)
        try:
            await _handle(ws)
        finally:
            live.discard(ws)

    async def _handle(ws) -> None:
        items: list[str] = []
        request = ws.request
        if request is not None:
            for value in request.headers.get_all("Sec-WebSocket-Protocol"):
                items.extend(parse_subprotocol(value))
        token = bearer(items)
        record = {"subprotocols": items, "frames": [], "token": token}
        api.conns.append(record)
        allowed = api.valid_tokens
        if api.fail_connects > 0 or (allowed is not None and token not in allowed):
            api.fail_connects = max(0, api.fail_connects - 1)
            await ws.close(api.close_code, api.close_reason)
            return
        try:
            async for raw in ws:
                if not isinstance(raw, str):
                    continue
                try:
                    frame = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if not isinstance(frame, dict):
                    continue
                record["frames"].append(frame)
                if frame.get("type") == "session_ready":
                    if api.on_session is not None:
                        await api.on_session(ws, frame)
                        continue
                    # the real backend sends `token` here
                    await ws.send(json.dumps({"type": "session", "token": "S1"}))
                    continue
                if frame.get("type") == "resume":
                    if api.expire_resume:
                        await ws.send(
                            json.dumps({"type": "error", "message": "session expired"})
                        )
                    hook = api.on_resume
                    if hook is not None:
                        await hook(ws, frame)
                    continue
                if frame.get("type") == "cancel" and api.on_cancel is not None:
                    await api.on_cancel(ws, frame)
                    continue
                if api.on_frame is not None:
                    await api.on_frame(ws, frame)
                if frame.get("type") != "chat":
                    continue
                hook = api.on_chat
                if hook is not None:
                    await hook(ws, frame)
                    continue
                await ws.send(json.dumps({"type": "token", "content": "hi ", "seq": 1}))
                await ws.send(json.dumps({"type": "token", "content": "there", "seq": 2}))
                await ws.send(
                    json.dumps(
                        {
                            "type": "complete",
                            "conversationId": "C1",
                            "message": "hi there",
                            "seq": 3,
                        }
                    )
                )
        except ConnectionClosed:
            return

    silent = logging.Logger("coco.ws.fake")  # noqa: LOG001
    silent.setLevel(logging.CRITICAL + 1)
    silent.addHandler(logging.NullHandler())

    async def serve_until_stopped() -> None:
        async with serve(
            handler,
            "127.0.0.1",
            0,
            select_subprotocol=select_subprotocol,
            logger=silent,
        ) as server:
            port = server.sockets[0].getsockname()[1]
            api.url = f"http://127.0.0.1:{port}"
            ready.set()
            await stop.wait()

    def run() -> None:
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(serve_until_stopped())
        finally:
            loop.close()

    def close_all(code: int = 1000, reason: str = "") -> None:
        async def _close() -> None:
            for ws in list(live):
                ws.close_timeout = 0.2
                try:
                    await ws.close(code, reason)
                except Exception:  # noqa: BLE001, S112
                    continue

        future = asyncio.run_coroutine_threadsafe(_close(), loop)
        future.result(timeout=5)

    api.close_all = close_all
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    try:
        if not ready.wait(5):
            raise RuntimeError("fake_ws did not start")
        yield api
    finally:
        if loop.is_running():
            loop.call_soon_threadsafe(stop.set)
        else:
            stop.set()
        thread.join(timeout=5)


@pytest.fixture
def drive(fake_ws, fake_api, cfg_home, monkeypatch):
    """Run one chat turn against scripted server cards.

    `cards` are sent after the chat frame; `answers` feed the card prompts. The turn ends
    when `replies` client reply frames arrived (or after a 3 s safety net).
    """
    import asyncio
    import json

    from coco.authapi import AccessToken
    from coco.creds import save
    from coco.repl import Repl

    def run(cards, answers, replies=1, mode=None, chat="hello", interactive=True):
        save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
        states: list[str] = []
        prompts: list[str] = []
        monkeypatch.setattr("coco.herdr.report", states.append)
        done = {"sent": False}

        async def finish(ws) -> None:
            if done["sent"]:
                return
            done["sent"] = True
            await ws.send(json.dumps({"type": "complete", "conversationId": "C1", "message": "ok"}))

        async def on_chat(ws, _frame: dict) -> None:
            done["sent"] = False
            for card in cards:
                await ws.send(json.dumps(card))
            if replies == 0:
                await finish(ws)
            else:
                asyncio.get_running_loop().call_later(
                    3, lambda: asyncio.ensure_future(finish(ws))
                )

        async def on_frame(ws, frame: dict) -> None:
            if frame.get("type") in ("chat", "session_ready", "resume"):
                return
            if frame.get("type") == "cancel":
                await ws.send(json.dumps({"type": "cancelled"}))
                return
            seen = [
                f for f in fake_ws.conns[-1]["frames"]
                if f.get("type") not in ("chat", "session_ready", "resume")
            ]
            if len(seen) >= replies:
                await finish(ws)

        fake_ws.on_chat = on_chat
        fake_ws.on_frame = on_frame
        pending = iter([chat, *answers, "/quit"] if mode is None else [*mode, chat, *answers, "/quit"])

        def read_line(prompt: str) -> str:
            prompts.append(prompt)
            try:
                return next(pending)
            except StopIteration:
                raise EOFError from None

        code = Repl(
            fake_ws.url,
            read_line=read_line,
            access=AccessToken(fake_api.url, "coco_cli_RT"),
            interactive=interactive,
        ).run()
        frames = [
            f for f in fake_ws.conns[-1]["frames"]
            if f.get("type") not in ("session_ready", "resume")
        ]
        return code, frames, prompts, states

    return run

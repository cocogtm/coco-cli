"""The real `coco` process on a real pty: Ctrl-C, /quit and EOF at the prompt end cleanly and in time."""

from __future__ import annotations

import asyncio
import base64
import os
import pty
import select
import sys
import threading
import time
import warnings
from urllib.parse import urlsplit

import pytest

from coco.creds import save

_DEADLINE = 15


@pytest.fixture
def one_origin(fake_ws, fake_api):
    """One local origin for the REPL: `/ws` goes to the websocket fake, everything else to the API."""
    loop = asyncio.new_event_loop()
    ready = threading.Event()
    state: dict = {}

    async def pipe(reader, writer) -> None:
        try:
            while data := await reader.read(65536):
                writer.write(data)
                await writer.drain()
        except OSError:
            pass
        finally:
            writer.close()

    async def handle(reader, writer) -> None:
        first = await reader.read(65536)
        target = fake_ws.url if first.startswith(b"GET /ws ") else fake_api.url
        parts = urlsplit(target)
        up_reader, up_writer = await asyncio.open_connection(parts.hostname, parts.port)
        up_writer.write(first)
        await asyncio.gather(pipe(reader, up_writer), pipe(up_reader, writer))

    async def main() -> None:
        server = await asyncio.start_server(handle, "127.0.0.1", 0)
        state["url"] = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        state["stop"] = asyncio.Event()
        ready.set()
        await state["stop"].wait()
        server.close()

    # asyncio.run: a request that the CLI abandoned is cancelled here, not left on a closed loop
    thread = threading.Thread(
        target=lambda: asyncio.run(main(), loop_factory=lambda: loop), daemon=True
    )
    thread.start()
    assert ready.wait(5)
    try:
        yield state["url"]
    finally:
        loop.call_soon_threadsafe(state["stop"].set)
        thread.join(timeout=5)


class _Session:
    def __init__(self, app: str) -> None:
        env = {**os.environ, "COCO_APP_URL": app, "PYTHONDONTWRITEBYTECODE": "1"}
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)  # fork with threads: the child execs at once
            self.pid, self.fd = pty.fork()
        if self.pid == 0:
            os.execve(sys.executable, [sys.executable, "-m", "coco"], env)
        self.output = b""

    def read(self) -> bool:
        ready, _, _ = select.select([self.fd], [], [], 0.1)
        if not ready:
            return True
        try:
            chunk = os.read(self.fd, 4096)
        except OSError:
            return False
        self.output += chunk
        return bool(chunk)

    def wait_for(self, text: bytes) -> None:
        deadline = time.monotonic() + _DEADLINE
        while text not in self.output:
            assert time.monotonic() < deadline, f"never saw {text!r}: {self.output!r}"
            assert self.read(), f"closed before {text!r}: {self.output!r}"

    def finish(self) -> int:
        deadline = time.monotonic() + _DEADLINE
        while True:
            self.read()
            done, status = os.waitpid(self.pid, os.WNOHANG)
            if done:
                while self.read():
                    pass
                return os.waitstatus_to_exitcode(status)
            if time.monotonic() > deadline:
                os.kill(self.pid, 9)
                os.waitpid(self.pid, 0)
                pytest.fail(f"coco hung after its exit input: {self.output!r}")


@pytest.mark.parametrize(
    "inputs",
    [[b"\x03"], [b"/quit\n"], [b"\x04"], [b"hello\n", b"\x03"], [b"hello\n", b"/quit\n"]],
    ids=["ctrl-c", "quit", "eof", "chat-then-ctrl-c", "chat-then-quit"],
)
def test_prompt_exits_cleanly_on_a_real_pty(fake_ws, fake_api, one_origin, cfg_home, inputs) -> None:
    save(one_origin, {"refreshToken": "coco_cli_RT"})
    session = _Session(one_origin)
    try:
        session.wait_for(b"> ")
        for item in inputs:
            if item == b"hello\n":
                os.write(session.fd, item)
                session.wait_for(b"hi there")
                session.wait_for(b"web: ")  # the turn is over; the prompt is back
                time.sleep(0.3)
            else:
                os.write(session.fd, item)
        code = session.finish()
    finally:
        os.close(session.fd)
    text = session.output.decode(errors="replace")
    assert code == 0, text
    for bad in ("Traceback", "Fatal Python error", "KeyboardInterrupt", "Exception"):
        assert bad not in text, text


def test_ctrl_c_stops_the_history_load_and_ends_the_picker(
    fake_ws, fake_api, one_origin, cfg_home
) -> None:
    late = threading.Event()
    loading = threading.Event()

    def slow(_req: dict) -> tuple[int, dict]:
        loading.set()
        late.wait(_DEADLINE)
        return 200, {"messages": []}

    fake_api.handlers["/api/sessions/A/messages"] = slow
    fake_api.handlers["/api/conversations"] = lambda _req: (
        200, {"conversations": [{"session_id": "A", "preview": "First chat"}]}
    )
    save(one_origin, {"refreshToken": "coco_cli_RT"})
    session = _Session(one_origin)
    try:
        session.wait_for(b"> ")
        os.write(session.fd, b"/open A\n")
        assert loading.wait(_DEADLINE)
        os.write(session.fd, b"\x03")
        session.wait_for(b"could not load the chat history: cancelled")
        session.wait_for(b"mode: ")  # opened, and back at the prompt
        os.write(session.fd, b"/chats\n")
        session.wait_for(b"1. First chat  (age unknown)")
        session.wait_for(b"open chat number")
        os.write(session.fd, b"\x03")
        code = session.finish()
    finally:
        late.set()
        os.close(session.fd)
    text = session.output.decode(errors="replace")
    assert code == 0, text
    assert "Traceback" not in text, text


def test_ctrl_c_stops_the_mode_lookup_at_start(fake_ws, fake_api, one_origin, cfg_home) -> None:
    late = threading.Event()
    loading = threading.Event()

    def slow(_req: dict) -> tuple[int, dict]:
        loading.set()
        late.wait(_DEADLINE)
        return 200, {"autonomyMode": "ask"}

    payload = base64.urlsafe_b64encode(b'{"sub": "u-1"}').decode().rstrip("=")
    fake_api.handlers["/api/auth/cli/refresh"] = lambda _req: (
        200, {"token": f"h.{payload}.s", "expiresIn": 900}
    )
    fake_api.handlers["/api/settings/u-1"] = slow
    save(one_origin, {"refreshToken": "coco_cli_RT"})
    session = _Session(one_origin)
    try:
        assert loading.wait(_DEADLINE)
        os.write(session.fd, b"\x03")
        session.wait_for(b"mode: unknown (cancelled)")
        session.wait_for(b"> ")
        os.write(session.fd, b"hello\n")
        session.wait_for(b"hi there")
        os.write(session.fd, b"/quit\n")
        code = session.finish()
    finally:
        late.set()
        os.close(session.fd)
    text = session.output.decode(errors="replace")
    assert code == 0, text
    assert "Traceback" not in text, text

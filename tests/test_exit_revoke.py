"""Every exit path: a revoked 4401 close seen anywhere leaves no stored login and exits AUTH."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import threading
import time

import pytest
from test_interrupted import _drop_after, _sigint_in, _until
from test_proactive import _refresher

from coco import repl as repl_mod
from coco.authapi import AccessToken
from coco.config import Exit
from coco.creds import load, save
from coco.repl import Repl
from coco.ws_client import WsClient

_REVOKED = "CLI login revoked"
_COMPLETE = {"type": "complete", "conversationId": "C1", "message": "answer", "seq": 1}


@pytest.fixture(autouse=True)
def _fast_backoff(monkeypatch):
    monkeypatch.setattr(repl_mod, "_BACKOFF", (0, 0, 0))


def _repl(fake_ws, fake_api, lines) -> Repl:
    it = iter(lines)

    def read_line(_prompt):
        item = next(it)
        if item is EOFError:
            raise EOFError
        return item

    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    return Repl(fake_ws.url, read_line=read_line, access=AccessToken(fake_api.url, "coco_cli_RT"))


def _assert_revoked_exit(repl: Repl, url: str, capsys) -> None:
    assert repl.run() == Exit.AUTH
    assert capsys.readouterr().err.count("coco login") == 1  # the hint, once
    assert load(url) is None


def _sigint_after_first_token(monkeypatch) -> None:
    real_out = repl_mod.answer  # the answer token goes through answer(), not out()

    def out_then_interrupt(text, **kwargs):
        real_out(text, **kwargs)
        if text == "hi ":
            os.kill(os.getpid(), signal.SIGINT)

    monkeypatch.setattr(repl_mod, "answer", out_then_interrupt)


@pytest.mark.parametrize("last", ["/quit", EOFError])
def test_revoked_after_the_turn_ends(fake_ws, fake_api, cfg_home, capsys, last) -> None:
    fake_ws.on_chat = _drop_after(_COMPLETE, 4401, _REVOKED)
    repl = _repl(fake_ws, fake_api, ["hello", last])
    _assert_revoked_exit(repl, fake_ws.url, capsys)


def test_revoked_during_the_ctrl_c_drain(fake_ws, fake_api, cfg_home, capsys, monkeypatch) -> None:
    fake_ws.on_chat = _drop_after({"type": "token", "content": "hi "}, 4401, _REVOKED)
    _sigint_after_first_token(monkeypatch)
    _assert_revoked_exit(_repl(fake_ws, fake_api, ["hello", "/quit"]), fake_ws.url, capsys)


def test_revoked_then_a_second_ctrl_c_in_the_teardown(
    fake_ws, fake_api, cfg_home, capsys, monkeypatch
) -> None:
    async def on_chat(ws, _frame: dict) -> None:
        await ws.send(json.dumps({"type": "token", "content": "hi ", "seq": 1}))

    async def on_cancel(ws, _frame: dict) -> None:
        await ws.close(4401, _REVOKED)

    fake_ws.on_chat, fake_ws.on_cancel = on_chat, on_cancel
    repl = _repl(fake_ws, fake_api, ["hello", "/quit"])
    _sigint_in(repl, "_drop")  # the second Ctrl-C lands in the first teardown after the cancel
    _sigint_after_first_token(monkeypatch)
    _assert_revoked_exit(repl, fake_ws.url, capsys)


def test_revoked_at_connect(fake_ws, fake_api, cfg_home, capsys) -> None:
    fake_ws.fail_connects, fake_ws.close_reason = 1, _REVOKED
    repl = _repl(fake_ws, fake_api, [])

    def read_line(_prompt):
        pytest.fail("startup revoke must exit before reading input")

    repl.read_line = read_line
    _assert_revoked_exit(repl, fake_ws.url, capsys)
    assert all(not c["frames"] for c in fake_ws.conns)


def test_revoked_beside_a_protocol_error(fake_ws, fake_api, cfg_home, capsys) -> None:
    async def on_chat(ws, _frame: dict) -> None:
        await ws.send("not json")
        await ws.close(4401, _REVOKED)

    fake_ws.on_chat = on_chat
    _assert_revoked_exit(_repl(fake_ws, fake_api, ["hello", "/quit"]), fake_ws.url, capsys)


@pytest.mark.parametrize("last", ["again", "/quit", EOFError])
def test_revoked_while_idle_at_the_prompt(fake_ws, fake_api, cfg_home, capsys, last) -> None:
    prompting = threading.Event()

    async def on_chat(ws, _frame: dict) -> None:
        await ws.send(json.dumps(_COMPLETE))
        await _until(prompting.is_set)
        await ws.close(4401, _REVOKED)

    fake_ws.on_chat = on_chat
    repl = _repl(fake_ws, fake_api, ["hello"])
    first_line = repl.read_line

    def read_line(prompt):
        try:
            return first_line(prompt)
        except StopIteration:
            prompting.set()
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline and not repl._client.closed:
                time.sleep(0.01)
            if last is EOFError:
                raise EOFError from None
            return last

    repl.read_line = read_line
    _assert_revoked_exit(repl, fake_ws.url, capsys)
    assert [f["type"] for c in fake_ws.conns for f in c["frames"]].count("chat") == 1  # never re-sent


def test_revoked_after_a_proactive_refresh(fake_ws, fake_api, cfg_home, capsys) -> None:
    _refresher(fake_api, [500, 3600])

    async def on_resume(ws, _frame: dict) -> None:
        await ws.close(4401, _REVOKED)

    fake_ws.on_resume = on_resume
    _assert_revoked_exit(_repl(fake_ws, fake_api, ["hello", "again", "/quit"]), fake_ws.url, capsys)


def test_ctrl_c_while_connecting_drops_the_half_open_session(
    fake_ws, fake_api, cfg_home, capsys
) -> None:
    seen = {"n": 0}

    async def on_session(ws, _frame: dict) -> None:
        seen["n"] += 1
        if seen["n"] == 1:
            await ws.wait_closed()  # startup never gets its `session`
            return
        await ws.send(json.dumps({"type": "session", "token": "S2"}))

    fake_ws.on_session = on_session
    repl = _repl(fake_ws, fake_api, ["hello", "/quit"])
    first_line = repl.read_line
    lines = {"n": 0}

    def read_line(prompt):
        lines["n"] += 1
        if lines["n"] == 1:  # Ctrl-C cancelled startup before the first prompt
            assert repl._client is None  # discarded, not left half open
        return first_line(prompt)

    repl.read_line = read_line
    timer = threading.Timer(0.6, os.kill, (os.getpid(), signal.SIGINT))
    timer.start()
    try:
        assert repl.run() == Exit.OK
    finally:
        timer.cancel()
    chats = [f for c in fake_ws.conns for f in c["frames"] if f["type"] == "chat"]
    assert [c["message"] for c in chats] == ["hello"]  # first chat on a fresh session
    assert chats[0]["startNew"] is True
    assert capsys.readouterr().err == "mode: unknown (not connected)\n"
    assert fake_ws.conns[-1]["frames"][0]["type"] == "session_ready"


def test_a_dropped_client_forgets_its_queue_and_keeps_its_first_close() -> None:
    async def go() -> None:
        client = WsClient("http://x", None)
        client._inbox.put_nowait("stale")
        client._first_close = (4401, _REVOKED)
        await client.close()
        assert client.buffered() is False
        assert client.first_close == (4401, _REVOKED)

    asyncio.run(go())

"""Every exit path: a revoked 4401 close seen anywhere leaves no stored login and exits AUTH."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import threading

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
    real_out = repl_mod.out

    def out_then_interrupt(text, **kwargs):
        real_out(text, **kwargs)
        if text == "hi ":
            os.kill(os.getpid(), signal.SIGINT)

    monkeypatch.setattr(repl_mod, "out", out_then_interrupt)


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
    _assert_revoked_exit(_repl(fake_ws, fake_api, ["hello", "/quit"]), fake_ws.url, capsys)


def test_revoked_beside_a_protocol_error(fake_ws, fake_api, cfg_home, capsys) -> None:
    async def on_chat(ws, _frame: dict) -> None:
        await ws.send("not json")
        await ws.close(4401, _REVOKED)

    fake_ws.on_chat = on_chat
    _assert_revoked_exit(_repl(fake_ws, fake_api, ["hello", "/quit"]), fake_ws.url, capsys)


@pytest.mark.parametrize("last", ["again", "/quit", EOFError])
def test_revoked_while_idle_at_the_prompt(
    fake_ws, fake_api, cfg_home, capsys, monkeypatch, last
) -> None:
    prompting, hinted = threading.Event(), threading.Event()
    seen: dict = {}
    real_err = repl_mod.err

    def err_then_signal(text, **kwargs):
        real_err(text, **kwargs)
        if "coco login" in text:
            hinted.set()

    monkeypatch.setattr(repl_mod, "err", err_then_signal)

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
            seen["hint_before_return"] = hinted.wait(3)  # noticed while prompting, not at exit
            if last is EOFError:
                raise EOFError from None
            return last

    repl.read_line = read_line
    _assert_revoked_exit(repl, fake_ws.url, capsys)
    repl._prompt_thread.join(5)
    assert seen["hint_before_return"]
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
            await asyncio.sleep(30)  # the first connect never gets its `session`
        await ws.send(json.dumps({"type": "session", "token": "S2"}))

    fake_ws.on_session = on_session
    repl = _repl(fake_ws, fake_api, ["hello", "again", "/quit"])
    first_line = repl.read_line
    lines = {"n": 0}

    def read_line(prompt):
        lines["n"] += 1
        if lines["n"] == 2:  # the connect is stuck by now
            assert repl._client is None  # discarded, not left half open
        return first_line(prompt)

    repl.read_line = read_line
    timer = threading.Timer(0.6, os.kill, (os.getpid(), signal.SIGINT))
    timer.start()
    assert repl.run() == Exit.OK
    timer.cancel()
    chats = [f for c in fake_ws.conns for f in c["frames"] if f["type"] == "chat"]
    assert [c["message"] for c in chats] == ["again"]  # on the fresh, established session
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


@pytest.mark.parametrize("command", ["/new", "/open C2"])
def test_revoke_recorded_while_forgetting_a_turn_stops_new_and_open(
    fake_ws, fake_api, cfg_home, capsys, monkeypatch, command
) -> None:
    def forget_then_revoke(self, _runner) -> None:
        self._revoked_seen = True  # the retired socket's close recorded a revoke

    monkeypatch.setattr(Repl, "_forget_owed", forget_then_revoke)
    sent = []
    fake_ws.on_chat = lambda _ws, frame: sent.append(frame)
    repl = _repl(fake_ws, fake_api, [command, "must not be sent"])
    assert repl.run() == Exit.AUTH
    captured = capsys.readouterr()
    assert captured.err.count("coco login") == 1 and load(fake_ws.url) is None
    assert sent == [] and "new conversation" not in captured.out and "opening" not in captured.out.lower()

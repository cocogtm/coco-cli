"""A turn cut off by a close is reported, never awaited: the server drops it with the socket."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import sys
import threading
import time
from types import SimpleNamespace

import pytest
from websockets.frames import Close

from coco import creds
from coco import repl as repl_mod
from coco.authapi import AccessToken
from coco.config import Exit
from coco.creds import load, save
from coco.repl import Repl
from coco.ws_client import LoginRevoked, TokenExpired, WsClient

_INTERRUPTED = "request interrupted; resend"
_PARTLY = "request interrupted; it may have partly run - check before resending"


@pytest.fixture(autouse=True)
def _fast_backoff(monkeypatch):
    monkeypatch.setattr(repl_mod, "_BACKOFF", (0, 0, 0))


async def _until(check, timeout: float = 5) -> None:
    """Setup poll that fails fast instead of hanging the suite."""
    async with asyncio.timeout(timeout):
        while not check():
            await asyncio.sleep(0.01)


def _repl(fake_ws, fake_api) -> Repl:
    return Repl(
        fake_ws.url,
        read_line=lambda _p: "",
        access=AccessToken(fake_api.url, "coco_cli_RT"),
    )


def _turn_once(repl: Repl, text: str = "hello"):
    async def go():
        try:
            return await asyncio.wait_for(repl._turn(text), 5)
        finally:
            await repl._drop()

    return asyncio.run(go())


def _drop_after(first: dict, code: int, reason: str):
    async def on_chat(ws, _frame: dict) -> None:
        await ws.send(json.dumps({**first, "seq": 1}))
        await ws.close(code, reason)

    return on_chat


@pytest.mark.parametrize(("code", "reason"), [(4401, "Token expired"), (1011, "auth check unavailable"), (1012, "")])
def test_mid_turn_close_returns_without_waiting_for_a_resumed_turn(
    fake_ws, fake_api, cfg_home, capsys, code, reason
) -> None:
    """The server cancelled the turn: report it, reconnect fresh, never resume or hang."""
    fake_ws.on_chat = _drop_after({"type": "token", "content": "hi "}, code, reason)
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    assert _turn_once(_repl(fake_ws, fake_api)) is None
    err = capsys.readouterr().err
    assert _INTERRUPTED in err
    assert "partly run" not in err
    assert len(fake_ws.conns) == 1  # no reconnect at the prompt: the next chat opens the new session


@pytest.mark.parametrize(
    "kind", ["tool_start", "tool_progress", "tool_result", "autonomous_action", "artifact_ready"]
)
def test_side_effect_frame_changes_the_interrupted_message(
    fake_ws, fake_api, cfg_home, capsys, kind
) -> None:
    fake_ws.on_chat = _drop_after({"type": kind}, 4401, "Token expired")
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    assert _turn_once(_repl(fake_ws, fake_api)) is None
    assert _PARTLY in capsys.readouterr().err


def test_completed_turn_prints_no_interrupted_notice(fake_ws, fake_api, cfg_home, capsys) -> None:
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    assert _turn_once(_repl(fake_ws, fake_api)) is None
    captured = capsys.readouterr()
    assert "hi there" in captured.out
    assert "interrupted" not in captured.err


def test_next_turn_after_interruption_gets_its_own_answer_only(
    fake_ws, fake_api, cfg_home, capsys
) -> None:
    state = {"n": 0}

    async def on_chat(ws, _frame: dict) -> None:
        state["n"] += 1
        if state["n"] == 1:
            await ws.send(json.dumps({"type": "token", "content": "hi ", "seq": 1}))
            await ws.close(1012)
            return
        await ws.send(json.dumps({"type": "complete", "conversationId": "C1", "message": "second answer", "seq": 5}))

    async def replay(ws, _frame: dict) -> None:
        await ws.send(json.dumps({"type": "token", "content": "STALE", "seq": 2}))
        await ws.send(json.dumps({"type": "complete", "conversationId": "C1", "message": "STALE", "seq": 3}))

    fake_ws.on_chat = on_chat
    fake_ws.on_resume = replay
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    lines = iter(["hello", "again", "/quit"])
    code = Repl(
        fake_ws.url,
        read_line=lambda _p: next(lines),
        access=AccessToken(fake_api.url, "coco_cli_RT"),
    ).run()
    assert code == 0
    captured = capsys.readouterr()
    assert "second answer" in captured.out
    assert "STALE" not in captured.out
    assert state["n"] == 2


def _cancelled_turn(fake_ws, fake_api, on_cancel):
    async def on_chat(ws, _frame: dict) -> None:
        await ws.send(json.dumps({"type": "token", "content": "hi ", "seq": 1}))

    fake_ws.on_chat = on_chat
    fake_ws.on_cancel = on_cancel
    repl = _repl(fake_ws, fake_api)

    async def go():
        task = asyncio.ensure_future(repl._turn("hello"))
        await asyncio.sleep(0.6)
        task.cancel()
        try:
            return await asyncio.wait_for(task, 5)
        finally:
            await repl._drop()

    return repl, asyncio.run(go())


def test_ctrl_c_cancel_with_expiry_refreshes_and_reconnects_fresh(
    fake_ws, fake_api, cfg_home, capsys
) -> None:
    async def on_cancel(ws, _frame: dict) -> None:
        await ws.close(4401, "Token expired")

    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    repl, status = _cancelled_turn(fake_ws, fake_api, on_cancel)
    assert status is None
    assert repl._expiries == 1
    assert len([r for r in fake_api.requests if r["path"] == "/api/auth/cli/refresh"]) == 1
    assert len(fake_ws.conns) == 1  # the refresh and the new session wait for the next chat
    assert _INTERRUPTED in capsys.readouterr().err


def test_ctrl_c_cancel_with_1011_backs_off_and_reconnects_fresh(
    fake_ws, fake_api, cfg_home, capsys
) -> None:
    async def on_cancel(ws, _frame: dict) -> None:
        await ws.close(1011, "auth check unavailable")

    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    repl, status = _cancelled_turn(fake_ws, fake_api, on_cancel)
    assert status is None
    assert repl._unavailable == 1
    assert len(fake_ws.conns) == 1


def test_close_reason_is_read_while_the_socket_is_still_closing() -> None:
    ws = SimpleNamespace(
        state=SimpleNamespace(name="CLOSING"),
        close_code=None,
        close_reason=None,
        protocol=SimpleNamespace(close_rcvd=Close(4401, "CLI login revoked")),
    )
    client = WsClient("http://x", None)
    client._ws = ws
    assert isinstance(client.close_error(), LoginRevoked)
    ws.protocol.close_rcvd = Close(4401, "Token expired")
    assert isinstance(client.close_error(), LoginRevoked)  # the first close is the record
    other = WsClient("http://x", None)
    other._ws = ws
    assert isinstance(other.close_error(), TokenExpired)


def test_delete_is_compare_and_delete(cfg_home) -> None:
    save("http://app", {"refreshToken": "coco_cli_NEW"})
    assert creds.delete("http://app", only_if_refresh="coco_cli_OLD") is False
    assert load("http://app")["refreshToken"] == "coco_cli_NEW"
    assert creds.delete("http://app", only_if_refresh="coco_cli_NEW") is True
    assert load("http://app") is None


def test_revoked_never_deletes_a_login_saved_after_the_check(
    fake_ws, fake_api, cfg_home, monkeypatch
) -> None:
    """A stale load() that still shows our token must not make us delete the newer login."""

    async def on_chat(ws, _frame: dict) -> None:
        await ws.close(4401, "CLI login revoked")

    fake_ws.on_chat = on_chat
    save(fake_ws.url, {"refreshToken": "coco_cli_NEW"})
    monkeypatch.setattr(creds, "load", lambda _app: {"refreshToken": "coco_cli_RT"})
    lines = iter(["hello"])
    code = Repl(
        fake_ws.url,
        read_line=lambda _p: next(lines),
        access=AccessToken(fake_api.url, "coco_cli_RT"),
    ).run()
    assert code != 0
    assert load(fake_ws.url)["refreshToken"] == "coco_cli_NEW"


def test_send_that_raises_after_writing_is_never_resent(
    fake_ws, fake_api, cfg_home, capsys, monkeypatch
) -> None:
    from coco.ws_client import WsClient, WsClosed

    real_send = WsClient.send

    async def write_then_fail(self, frame: dict) -> None:
        await real_send(self, frame)
        if frame.get("type") == "chat":
            raise WsClosed("connection closed")

    monkeypatch.setattr(WsClient, "send", write_then_fail)
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    assert _turn_once(_repl(fake_ws, fake_api)) is None
    assert len([f for c in fake_ws.conns for f in c["frames"] if f.get("type") == "chat"]) == 1
    assert _INTERRUPTED in capsys.readouterr().err


def test_close_landing_before_cancel_still_prints_the_hint(
    fake_ws, fake_api, cfg_home, capsys
) -> None:
    fake_ws.on_chat = _drop_after({"type": "tool_start"}, 1012, "")
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    repl = _repl(fake_ws, fake_api)

    async def go():
        try:
            await repl._open()
            await repl._client.send({"type": "chat", "message": "hi"})
            repl._side_effect = True
            await _until(lambda: repl._client.closed)
            return await asyncio.wait_for(repl._on_cancel(), 5)
        finally:
            await repl._drop()

    assert asyncio.run(go()) is None
    assert _PARTLY in capsys.readouterr().err
    assert len(fake_ws.conns) == 1


def test_a_silent_server_after_a_mid_turn_close_does_not_end_the_repl(
    fake_ws, fake_api, cfg_home
) -> None:
    """The reconnect is the next chat's job: the prompt returns at once, never Exit.TIMEOUT."""
    drop = _drop_after({"type": "token", "content": "hi "}, 1012, "")

    async def silent(_ws, _frame: dict) -> None:
        await asyncio.sleep(3600)  # a server that never answers session_ready

    async def on_chat(ws, frame: dict) -> None:
        fake_ws.on_session = silent  # every connect after this one gets no `session`
        await drop(ws, frame)

    fake_ws.on_chat = on_chat
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    prompts: list[str] = []
    lines = iter(["hello", "/quit"])

    def read_line(_p: str) -> str:
        prompts.append(next(lines))
        return prompts[-1]

    repl = _repl(fake_ws, fake_api)
    repl.read_line = read_line
    started = time.monotonic()
    assert repl.run() == Exit.OK
    assert prompts == ["hello", "/quit"]  # back at the prompt after the close
    assert time.monotonic() - started < 5
    assert len(fake_ws.conns) == 1


@pytest.mark.parametrize("tty", [True, False])
def test_revoked_mid_turn_exits_to_coco_login_on_any_terminal(
    fake_ws, fake_api, cfg_home, capsys, monkeypatch, tty
) -> None:
    async def on_chat(ws, _frame: dict) -> None:
        await ws.close(4401, "CLI login revoked")

    def no_login(_app: str) -> int:
        raise AssertionError("no inline login")

    fake_ws.on_chat = on_chat
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    monkeypatch.setattr(sys.stdin, "isatty", lambda: tty, raising=False)
    monkeypatch.setattr("coco.login.login", no_login)
    lines = iter(["hello", "again", "/quit"])
    code = Repl(
        fake_ws.url,
        read_line=lambda _p: next(lines),
        access=AccessToken(fake_api.url, "coco_cli_RT"),
    ).run()
    assert code == Exit.AUTH
    assert "coco login" in capsys.readouterr().err
    assert load(fake_ws.url) is None
    assert "resume" not in [f.get("type") for c in fake_ws.conns for f in c["frames"]]
    assert len(fake_ws.conns) == 1


def test_bootstrap_review_card_does_not_end_the_next_turn(
    fake_ws, fake_api, cfg_home, capsys
) -> None:
    """A pending meta_review pushed at connect carries no conversationId: not this turn's frame."""

    async def on_chat(ws, _frame: dict) -> None:
        await ws.send(json.dumps({"type": "meta_review", "cardId": "P1", "seq": 1}))
        await ws.send(json.dumps({"type": "complete", "conversationId": "C1", "message": "the answer", "seq": 2}))

    fake_ws.on_chat = on_chat
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    assert _turn_once(_repl(fake_ws, fake_api)) is None
    out = capsys.readouterr().out
    assert "the answer" in out
    assert "meta_review" in out


def test_bootstrap_notice_never_borrows_the_entered_conversation_target(
    fake_ws, fake_api, cfg_home, capsys
) -> None:
    async def on_session(ws, _frame: dict) -> None:
        await ws.send(json.dumps({"type": "meta_review", "cardId": "P1"}))
        await ws.send(json.dumps({"type": "session", "token": "S1"}))

    fake_ws.on_session = on_session
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    lines = iter(["/open /cb?code=CANARY", "hello", "/quit"])
    repl = _repl(fake_ws, fake_api)
    repl.read_line = lambda _p: next(lines)
    repl.run()
    captured = capsys.readouterr()
    assert "meta_review: review in the web app" in captured.out
    assert "CANARY" not in captured.out + captured.err


def test_ctrl_c_racing_a_close_after_complete_shows_the_answer(
    fake_ws, fake_api, cfg_home, capsys
) -> None:
    fake_ws.on_chat = _drop_after(
        {"type": "complete", "conversationId": "C1", "message": "finished answer"}, 1012, ""
    )
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    repl = _repl(fake_ws, fake_api)

    async def go():
        try:
            await repl._open()
            await repl._client.send({"type": "chat", "message": "hi"})
            await _until(lambda: repl._client.closed)
            return await asyncio.wait_for(repl._on_cancel(), 5)
        finally:
            await repl._drop()

    assert asyncio.run(go()) is None
    captured = capsys.readouterr()
    assert "finished answer" in captured.out
    assert "resend" not in captured.err


def _sigint_in(repl: Repl, name: str, nth: int = 1) -> None:
    real = getattr(repl, name)
    calls = {"n": 0}

    async def interrupt(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == nth:
            os.kill(os.getpid(), signal.SIGINT)
            await asyncio.sleep(5)
        return await real(*args, **kwargs)

    setattr(repl, name, interrupt)


def test_ctrl_c_during_the_1011_backoff_exits_130(fake_ws, fake_api, cfg_home) -> None:
    fake_ws.on_chat = _drop_after({"type": "token", "content": "hi "}, 1011, "auth check unavailable")
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    repl = _repl(fake_ws, fake_api)
    _sigint_in(repl, "_on_auth_close")
    lines = iter(["hello", "/quit"])
    repl.read_line = lambda _p: next(lines)
    assert repl.run() == repl_mod._SIGINT


def test_second_ctrl_c_during_the_reconnect_after_cancel_exits_130(
    fake_ws, fake_api, cfg_home, monkeypatch
) -> None:
    async def on_chat(ws, _frame: dict) -> None:
        await ws.send(json.dumps({"type": "token", "content": "hi ", "seq": 1}))

    async def on_cancel(ws, _frame: dict) -> None:
        await ws.close(1012)

    fake_ws.on_chat = on_chat
    fake_ws.on_cancel = on_cancel
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    repl = _repl(fake_ws, fake_api)
    _sigint_in(repl, "_drop")  # the first teardown after the cancel
    real_out = repl_mod.out

    def out_then_interrupt(text, **kwargs):
        real_out(text, **kwargs)
        if text == "hi ":
            os.kill(os.getpid(), signal.SIGINT)  # the first Ctrl-C, once the token has streamed

    monkeypatch.setattr(repl_mod, "out", out_then_interrupt)
    lines = iter(["hello", "/quit"])
    repl.read_line = lambda _p: next(lines)
    assert repl.run() == repl_mod._SIGINT


def _wait_buffered(repl: Repl):
    async def go():
        await repl._open()
        await repl._client.send({"type": "chat", "message": "hi"})
        await _until(repl._client.buffered)

    return go


def test_ctrl_c_keeps_a_buffered_answer_when_the_cancel_write_fails(
    fake_ws, fake_api, cfg_home, capsys
) -> None:
    async def on_chat(ws, _frame: dict) -> None:
        await ws.send(json.dumps({"type": "complete", "conversationId": "C1", "message": "kept answer", "seq": 1}))

    fake_ws.on_chat = on_chat
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    repl = _repl(fake_ws, fake_api)

    async def go():
        try:
            await _wait_buffered(repl)()

            async def backpressure(_frame):
                raise repl_mod.WsClosed("write failed")

            repl._client.send = backpressure
            return await asyncio.wait_for(repl._on_cancel(), 5)
        finally:
            await repl._drop()

    assert asyncio.run(go()) is None
    captured = capsys.readouterr()
    assert "kept answer" in captured.out
    assert "resend" not in captured.err


def test_ctrl_c_drain_from_a_revoked_socket_exits_to_coco_login(
    fake_ws, fake_api, cfg_home, capsys
) -> None:
    fake_ws.on_chat = _drop_after(
        {"type": "complete", "conversationId": "C1", "message": "last answer"}, 4401, "CLI login revoked"
    )
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    repl = _repl(fake_ws, fake_api)

    async def go():
        try:
            await _wait_buffered(repl)()
            await _until(lambda: repl._client.closed)
            return await asyncio.wait_for(repl._on_cancel(), 5)
        finally:
            await repl._drop()

    assert asyncio.run(go()) == Exit.AUTH
    assert repl._finish(Exit.AUTH) == Exit.AUTH  # the exit path prints the hint and deletes
    captured = capsys.readouterr()
    assert "last answer" in captured.out
    assert "coco login" in captured.err
    assert load(fake_ws.url) is None


def test_ctrl_c_sends_cancel_while_a_message_is_half_received(fake_ws, fake_api, cfg_home, capsys) -> None:
    tasks: list = []

    async def on_chat(ws, _frame: dict) -> None:
        record = fake_ws.conns[-1]

        async def parts():
            yield '{"type": "complete", "conversationId": "C1", '
            await _until(lambda: any(f.get("type") == "cancel" for f in record["frames"]))
            yield '"message": "late answer", "seq": 1}'

        tasks.append(asyncio.create_task(ws.send(parts())))

    fake_ws.on_chat = on_chat
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    repl = _repl(fake_ws, fake_api)

    async def go():
        try:
            await repl._open()
            await repl._client.send({"type": "chat", "message": "hi"})
            await asyncio.sleep(0.3)  # the first fragment is in; the rest is withheld
            return await asyncio.wait_for(repl._on_cancel(), 5)
        finally:
            await repl._drop()

    assert asyncio.run(go()) is None
    assert "late answer" in capsys.readouterr().out


def test_complete_arriving_while_the_cancel_write_fails_is_still_printed(
    fake_ws, fake_api, cfg_home, capsys
) -> None:
    go_ahead = {"now": False}

    async def on_chat(ws, _frame: dict) -> None:
        await _until(lambda: go_ahead["now"])
        await ws.send(json.dumps({"type": "complete", "conversationId": "C1", "message": "raced answer", "seq": 1}))

    fake_ws.on_chat = on_chat
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    repl = _repl(fake_ws, fake_api)

    async def go():
        try:
            await repl._open()
            await repl._client.send({"type": "chat", "message": "hi"})

            async def stalled_then_reset(_frame):
                go_ahead["now"] = True
                await _until(repl._client.buffered)  # the answer lands while the write is stalled
                raise repl_mod.WsClosed("write failed")

            repl._client.send = stalled_then_reset
            return await asyncio.wait_for(repl._on_cancel(), 5)
        finally:
            await repl._drop()

    assert asyncio.run(go()) is None
    captured = capsys.readouterr()
    assert "raced answer" in captured.out
    assert "resend" not in captured.err


def test_ctrl_c_after_a_protocol_error_still_exits_to_coco_login_on_a_revoked_close(
    fake_ws, fake_api, cfg_home, capsys
) -> None:
    async def on_chat(ws, _frame: dict) -> None:
        await ws.send("not json")
        await ws.close(4401, "CLI login revoked")

    fake_ws.on_chat = on_chat
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    repl = _repl(fake_ws, fake_api)

    async def go():
        try:
            await _wait_buffered(repl)()
            await _until(lambda: repl._client.closed)
            return await asyncio.wait_for(repl._on_cancel(), 5)
        finally:
            await repl._drop()

    assert asyncio.run(go()) == Exit.AUTH
    assert repl._finish(Exit.AUTH) == Exit.AUTH
    assert "coco login" in capsys.readouterr().err
    assert load(fake_ws.url) is None


@pytest.mark.parametrize("last", ["/quit", None])
def test_revoked_close_landing_while_the_prompt_waits_exits_auth_on_quit_and_eof(
    fake_ws, fake_api, cfg_home, capsys, monkeypatch, last
) -> None:
    """The close that arrives during read_line is acted on at once: hint printed before read_line returns."""
    prompting, hinted = threading.Event(), threading.Event()
    seen: dict = {}
    real_err = repl_mod.err

    def err_then_signal(text, **kwargs):
        real_err(text, **kwargs)
        if "coco login" in text:
            hinted.set()

    monkeypatch.setattr(repl_mod, "err", err_then_signal)

    async def on_chat(ws, _frame: dict) -> None:
        await ws.send(json.dumps({"type": "complete", "conversationId": "C1", "message": "last answer", "seq": 1}))
        await _until(prompting.is_set)  # the close comes only once read_line is waiting
        await ws.close(4401, "CLI login revoked")

    fake_ws.on_chat = on_chat
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    repl = _repl(fake_ws, fake_api)
    lines = iter(["hello"])

    def read_line(_prompt):
        try:
            return next(lines)
        except StopIteration:
            prompting.set()
            seen["hint_before_return"] = hinted.wait(3)  # a loop that only looks at exit never hints
            if last is None:
                raise EOFError
            return last

    repl.read_line = read_line
    assert repl.run() == Exit.AUTH
    repl._prompt_thread.join(5)
    assert seen["hint_before_return"]
    captured = capsys.readouterr()
    assert "last answer" in captured.out
    assert "coco login" in captured.err
    assert load(fake_ws.url) is None


def test_reader_never_blocks_on_a_burst_and_a_replaced_client_leaves_no_reader(
    fake_ws, fake_api, cfg_home
) -> None:
    async def on_chat(ws, _frame: dict) -> None:
        for _ in range(40):
            await ws.send(json.dumps({"type": "notice", "seq": 1}))
        await ws.send(json.dumps({"type": "complete", "conversationId": "C1", "message": "end", "seq": 2}))
        await ws.close(1012)

    fake_ws.on_chat = on_chat
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    repl = _repl(fake_ws, fake_api)

    async def go():
        try:
            await repl._open()
            old = repl._client
            reader = old._pump_task
            await old.send({"type": "chat", "message": "hi"})
            await _until(lambda: old._inbox.qsize() >= 42)  # 40 + complete + the close, nobody reading
            await _until(lambda: old.closed)
            await repl._open()  # replaces the closed client
            assert repl._client is not old
            # the replacement closed the old client: reader gone and nothing left to read from it
            return reader.done() and old._pump_task is None and old._inbox.empty()
        finally:
            await repl._drop()

    assert asyncio.run(go()) is True


@pytest.mark.parametrize("where", ["turn", "connect"])
def test_revoked_close_with_a_protocol_error_still_exits_auth(
    fake_ws, fake_api, cfg_home, capsys, where
) -> None:
    async def bad_then_revoked(ws, _frame: dict) -> None:
        await ws.send("not json")
        await ws.close(4401, "CLI login revoked")

    if where == "turn":
        fake_ws.on_chat = bad_then_revoked
    else:
        fake_ws.on_session = bad_then_revoked
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    repl = _repl(fake_ws, fake_api)
    lines = iter(["hello", "/quit"])
    repl.read_line = lambda _p: next(lines)
    assert repl.run() == Exit.AUTH
    assert "coco login" in capsys.readouterr().err
    assert load(fake_ws.url) is None


def test_unwritable_store_still_prints_the_login_hint_and_exits_auth(
    fake_ws, fake_api, cfg_home, capsys, monkeypatch
) -> None:
    fake_api.handlers["/api/auth/cli/refresh"] = lambda _req: (401, {"detail": "invalid_grant"})

    def refuse(*_args, **_kwargs):
        raise OSError("read-only store")

    monkeypatch.setattr(creds, "delete", refuse)
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    repl = _repl(fake_ws, fake_api)
    lines = iter(["hello", "/quit"])
    repl.read_line = lambda _p: next(lines)
    assert repl.run() == Exit.AUTH
    assert "coco login" in capsys.readouterr().err


def test_ctrl_c_during_the_revoked_teardown_still_deletes_and_exits_auth(
    fake_ws, fake_api, cfg_home, capsys
) -> None:
    fake_ws.on_chat = _drop_after(
        {"type": "complete", "conversationId": "C1", "message": "last answer"}, 4401, "CLI login revoked"
    )
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    repl = _repl(fake_ws, fake_api)
    _sigint_in(repl, "_drop")
    lines = iter(["hello", "/quit"])

    def read_line(_prompt):
        line = next(lines)
        if line == "/quit":
            time.sleep(0.3)  # the close behind the answer lands first
        return line

    repl.read_line = read_line
    try:
        code = repl.run()
    except KeyboardInterrupt:
        code = "KeyboardInterrupt escaped"
    assert code == Exit.AUTH
    assert "coco login" in capsys.readouterr().err
    assert load(fake_ws.url) is None


def test_invalid_grant_on_the_first_refresh_deletes_the_login(fake_ws, fake_api, cfg_home, capsys) -> None:
    fake_api.handlers["/api/auth/cli/refresh"] = lambda _req: (401, {"detail": "invalid_grant"})
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    repl = _repl(fake_ws, fake_api)
    lines = iter(["hello", "/quit"])
    repl.read_line = lambda _p: next(lines)
    assert repl.run() == Exit.AUTH
    assert "coco login" in capsys.readouterr().err
    assert load(fake_ws.url) is None


def test_ctrl_c_with_a_stalled_cancel_write_still_ends_within_the_drain(
    fake_ws, fake_api, cfg_home, capsys, monkeypatch
) -> None:
    monkeypatch.setattr(repl_mod, "_DRAIN", 0.2)

    async def on_chat(ws, _frame: dict) -> None:
        await ws.send(json.dumps({"type": "token", "content": "hi ", "seq": 1}))

    fake_ws.on_chat = on_chat
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    repl = _repl(fake_ws, fake_api)

    async def go():
        try:
            await _wait_buffered(repl)()

            async def stalled(_frame):
                await asyncio.sleep(3600)  # a full socket buffer: the write never completes

            repl._client.send = stalled
            return await asyncio.wait_for(repl._on_cancel(), 2)
        finally:
            await repl._drop()

    assert asyncio.run(go()) is None
    assert _INTERRUPTED in capsys.readouterr().err


def test_protocol_error_while_cancelling_drops_the_socket_so_a_stale_complete_never_answers(
    fake_ws, fake_api, cfg_home, capsys
) -> None:
    state = {"n": 0}

    async def on_chat(ws, _frame: dict) -> None:
        state["n"] += 1
        if state["n"] == 1:
            await ws.send("not json")
            await ws.send(json.dumps({"type": "complete", "conversationId": "C1", "message": "STALE", "seq": 2}))
        else:
            await ws.send(json.dumps({"type": "complete", "conversationId": "C1", "message": "second answer", "seq": 1}))

    fake_ws.on_chat = on_chat
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    repl = _repl(fake_ws, fake_api)

    async def go():
        try:
            await _wait_buffered(repl)()
            assert await asyncio.wait_for(repl._on_cancel(), 5) is None
            assert repl._client is None
            return await asyncio.wait_for(repl._turn("again"), 5)
        finally:
            await repl._drop()

    assert asyncio.run(go()) is None
    captured = capsys.readouterr()
    assert "second answer" in captured.out
    assert "STALE" not in captured.out


def test_a_revoked_close_already_received_survives_ctrl_c_in_close() -> None:
    ws = SimpleNamespace(
        state=SimpleNamespace(name="CLOSING"),
        close_code=None,
        close_reason=None,
        protocol=SimpleNamespace(close_rcvd=Close(4401, "CLI login revoked")),
    )

    async def go():
        client = WsClient("http://x", None)
        client._ws = ws
        client._pump_task = asyncio.ensure_future(asyncio.sleep(3600))  # has not recorded the close
        closing = asyncio.ensure_future(client.close())
        await asyncio.sleep(0)  # close() is now waiting on the pump
        closing.cancel()  # Ctrl-C
        try:
            await closing
        except asyncio.CancelledError:
            pass
        return client._first_close

    assert asyncio.run(go()) == (4401, "CLI login revoked")


def test_sigint_during_the_credentials_delete_still_deletes_and_exits_auth(
    fake_ws, fake_api, cfg_home, capsys, monkeypatch
) -> None:
    fake_ws.on_chat = _drop_after(
        {"type": "complete", "conversationId": "C1", "message": "last answer"}, 4401, "CLI login revoked"
    )
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    repl = _repl(fake_ws, fake_api)
    real_delete = creds.delete

    def delete_after_ctrl_c(*args, **kwargs):
        os.kill(os.getpid(), signal.SIGINT)  # Ctrl-C lands inside the teardown
        return real_delete(*args, **kwargs)

    monkeypatch.setattr(creds, "delete", delete_after_ctrl_c)
    lines = iter(["hello", "/quit"])

    def read_line(_prompt):
        line = next(lines)
        if line == "/quit":
            time.sleep(0.3)  # the close behind the answer lands first
        return line

    repl.read_line = read_line
    assert repl.run() == Exit.AUTH
    assert load(fake_ws.url) is None
    assert "coco login" in capsys.readouterr().err


def test_ctrl_c_in_herdr_release_never_skips_the_hint_or_the_delete(
    fake_ws, fake_api, cfg_home, capsys, monkeypatch
) -> None:
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    repl = _repl(fake_ws, fake_api)
    repl._revoked_seen = True

    def slow_release():
        raise KeyboardInterrupt  # Ctrl-C while `herdr pane release` waits

    def eof(_prompt):
        raise EOFError

    repl.read_line = eof
    monkeypatch.setattr(repl_mod.herdr, "release", slow_release)
    assert repl.run() == Exit.AUTH
    assert "coco login" in capsys.readouterr().err
    assert load(fake_ws.url) is None


def test_a_revoked_close_arriving_during_close_survives_ctrl_c_in_close() -> None:
    protocol = SimpleNamespace(close_rcvd=None)
    ws = SimpleNamespace(state=SimpleNamespace(name="CLOSING"), close_code=None, close_reason=None,
                         protocol=protocol)

    async def go():
        client = WsClient("http://x", None)
        client._ws = ws
        client._pump_task = asyncio.ensure_future(asyncio.sleep(3600))
        closing = asyncio.ensure_future(client.close())
        await asyncio.sleep(0)  # the first snapshot saw nothing; close() now waits on the pump
        protocol.close_rcvd = Close(4401, "CLI login revoked")  # the revoke lands during that wait
        closing.cancel()  # Ctrl-C
        try:
            await closing
        except asyncio.CancelledError:
            pass
        return client._first_close

    assert asyncio.run(go()) == (4401, "CLI login revoked")


def test_protocol_error_cancelling_the_first_chat_restarts_the_conversation(
    fake_ws, fake_api, cfg_home
) -> None:
    async def on_cancel(ws, _frame: dict) -> None:
        await ws.send("not json")

    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})

    async def on_chat(ws, _frame: dict) -> None:
        await ws.send(json.dumps({"type": "token", "content": "hi ", "seq": 1}))

    fake_ws.on_chat = on_chat
    fake_ws.on_cancel = on_cancel
    repl = _repl(fake_ws, fake_api)

    async def run():
        task = asyncio.ensure_future(repl._turn("hello"))
        await asyncio.sleep(0.6)
        task.cancel()
        assert await asyncio.wait_for(task, 5) is None
        assert repl._client is None
        fake_ws.on_chat = lambda ws, _f: ws.send(
            json.dumps({"type": "complete", "conversationId": "C1", "message": "ok", "seq": 1})
        )
        try:
            await asyncio.wait_for(repl._turn("again"), 5)
        finally:
            await repl._drop()

    asyncio.run(run())
    chats = [f for c in fake_ws.conns for f in c["frames"] if f["type"] == "chat"]
    assert [bool(f.get("startNew")) for f in chats] == [True, True]


def test_chat_after_a_cancel_in_the_same_conversation_ignores_the_late_complete(
    fake_ws, fake_api, cfg_home, capsys
) -> None:
    state = {"n": 0}

    async def on_chat(ws, _frame: dict) -> None:
        state["n"] += 1
        if state["n"] == 1:
            await ws.send(json.dumps({"type": "token", "content": "A ", "seq": 1}))
            return
        await asyncio.sleep(0.6)  # B answers after A's late complete would have arrived
        await ws.send(json.dumps({"type": "complete", "conversationId": "C1", "message": "B text", "seq": 1}))

    async def on_cancel(ws, _frame: dict) -> None:
        await ws.send(json.dumps({"type": "cancelled"}))
        asyncio.get_running_loop().call_later(
            0.3, lambda: asyncio.ensure_future(
                ws.send(json.dumps({"type": "complete", "conversationId": "C1", "message": "A late"}))
            )
        )

    fake_ws.on_chat = on_chat
    fake_ws.on_cancel = on_cancel
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    repl = _repl(fake_ws, fake_api)
    repl.conversation_id, repl._started = "C1", True

    async def go():
        task = asyncio.ensure_future(repl._turn("A"))
        await asyncio.sleep(0.6)
        task.cancel()
        assert await asyncio.wait_for(task, 5) is None
        try:
            await asyncio.wait_for(repl._turn("B"), 5)
        finally:
            await repl._drop()

    asyncio.run(go())
    out = capsys.readouterr().out
    assert "B text" in out and "A late" not in out
    assert repl.conversation_id == "C1"
    chats = [(i, f.get("conversationId")) for i, c in enumerate(fake_ws.conns) for f in c["frames"] if f["type"] == "chat"]
    assert chats == [(0, "C1"), (1, "C1")]  # B on a fresh socket, same conversation


def test_frames_before_session_retain_only_bootstrap_cards(fake_ws, fake_api, cfg_home) -> None:
    async def on_session(ws, _frame: dict) -> None:
        for n in range(50):
            await ws.send(json.dumps({"type": "token", "content": "x" * 100, "seq": n}))
        await ws.send(json.dumps({"type": "meta_review", "cardId": "P1"}))
        await ws.send(json.dumps({"type": "session", "token": "S1"}))

    fake_ws.on_session = on_session
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    client = WsClient(fake_ws.url, AccessToken(fake_api.url, "coco_cli_RT"))

    async def go():
        try:
            await client.connect()
            return list(client.early)
        finally:
            await client.close()

    assert [f["type"] for f in asyncio.run(go())] == ["meta_review"]


def test_revoke_while_the_card_closed_cue_waits_exits_auth_without_input(
    fake_ws, fake_api, cfg_home, capsys
) -> None:
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    repl = _repl(fake_ws, fake_api)

    def read_line(_prompt):
        raise AssertionError("no input may be needed once the login is revoked")

    repl.read_line = read_line

    async def go():
        await repl._open()
        repl._reading = True  # a stale card reader still owns stdin
        loop = asyncio.get_running_loop()
        loop.call_later(0.3, lambda: loop.run_in_executor(None, fake_ws.close_all, 4401, "CLI login revoked"))
        try:
            await asyncio.wait_for(repl._prompt(), 5)
        except repl_mod._Stop as ended:
            return ended.code
        finally:
            await repl._drop()

    assert asyncio.run(go()) == Exit.AUTH
    assert repl._finish(Exit.AUTH) == Exit.AUTH
    assert "coco login" in capsys.readouterr().err
    assert load(fake_ws.url) is None


def test_complete_buffered_while_the_cancel_write_stalls_is_printed_not_lost(
    fake_ws, fake_api, cfg_home, capsys, monkeypatch
) -> None:
    monkeypatch.setattr(repl_mod, "_DRAIN", 0.6)
    release = threading.Event()  # the fake server runs on its own loop

    async def on_chat(ws, _frame: dict) -> None:
        await ws.send(json.dumps({"type": "token", "content": "hi ", "seq": 1}))
        while not release.is_set():  # the complete lands only once the cancel write is stalling
            await asyncio.sleep(0.01)
        await ws.send(json.dumps({"type": "complete", "conversationId": "C1", "message": "the answer", "seq": 2}))

    fake_ws.on_chat = on_chat
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    repl = _repl(fake_ws, fake_api)
    entered = asyncio.Event()

    async def go():
        try:
            await _wait_for_token(repl)

            async def stalled(_frame):
                entered.set()
                release.set()
                await asyncio.sleep(3600)

            repl._client.send = stalled
            status = await asyncio.wait_for(repl._on_cancel(), 3)
            assert entered.is_set()
            return status, repl._client  # the stalled socket must already be dropped
        finally:
            await repl._drop()

    status, client_after = asyncio.run(go())
    assert status is None and client_after is None
    captured = capsys.readouterr()
    assert repl.conversation_id == "C1"
    assert _INTERRUPTED not in captured.err
    assert "web: " in captured.out  # the complete was processed


async def _wait_for_token(repl: Repl) -> None:
    await repl._open()
    await repl._client.send({"type": "chat", "message": "hi"})
    for _ in range(100):
        if repl._client.buffered():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("no frame buffered")


def test_buffered_token_expired_close_during_a_stalled_cancel_write_clears_the_token(
    fake_ws, fake_api, cfg_home, monkeypatch
) -> None:
    monkeypatch.setattr(repl_mod, "_DRAIN", 0.4)
    release = threading.Event()  # the fake server runs on its own loop

    async def on_chat(ws, _frame: dict) -> None:
        await ws.send(json.dumps({"type": "token", "content": "hi ", "seq": 1}))
        while not release.is_set():
            await asyncio.sleep(0.01)
        await ws.close(4401, "Token expired")

    fake_ws.on_chat = on_chat
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    repl = _repl(fake_ws, fake_api)

    async def go():
        try:
            await _wait_for_token(repl)
            assert repl.access._token is not None

            async def stalled(_frame):
                release.set()
                await asyncio.sleep(3600)

            repl._client.send = stalled
            await asyncio.wait_for(repl._on_cancel(), 3)
            return repl.access._token
        finally:
            await repl._drop()

    assert asyncio.run(go()) is None  # the rejected JWT is not reused


def test_refresh_503_after_a_buffered_token_expired_close_exits_auth(
    fake_ws, fake_api, cfg_home, monkeypatch
) -> None:
    monkeypatch.setattr(repl_mod, "_DRAIN", 0.4)
    release = threading.Event()

    async def on_chat(ws, _frame: dict) -> None:
        await ws.send(json.dumps({"type": "token", "content": "hi ", "seq": 1}))
        while not release.is_set():
            await asyncio.sleep(0.01)
        await ws.send(json.dumps({"type": "complete", "conversationId": "C1", "message": "x", "seq": 2}))
        await ws.close(4401, "Token expired")

    fake_ws.on_chat = on_chat
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    repl = _repl(fake_ws, fake_api)

    async def go():
        try:
            await _wait_for_token(repl)

            async def stalled(_frame):
                release.set()
                await asyncio.sleep(3600)

            repl._client.send = stalled
            await asyncio.wait_for(repl._on_cancel(), 3)
            fake_api.handlers["/api/auth/cli/refresh"] = lambda _req: (503, {"error": "down"})
            return await asyncio.wait_for(repl._open(), 5)
        finally:
            await repl._drop()

    assert asyncio.run(go()) == Exit.AUTH  # a refresh that fails after Token expired is auth, not backend


def test_new_retires_the_owed_socket_through_run_even_when_ctrl_c_cuts_the_close(
    fake_ws, fake_api, cfg_home, monkeypatch
) -> None:
    monkeypatch.setattr(repl_mod, "_DRAIN", 1.0)
    finished: list = []

    async def on_chat(ws, _frame: dict) -> None:
        await ws.send(json.dumps({"type": "cancelled"}))  # the turn is cancelled: its socket is owed

    fake_ws.on_chat = on_chat
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    repl = _repl(fake_ws, fake_api)
    lines = iter(["hello", "/new", "/quit"])

    def read_line(_prompt: str) -> str:
        line = next(lines)
        if line == "/new":
            _slow_transport_close(repl._client, finished)
            threading.Timer(0.1, os.kill, (os.getpid(), signal.SIGINT)).start()  # Ctrl-C mid-close
        return line

    repl.read_line = read_line
    repl.run()
    assert finished == [1]  # the real close ran to the transport; a plain _drop() would be cancelled


def test_frame_with_a_non_string_type_before_session_is_skipped(fake_ws, fake_api, cfg_home) -> None:
    async def on_session(ws, _frame: dict) -> None:
        await ws.send(json.dumps({"type": []}))
        await ws.send(json.dumps({"type": {"a": 1}}))
        await ws.send(json.dumps({"type": "meta_review", "conversationId": "C9"}))  # never announced: not kept
        await ws.send(json.dumps({"type": "session", "token": "S1"}))

    fake_ws.on_session = on_session
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    client = WsClient(fake_ws.url, AccessToken(fake_api.url, "coco_cli_RT"))

    async def go():
        try:
            await client.connect()
            return list(client.early)
        finally:
            await client.close()

    assert asyncio.run(go()) == []


def test_complete_then_token_expired_during_a_stalled_cancel_write_keeps_the_answer_and_clears_the_token(
    fake_ws, fake_api, cfg_home, monkeypatch
) -> None:
    monkeypatch.setattr(repl_mod, "_DRAIN", 0.4)
    release = threading.Event()

    async def on_chat(ws, _frame: dict) -> None:
        await ws.send(json.dumps({"type": "token", "content": "hi ", "seq": 1}))
        while not release.is_set():
            await asyncio.sleep(0.01)
        await ws.send(json.dumps({"type": "complete", "conversationId": "C1", "message": "the answer", "seq": 2}))
        await ws.close(4401, "Token expired")

    fake_ws.on_chat = on_chat
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    repl = _repl(fake_ws, fake_api)

    async def go():
        try:
            await _wait_for_token(repl)

            async def stalled(_frame):
                release.set()
                await asyncio.sleep(3600)

            repl._client.send = stalled
            await asyncio.wait_for(repl._on_cancel(), 3)
            return repl.access._token
        finally:
            await repl._drop()

    assert asyncio.run(go()) is None  # the rejected JWT is not reused
    assert repl.conversation_id == "C1"  # ...and the answer that landed first is kept


def _slow_transport_close(client, finished: list) -> None:
    ws, original = client._ws, client._ws.close

    async def slow(*args, **kwargs):
        await asyncio.sleep(0.2)
        finished.append(1)
        await original(*args, **kwargs)

    ws.close = slow


@pytest.mark.parametrize("via_turn", [True, False])
def test_ctrl_c_while_retiring_a_cancelled_turn_still_closes_the_real_transport(
    fake_ws, fake_api, cfg_home, via_turn
) -> None:
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    repl = _repl(fake_ws, fake_api)
    finished: list = []

    async def go():
        await repl._open()
        _slow_transport_close(repl._client, finished)
        if via_turn:
            repl._owed = "A"  # a cancelled turn is owed: the next chat retires its socket first
            task = asyncio.ensure_future(repl._turn("again"))
        else:
            task = asyncio.ensure_future(repl._retire())  # what /new and /open run
        await asyncio.sleep(0.05)
        task.cancel()  # Ctrl-C mid-close
        result = await asyncio.wait_for(task, 3)
        await repl._drop()
        return result

    assert asyncio.run(go()) in (None, True)  # back at the prompt, not cancelled out of the REPL
    assert finished == [1]  # the one close ran to the underlying transport

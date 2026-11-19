"""A turn cut off by a close is reported, never awaited: the server drops it with the socket."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from websockets.frames import Close

from coco import creds
from coco import repl as repl_mod
from coco.authapi import AccessToken
from coco.creds import load, save
from coco.repl import Repl
from coco.ws_client import LoginRevoked, TokenExpired, WsClient

_INTERRUPTED = "request interrupted; resend"
_PARTLY = "request interrupted; it may have partly run - check before resending"


@pytest.fixture(autouse=True)
def _fast_backoff(monkeypatch):
    monkeypatch.setattr(repl_mod, "_BACKOFF", (0, 0, 0))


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
    """The resumed socket never gets the turn back (silent on_resume); must not hang."""
    fake_ws.on_chat = _drop_after({"type": "token", "content": "hi "}, code, reason)
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    assert _turn_once(_repl(fake_ws, fake_api)) is None
    err = capsys.readouterr().err
    assert _INTERRUPTED in err
    assert "partly run" not in err
    assert [f["type"] for c in fake_ws.conns[1:] for f in c["frames"]] == ["resume"]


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


def test_ctrl_c_cancel_with_expiry_keeps_resume_cursor_and_refreshes(
    fake_ws, fake_api, cfg_home, capsys
) -> None:
    async def on_cancel(ws, _frame: dict) -> None:
        await ws.close(4401, "Token expired")

    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    repl, status = _cancelled_turn(fake_ws, fake_api, on_cancel)
    assert status is None
    assert repl._expiries == 1
    assert len([r for r in fake_api.requests if r["path"] == "/api/auth/cli/refresh"]) == 2
    assert [c["frames"] for c in fake_ws.conns[1:]] == [
        [{"type": "resume", "session_token": "S1", "last_seq": 1}]
    ]  # cursor kept, session resumed and drained before the next prompt
    assert "connection lost" not in capsys.readouterr().err


def test_ctrl_c_cancel_with_1011_keeps_backoff_and_cursor(
    fake_ws, fake_api, cfg_home, capsys
) -> None:
    async def on_cancel(ws, _frame: dict) -> None:
        await ws.close(1011, "auth check unavailable")

    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    repl, status = _cancelled_turn(fake_ws, fake_api, on_cancel)
    assert status is None
    assert repl._unavailable == 1
    assert [c["frames"] for c in fake_ws.conns[1:]] == [
        [{"type": "resume", "session_token": "S1", "last_seq": 1}]
    ]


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
    assert isinstance(client.close_error(), TokenExpired)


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


def test_second_close_during_the_idle_drain_is_retried_before_the_next_prompt(
    fake_ws, fake_api, cfg_home, capsys
) -> None:
    state = {"chat": 0, "resume": 0}

    async def on_chat(ws, _frame: dict) -> None:
        state["chat"] += 1
        if state["chat"] == 1:
            await ws.send(json.dumps({"type": "token", "content": "hi ", "seq": 1}))
            await ws.close(1012)
            return
        await ws.send(json.dumps({"type": "complete", "conversationId": "C1", "message": "second answer", "seq": 9}))

    async def on_resume(ws, _frame: dict) -> None:
        state["resume"] += 1
        if state["resume"] == 1:
            await ws.close(1012)  # the drain loses its socket
            return
        await ws.send(json.dumps({"type": "complete", "conversationId": "C1", "message": "STALE", "seq": 2}))

    fake_ws.on_chat = on_chat
    fake_ws.on_resume = on_resume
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


def test_drained_resume_rejection_does_not_swallow_the_next_turns_error(
    fake_ws, fake_api, cfg_home, capsys
) -> None:
    state = {"chat": 0}

    async def on_chat(ws, _frame: dict) -> None:
        state["chat"] += 1
        if state["chat"] == 1:
            await ws.send(json.dumps({"type": "token", "content": "hi ", "seq": 1}))
            await ws.close(1012)
            return
        await ws.send(json.dumps({"type": "error", "message": "scope mismatch", "seq": 2}))
        await ws.send(json.dumps({"type": "complete", "conversationId": "C1", "message": "after", "seq": 3}))

    fake_ws.on_chat = on_chat
    fake_ws.expire_resume = True  # the eager resume is rejected and drained
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    lines = iter(["hello", "again", "/quit"])
    code = Repl(
        fake_ws.url,
        read_line=lambda _p: next(lines),
        access=AccessToken(fake_api.url, "coco_cli_RT"),
    ).run()
    assert code == 0
    assert "error: scope mismatch" in capsys.readouterr().err


def test_plain_drop_during_cancel_keeps_the_drain_owed_for_the_next_turn(
    fake_ws, fake_api, cfg_home, capsys
) -> None:
    state = {"chat": 0}

    async def on_chat(ws, _frame: dict) -> None:
        state["chat"] += 1
        if state["chat"] == 1:
            await ws.send(json.dumps({"type": "tool_start", "seq": 1}))
            return
        await ws.send(json.dumps({"type": "complete", "conversationId": "C1", "message": "second answer", "seq": 9}))

    async def on_cancel(ws, _frame: dict) -> None:
        await ws.close(1012)

    async def replay(ws, _frame: dict) -> None:
        await ws.send(json.dumps({"type": "complete", "conversationId": "C1", "message": "STALE", "seq": 2}))

    fake_ws.on_chat = on_chat
    fake_ws.on_cancel = on_cancel
    fake_ws.on_resume = replay
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    repl = _repl(fake_ws, fake_api)

    async def go():
        task = asyncio.ensure_future(repl._turn("hello"))
        await asyncio.sleep(0.6)
        task.cancel()
        await asyncio.wait_for(task, 5)
        try:
            return await asyncio.wait_for(repl._turn("again"), 5)
        finally:
            await repl._drop()

    assert asyncio.run(go()) is None
    captured = capsys.readouterr()
    assert "second answer" in captured.out
    assert "STALE" not in captured.out
    assert "partly run" in captured.err


def test_drain_owed_flag_survives_a_drain_that_never_goes_quiet(
    fake_ws, fake_api, cfg_home
) -> None:
    async def on_resume(ws, _frame: dict) -> None:
        await ws.close(1012)

    fake_ws.on_chat = _drop_after({"type": "token", "content": "hi "}, 1012, "")
    fake_ws.on_resume = on_resume
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    repl = _repl(fake_ws, fake_api)
    assert _turn_once(repl) is None
    assert repl._needs_drain is True

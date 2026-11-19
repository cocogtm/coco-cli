"""Reconnect a turn after the idle socket closes, including an expired resume."""

from __future__ import annotations

import json

from coco.authapi import AccessToken
from coco.creds import save
from coco.repl import Repl

_CHAT = {"type": "chat", "conversationId": "C1", "message": "message 2"}
_RESUME = {"type": "resume", "session_token": "S1", "last_seq": 3}


def test_resume_after_idle_close(fake_ws, fake_api, cfg_home, capsys) -> None:
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})

    def run() -> int:
        lines = iter(["hello", "message 2", "/quit"])

        def read_line(_prompt: str) -> str:
            line = next(lines)
            if line == "message 2":
                fake_ws.close_all()
            return line

        return Repl(
            fake_ws.url,
            read_line=read_line,
            access=AccessToken(fake_api.url, "coco_cli_RT"),
        ).run()

    assert run() == 0
    assert fake_ws.conns[0]["frames"][0] == {"type": "session_ready", "newChat": True}
    assert fake_ws.conns[1]["frames"] == [_RESUME, _CHAT]
    assert capsys.readouterr().out.count("hi there") >= 2

    fake_ws.expire_resume = True
    before = len(fake_ws.conns)
    assert run() == 0
    opened = fake_ws.conns[before:]
    assert len(opened) == 2
    assert opened[1]["frames"] == [_RESUME, _CHAT]
    chats = [
        frame
        for conn in opened
        for frame in conn["frames"]
        if frame.get("type") == "chat"
    ]
    assert [frame for frame in chats if frame.get("message") == "message 2"] == [_CHAT]
    captured = capsys.readouterr()
    assert "hi there" in captured.out
    blob = captured.out + captured.err
    assert "session expired" not in blob.lower()


def test_mid_turn_close_reports_interrupted_never_resends_or_renders_replay(fake_ws, fake_api, cfg_home, capsys) -> None:
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})

    async def on_chat(ws, _frame: dict) -> None:
        await ws.send(json.dumps({"type": "token", "content": "hi ", "seq": 1}))
        await ws.close(1012)

    async def on_resume(ws, _frame: dict) -> None:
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

    fake_ws.on_chat = on_chat
    fake_ws.on_resume = on_resume
    lines = iter(["hello", "/quit"])
    code = Repl(
        fake_ws.url,
        read_line=lambda _prompt: next(lines),
        access=AccessToken(fake_api.url, "coco_cli_RT"),
    ).run()
    assert code == 0
    captured = capsys.readouterr()
    assert "there" not in captured.out
    assert "request interrupted; resend" in captured.err
    chats = [
        frame
        for conn in fake_ws.conns
        for frame in conn["frames"]
        if frame.get("type") == "chat"
    ]
    assert len(chats) == 1
    assert fake_ws.conns[1]["frames"][0] == {
        "type": "resume",
        "session_token": "S1",
        "last_seq": 1,
    }


def test_close_before_any_frame_never_resends(fake_ws, fake_api, cfg_home, capsys) -> None:
    import asyncio

    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})

    async def on_chat(ws, _frame: dict) -> None:
        await ws.close(1012)

    fake_ws.on_chat = on_chat
    repl = Repl(
        fake_ws.url,
        read_line=lambda _prompt: "hello",
        access=AccessToken(fake_api.url, "coco_cli_RT"),
    )

    async def go() -> int | None:
        try:
            return await asyncio.wait_for(repl._turn("hello"), 5)
        finally:
            await repl._drop()

    assert asyncio.run(go()) is None
    chats = [f for c in fake_ws.conns for f in c["frames"] if f.get("type") == "chat"]
    assert len(chats) == 1
    assert "resend" in capsys.readouterr().err


def test_rejected_resume_mid_turn_prints_resend_hint(
    fake_ws, fake_api, cfg_home, capsys
) -> None:
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})

    async def on_chat(ws, _frame: dict) -> None:
        await ws.send(json.dumps({"type": "token", "content": "hi ", "seq": 1}))
        await ws.close(1012)

    fake_ws.on_chat = on_chat
    fake_ws.expire_resume = True
    lines = iter(["hello", "/quit"])
    code = Repl(
        fake_ws.url,
        read_line=lambda _prompt: next(lines),
        access=AccessToken(fake_api.url, "coco_cli_RT"),
    ).run()
    assert code == 0
    err = capsys.readouterr().err
    assert "resend" in err
    assert "session expired" not in err.lower()

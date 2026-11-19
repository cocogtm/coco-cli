"""REPL chat frames, a rejected socket, and secret redaction."""

from __future__ import annotations

import json
import logging

from coco.authapi import AccessToken
from coco.creds import save
from coco.repl import Repl


def _read(lines: list[str]):
    pending = iter(lines)

    def read_line(_prompt: str) -> str:
        return next(pending)

    return read_line


def test_repl_new_and_existing_conversation(fake_ws, fake_api, cfg_home, capsys) -> None:
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    first = Repl(
        fake_ws.url,
        read_line=_read(["hello", "again", "/quit"]),
        access=AccessToken(fake_api.url, "coco_cli_RT"),
    )
    assert first.run() == 0
    chats = [
        frame
        for conn in fake_ws.conns
        for frame in conn["frames"]
        if frame.get("type") == "chat"
    ]
    assert chats[0]["startNew"] is True
    assert "conversationId" not in chats[0]
    assert chats[1]["conversationId"] == "C1"
    assert "startNew" not in chats[1]
    captured = capsys.readouterr()
    assert "web: " in captured.out
    assert "/coco?session=C1" in captured.out

    before = len(fake_ws.conns)
    second = Repl(
        fake_ws.url,
        conversation="C9",
        read_line=_read(["hello", "/quit"]),
        access=AccessToken(fake_api.url, "coco_cli_RT"),
    )
    assert second.run() == 0
    opened = [
        frame
        for conn in fake_ws.conns[before:]
        for frame in conn["frames"]
        if frame.get("type") == "chat"
    ]
    assert opened[0]["conversationId"] == "C9"
    assert "startNew" not in opened[0]


def test_repl_rejects_4401_then_retries(fake_ws, fake_api, cfg_home) -> None:
    fake_ws.valid_tokens = {"jwtB"}
    issued = {"n": 0}

    def refresh(_req: dict) -> tuple[int, dict]:
        issued["n"] += 1
        token = "jwtA" if issued["n"] == 1 else "jwtB"
        return 200, {"token": token, "expiresIn": 900}

    fake_api.handlers["/api/auth/cli/refresh"] = refresh
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    code = Repl(
        fake_ws.url,
        read_line=_read(["hello", "/quit"]),
        access=AccessToken(fake_api.url, "coco_cli_RT"),
    ).run()
    assert code == 0
    refreshes = [item for item in fake_api.requests if item["path"] == "/api/auth/cli/refresh"]
    assert len(refreshes) == 2
    assert [conn["token"] for conn in fake_ws.conns] == ["jwtA", "jwtB"]
    assert not any(frame.get("type") == "chat" for frame in fake_ws.conns[0]["frames"])
    assert any(frame.get("type") == "chat" for frame in fake_ws.conns[1]["frames"])


def test_repl_output_does_not_leak_secrets(fake_ws, fake_api, cfg_home, capsys, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    jwt = "jwtA.eyJhbGciOiJIUzI1NiJ9.sig"

    def refresh(_req: dict) -> tuple[int, dict]:
        return 200, {"token": jwt, "expiresIn": 900}

    fake_api.handlers["/api/auth/cli/refresh"] = refresh

    async def on_chat(ws, _frame: dict) -> None:
        await ws.send(json.dumps({"type": "token", "content": f"coco.token.{jwt}", "seq": 1}))
        await ws.send(
            json.dumps(
                {"type": "complete", "conversationId": "C1", "message": "ok", "seq": 2}
            )
        )

    fake_ws.on_chat = on_chat
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    code = Repl(
        fake_ws.url,
        read_line=_read(["hello", "/quit"]),
        access=AccessToken(fake_api.url, "coco_cli_RT"),
    ).run()
    assert code == 0
    captured = capsys.readouterr()
    blob = captured.out + captured.err + caplog.text
    assert jwt not in blob
    assert "coco_cli_RT" not in blob
    assert "coco.token." + jwt not in blob

"""REPL chat frames, a rejected socket, and secret redaction."""

from __future__ import annotations

import asyncio
import json
import logging

import pytest

from coco.authapi import AccessToken
from coco.creds import save
from coco.repl import Repl
from coco.ws_client import WsClient, WsProtocolError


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


def test_session_frame_requires_token() -> None:
    client = WsClient("https://app.example", None)
    with pytest.raises(WsProtocolError, match="protocol error"):
        client._apply({"type": "session"})
    with pytest.raises(WsProtocolError, match="protocol error"):
        client._apply({"type": "session", "token": ""})
    with pytest.raises(WsProtocolError, match="protocol error"):
        client._apply({"type": "session", "session_token": ""})
    client._apply({"type": "session", "token": "S1"})
    assert client.session_token == "S1"
    assert client.last_seq == 0


def test_start_new_survives_cancelled_open(fake_ws, fake_api, cfg_home, monkeypatch) -> None:
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    calls = {"n": 0}
    original = Repl._open

    async def open_once(self):
        calls["n"] += 1
        if calls["n"] == 1:
            raise asyncio.CancelledError()
        return await original(self)

    monkeypatch.setattr(Repl, "_open", open_once)
    code = Repl(
        fake_ws.url,
        read_line=_read(["hello", "again", "/quit"]),
        access=AccessToken(fake_api.url, "coco_cli_RT"),
    ).run()
    assert code == 0
    chats = [
        frame
        for conn in fake_ws.conns
        for frame in conn["frames"]
        if frame.get("type") == "chat"
    ]
    assert len(chats) == 1
    assert chats[0]["message"] == "again"
    assert chats[0]["startNew"] is True


def test_announce_prints_each_conversation_once(fake_ws, fake_api, cfg_home, capsys) -> None:
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})

    async def on_chat(ws, frame: dict) -> None:
        conversation = "C2" if frame.get("message") == "fresh" else "C1"
        await ws.send(json.dumps({"type": "token", "content": "ok", "seq": 1}))
        await ws.send(
            json.dumps(
                {
                    "type": "complete",
                    "conversationId": conversation,
                    "message": "ok",
                    "seq": 2,
                }
            )
        )

    fake_ws.on_chat = on_chat
    code = Repl(
        fake_ws.url,
        read_line=_read(["hello", "again", "/new", "fresh", "/quit"]),
        access=AccessToken(fake_api.url, "coco_cli_RT"),
    ).run()
    assert code == 0
    captured = capsys.readouterr().out
    assert captured.count("/coco?session=C1") == 1
    assert "/coco?session=C2" in captured


def test_non_json_frame_exits_protocol(fake_ws, fake_api, cfg_home) -> None:
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})

    async def on_chat(ws, _frame: dict) -> None:
        await ws.send("not json")

    fake_ws.on_chat = on_chat
    code = Repl(
        fake_ws.url,
        read_line=_read(["hello", "/quit"]),
        access=AccessToken(fake_api.url, "coco_cli_RT"),
    ).run()
    assert code == 4


def test_connect_timeout_exits_timeout(fake_ws, fake_api, cfg_home, capsys, monkeypatch) -> None:
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})

    async def timed_out(*_args, **_kwargs):
        raise TimeoutError()

    monkeypatch.setattr("coco.ws_client.ws_connect", timed_out)
    code = Repl(
        fake_ws.url,
        read_line=_read(["hello", "/quit"]),
        access=AccessToken(fake_api.url, "coco_cli_RT"),
    ).run()
    assert code == 3
    captured = capsys.readouterr()
    assert captured.err.strip() == "connection timed out"
    blob = captured.out + captured.err
    assert "jwt2" not in blob
    assert "coco_cli_RT" not in blob
    assert "coco.token." not in blob

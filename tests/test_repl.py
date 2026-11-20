"""REPL chat frames, a rejected socket, and secret redaction."""

from __future__ import annotations

import asyncio
import json
import logging
import time

import pytest

from coco import repl as repl_mod
from coco.authapi import AccessToken
from coco.config import Exit
from coco.creds import save
from coco.repl import Repl
from coco.ws_client import AuthRejected, WsClient, WsProtocolError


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
    fake_ws.valid_tokens = {"jwtB.x.y"}
    issued = {"n": 0}

    def refresh(_req: dict) -> tuple[int, dict]:
        issued["n"] += 1
        token = "jwtA.x.y" if issued["n"] == 1 else "jwtB.x.y"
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
    assert [conn["token"] for conn in fake_ws.conns] == ["jwtA.x.y", "jwtB.x.y"]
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
    monkeypatch.setattr("coco.ws_client._NoRedirectConnect", timed_out, raising=False)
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


def test_connect_rejects_redirect_without_a_second_request(monkeypatch) -> None:
    import socket

    attempts: list[tuple] = []
    real_connect = socket.socket.connect

    def spy(self, address):  # type: ignore[no-untyped-def]
        attempts.append(address)
        return real_connect(self, address)

    monkeypatch.setattr(socket.socket, "connect", spy)

    async def scenario() -> None:
        hits = {"n": 0}

        async def handle(reader, writer) -> None:
            hits["n"] += 1
            data = b""
            while b"\r\n\r\n" not in data:
                chunk = await reader.read(4096)
                if not chunk:
                    break
                data += chunk
            writer.write(
                b"HTTP/1.1 302 Found\r\n"
                b"Location: ws://127.0.0.1:1/\r\n"
                b"Content-Length: 0\r\n"
                b"\r\n"
            )
            await writer.drain()
            writer.close()

        server = await asyncio.start_server(handle, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]

        class Access:
            def get(self) -> str:
                return "a.b.c"

        client = WsClient(f"http://127.0.0.1:{port}", Access())
        try:
            with pytest.raises(WsProtocolError, match="unexpected redirect"):
                await client.connect()
        finally:
            server.close()
            await server.wait_closed()
        assert hits["n"] == 1

    asyncio.run(scenario())
    assert ("127.0.0.1", 1) not in attempts


def test_connect_rejects_malformed_token() -> None:
    class Access:
        def get(self) -> str:
            return "bad token with spaces\n"

    client = WsClient("http://127.0.0.1:9", Access())

    async def connect() -> None:
        await client.connect()

    with pytest.raises(AuthRejected) as raised:
        asyncio.run(connect())
    blob = str(raised.value) + repr(raised.value)
    assert "bad token" not in blob


def test_repl_rejects_malformed_access_token(fake_ws, fake_api, cfg_home, capsys) -> None:
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    secret = "bad token with spaces\n"

    class Access:
        def get(self) -> str:
            return secret

        def invalidate(self) -> None:
            return None

    code = Repl(
        fake_ws.url,
        read_line=_read(["hello", "/quit"]),
        access=Access(),
    ).run()
    assert code == 2
    captured = capsys.readouterr()
    blob = captured.out + captured.err
    assert secret not in blob
    assert "bad token" not in blob


def test_non_string_frame_type_does_not_crash(cfg_home) -> None:
    frames = iter([{"type": ["x"]}, {"type": {"a": 1}}, {"type": "complete", "message": "ok"}])

    class Stub:
        async def recv(self) -> dict:
            return next(frames)

    repl = Repl("http://127.0.0.1:1", read_line=_read([]))
    repl._client = Stub()  # type: ignore[assignment]
    asyncio.run(repl._read_until_end())


def test_stale_complete_from_cancelled_turn_is_dropped(cfg_home) -> None:
    frames = iter([{"type": "cancelled"}, {"type": "complete", "conversationId": "A", "message": "x"},
                   {"type": "complete", "conversationId": "B", "message": "ok"}])

    class Stub:
        async def recv(self) -> dict:
            return next(frames)

    repl = Repl("http://127.0.0.1:1", read_line=_read([]), conversation="A")
    repl._client = Stub()  # type: ignore[assignment]
    asyncio.run(repl._read_until_end())  # cancelled turn on A; its complete is still owed
    repl.conversation_id = "B"  # user ran /open B
    asyncio.run(repl._read_until_end())
    assert repl.conversation_id == "B"


def test_stale_complete_of_cancelled_first_turn_is_dropped(cfg_home) -> None:
    frames = iter([{"type": "cancelled"}, {"type": "complete", "conversationId": "A", "message": "x"},
                   {"type": "complete", "conversationId": "B", "message": "ok"}])

    class Stub:
        async def recv(self) -> dict:
            return next(frames)

    repl = Repl("http://127.0.0.1:1", read_line=_read([]))  # first turn: no conversation id yet
    repl._client = Stub()  # type: ignore[assignment]
    asyncio.run(repl._read_until_end())
    repl.conversation_id = "B"  # user ran /open B
    asyncio.run(repl._read_until_end())
    assert repl.conversation_id == "B"


def test_new_after_a_cancelled_first_turn_never_adopts_the_late_complete(
    fake_ws, fake_api, cfg_home, capsys
) -> None:
    """Cancel A, /new, chat B: A's late complete must not end B's turn or become its conversation."""
    import time

    state = {"n": 0}

    async def on_chat(ws, _frame: dict) -> None:
        state["n"] += 1
        if state["n"] == 1:
            await ws.send(json.dumps({"type": "cancelled"}))  # first turn cancelled: no id known yet
            await asyncio.sleep(0.1)
            try:
                await ws.send(json.dumps({"type": "complete", "conversationId": "A", "message": "answer A"}))
            except Exception:  # noqa: BLE001, S110 - the socket is gone once /new drops it
                pass
        else:
            await ws.send(json.dumps({"type": "complete", "conversationId": "B", "message": "answer B"}))

    fake_ws.on_chat = on_chat
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    lines = iter(["hello", "/new", "again", "/quit"])

    def read_line(_prompt: str) -> str:
        line = next(lines)
        if line == "/new":
            time.sleep(0.3)  # A's late complete is on the wire before the user moves on
        return line

    repl = Repl(fake_ws.url, read_line=read_line, access=AccessToken(fake_api.url, "coco_cli_RT"))
    assert repl.run() == 0
    out = capsys.readouterr().out
    assert "answer B" in out
    assert "answer A" not in out
    assert repl.conversation_id == "B"


def test_bootstrap_card_pushed_before_session_is_announced(fake_ws, fake_api, cfg_home, capsys) -> None:
    async def on_session(ws, _frame: dict) -> None:
        await ws.send(json.dumps({"type": "meta_review", "id": "M1"}))
        await ws.send(json.dumps({"type": "session", "token": "S1"}))

    fake_ws.on_session = on_session
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    lines = iter(["hello", "/quit"])
    repl = Repl(fake_ws.url, read_line=lambda _p: next(lines), access=AccessToken(fake_api.url, "coco_cli_RT"))
    assert repl.run() == 0
    assert "meta_review: review in the web app" in capsys.readouterr().out


def test_chat_after_a_cancelled_first_turn_starts_a_new_conversation(fake_ws, fake_api, cfg_home) -> None:
    state = {"n": 0}

    async def on_chat(ws, _frame: dict) -> None:
        state["n"] += 1
        if state["n"] == 1:
            await ws.send(json.dumps({"type": "cancelled"}))  # no conversation id yet
        else:
            await ws.send(json.dumps({"type": "complete", "conversationId": "B", "message": "answer B"}))

    fake_ws.on_chat = on_chat
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    lines = iter(["hello", "again", "/quit"])

    def read_line(_prompt: str) -> str:
        line = next(lines)
        if line == "again":
            time.sleep(0.3)
        return line

    repl = Repl(fake_ws.url, read_line=read_line, access=AccessToken(fake_api.url, "coco_cli_RT"))
    assert repl.run() == 0
    assert len(fake_ws.conns) == 2  # A's socket is retired; B talks on a fresh one
    frames = fake_ws.conns[1]["frames"]
    assert next(f for f in frames if f["type"] == "chat" and f["message"] == "again").get("startNew")
    assert next(f for f in frames if f["type"] == "session_ready").get("newChat")  # the handshake too


def test_revoke_recorded_while_retiring_ends_the_prompt_without_input(cfg_home) -> None:
    def read_line(_prompt: str) -> str:
        raise AssertionError("no input may be needed once the login is revoked")

    repl = Repl("http://127.0.0.1:1", read_line=read_line)
    repl._revoked_seen = True  # recorded by _drop() while /new retired a socket; _client is None

    async def go():
        try:
            await asyncio.wait_for(repl._prompt(), 3)
        except repl_mod._PromptEnded as ended:
            return ended.status

    assert asyncio.run(go()) == Exit.AUTH


def test_prompt_race_absorbs_a_revoke_the_pump_recorded_with_input_ready(cfg_home) -> None:
    class Stub:
        first_close = (4401, "CLI login revoked")  # recorded, but wait_ended has not fired yet

        async def wait_ended(self) -> None:
            await asyncio.sleep(3600)

        async def close(self) -> None:
            pass

    repl = Repl("http://127.0.0.1:1", read_line=lambda _p: "/attach /etc/passwd")
    repl._client = Stub()  # type: ignore[assignment]

    async def go():
        try:
            await asyncio.wait_for(repl._prompt(), 3)
        except repl_mod._PromptEnded as ended:
            return ended.status
        return "input returned"

    assert asyncio.run(go()) == Exit.AUTH  # the typed line is never handed back for dispatch

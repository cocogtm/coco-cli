"""Startup connects before input, without starting a conversation."""

from __future__ import annotations

import pytest

from coco import repl as repl_mod
from coco import ws_client
from coco.authapi import AccessToken
from coco.config import Exit
from coco.creds import load, save
from coco.repl import Repl


@pytest.mark.parametrize(
    "conversation,commands,ready,chat",
    [
        (None, [], {"type": "session_ready", "newChat": True}, {"startNew": True}),
        ("C9", [], {"type": "session_ready", "newChat": True}, {"conversationId": "C9"}),
        (None, ["/open C9"], {"type": "session_ready", "newChat": True},
         {"conversationId": "C9"}),
    ],
)
def test_startup_handshake_precedes_input_without_starting_chat(
    fake_ws, fake_api, cfg_home, conversation, commands, ready, chat
):
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    lines = iter([*commands, "hello", "/quit"])
    prompted = False

    def read_line(_prompt):
        nonlocal prompted
        if not fake_ws.conns:
            pytest.fail("the first prompt appeared before the WebSocket handshake")
        if not prompted:
            prompted = True
            assert fake_ws.conns[0]["frames"] == [ready]
        return next(lines)

    assert Repl(
        fake_ws.url, conversation=conversation, read_line=read_line,
        access=AccessToken(fake_api.url, "coco_cli_RT")
    ).run() == Exit.OK
    assert len(fake_ws.conns) == 1
    assert fake_ws.conns[0]["frames"] == [
        ready,
        {"type": "chat", "message": "hello", **chat},
    ]


@pytest.mark.parametrize("failure", ["unreachable", "timeout", "unavailable", "api_unavailable"])
def test_startup_failure_prompts_and_first_chat_connects_lazily(
    fake_ws, fake_api, cfg_home, monkeypatch, capsys, failure
):
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    connect = ws_client._NoRedirectConnect
    attempts = 0

    async def fail_once(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            if failure == "timeout":
                raise TimeoutError
            raise ConnectionRefusedError
        return await connect(*args, **kwargs)

    if failure in ("unreachable", "timeout"):
        monkeypatch.setattr(ws_client, "_NoRedirectConnect", fail_once)
    elif failure == "unavailable":
        monkeypatch.setattr(repl_mod, "_BACKOFF", (0, 0, 0))
        fake_ws.fail_connects = 4
        fake_ws.close_code, fake_ws.close_reason = 1011, "auth check unavailable"
    else:
        refresh = fake_api.handlers["/api/auth/cli/refresh"]
        fake_api.handlers["/api/auth/cli/refresh"] = lambda _req: (503, {})

    lines = iter(["hello", "/quit"])
    prompted = False

    def read_line(_prompt):
        nonlocal prompted
        if not prompted:
            prompted = True
            assert repl._client is None
            assert all(not conn["frames"] for conn in fake_ws.conns)
            assert load(fake_ws.url) is not None
            shown = capsys.readouterr().err.splitlines()
            assert shown[-1] == "mode: unknown (not connected)"
            assert len(shown) <= 2
            if failure == "api_unavailable":
                assert len(fake_api.requests) == 1
                fake_api.handlers["/api/auth/cli/refresh"] = refresh
        return next(lines)

    repl = Repl(
        fake_ws.url, read_line=read_line, access=AccessToken(fake_api.url, "coco_cli_RT")
    )
    assert repl.run() == Exit.OK
    assert prompted
    assert fake_ws.conns[-1]["frames"] == [
        {"type": "session_ready", "newChat": True},
        {"type": "chat", "message": "hello", "startNew": True},
    ]
    assert "hi there" in capsys.readouterr().out


@pytest.mark.parametrize("failure", ["invalid_grant", "rejected"])
def test_startup_auth_failure_exits_without_reading_input(
    fake_ws, fake_api, cfg_home, capsys, failure
):
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    if failure == "invalid_grant":
        fake_api.handlers["/api/auth/cli/refresh"] = lambda _req: (
            401, {"detail": "invalid_grant"}
        )
    else:
        fake_api.handlers["/api/auth/cli/refresh"] = lambda _req: (
            200, {"token": "malformed", "expiresIn": 900}
        )

    def read_line(_prompt):
        pytest.fail("an authentication failure must exit before reading input")

    assert Repl(
        fake_ws.url, read_line=read_line, access=AccessToken(fake_api.url, "coco_cli_RT")
    ).run() == Exit.AUTH
    assert "coco login" in capsys.readouterr().err
    assert fake_ws.conns == []
    # Only a confirmed dead login is deleted, matching the existing _open policy.
    assert (load(fake_ws.url) is None) == (failure == "invalid_grant")

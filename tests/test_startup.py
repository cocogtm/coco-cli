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
        (None, [], {"type": "session_ready", "prewarm": True, "newChat": True}, {"startNew": True}),
        ("C9", [], {"type": "session_ready", "prewarm": True, "newChat": True}, {"conversationId": "C9"}),
        (None, ["/open C9"], {"type": "session_ready", "prewarm": True, "newChat": True},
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
        {"type": "session_ready", "prewarm": True, "newChat": True},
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


_SLACK = 1.5  # seconds a loaded test host may add to the budget


@pytest.mark.parametrize("stall", ["refresh", "open", "session", "unavailable"])
def test_a_stalled_backend_shows_the_prompt_within_the_startup_budget(
    fake_ws, fake_api, cfg_home, monkeypatch, stall
):
    """COC-2283: the startup connect has its own short budget; running out is a lazy connect."""
    import asyncio
    import threading
    import time

    budget = 1.0
    monkeypatch.setattr(repl_mod, "_STARTUP_BUDGET", budget, raising=False)  # raising: RED on old code
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    release = threading.Event()
    if stall == "refresh":
        refresh = fake_api.handlers["/api/auth/cli/refresh"]

        def slow_refresh(req):
            release.wait(20)
            return refresh(req)

        fake_api.handlers["/api/auth/cli/refresh"] = slow_refresh
    elif stall == "open":
        connect = ws_client._NoRedirectConnect

        async def hang_once(*args, **kwargs):
            if not release.is_set():
                await asyncio.sleep(60)
            return await connect(*args, **kwargs)

        monkeypatch.setattr(ws_client, "_NoRedirectConnect", hang_once)
    elif stall == "session":
        async def on_session(ws, _frame):
            if len(fake_ws.conns) == 1:
                return  # never answers session_ready
            await ws.send('{"type": "session", "token": "S2"}')

        fake_ws.on_session = on_session
    else:
        fake_ws.fail_connects = 50
        fake_ws.close_code, fake_ws.close_reason = 1011, "auth check unavailable"

    lines = iter(["hello", "/quit"])
    waited: list[float] = []

    def read_line(_prompt):
        if not waited:
            waited.append(time.monotonic() - started)
            release.set()  # the backend is back for the first chat
            fake_ws.fail_connects = 0
        return next(lines)

    repl = Repl(
        fake_ws.url, read_line=read_line, access=AccessToken(fake_api.url, "coco_cli_RT"),
        interactive=True,
    )
    started = time.monotonic()
    try:
        assert repl.run() == Exit.OK
    finally:
        release.set()
    assert waited and waited[0] < budget + _SLACK, waited
    chats = [f for c in fake_ws.conns for f in c["frames"] if f.get("type") == "chat"]
    assert [f["message"] for f in chats] == ["hello"]  # the first chat connected lazily
    assert load(fake_ws.url) is not None


def test_the_startup_budget_is_about_five_seconds():
    assert 0 < repl_mod._STARTUP_BUDGET <= 5



@pytest.mark.parametrize("interactive", [False, True])
def test_ctrl_c_during_the_startup_token_refresh_shows_the_prompt(
    fake_ws, fake_api, cfg_home, monkeypatch, capsys, interactive
):
    """COC-2284: a Ctrl-C while the startup refresh is in flight shows `> ` at once, not exit 130.

    Without a terminal the refresh is the synchronous one of the connect; with one it is the first
    API read of the start (the onboarding status). The refresh then times out, as on a dead backend.
    """
    import os
    import signal
    import threading
    import time

    monkeypatch.setattr(repl_mod, "_STARTUP_BUDGET", 3.0)
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    refresh = fake_api.handlers["/api/auth/cli/refresh"]
    stalled = threading.Event()
    release = threading.Event()

    def slow_refresh(req):
        if not release.is_set():
            stalled.set()
            release.wait(10)  # longer than the budget: the refresh times out
        return refresh(req)

    fake_api.handlers["/api/auth/cli/refresh"] = slow_refresh
    pressed: list[float] = []

    def ctrl_c() -> None:
        if stalled.wait(10):
            time.sleep(0.2)
            pressed.append(time.monotonic())
            os.kill(os.getpid(), signal.SIGINT)

    lines = iter(["hello", "/quit"])
    waited: list[float] = []

    def read_line(_prompt):
        if not waited:
            waited.append(time.monotonic() - pressed[0] if pressed else -1.0)
            release.set()  # the backend is back for the first chat
        return next(lines)

    threading.Thread(target=ctrl_c, daemon=True).start()
    repl = Repl(
        fake_ws.url, read_line=read_line, access=AccessToken(fake_api.url, "coco_cli_RT"),
        interactive=interactive,
    )
    try:
        code = repl.run()
    finally:
        release.set()
    assert code == Exit.OK  # not 130
    assert waited and 0 <= waited[0] < 1.0, waited  # at once, not when the refresh gives up
    chats = [f for c in fake_ws.conns for f in c["frames"] if f.get("type") == "chat"]
    assert [f["message"] for f in chats] == ["hello"]  # the first chat connects lazily
    assert load(fake_ws.url) is not None

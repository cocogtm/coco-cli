"""Contract v1.2: the server closes /ws sockets whose CLI login ended."""

from __future__ import annotations

import json

import pytest

from coco import repl as repl_mod
from coco.authapi import AccessToken
from coco.config import Exit
from coco.creds import load, save
from coco.repl import Repl

_REVOKED = "CLI login revoked"
_EXPIRED = "Token expired"
_UNAVAILABLE = "auth check unavailable"


@pytest.fixture(autouse=True)
def _fast_backoff(monkeypatch):
    monkeypatch.setattr(repl_mod, "_BACKOFF", (0, 0, 0))


def _run(fake_ws, fake_api, lines):
    it = iter(lines)
    return Repl(
        fake_ws.url,
        read_line=lambda _p: next(it),
        access=AccessToken(fake_api.url, "coco_cli_RT"),
    ).run()


def _refreshes(fake_api) -> int:
    return len([r for r in fake_api.requests if r["path"] == "/api/auth/cli/refresh"])


def _chats(fake_ws) -> list:
    return [f for c in fake_ws.conns for f in c["frames"] if f.get("type") == "chat"]


def _drop_once(code: int, reason: str):
    state = {"n": 0}

    async def on_chat(ws, _frame: dict) -> None:
        state["n"] += 1
        await ws.send(json.dumps({"type": "token", "content": "hi ", "seq": 1}))
        await ws.close(code, reason)

    return on_chat


async def _finish(ws, _frame: dict) -> None:
    await ws.send(json.dumps({"type": "token", "content": "there", "seq": 2}))
    await ws.send(
        json.dumps(
            {"type": "complete", "conversationId": "C1", "message": "hi there", "seq": 3}
        )
    )


def test_revoked_4401_at_connect_requires_login(
    fake_ws, fake_api, cfg_home, capsys
) -> None:
    fake_ws.close_reason = _REVOKED
    fake_ws.fail_connects = 5
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    assert _run(fake_ws, fake_api, ["hello", "/quit"]) == Exit.AUTH
    assert _refreshes(fake_api) == 1
    assert len(fake_ws.conns) == 1
    assert "coco login" in capsys.readouterr().err
    assert load(fake_ws.url) is None


def test_revoked_4401_mid_turn_stops(fake_ws, fake_api, cfg_home, capsys) -> None:
    fake_ws.on_chat = _drop_once(4401, _REVOKED)
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    assert _run(fake_ws, fake_api, ["hello", "again"]) == Exit.AUTH
    assert _refreshes(fake_api) == 1
    assert len(fake_ws.conns) == 1
    assert len(_chats(fake_ws)) == 1
    assert "coco login" in capsys.readouterr().err
    assert load(fake_ws.url) is None


def test_expired_mid_turn_refreshes_resumes_and_reports_interrupted(
    fake_ws, fake_api, cfg_home, capsys
) -> None:
    fake_ws.on_chat = _drop_once(4401, _EXPIRED)
    fake_ws.on_resume = _finish  # a replay of the dead turn: never rendered
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    assert _run(fake_ws, fake_api, ["hello", "/quit"]) == 0
    assert _refreshes(fake_api) == 2
    assert len(_chats(fake_ws)) == 1
    assert fake_ws.conns[1]["frames"][0] == {
        "type": "resume",
        "session_token": "S1",
        "last_seq": 1,
    }
    captured = capsys.readouterr()
    assert "there" not in captured.out
    assert "request interrupted; resend" in captured.err
    assert load(fake_ws.url) is not None


@pytest.mark.parametrize("reason", ["something new", ""])
def test_unknown_4401_at_connect_is_expiry_not_revocation(
    fake_ws, fake_api, cfg_home, capsys, reason
) -> None:
    fake_ws.close_reason = reason
    fake_ws.fail_connects = 5
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    assert _run(fake_ws, fake_api, ["hello", "/quit"]) == Exit.AUTH
    assert _refreshes(fake_api) == 2  # it tried a refresh before giving up
    assert len(fake_ws.conns) == 2
    assert load(fake_ws.url) is not None


@pytest.mark.parametrize("reason", ["something new", ""])
def test_unknown_4401_then_refresh_works_connects(
    fake_ws, fake_api, cfg_home, capsys, reason
) -> None:
    fake_ws.close_reason = reason
    fake_ws.fail_connects = 1
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    assert _run(fake_ws, fake_api, ["hello", "/quit"]) == 0
    assert "hi there" in capsys.readouterr().out
    assert load(fake_ws.url) is not None


@pytest.mark.parametrize("reason", ["something new", ""])
def test_unknown_4401_refresh_rejected_as_invalid_is_revoked(
    fake_ws, fake_api, cfg_home, capsys, reason
) -> None:
    fake_ws.close_reason = reason
    fake_ws.fail_connects = 5
    calls = {"n": 0}

    def refresh(_req: dict):
        calls["n"] += 1
        if calls["n"] == 1:
            return 200, {"token": "jwt2.payload.sig", "expiresIn": 900}
        return 401, {"detail": "invalid_grant"}

    fake_api.handlers["/api/auth/cli/refresh"] = refresh
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    assert _run(fake_ws, fake_api, ["hello", "/quit"]) == Exit.AUTH
    assert "revoked" in capsys.readouterr().err
    assert load(fake_ws.url) is None


@pytest.mark.parametrize("reason", ["something new", ""])
def test_unknown_4401_mid_turn_is_expiry_not_revocation(
    fake_ws, fake_api, cfg_home, capsys, reason
) -> None:
    fake_ws.on_chat = _drop_once(4401, reason)
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    assert _run(fake_ws, fake_api, ["hello", "/quit"]) == 0
    assert _refreshes(fake_api) == 2
    assert "request interrupted; resend" in capsys.readouterr().err
    assert load(fake_ws.url) is not None


def test_expired_again_after_refresh_is_revoked(fake_ws, fake_api, cfg_home, capsys) -> None:
    fake_ws.close_reason = _EXPIRED
    fake_ws.fail_connects = 5
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    assert _run(fake_ws, fake_api, ["hello", "/quit"]) == Exit.AUTH
    assert _refreshes(fake_api) == 2
    assert len(fake_ws.conns) == 2
    assert "coco login" in capsys.readouterr().err


def test_unavailable_at_connect_retries_then_gives_up(
    fake_ws, fake_api, cfg_home, capsys
) -> None:
    fake_ws.close_code = 1011
    fake_ws.close_reason = _UNAVAILABLE
    fake_ws.fail_connects = 99
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    assert _run(fake_ws, fake_api, ["hello", "/quit"]) == Exit.BACKEND
    assert len(fake_ws.conns) == 4
    assert _refreshes(fake_api) == 1
    assert "unavailable" in capsys.readouterr().err
    assert load(fake_ws.url) is not None


def test_unavailable_at_connect_recovers(fake_ws, fake_api, cfg_home, capsys) -> None:
    fake_ws.close_code = 1011
    fake_ws.close_reason = _UNAVAILABLE
    fake_ws.fail_connects = 2
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    assert _run(fake_ws, fake_api, ["hello", "/quit"]) == 0
    assert len(fake_ws.conns) == 3
    assert "hi there" in capsys.readouterr().out
    assert load(fake_ws.url) is not None


def test_unavailable_mid_turn_reports_interrupted_and_resumes(
    fake_ws, fake_api, cfg_home, capsys
) -> None:
    fake_ws.on_chat = _drop_once(1011, _UNAVAILABLE)
    fake_ws.on_resume = _finish
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    assert _run(fake_ws, fake_api, ["hello", "/quit"]) == 0
    assert len(_chats(fake_ws)) == 1
    assert fake_ws.conns[1]["frames"][0]["type"] == "resume"
    assert _refreshes(fake_api) == 1
    captured = capsys.readouterr()
    assert "there" not in captured.out
    assert "request interrupted; resend" in captured.err


def test_revoked_between_turns_never_resumes(fake_ws, fake_api, cfg_home, capsys) -> None:
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    lines = iter(["hello", "again", "/quit"])

    def read_line(_p: str) -> str:
        line = next(lines)
        if line == "again":
            fake_ws.close_all(4401, _REVOKED)
        return line

    code = Repl(
        fake_ws.url, read_line=read_line, access=AccessToken(fake_api.url, "coco_cli_RT")
    ).run()
    assert code == Exit.AUTH
    assert len(fake_ws.conns) == 1
    assert "resume" not in [f.get("type") for c in fake_ws.conns for f in c["frames"]]
    assert "coco login" in capsys.readouterr().err
    assert load(fake_ws.url) is None


def test_expired_again_on_resume_is_auth_and_keeps_the_login(
    fake_ws, fake_api, cfg_home, capsys
) -> None:
    fake_ws.on_chat = _drop_once(4401, _EXPIRED)

    async def drop_again(ws, _frame: dict) -> None:
        await ws.close(4401, _EXPIRED)

    fake_ws.on_resume = drop_again
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    assert _run(fake_ws, fake_api, ["hello", "/quit"]) == Exit.AUTH
    assert _refreshes(fake_api) == 2
    assert "coco login" in capsys.readouterr().err
    assert load(fake_ws.url) is not None  # expiry is not revocation


@pytest.mark.parametrize("status", [503, 401])
def test_refresh_failure_after_expiry_is_auth(
    fake_ws, fake_api, cfg_home, capsys, status
) -> None:
    fake_ws.on_chat = _drop_once(4401, _EXPIRED)
    calls = {"n": 0}

    def refresh(_req: dict):
        calls["n"] += 1
        if calls["n"] == 1:
            return 200, {"token": "jwt2.payload.sig", "expiresIn": 900}
        return status, {"error": "nope"}

    fake_api.handlers["/api/auth/cli/refresh"] = refresh
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    assert _run(fake_ws, fake_api, ["hello", "/quit"]) == Exit.AUTH


def test_unavailable_persistent_on_resume_is_retried_by_the_next_prompt(
    fake_ws, fake_api, cfg_home, capsys
) -> None:
    fake_ws.on_chat = _drop_once(1011, _UNAVAILABLE)

    async def drop_again(ws, _frame: dict) -> None:
        await ws.close(1011, _UNAVAILABLE)

    fake_ws.on_resume = drop_again
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    assert _run(fake_ws, fake_api, ["hello", "/quit"]) == 0
    assert len(_chats(fake_ws)) == 1
    assert "request interrupted; resend" in capsys.readouterr().err
    assert load(fake_ws.url) is not None


def test_expired_before_first_frame_resumes_quietly_and_never_resends(
    fake_ws, fake_api, cfg_home, capsys
) -> None:
    """The server may not have seen the chat: report it, keep the session, never wait."""

    async def on_chat(ws, _frame: dict) -> None:
        await ws.close(4401, _EXPIRED)

    fake_ws.on_chat = on_chat
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    assert _run(fake_ws, fake_api, ["hello", "/quit"]) == 0
    assert len(_chats(fake_ws)) == 1
    assert "resend" in capsys.readouterr().err
    assert fake_ws.conns[1]["frames"] == [
        {"type": "resume", "session_token": "S1", "last_seq": 0}
    ]


def test_revoke_keeps_a_newer_login_from_another_terminal(
    fake_ws, fake_api, cfg_home
) -> None:
    async def on_chat(ws, _frame: dict) -> None:
        save(fake_ws.url, {"refreshToken": "coco_cli_NEW"})
        await ws.close(4401, _REVOKED)

    fake_ws.on_chat = on_chat
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    assert _run(fake_ws, fake_api, ["hello"]) == Exit.AUTH
    assert load(fake_ws.url)["refreshToken"] == "coco_cli_NEW"


def test_refresh_failure_on_resend_after_expiry_is_auth(fake_ws, fake_api, cfg_home) -> None:
    async def on_chat(ws, _frame: dict) -> None:
        await ws.close(4401, _EXPIRED)

    fake_ws.on_chat = on_chat
    calls = {"n": 0}

    def refresh(_req: dict):
        calls["n"] += 1
        if calls["n"] == 1:
            return 200, {"token": "jwt2.payload.sig", "expiresIn": 900}
        return 503, {"error": "down"}

    fake_api.handlers["/api/auth/cli/refresh"] = refresh
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    assert _run(fake_ws, fake_api, ["hello", "again"]) == Exit.AUTH


@pytest.mark.parametrize(
    ("code", "reason"), [(4401, _EXPIRED), (1011, _UNAVAILABLE), (1001, "going away")]
)
def test_replayed_session_event_before_close_is_not_a_side_effect(
    fake_ws, fake_api, cfg_home, capsys, code, reason
) -> None:
    """A session event is not a side effect: plain `resend`, replay of the dead turn is dropped."""

    async def on_chat(ws, _frame: dict) -> None:
        await ws.send(json.dumps({"type": "balance_update", "balance": 5, "seq": 1}))
        await ws.close(code, reason)

    fake_ws.on_chat = on_chat
    fake_ws.on_resume = _finish
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    assert _run(fake_ws, fake_api, ["hello", "/quit"]) == 0
    assert len(_chats(fake_ws)) == 1
    captured = capsys.readouterr()
    assert "request interrupted; resend" in captured.err
    assert "partly run" not in captured.err
    assert "there" not in captured.out
    assert fake_ws.conns[1]["frames"][0]["type"] == "resume"

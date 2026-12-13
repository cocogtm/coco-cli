"""Refresh the access JWT before it lapses instead of waiting for a 4401 mid-turn."""

from __future__ import annotations

import base64
import json
import time

from coco.authapi import AccessToken
from coco.creds import save
from coco.repl import Repl


def _jwt(left: float, tag: str) -> str:
    def part(data: dict) -> str:
        raw = json.dumps(data).encode()
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")

    return f"{part({'alg': 'none'})}.{part({'exp': int(time.time() + left), 'tag': tag})}.sig"


def _refresher(fake_api, lefts: list[float]):
    calls = {"n": 0}

    def refresh(_req: dict):
        calls["n"] += 1
        left = lefts[min(calls["n"], len(lefts)) - 1]
        return 200, {"token": _jwt(left, str(calls["n"])), "expiresIn": 900}

    fake_api.handlers["/api/auth/cli/refresh"] = refresh
    return calls


def _run(fake_ws, fake_api, lines, access: AccessToken | None = None) -> int:
    """`lines` may be a generator: its code then runs while the prompt is open."""
    it = iter(lines)
    return Repl(
        fake_ws.url,
        read_line=lambda _p: next(it),
        access=access or AccessToken(fake_api.url, "coco_cli_RT"),
    ).run()


def _types(conn: dict) -> list[str]:
    return [f["type"] for f in conn["frames"]]


def test_idle_with_under_ten_minutes_refreshes_and_resumes_without_a_4401(
    fake_ws, fake_api, cfg_home, capsys
) -> None:
    calls = _refresher(fake_api, [500, 3600])
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    assert _run(fake_ws, fake_api, ["hello", "again", "/quit"]) == 0
    assert calls["n"] == 2
    assert len(fake_ws.conns) == 2
    assert _types(fake_ws.conns[0]) == ["session_ready"]
    assert _types(fake_ws.conns[1]) == ["resume", "chat", "chat"]
    assert fake_ws.conns[1]["frames"][0]["session_token"] == "S1"
    assert capsys.readouterr().out.count("hi there") == 2


def test_under_five_minutes_at_connect_refreshes_before_the_first_chat(
    fake_ws, fake_api, cfg_home, capsys
) -> None:
    calls = _refresher(fake_api, [200, 3600])
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    assert _run(fake_ws, fake_api, ["hello", "/quit"]) == 0
    assert calls["n"] == 2
    types = [t for c in fake_ws.conns for t in _types(c)]
    assert types.index("resume") < types.index("chat")
    assert types.count("chat") == 1
    assert "hi there" in capsys.readouterr().out


def test_token_that_ages_at_the_open_prompt_refreshes_and_resumes_before_the_chat_frame(
    fake_ws, fake_api, cfg_home, capsys
) -> None:
    calls = _refresher(fake_api, [3600])
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    access = AccessToken(fake_api.url, "coco_cli_RT")
    at_prompt = []

    def lines():
        # the idle refresh already ran for this prompt: only the one before the send is left
        at_prompt.append((calls["n"], len(fake_ws.conns)))
        access._token = _jwt(200, "aged")
        yield "hello"
        yield "/quit"

    assert _run(fake_ws, fake_api, lines(), access) == 0
    assert at_prompt == [(1, 1)]
    assert _types(fake_ws.conns[0]) == ["session_ready"], "chat sent on the aged token's socket"
    assert _types(fake_ws.conns[1]) == ["resume", "chat"]
    assert calls["n"] == len(fake_ws.conns) == 2
    assert fake_ws.conns[1]["token"] != fake_ws.conns[0]["token"]
    assert "hi there" in capsys.readouterr().out


def test_early_refresh_after_a_completed_chat_resumes_from_the_last_cursor(
    fake_ws, fake_api, cfg_home, capsys
) -> None:
    calls = _refresher(fake_api, [3600])
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    access = AccessToken(fake_api.url, "coco_cli_RT")

    def lines():
        # enough for this chat on the old socket, too little for the next idle check
        access._token = _jwt(500, "aged")
        yield "hello"
        yield "again"
        yield "/quit"

    assert _run(fake_ws, fake_api, lines(), access) == 0
    assert [_types(c) for c in fake_ws.conns] == [["session_ready", "chat"], ["resume", "chat"]]
    resume = fake_ws.conns[1]["frames"][0]
    assert resume["session_token"] == "S1"
    assert resume["last_seq"] == 3, "resume must carry the cursor of the completed chat"
    assert calls["n"] == 2
    assert capsys.readouterr().out.count("hi there") == 2


def test_over_ten_minutes_never_refreshes_early(fake_ws, fake_api, cfg_home) -> None:
    calls = _refresher(fake_api, [3600])
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    assert _run(fake_ws, fake_api, ["hello", "again", "/quit"]) == 0
    assert calls["n"] == 1
    assert len(fake_ws.conns) == 1


def test_proactive_refresh_rejected_as_invalid_is_revoked(
    fake_ws, fake_api, cfg_home, capsys
) -> None:
    from coco.config import Exit
    from coco.creds import load

    calls = {"n": 0}

    def refresh(_req: dict):
        calls["n"] += 1
        if calls["n"] == 1:
            return 200, {"token": _jwt(200, "1"), "expiresIn": 900}
        return 401, {"detail": "invalid_grant"}

    fake_api.handlers["/api/auth/cli/refresh"] = refresh
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    assert _run(fake_ws, fake_api, ["hello", "/quit"]) == Exit.AUTH
    assert load(fake_ws.url) is None
    assert "chat" not in [t for c in fake_ws.conns for t in _types(c)]


def test_seconds_left_reads_jwt_exp_and_falls_back_to_expires_in() -> None:
    tok = AccessToken("http://x", "rt")
    assert tok.seconds_left() == 0
    tok._token = _jwt(120, "a")
    assert 100 < tok.seconds_left() <= 120
    tok._token = "jwtA.x.y"  # unparseable exp: the server's expiresIn decides
    tok._expiry = time.time() + 900
    assert 800 < tok.seconds_left() <= 900


def test_unusable_exp_falls_back_to_expires_in() -> None:
    tok = AccessToken("http://x", "rt")
    tok._expiry = time.time() + 900
    for exp in ("10**400", "1e999", "NaN"):
        payload = base64.urlsafe_b64encode(b'{"exp": ' + exp.replace("10**400", "1" + "0" * 400).encode() + b"}")
        tok._token = f"h.{payload.decode().rstrip('=')}.s"
        assert 800 < tok.seconds_left() <= 900, exp

"""Reconnect a turn after the idle socket closes, including an expired resume."""

from __future__ import annotations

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
    third = fake_ws.conns[before:][2]["frames"]
    assert third == [{"type": "session_ready"}, _CHAT]
    assert not any(frame.get("type") == "resume" for frame in third)
    captured = capsys.readouterr()
    blob = captured.out + captured.err
    assert "session expired" not in blob.lower()

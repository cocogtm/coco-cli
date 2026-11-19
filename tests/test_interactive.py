"""Interactive frames end the turn with a web link."""

from __future__ import annotations

import json

from coco.authapi import AccessToken
from coco.creds import save
from coco.repl import Repl


def _read(lines: list[str]):
    pending = iter(lines)

    def read_line(_prompt: str) -> str:
        return next(pending)

    return read_line


def _states(monkeypatch) -> list[str]:
    seen: list[str] = []

    def report(state: str) -> None:
        seen.append(state)

    monkeypatch.setattr("coco.herdr.report", report)
    return seen


def test_approval_needed_blocks(fake_ws, fake_api, cfg_home, capsys, monkeypatch) -> None:
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    states = _states(monkeypatch)

    async def on_chat(ws, _frame: dict) -> None:
        await ws.send(
            json.dumps({"type": "approval_needed", "conversationId": "C1"})
        )

    fake_ws.on_chat = on_chat
    code = Repl(
        fake_ws.url,
        read_line=_read(["hello", "/quit"]),
        access=AccessToken(fake_api.url, "coco_cli_RT"),
    ).run()
    assert code == 0
    link = f"{fake_ws.url}/coco?session=C1"
    assert f"approval_needed: answer in the web app: {link}" in capsys.readouterr().out
    assert "blocked" in states


def test_belief_review_links_without_blocked(
    fake_ws, fake_api, cfg_home, capsys, monkeypatch
) -> None:
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    states = _states(monkeypatch)

    async def on_chat(ws, _frame: dict) -> None:
        await ws.send(json.dumps({"type": "belief_review", "conversationId": "C1"}))

    fake_ws.on_chat = on_chat
    code = Repl(
        fake_ws.url,
        read_line=_read(["hello", "/quit"]),
        access=AccessToken(fake_api.url, "coco_cli_RT"),
    ).run()
    assert code == 0
    link = f"{fake_ws.url}/coco?session=C1"
    assert f"belief_review: answer in the web app: {link}" in capsys.readouterr().out
    assert "blocked" not in states


def test_no_idle_report_right_after_blocked(
    fake_ws, fake_api, cfg_home, monkeypatch
) -> None:
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    states = _states(monkeypatch)

    async def on_chat(ws, _frame: dict) -> None:
        await ws.send(json.dumps({"type": "approval_needed", "conversationId": "C1"}))

    fake_ws.on_chat = on_chat
    Repl(
        fake_ws.url,
        read_line=_read(["hello", "/quit"]),
        access=AccessToken(fake_api.url, "coco_cli_RT"),
    ).run()
    assert states[states.index("blocked") + 1 :][:1] != ["idle"]

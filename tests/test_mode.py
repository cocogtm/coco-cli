"""/mode only rides the chat frame; it never answers a card."""

from __future__ import annotations


def _chats(frames: list[dict]) -> list[dict]:
    return [f for f in frames if f["type"] == "chat"]


def test_default_sends_no_mode(drive) -> None:
    _c, frames, _p, _s = drive([], [], replies=0)
    assert "autonomyMode" not in _chats(frames)[0]


def test_autonomous_rides_chat_frame(drive, capsys) -> None:
    _c, frames, _p, _s = drive([], [], replies=0, mode=["/mode autonomous"])
    assert _chats(frames)[0]["autonomyMode"] == "autonomous"
    assert "sends, deletes and paid lookups still ask" in capsys.readouterr().out


def test_mode_ask_and_query(drive, capsys) -> None:
    _c, frames, _p, _s = drive([], [], replies=0, mode=["/mode ask", "/mode"])
    assert _chats(frames)[0]["autonomyMode"] == "ask"
    assert "mode: ask" in capsys.readouterr().out


def test_invalid_mode_rejected(drive, capsys) -> None:
    _c, frames, _p, _s = drive([], [], replies=0, mode=["/mode safe", "/mode bogus"])
    assert "autonomyMode" not in _chats(frames)[0]
    assert "usage: /mode ask|autonomous" in capsys.readouterr().err


def test_autonomous_never_answers_a_card(drive) -> None:
    card = {
        "type": "approval_needed",
        "taskId": "T1",
        "toolName": "hubspot_create_note",
        "description": "d",
        "payload": {"type": "hubspot_write"},
    }
    _c, frames, prompts, _s = drive([card], [], mode=["/mode autonomous"])
    assert [f["type"] for f in frames if f["type"] not in ("chat",)] == ["cancel"]
    assert any(p.startswith("approve?") for p in prompts)


def test_mode_override_cleared_on_new_and_open(drive, capsys) -> None:
    _c, frames, _p, _s = drive([], [], replies=0, mode=["/mode autonomous", "/new"])
    assert "autonomyMode" not in _chats(frames)[0]
    assert "not set" in capsys.readouterr().out
    _c, frames, _p, _s = drive([], [], replies=0, mode=["/mode autonomous", "/open C9"])
    assert "autonomyMode" not in _chats(frames)[0]

"""COC-2414: after a stop of the first answer, the next message stays in the same chat, or the CLI says so."""

from __future__ import annotations

import json
import os
import signal

import pytest
from test_attach import _csv, _wire
from test_mode import _mode_lines, backend, chat  # noqa: F401 - fixtures
from test_model_strategy import DEEP, LIVE, coco  # noqa: F401 - a fixture
from test_pty import one_origin  # noqa: F401 - a fixture

from coco import repl as repl_mod
from coco.config import Exit

_NEW_CHAT = "so your next message starts a new chat"
_FAILED = {"type": "error", "message": "The provider failed.", "code": "provider_5xx", "retryable": True}


class _Server:
    """A first turn as ws/proxy.py relays it: `container_session` has the id of the chat, before the first
    text; `cancelled` has no id."""

    def __init__(self, fake_ws) -> None:
        self.turns: list[str] = []  # how each turn goes; after them each turn completes
        self.late: list[dict] = []  # what still comes on the socket of a stopped turn
        self.frames: list[dict] = []
        self._new = 0
        self._answer: list[dict] = []
        fake_ws.on_chat, fake_ws.on_cancel = self.on_chat, self.on_cancel

    async def on_chat(self, ws, frame: dict) -> None:
        self.frames.append(frame)
        chat_id = frame.get("conversationId")
        if not chat_id:
            self._new += 1
            chat_id = f"N{self._new}"
        how = self.turns.pop(0) if self.turns else "complete"
        named = {"type": "container_session", "session_id": chat_id}
        stopped = {"type": "cancelled", "reason": "user_stop"}
        before, self._answer = {
            "complete": ([named, {"type": "complete", "conversationId": chat_id, "message": "ok"}], []),
            "fail": ([named, {**_FAILED, "turnId": "T1"}], []),
            "drop": ([named, {"type": "token", "content": "part"}], []),
            "stop in the text": ([named, {"type": "token", "content": "part"}], [stopped]),
            "stop before the text": ([named], [stopped]),
            "stop before the id": ([], [named, stopped]),
            "stop without an answer": ([named], []),
            "stop, no id": ([], [stopped]),
            "stop, no id and no answer": ([], []),
        }[how]
        for item in before:
            await ws.send(json.dumps(item))
        if how.startswith("stop"):
            os.kill(os.getpid(), signal.SIGINT)
        elif how == "drop":
            await ws.close(1012)

    async def on_cancel(self, ws, _frame: dict) -> None:
        for item in (*self._answer, *self.late):
            await ws.send(json.dumps(item))

    def sent(self) -> list[tuple]:
        return [(f["message"], f.get("conversationId"), f.get("startNew")) for f in self.frames]


@pytest.fixture
def server(backend, fake_ws, monkeypatch):  # noqa: F811
    monkeypatch.setattr(repl_mod, "_DRAIN", 0.3)
    return _Server(fake_ws)


@pytest.mark.parametrize(
    "how", ["stop in the text", "stop before the text", "stop before the id", "stop without an answer", "drop"]
)
def test_the_next_message_continues_the_stopped_chat(chat, server, backend, capsys, how) -> None:  # noqa: F811
    server.turns = [how]
    backend.saved["N1"] = "ask"  # the server saves the mode of the first message for the chat
    seen: list[str] = []
    assert chat(
        "/mode ask", "one", lambda: seen.append(capsys.readouterr().out), "/mode", "two"
    ) == Exit.OK
    assert server.sent() == [("one", None, True), ("two", "N1", None)]
    assert [f["autonomyMode"] for f in server.frames] == ["ask", "ask"]
    shown = capsys.readouterr()
    assert seen[0].count("/coco?session=N1\n") == 1  # the link comes with the stop, and only once
    assert "web: " not in shown.out
    assert _mode_lines(shown.out) == ["mode: ask (saved for this chat)"]
    assert _NEW_CHAT not in shown.err


@pytest.mark.parametrize("how", ["stop, no id", "stop, no id and no answer"])
def test_without_the_id_the_cli_says_that_a_new_chat_starts(chat, server, capsys, how) -> None:  # noqa: F811
    server.turns = [how]
    seen: list = []
    assert chat("/mode ask", "one", lambda: seen.append(capsys.readouterr()), "two") == Exit.OK
    assert server.sent() == [("one", None, True), ("two", None, True)]
    assert [f["autonomyMode"] for f in server.frames] == ["ask", "ask"]
    assert _NEW_CHAT in seen[0].err and "/chats" in seen[0].err
    assert "web: " not in seen[0].out
    assert _NEW_CHAT not in capsys.readouterr().err


def test_two_stops_stay_in_the_same_chat(chat, server) -> None:  # noqa: F811
    server.turns = ["stop before the text", "stop in the text"]
    chat("one", "two", "three")
    assert server.sent() == [("one", None, True), ("two", "N1", None), ("three", "N1", None)]


def test_a_second_stop_can_name_the_new_chat(chat, server) -> None:  # noqa: F811
    server.turns = ["stop, no id", "stop in the text"]
    chat("one", "two", "three")
    assert server.sent() == [("one", None, True), ("two", None, True), ("three", "N2", None)]


@pytest.mark.parametrize("command", [None, "/new"])
def test_a_late_complete_of_the_stopped_turn_is_not_an_answer(chat, server, capsys, command) -> None:  # noqa: F811
    server.turns = ["stop in the text"]
    server.late = [{"type": "complete", "conversationId": "N1", "message": "STALE"}]
    chat("one", *([command] if command else []), "two", "three")
    second = ("two", None, True) if command else ("two", "N1", None)
    assert server.sent() == [("one", None, True), second, ("three", "N2" if command else "N1", None)]
    assert "STALE" not in capsys.readouterr().out


@pytest.mark.parametrize("how,told", [("stop in the text", False), ("stop, no id", True)])
def test_the_files_of_the_stopped_message_are_not_sent_again(
    chat, server, fake_api, tmp_path, capsys, how, told  # noqa: F811
) -> None:
    _wire(fake_api)
    server.turns = [how]
    chat(f"/attach {_csv(tmp_path)}", "one", "two")
    assert ["attachments" in f for f in server.frames] == [True, False]
    assert ("The attached files went with the stopped message" in capsys.readouterr().err) is told


def test_a_stopped_turn_cannot_be_retried(chat, server, capsys) -> None:  # noqa: F811
    server.turns = ["stop in the text"]
    chat("one", "/retry", "two")
    assert server.sent() == [("one", None, True), ("two", "N1", None)]
    assert "There is no failed turn to retry." in capsys.readouterr().err


def test_a_retry_of_the_first_turn_stays_in_its_chat(chat, server) -> None:  # noqa: F811
    """resendLastUserMessage of the web app: the id of the chat, and no startNew."""
    server.turns = ["fail"]
    chat("one", "/retry", "two")
    assert server.frames[1] == {
        "type": "chat", "message": "one", "conversationId": "N1", "retryTurnId": "T1",
    }
    assert server.sent()[2] == ("two", "N1", None)


def test_the_model_and_the_strategy_stay_after_a_stop(coco, server) -> None:  # noqa: F811
    server.turns = ["stop in the text"]
    assert coco.run("one", "two", options=["--model", DEEP, "--strategy", LIVE]) == Exit.OK
    both = {"type": "chat", "model": DEEP, "strategyId": LIVE}
    assert server.frames == [
        {**both, "message": "one", "startNew": True},
        {**both, "message": "two", "conversationId": "N1"},
    ]


@pytest.mark.parametrize("ident", [None, "", "  ", 7])
def test_a_broken_id_is_not_used(chat, fake_ws, backend, ident) -> None:  # noqa: F811
    async def named(ws) -> bool:
        await ws.send(json.dumps({"type": "container_session", "session_id": ident}))
        return False

    backend.before_complete = named
    chat("one", "two")
    assert [f.get("conversationId") for f in backend.frames] == [None, "N1"]

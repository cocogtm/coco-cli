"""COC-2356: `/retry` runs the failed turn again with the frame of the web app, once, and only when it can."""

from __future__ import annotations

import json
import os
import re

import pytest
from test_attach import _calls, _count_uploads, _csv, _wire
from test_contract import _source
from test_line_editing import _ENTER, _Terminal
from test_mode import backend, chat  # noqa: F401 - fixtures
from test_pty import one_origin  # noqa: F401 - a fixture

from coco.config import Exit
from coco.creds import save

_FAILED = {
    "type": "error", "message": "The model provider is still unavailable.", "code": "provider_5xx",
    "retryable": True,
}
_PAUSED = {  # ChatContext.test.tsx
    "type": "error", "message": "Your turn is paused because the credit balance is too low.",
    "code": "credits_paused", "retryable": False, "resumable": True, "neededCredits": 25, "balance": -8,
    "resumeAtBalance": 17,
    "upgrade": {
        "available": False, "blockedFeature": "chat", "currentTier": "credits",
        "upgradeUrl": "/account?tab=billing",
    },
}
_TYPE_RETRY = "Type /retry to run the failed turn again."
_NONE = "There is no failed turn to retry. Nothing was sent."
_GONE = "This failed turn can no longer be retried safely"
_SAME = ("message", "attachments", "autonomyMode", "model", "strategyId")


class _Server:
    """The retry rules of ws/proxy.py: a failed turn is kept on its own socket, for one retry, until a new turn."""

    def __init__(self, fake_ws, fake_api) -> None:
        self.results: list[dict] = []  # the error of each turn, in order; after them each turn works
        self.frames: list[dict] = []
        self.ran: list[tuple[str, str]] = []  # (message, "new" or "retry of <turn id>")
        self.balance = 500
        self.during = None
        self._kept: dict = {}
        fake_ws.on_chat = self.on_chat
        fake_api.handlers["/api/credits/u-1"] = lambda _req: (
            200, {"balance": self.balance, "recentTransactions": []}
        )

    async def on_chat(self, ws, frame: dict) -> None:
        self.frames.append(frame)
        kept = self._kept.setdefault(ws, {})
        source = frame.get("retryTurnId")
        if source is None:
            kept.clear()
        else:
            first = kept.get(source)
            if first is None or any(first.get(key) != frame.get(key) for key in _SAME):
                await ws.send(json.dumps({
                    "type": "error", "code": "retry_not_available", "retryable": False,
                    "message": "This failed turn can no longer be retried safely.",
                }))
                return
            del kept[source]
        self.ran.append((frame["message"], f"retry of {source}" if source else "new"))
        if self.during is not None and await self.during(ws):
            return
        turn_id = f"T{len(self.ran)}"
        if self.results:
            error = {"turnId": turn_id, **self.results.pop(0)}
            if error.get("retryable") or error.get("resumable"):
                kept[turn_id] = frame
            await ws.send(json.dumps(error))
            return
        done = {"type": "complete", "conversationId": frame.get("conversationId") or "N1", "message": "ok"}
        await ws.send(json.dumps(done))


@pytest.fixture
def server(backend, fake_ws, fake_api):  # noqa: F811
    return _Server(fake_ws, fake_api)


def _web_retry(frame: dict, turn_id: str) -> dict:
    """resendLastUserMessage in ChatContext.tsx: the frame of the first try and the id of the failed turn."""
    return {**frame, "retryTurnId": turn_id}


# --- the same turn again ------------------------------------------------------------------


@pytest.mark.parametrize("conversation", [None, "A"], ids=["new-chat", "open-chat"])
def test_retry_sends_the_frame_of_the_web_app(
    chat, server, fake_api, tmp_path, capsys, conversation  # noqa: F811
) -> None:
    _wire(fake_api)
    server.results = [_FAILED]
    assert chat(
        "/mode ask", f"/attach {_csv(tmp_path)}", "analyze", "/retry", conversation=conversation
    ) == Exit.OK
    first, again = server.frames
    assert first["autonomyMode"] == "ask" and first["attachments"][0]["fileId"] == "F1"
    assert first.get("startNew") is (True if conversation is None else None)
    assert again == _web_retry(first, "T1")
    contract = re.search(r"export interface ChatMessage \{(.*?)\n\}", _source(), re.DOTALL)[1]
    assert set(again) <= set(re.findall(r"^  (\w+)\??:", contract, re.MULTILINE))
    assert server.ran == [("analyze", "new"), ("analyze", "retry of T1")]
    shown = capsys.readouterr()
    assert "error: The model provider is still unavailable. (provider_5xx)" in shown.err
    assert shown.out.count(_TYPE_RETRY) == 1


def test_a_paused_turn_waits_for_the_balance(chat, server, capsys) -> None:  # noqa: F811
    server.results = [_PAUSED]
    server.balance = 16
    chat("analyze", "/retry", lambda: setattr(server, "balance", 17), "/retry", conversation="A")
    assert server.ran == [("analyze", "new"), ("analyze", "retry of T1")]
    assert server.frames[1] == _web_retry(server.frames[0], "T1")
    shown = capsys.readouterr()
    words = (
        "Coco needs {} more credits. Self-serve purchases aren’t available yet; if you received a trial "
        "code, redeem it in Billing. This turn stays paused until your balance reaches 17."
    )
    assert words.format(25) in shown.err
    assert words.format(1) in shown.err  # the first /retry: checked, not sent
    assert "/account?tab=billing#billing-options" in shown.err
    assert "When your balance reaches 17, type /retry to continue the paused turn." in shown.out


def test_a_paused_turn_is_kept_when_the_balance_is_not_known(chat, server, fake_api, capsys) -> None:  # noqa: F811
    server.results = [_PAUSED]
    works = fake_api.handlers["/api/credits/u-1"]

    def broken(on: bool):
        return lambda: fake_api.handlers.update(
            {"/api/credits/u-1": (lambda _req: (500, {})) if on else works}
        )

    chat("analyze", broken(True), "/retry", broken(False), "/retry", conversation="A")
    assert server.ran == [("analyze", "new"), ("analyze", "retry of T1")]
    assert "Couldn’t refresh balance. Try again." in capsys.readouterr().err


def test_a_retry_that_fails_can_be_retried_with_its_own_id(chat, server) -> None:  # noqa: F811
    server.results = [_FAILED, _FAILED]
    chat("analyze", "/retry", "/retry")
    assert [how for _text, how in server.ran] == ["new", "retry of T1", "retry of T2"]
    assert server.frames[2] == _web_retry(server.frames[0], "T2")


# --- never twice, never as a second message ------------------------------------------------


def test_a_second_retry_sends_nothing(chat, server, capsys) -> None:  # noqa: F811
    server.results = [_FAILED]
    chat("analyze", "/retry", "/retry")
    assert len(server.frames) == 2
    assert capsys.readouterr().err.count(_NONE) == 1


@pytest.mark.parametrize(
    "between", [["something else"], ["/new"], ["/open B"]], ids=["message", "new", "open"]
)
def test_the_failed_turn_ends_with(chat, server, capsys, between) -> None:  # noqa: F811
    server.results = [_FAILED]
    chat("analyze", *between, "/retry", conversation="A")
    assert [f for f in server.frames if "retryTurnId" in f] == []
    assert [text for text, _how in server.ran].count("analyze") == 1
    assert _NONE in capsys.readouterr().err


def test_a_lost_chat_ends_the_failed_turn(chat, server, capsys) -> None:  # noqa: F811
    server.results = [_FAILED, {"type": "error", "message": "session_not_found"}]
    chat("analyze", "next", "/retry", conversation="A")
    assert [f["message"] for f in server.frames] == ["analyze", "next"]
    assert _NONE in capsys.readouterr().err


def test_an_unknown_chat_keeps_the_failed_turn(chat, server) -> None:  # noqa: F811
    server.results = [_FAILED]
    chat("analyze", "/open nope", "/retry", conversation="A")  # the chat did not change
    assert [how for _text, how in server.ran] == ["new", "retry of T1"]


def test_a_new_connection_ends_the_failed_turn(chat, server, fake_ws, capsys) -> None:  # noqa: F811
    """The server keeps a failed turn only on its own socket, as INVALIDATE_SOCKET_RECOVERY says."""
    server.results = [_FAILED]
    chat("analyze", lambda: fake_ws.close_all(), "/retry", "/retry", conversation="A")
    assert len(server.frames) == 1
    shown = capsys.readouterr().err
    assert shown.count(_GONE) == 1 and shown.count(_NONE) == 1


def test_a_connection_lost_during_a_retry_sends_nothing_again(chat, server, capsys) -> None:  # noqa: F811
    server.results = [_FAILED]

    async def drop(ws) -> bool:
        if len(server.ran) == 2:
            await ws.close(1011, "")
            return True
        return False

    server.during = drop
    chat("analyze", "/retry", "/retry", conversation="A")
    assert len(server.frames) == 2
    shown = capsys.readouterr().err
    assert "request interrupted; resend" in shown and _NONE in shown


def test_an_open_retry_keeps_its_connection(chat, server, fake_ws, fake_api, capsys) -> None:  # noqa: F811
    """The early token refresh makes a new connection, which would end the retry just after its hint."""
    issued = fake_api.handlers["/api/auth/cli/refresh"]
    fake_api.handlers["/api/auth/cli/refresh"] = lambda req: (200, {**issued(req)[1], "expiresIn": 250})
    server.results = [_FAILED]
    used: list[int] = []
    chat("analyze", lambda: used.append(len(fake_ws.conns)), "/retry",
         lambda: used.append(len(fake_ws.conns)), conversation="A")
    assert [how for _text, how in server.ran] == ["new", "retry of T1"]
    assert used[1] == used[0] + 1  # and after the retry the refresh comes


# --- only when it is possible ---------------------------------------------------------------


@pytest.mark.parametrize(
    "error",
    [
        {**_FAILED, "retryable": False},
        {**_FAILED, "retryable": False, "toolExecutionStarted": True, "externalSideEffectStarted": True},
        {**_FAILED, "turnId": None},
        {**_FAILED, "code": "turn_interrupted"},  # exactRetryTurnId in Coco.tsx
        {**_PAUSED, "resumable": False},
        {**_PAUSED, "turnId": ""},
        {"type": "error", "message": "Rate limit exceeded."},
    ],
    ids=["not-retryable", "a-tool-wrote", "no-turn", "interrupted", "paused-for-good", "paused-no-turn", "plain"],
)
def test_no_retry_is_offered_or_sent(chat, server, capsys, error) -> None:  # noqa: F811
    server.results = [error]
    chat("analyze", "/retry", conversation="A")
    assert len(server.frames) == 1
    shown = capsys.readouterr()
    assert "/retry" not in shown.out + shown.err
    assert _NONE in shown.err
    if error.get("code") == "credits_paused":
        assert "This turn can’t be replayed safely." in shown.err


def test_another_mode_is_not_mixed_into_the_failed_turn(chat, server, capsys) -> None:  # noqa: F811
    server.results = [_FAILED]
    chat("/mode ask", "analyze", "/mode autonomous", "/retry", "/mode ask", "/retry", conversation="A")
    assert server.ran == [("analyze", "new"), ("analyze", "retry of T1")]
    assert server.frames[1]["autonomyMode"] == "ask"
    assert "/mode ask" in capsys.readouterr().err


def test_a_file_added_after_the_failure_waits_for_the_next_message(
    chat, server, fake_api, tmp_path  # noqa: F811
) -> None:
    _wire(fake_api)
    server.results = [_FAILED]
    chat("analyze", f"/attach {_csv(tmp_path)}", "/retry", "next", conversation="A")
    assert ["attachments" in frame for frame in server.frames] == [False, False, True]


@pytest.mark.parametrize("retried", [False, True])
def test_clear_deletes_only_a_file_that_no_message_has(
    chat, server, fake_api, tmp_path, retried  # noqa: F811
) -> None:
    """A message that was not sent gives its file back: --clear deletes it, unless the first try has it (COC-2432)."""
    _count_uploads(fake_api)
    lost = {"type": "error", "message": "session_not_found", "turnId": None}
    server.results = [_FAILED, lost] if retried else [lost]
    lines = ["analyze", "/retry"] if retried else ["analyze"]
    chat(f"/attach {_csv(tmp_path)}", *lines, "/attach --clear", conversation="A")
    assert len(server.frames) == len(lines)
    assert _calls(fake_api, "DELETE") == ([] if retried else ["/api/files/F1"])


def test_without_a_terminal_there_is_only_the_error(chat, server, capsys) -> None:  # noqa: F811
    server.results = [_FAILED, _PAUSED]
    assert chat("one", "two", conversation="A", interactive=False) == Exit.OK
    assert len(server.frames) == 2
    shown = capsys.readouterr()
    assert "/retry" not in shown.out + shown.err
    assert "(provider_5xx)" in shown.err and "(credits_paused)" in shown.err


def test_retry_on_a_real_terminal(server, fake_ws, one_origin) -> None:  # noqa: F811
    save(one_origin, {"refreshToken": "coco_cli_RT"})
    server.results = [_PAUSED]
    server.balance = 60
    terminal = _Terminal(one_origin)
    try:
        terminal.wait_for(b"Credits running low")
        terminal.type("analyze", _ENTER)
        terminal.wait_for(b"type /retry to continue the paused turn.")
        terminal.settle()
        start = len(terminal.output)
        terminal.type("/retry", _ENTER)
        terminal.wait_after(start, b"web: ")
        terminal.settle()
        terminal.type("/quit", _ENTER)
        assert terminal.finish() == 0
    finally:
        os.close(terminal.fd)
    assert server.ran == [("analyze", "new"), ("analyze", "retry of T1")]

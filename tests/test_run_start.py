"""An approved run starts once, after the turn, as in the web app (useRunGrant.ts); its limits only go down."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import time

import pytest
from test_reviews import _BELIEF

from coco import cards
from coco.authapi import AccessToken
from coco.config import Exit
from coco.creds import save
from coco.repl import Repl

_DIGEST = "d" * 64
_GRANT = {
    "id": "G1", "conversationId": "C1", "summary": "Enrich 50 leads", "planDigest": _DIGEST, "status": "proposed",
    "actions": [{"provider": "apollo", "tool": "enrich"}], "sample": [],
    "maxCalls": 5, "maxItems": 50, "maxCredits": "12.5", "durationSeconds": 7200, "expiresAt": None,
}
_RUN = {"type": "run_approval_needed", "taskId": "T1", "conversationId": "C1", "grantId": "G1", "grant": _GRANT}
_START = {"type": "chat", "message": "Run approved. Start the run.", "conversationId": "C1"}
_COMPLETE = {"type": "complete", "conversationId": "C1", "message": "ok"}


class _Grants:
    """The run-grants routes with the state that the real server keeps."""

    def __init__(self, fake_api) -> None:
        self.grant = dict(_GRANT)
        self.posts: list[tuple[str, dict | None]] = []
        self.reads = 0
        self.fail_reads = False
        self.on_approve = None
        fake_api.handlers["/api/run-grants"] = self._read
        for action, status in (("approve", "active"), ("deny", "denied"), ("stop", "stopped")):
            fake_api.handlers[f"/api/run-grants/G1/{action}"] = self._post(action, status)

    def _read(self, _req):
        self.reads += 1
        if self.fail_reads:
            return 503, {"detail": "down"}
        status = self.grant["status"]
        return 200, {"active": self.grant if status == "active" else None,
                     "proposed": [self.grant] if status == "proposed" else []}

    def _post(self, action: str, status: str):
        def handle(req):
            self.posts.append((action, req["body"]))
            if action == "approve" and self.on_approve is not None:
                return self.on_approve()
            self.grant["status"] = status
            return 200, {"grant": self.grant}

        return handle


@pytest.fixture
def grants(fake_api) -> _Grants:
    return _Grants(fake_api)


def _chats(fake_ws) -> list[dict]:
    return [f for c in fake_ws.conns for f in c["frames"] if f["type"] == "chat"]


def _starts(fake_ws) -> list[dict]:
    return [f for f in _chats(fake_ws) if f["message"] == _START["message"]]


def _session(fake_ws, fake_api, lines, on_chat, chat: str | None = "C1") -> int:
    """One REPL session; `on_chat(ws, frame)` plays the server."""
    fake_api.handlers["/api/sessions/C1/messages"] = lambda _r: (200, {"messages": []})
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    fake_ws.on_chat = on_chat
    it = iter(lines)

    def read_line(_prompt: str) -> str:
        line = next(it, None)
        if line is None:
            raise EOFError
        return line() if callable(line) else line

    return Repl(fake_ws.url, conversation=chat, read_line=read_line, interactive=True,
                access=AccessToken(fake_api.url, "coco_cli_RT")).run()


async def _until(check) -> None:
    """The fake server waits for the CLI, but never for ever: a failure must not hang the suite."""
    for _ in range(300):
        if check():
            return
        await asyncio.sleep(0.01)


async def _send(ws, *frames: dict) -> None:
    for frame in frames:
        await ws.send(json.dumps(frame))


def test_the_approved_run_starts_after_the_turn_with_the_frame_of_the_web_app(
    fake_ws, fake_api, grants, cfg_home, capsys
) -> None:
    early: list[int] = []

    async def on_chat(ws, frame: dict) -> None:
        if frame["message"] == _START["message"]:
            await _send(ws, _RUN, _COMPLETE)  # a replayed card is not asked again
            return
        await _send(ws, _RUN)
        await _until(lambda: grants.posts)
        await asyncio.sleep(0.3)  # the turn still runs: no start yet
        early.append(len(_starts(fake_ws)))
        await _send(ws, _COMPLETE)

    assert _session(fake_ws, fake_api, ["go", "a", "thanks", "/quit"], on_chat) == Exit.OK
    assert early[0] == 0
    assert grants.posts == [("approve", {"planDigest": _DIGEST})]
    assert [f["message"] for f in _chats(fake_ws)] == ["go", _START["message"], "thanks"]
    assert _starts(fake_ws) == [_START]
    shown = capsys.readouterr().out
    assert "The run starts when this turn ends." in shown and "Starting the approved run." in shown


def test_the_run_of_a_new_chat_starts_in_that_chat(fake_ws, fake_api, grants, cfg_home) -> None:
    async def on_chat(ws, _frame: dict) -> None:
        await _send(ws, _RUN, _COMPLETE)

    _session(fake_ws, fake_api, ["go", "a", "/quit"], on_chat, chat=None)
    assert _chats(fake_ws) == [{"type": "chat", "message": "go", "startNew": True}, _START]


@pytest.mark.parametrize("runs", [True, False])
def test_a_review_of_the_turn_is_asked_after_the_run_start(fake_ws, fake_api, grants, cfg_home, capsys, runs) -> None:
    review = {"type": "belief_review", "cardId": "B1", "proposalId": "B1", "proposal": _BELIEF}

    async def on_chat(ws, frame: dict) -> None:
        if frame["message"] == _START["message"]:
            await _send(ws, _COMPLETE)
            return
        await _send(ws, review, _RUN)
        await _until(lambda: grants.reads >= 2)
        await asyncio.sleep(0.1)
        if not runs:
            grants.grant["status"] = "stopped"
        await _send(ws, _COMPLETE)

    asked: list[int] = []

    def skip() -> str:
        asked.append(len(_starts(fake_ws)))
        return "s"

    _session(fake_ws, fake_api, ["go", "a", skip, "/quit"], on_chat)
    assert asked == [int(runs)]
    assert "Founders answer on Tuesday." in capsys.readouterr().out


def test_a_denied_run_never_starts(fake_ws, fake_api, grants, cfg_home) -> None:
    async def on_chat(ws, _frame: dict) -> None:
        await _send(ws, _RUN, _COMPLETE)

    _session(fake_ws, fake_api, ["go", "d", "/quit"], on_chat)
    assert grants.posts == [("deny", None)] and _starts(fake_ws) == []


def test_a_refused_approval_never_starts_a_run_that_was_approved_elsewhere(
    fake_ws, fake_api, grants, cfg_home, capsys
) -> None:
    def approved_in_the_web_app():
        grants.grant["status"] = "active"  # the web app sends the start message for it
        return 409, {"detail": "run_grant_not_proposed"}

    async def on_chat(ws, _frame: dict) -> None:
        await _send(ws, _RUN, _COMPLETE)

    grants.on_approve = approved_in_the_web_app
    _session(fake_ws, fake_api, ["go", "a", "/quit"], on_chat)
    assert _starts(fake_ws) == []
    assert "run_grant_not_proposed" in capsys.readouterr().err


@pytest.mark.parametrize("status", ["expired", "stopped"])
def test_a_run_that_ended_during_the_turn_does_not_start(
    fake_ws, fake_api, grants, cfg_home, capsys, status
) -> None:
    async def on_chat(ws, _frame: dict) -> None:
        await _send(ws, _RUN)
        await _until(lambda: grants.reads >= 2)  # the read after the approval
        await asyncio.sleep(0.1)
        grants.grant["status"] = status
        await _send(ws, _COMPLETE)

    _session(fake_ws, fake_api, ["go", "a", "/quit"], on_chat)
    assert _starts(fake_ws) == []
    assert "not active any more" in capsys.readouterr().err


@pytest.mark.parametrize("arrived", [True, False])
def test_a_lost_answer_starts_the_run_only_when_the_server_shows_it_active(
    fake_ws, fake_api, grants, cfg_home, capsys, arrived
) -> None:
    def lost():
        if arrived:
            grants.grant["status"] = "active"
        return 502, {}

    async def on_chat(ws, _frame: dict) -> None:
        await _send(ws, _RUN, _COMPLETE) if not grants.posts else await _send(ws, _COMPLETE)

    grants.on_approve = lost
    _session(fake_ws, fake_api, ["go", "a", "/quit"], on_chat)
    assert _starts(fake_ws) == ([_START] if arrived else [])
    assert ("did not confirm" in capsys.readouterr().err) is not arrived


def test_an_unknown_answer_never_starts_the_run(fake_ws, fake_api, grants, cfg_home, capsys) -> None:
    def lost():
        grants.fail_reads = True
        return 502, {}

    async def on_chat(ws, _frame: dict) -> None:
        await _send(ws, _RUN, _COMPLETE)

    grants.on_approve = lost
    _session(fake_ws, fake_api, ["go", "a", "/quit"], on_chat)
    assert _starts(fake_ws) == []
    assert "did not confirm" in capsys.readouterr().err


def test_no_start_when_the_state_after_the_turn_is_unknown(fake_ws, fake_api, grants, cfg_home, capsys) -> None:
    async def on_chat(ws, _frame: dict) -> None:
        await _send(ws, _RUN)
        await _until(lambda: grants.reads >= 2)
        await asyncio.sleep(0.1)
        grants.fail_reads = True
        await _send(ws, _COMPLETE)

    _session(fake_ws, fake_api, ["go", "a", "/quit"], on_chat)
    assert _starts(fake_ws) == []
    assert "The run is approved, but it did not start." in capsys.readouterr().err


def test_a_cancelled_turn_never_starts_the_run(fake_ws, fake_api, grants, cfg_home, capsys) -> None:
    text = {"type": "text_question", "cardId": "K", "question": {"id": "Q", "ask": "Why?"}}

    async def on_chat(ws, _frame: dict) -> None:
        await _send(ws, _RUN, text)

    async def on_cancel(ws, _frame: dict) -> None:
        await _send(ws, {"type": "cancelled"})

    def ctrl_c() -> str:
        os.kill(os.getpid(), signal.SIGINT)
        time.sleep(0.3)
        return ""

    fake_ws.on_cancel = on_cancel
    assert _session(fake_ws, fake_api, ["go", "a", ctrl_c, "/quit"], on_chat) == Exit.OK
    assert grants.posts == [("approve", {"planDigest": _DIGEST})] and _starts(fake_ws) == []
    assert "The run is approved, but it did not start." in capsys.readouterr().err


def test_a_turn_that_the_server_cancels_never_starts_the_run(fake_ws, fake_api, grants, cfg_home) -> None:
    async def on_chat(ws, _frame: dict) -> None:
        await _send(ws, _RUN, {"type": "cancelled"})

    _session(fake_ws, fake_api, ["go", "a", "/quit"], on_chat)
    assert len(grants.posts) == 1 and _starts(fake_ws) == []


def test_after_a_reconnect_the_run_starts_exactly_once(fake_ws, fake_api, grants, cfg_home, capsys) -> None:
    """The socket drops after the approval, and the new connection gets the card again."""

    async def on_chat(ws, frame: dict) -> None:
        await _send(ws, _RUN)
        if frame["message"] != "go":
            await _send(ws, _COMPLETE)
            return
        await _until(lambda: grants.reads >= 2)
        await asyncio.sleep(0.1)
        await ws.close(1012, "restart")

    assert _session(fake_ws, fake_api, ["go", "a", "next", "/quit"], on_chat) == Exit.OK
    assert len(fake_ws.conns) == 2
    assert [f["message"] for f in _chats(fake_ws)] == ["go", _START["message"], "next"]
    assert len(grants.posts) == 1
    assert "request interrupted" in capsys.readouterr().err


def test_a_start_message_that_is_cut_off_is_not_sent_again(fake_ws, fake_api, grants, cfg_home) -> None:
    async def on_chat(ws, frame: dict) -> None:
        if frame["message"] == _START["message"]:
            await ws.close(1012, "restart")
            return
        await _send(ws, _RUN, _COMPLETE)

    assert _session(fake_ws, fake_api, ["go", "a", "next", "/quit"], on_chat) == Exit.OK
    assert [f["message"] for f in _chats(fake_ws)] == ["go", _START["message"], "next"]


def test_the_run_starts_in_its_own_chat_only(fake_ws, fake_api, grants, cfg_home, capsys) -> None:
    async def on_chat(ws, _frame: dict) -> None:
        await _send(ws, _RUN, {**_COMPLETE, "conversationId": "C2"})

    _session(fake_ws, fake_api, ["go", "a", "/quit"], on_chat)
    assert _starts(fake_ws) == []
    assert "/open C1" in capsys.readouterr().err


# RunApprovalCard.tsx: the limits, `lowered`, and the body of approveRunGrant
def _approve(grants, fake_api, typed: list[str], capsys) -> tuple[list, str]:
    answers = iter(typed)
    api = AccessToken(fake_api.url, "coco_cli_RT").request
    cards.run_approval_needed(_RUN, lambda _p: next(answers), cards.Turn(), api=api, conversation_id="C1")
    assert list(answers) == []
    return grants.posts, capsys.readouterr().out


def test_the_card_shows_the_limits_of_the_server_not_of_the_frame(grants, fake_api, capsys) -> None:
    grants.grant.update(maxItems=40, durationSeconds=5400)
    _posts, shown = _approve(grants, fake_api, ["d"], capsys)
    for line in ("max items: 40", "max calls: 5", "max credits: 12.5", "valid for: 1 h 30 min after you approve"):
        assert line in shown


def test_lowered_limits_are_sent_as_the_web_app_sends_them(grants, fake_api, capsys) -> None:
    posts, shown = _approve(grants, fake_api, ["e", "10", "", "5.5", "30", "a"], capsys)
    body = {"planDigest": _DIGEST, "maxItems": 10, "maxCredits": "5.5", "expiresInSeconds": 1800}
    assert posts == [("approve", body)]
    assert "max items: 10" in shown and "max credits: 5.5" in shown and "valid for: 30 min" in shown


def test_a_limit_is_never_raised_and_a_wrong_value_is_asked_again(grants, fake_api, capsys) -> None:
    items, calls = ["51", "0", "-1", "1.5", "x", "9" * 5000, "50"], ["6", "4"]
    credits, minutes = ["12.6", "0", "nan", "1e1", "12.5"], ["121", "0.5", "0", "120"]
    posts, shown = _approve(grants, fake_api, ["e", *items, *calls, *credits, *minutes, "a"], capsys)
    assert posts == [("approve", {"planDigest": _DIGEST, "maxCalls": 4})]  # an equal value is not sent
    assert "Type a number from 1 to 50" in shown


def test_large_and_odd_limits_are_shown_in_plain_numbers(grants, fake_api) -> None:
    grants.grant.update(maxCredits="1000000", durationSeconds=100)
    prompts: list[str] = []
    answers = iter(["e", "", "", "", "1.6666", "a"])
    api = AccessToken(fake_api.url, "coco_cli_RT").request
    cards.run_approval_needed(_RUN, lambda p: prompts.append(p) or next(answers), cards.Turn(), api=api)
    assert prompts[3:5] == ["max credits [1000000]: ", "valid for, in minutes [1.6666]: "]
    assert grants.posts == [("approve", {"planDigest": _DIGEST})]


def test_limits_do_not_approve_and_a_second_edit_keeps_them(grants, fake_api, capsys) -> None:
    edit = ["e", "10", "", "", ""]
    posts, _out = _approve(grants, fake_api, [*edit, "e", "", "3", "", "", "", "approve it", "d"], capsys)
    assert posts == [("deny", None)]
    grants.posts.clear()
    grants.grant["status"] = "proposed"
    posts, _out = _approve(grants, fake_api, [*edit, "e", "", "3", "", "", "a"], capsys)
    assert posts == [("approve", {"planDigest": _DIGEST, "maxItems": 10, "maxCalls": 3})]

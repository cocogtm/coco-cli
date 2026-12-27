"""COC-2270: a server close lands while the REPL waits at `> ` or at a card prompt."""

from __future__ import annotations

import json
import threading
import time

from test_interrupted import _until

from coco.authapi import AccessToken
from coco.config import Exit
from coco.creds import load, save
from coco.repl import Repl

_REVOKED = "CLI login revoked"
_COMPLETE = {"type": "complete", "conversationId": "C1", "message": "answer", "seq": 1}
_CARD = {
    "type": "approval_needed",
    "taskId": "T1",
    "toolName": "hubspot_create_note",
    "description": "Create a note",
    "payload": {"type": "hubspot_write", "body": "hello"},
}
_BOUND = 2.0  # seconds from the server close to the REPL's exit


class _Session:
    """A REPL on a thread whose blocked read_line (the `> ` or card prompt) the test releases."""

    def __init__(self, fake_ws, fake_api, *, blocked_prefix: str, lines_after: list[str]) -> None:
        self.prompting = threading.Event()
        self.release = threading.Event()
        self.code: list[int] = []
        self.closed_at = 0.0
        after = iter(lines_after)

        def read_line(prompt: str) -> str:
            if not self.first_done:
                self.first_done = True
                return "hello"
            if prompt.startswith(blocked_prefix) and not self.prompting.is_set():
                self.prompting.set()
                self.release.wait(10)
                return "typed ahead"
            return next(after, "/quit")

        self.first_done = False
        save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
        self.repl = Repl(
            fake_ws.url,
            read_line=read_line,
            access=AccessToken(fake_api.url, "coco_cli_RT"),
            interactive=True,
        )
        self.thread = threading.Thread(target=lambda: self.code.append(self.repl.run()), daemon=True)

    def start(self) -> None:
        self.thread.start()

    def finish(self) -> None:
        self.release.set()
        self.thread.join(5)


def _frames(fake_ws, kind: str) -> list:
    return [f for c in fake_ws.conns for f in c["frames"] if f.get("type") == kind]


def test_revoke_while_idle_at_the_prompt_exits_auth_within_bound(
    fake_ws, fake_api, cfg_home
) -> None:
    box: list[_Session] = []

    async def on_chat(ws, _frame: dict) -> None:
        await ws.send(json.dumps(_COMPLETE))
        await _until(box[0].prompting.is_set)
        box[0].closed_at = time.monotonic()
        await ws.close(4401, _REVOKED)

    fake_ws.on_chat = on_chat
    box.append(_Session(fake_ws, fake_api, blocked_prefix="> ", lines_after=[]))
    box[0].start()
    try:
        box[0].thread.join(10)
        assert box[0].code == [Exit.AUTH]
        assert time.monotonic() - box[0].closed_at < _BOUND + 0.5
        assert box[0].closed_at and box[0].thread.is_alive() is False
    finally:
        box[0].finish()
    assert load(fake_ws.url) is None
    assert len(fake_ws.conns) == 1 and len(_frames(fake_ws, "chat")) == 1  # nothing after the close


def test_revoke_while_a_card_prompt_waits_sends_no_answer(fake_ws, fake_api, cfg_home) -> None:
    box: list[_Session] = []

    async def on_chat(ws, _frame: dict) -> None:
        await ws.send(json.dumps(_CARD))
        await _until(box[0].prompting.is_set)
        box[0].closed_at = time.monotonic()
        await ws.close(4401, _REVOKED)

    fake_ws.on_chat = on_chat
    box.append(_Session(fake_ws, fake_api, blocked_prefix="approve?", lines_after=[]))
    box[0].start()
    try:
        box[0].thread.join(10)
        assert box[0].code == [Exit.AUTH]
        assert time.monotonic() - box[0].closed_at < _BOUND + 0.5
    finally:
        box[0].finish()
    assert load(fake_ws.url) is None
    assert _frames(fake_ws, "approval_response") == []
    assert len(fake_ws.conns) == 1


_REFRESH = "/api/auth/cli/refresh"


def _refreshes(fake_api) -> int:
    return sum(1 for r in fake_api.requests if r["path"] == _REFRESH)


def _chat_messages(conn: dict) -> list:
    return [f["message"] for f in conn["frames"] if f.get("type") == "chat"]


class _Idle:
    """A REPL that has sent no chat: it waits at its first `> ` until the test lets the user type."""

    def __init__(self, fake_ws, fake_api, lines_after: list[str]) -> None:
        self.prompting = threading.Event()
        self.release = threading.Event()
        self.code: list[int] = []
        after = iter(lines_after)

        def read_line(prompt: str) -> str:
            if prompt == "> " and not self.prompting.is_set():
                self.prompting.set()
                self.release.wait(10)
                return next(after)
            return next(after, "/quit")

        save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
        self.repl = Repl(
            fake_ws.url, read_line=read_line, access=AccessToken(fake_api.url, "coco_cli_RT"),
            interactive=True,
        )
        self.thread = threading.Thread(target=lambda: self.code.append(self.repl.run()), daemon=True)
        self.thread.start()

    def finish(self) -> None:
        self.release.set()
        self.thread.join(10)


def _close_the_startup_socket(fake_ws, idle: list[_Idle], code: int, reason: str) -> None:
    async def on_session(ws, _frame: dict) -> None:
        await ws.send(json.dumps({"type": "session", "token": "S1"}))
        if len(fake_ws.conns) == 1:
            await _until(idle[0].prompting.is_set)
            await ws.close(code, reason)

    fake_ws.on_session = on_session


def _stays_quiet(fake_ws, fake_api, conns: int, refreshes: int) -> None:
    """No reconnect and no token refresh for a while after the close (COC-2282)."""
    deadline = time.monotonic() + _BOUND
    while time.monotonic() < deadline:
        assert len(fake_ws.conns) == conns
        assert _refreshes(fake_api) == refreshes
        time.sleep(0.05)


def test_token_expired_while_idle_with_no_chat_does_not_reconnect_until_the_next_chat(
    fake_ws, fake_api, cfg_home, capsys
) -> None:
    """COC-2282: a chat-less REPL must not refresh its login on every expiry, so about once an hour."""
    idle: list[_Idle] = []
    _close_the_startup_socket(fake_ws, idle, 4401, "Token expired")
    idle.append(_Idle(fake_ws, fake_api, ["hello", "/quit"]))
    try:
        assert idle[0].prompting.wait(10)
        _stays_quiet(fake_ws, fake_api, conns=1, refreshes=1)  # the startup connect only
        assert idle[0].thread.is_alive()  # still at the prompt
        assert capsys.readouterr().err == ""  # no line about the close
        idle[0].release.set()  # the user now types: the chat connects lazily
        idle[0].thread.join(10)
    finally:
        idle[0].finish()
    assert idle[0].code == [Exit.OK]
    assert len(fake_ws.conns) == 2 and _refreshes(fake_api) == 2
    assert _chat_messages(fake_ws.conns[1]) == ["hello"]
    assert load(fake_ws.url) is not None


def test_revoke_while_idle_with_no_chat_still_exits_auth_within_bound(
    fake_ws, fake_api, cfg_home
) -> None:
    idle: list[_Idle] = []
    _close_the_startup_socket(fake_ws, idle, 4401, _REVOKED)
    idle.append(_Idle(fake_ws, fake_api, ["hello"]))
    try:
        assert idle[0].prompting.wait(10)
        closed_at = time.monotonic()
        idle[0].thread.join(10)
        assert time.monotonic() - closed_at < _BOUND + 0.5
    finally:
        idle[0].finish()
    assert idle[0].code == [Exit.AUTH]
    assert load(fake_ws.url) is None
    assert len(fake_ws.conns) == 1 and _frames(fake_ws, "chat") == []


def test_token_expired_while_idle_after_a_chat_resumes_on_the_next_chat_only(
    fake_ws, fake_api, cfg_home
) -> None:
    box: list[_Session] = []

    async def on_chat(ws, _frame: dict) -> None:
        await ws.send(json.dumps(_COMPLETE))
        if len(_frames(fake_ws, "chat")) == 1:
            await _until(box[0].prompting.is_set)
            await ws.close(4401, "Token expired")

    fake_ws.on_chat = on_chat
    box.append(_Session(fake_ws, fake_api, blocked_prefix="> ", lines_after=["/quit"]))
    box[0].start()
    try:
        deadline = time.monotonic() + 10
        while not box[0].prompting.is_set() and time.monotonic() < deadline:
            time.sleep(0.01)
        _stays_quiet(fake_ws, fake_api, conns=1, refreshes=1)
        box[0].release.set()  # the user now types
        box[0].thread.join(10)
    finally:
        box[0].finish()
    assert box[0].code == [Exit.OK]
    assert len(fake_ws.conns) == 2 and _refreshes(fake_api) == 2
    assert [f["type"] for f in fake_ws.conns[1]["frames"]] == ["resume", "chat"]
    assert _chat_messages(fake_ws.conns[1]) == ["typed ahead"]


def test_two_idle_expiries_each_followed_by_a_chat_never_exit(fake_ws, fake_api, cfg_home) -> None:
    """Idling across two token lifetimes is not a refresh loop: each chat earns one refresh."""
    gates = [threading.Event(), threading.Event()]
    blocked = [threading.Event(), threading.Event()]
    lines = iter(["one", "two", "/quit"])
    prompts = 0

    def read_line(prompt: str) -> str:
        nonlocal prompts
        if prompt == "> " and prompts < 2:
            blocked[prompts].set()
            gates[prompts].wait(10)
            prompts += 1
        return next(lines)

    async def on_session(ws, _frame: dict) -> None:
        await ws.send(json.dumps({"type": "session", "token": "S1"}))
        await _until(blocked[0].is_set)
        await ws.close(4401, "Token expired")

    async def on_chat(ws, _frame: dict) -> None:
        await ws.send(json.dumps(_COMPLETE))
        await _until(blocked[1].is_set)
        await ws.close(4401, "Token expired")

    fake_ws.on_session, fake_ws.on_chat = on_session, on_chat
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    repl = Repl(fake_ws.url, read_line=read_line, access=AccessToken(fake_api.url, "coco_cli_RT"),
                interactive=True)
    code: list[int] = []
    thread = threading.Thread(target=lambda: code.append(repl.run()), daemon=True)
    thread.start()
    try:
        assert blocked[0].wait(10)
        _stays_quiet(fake_ws, fake_api, conns=1, refreshes=1)
        gates[0].set()
        assert blocked[1].wait(10)
        _stays_quiet(fake_ws, fake_api, conns=2, refreshes=2)
        gates[1].set()
        thread.join(10)
    finally:
        for gate in gates:
            gate.set()
        thread.join(5)
    assert code == [Exit.OK]
    assert [_chat_messages(c) for c in fake_ws.conns] == [[], ["one"], ["two"]]


def test_server_idle_timeout_close_is_silent_and_the_next_chat_resumes(
    fake_ws, fake_api, cfg_home, capsys
) -> None:
    """The backend's 30-minute idle timeout ends the handler: the socket closes 1000 with no reason."""
    box: list[_Session] = []

    async def on_chat(ws, _frame: dict) -> None:
        await ws.send(json.dumps(_COMPLETE))
        if len(_frames(fake_ws, "chat")) == 1:
            await _until(box[0].prompting.is_set)
            await ws.close(1000, "")

    fake_ws.on_chat = on_chat
    box.append(_Session(fake_ws, fake_api, blocked_prefix="> ", lines_after=["/quit"]))
    box[0].start()
    try:
        deadline = time.monotonic() + 10
        while not box[0].prompting.is_set() and time.monotonic() < deadline:
            time.sleep(0.01)
        capsys.readouterr()
        _stays_quiet(fake_ws, fake_api, conns=1, refreshes=1)
        assert capsys.readouterr().err == ""  # nothing said about the close
        box[0].release.set()
        box[0].thread.join(10)
    finally:
        box[0].finish()
    assert box[0].code == [Exit.OK]
    assert _chat_messages(fake_ws.conns[1]) == ["typed ahead"]


def test_new_session_frame_after_an_idle_close_is_silent_and_its_token_is_kept(
    fake_ws, fake_api, cfg_home, capsys
) -> None:
    """COC-2478: the old session is gone, so the server answers `resume` with an error and a new `session`."""
    box: list[_Session] = []

    async def on_resume(ws, frame: dict) -> None:
        await ws.send(json.dumps({"type": "error", "message": "session expired"}))
        await ws.send(json.dumps({"type": "session", "token": f"after-{frame['session_token']}"}))

    async def on_chat(ws, _frame: dict) -> None:
        count = len(_frames(fake_ws, "chat"))
        await ws.send(json.dumps({**_COMPLETE, "message": f"answer {count}", "seq": count}))
        if count == 1:
            await _until(box[0].prompting.is_set)
        if count < 3:
            await ws.close(1000, "")

    fake_ws.on_resume, fake_ws.on_chat = on_resume, on_chat
    box.append(_Session(fake_ws, fake_api, blocked_prefix="> ", lines_after=["third", "/quit"]))
    box[0].start()
    try:
        assert box[0].prompting.wait(10)
        box[0].release.set()
        box[0].thread.join(10)
    finally:
        box[0].finish()
    assert box[0].code == [Exit.OK]
    printed = capsys.readouterr()
    assert "[session]" not in printed.out + printed.err
    assert [f"answer {n}" in printed.out for n in (1, 2, 3)] == [True, True, True]
    assert [f["session_token"] for f in _frames(fake_ws, "resume")] == ["S1", "after-S1"]

"""COC-2270: a server close lands while the REPL waits at `> ` or at a card prompt."""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time

from test_interrupted import _until
from test_pty import _Session as _PtySession
from test_pty import one_origin  # noqa: F401 - a fixture

from coco import repl as repl_mod
from coco.authapi import AccessToken
from coco.config import Exit
from coco.creds import load, save
from coco.repl import Repl
from coco.ws_client import WsClient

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


def _refreshes(fake_api) -> int:
    return len([r for r in fake_api.requests if r["path"] == "/api/auth/cli/refresh"])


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


def test_token_expired_while_idle_reconnects_and_the_next_line_goes_on_the_new_socket(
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
        deadline = time.monotonic() + _BOUND + 3
        while len(fake_ws.conns) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert len(fake_ws.conns) == 2  # reconnected without a line typed
        assert _refreshes(fake_api) == 2  # the first token, then the refresh behind the 4401
        assert box[0].thread.is_alive()  # still at the prompt
        box[0].release.set()  # the user now types
        box[0].thread.join(10)
    finally:
        box[0].finish()
    assert box[0].code == [Exit.OK]
    assert [f["message"] for f in fake_ws.conns[1]["frames"] if f.get("type") == "chat"] == [
        "typed ahead"
    ]
    assert load(fake_ws.url) is not None


def _expire_idle_twice(fake_ws, box: list[_Session], *, second_after: float) -> None:
    async def on_chat(ws, _frame: dict) -> None:
        await ws.send(json.dumps(_COMPLETE))
        if len(_frames(fake_ws, "chat")) == 1:
            await _until(box[0].prompting.is_set)
            await ws.close(4401, "Token expired")

    async def on_resume(ws, _frame: dict) -> None:
        if len(fake_ws.conns) == 2:  # the refreshed connection, expiring again
            await asyncio.sleep(second_after)
            await ws.close(4401, "Token expired")

    fake_ws.on_chat = on_chat
    fake_ws.on_resume = on_resume


def test_a_later_token_expired_while_idle_refreshes_again(
    fake_ws, fake_api, cfg_home, monkeypatch
) -> None:
    """Idling across two access-token lifetimes must not quit: the healthy connection earns a refresh."""
    monkeypatch.setattr(repl_mod, "_HEALTHY_CONNECTION", 0.2)
    box: list[_Session] = []
    _expire_idle_twice(fake_ws, box, second_after=0.5)
    box.append(_Session(fake_ws, fake_api, blocked_prefix="> ", lines_after=["/quit"]))
    box[0].start()
    try:
        deadline = time.monotonic() + 10
        while len(fake_ws.conns) < 3 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert len(fake_ws.conns) == 3
        assert box[0].thread.is_alive()  # still prompting, not exited AUTH
        box[0].release.set()
        box[0].thread.join(10)
    finally:
        box[0].finish()
    assert box[0].code == [Exit.OK]
    assert [f["message"] for f in fake_ws.conns[2]["frames"] if f.get("type") == "chat"] == [
        "typed ahead"
    ]


def test_an_immediate_repeat_token_expired_while_idle_still_exits_auth(
    fake_ws, fake_api, cfg_home
) -> None:
    """A server that rejects the fresh token at once is not a refresh loop."""
    box: list[_Session] = []
    _expire_idle_twice(fake_ws, box, second_after=0.0)
    box.append(_Session(fake_ws, fake_api, blocked_prefix="> ", lines_after=["/quit"]))
    box[0].start()
    try:
        box[0].thread.join(10)
    finally:
        box[0].finish()
    assert box[0].code == [Exit.AUTH]
    assert len(fake_ws.conns) == 2


def test_token_expired_at_a_card_prompt_is_handled_before_the_card_is_answered(
    fake_ws, fake_api, cfg_home, capsys
) -> None:
    """The dead card is not waited on: the close ends the turn at once, the late line answers nothing."""
    box: list[_Session] = []

    async def on_chat(ws, _frame: dict) -> None:
        if len(_frames(fake_ws, "chat")) == 1:
            await ws.send(json.dumps(_CARD))
            await _until(box[0].prompting.is_set)
            await ws.close(4401, "Token expired")
        else:
            await ws.send(json.dumps(_COMPLETE))

    fake_ws.on_chat = on_chat
    box.append(_Session(fake_ws, fake_api, blocked_prefix="approve?", lines_after=["next", "/quit"]))
    box[0].start()
    try:
        deadline = time.monotonic() + _BOUND
        seen = ""
        while "request interrupted" not in seen and time.monotonic() < deadline:
            time.sleep(0.01)
            seen += capsys.readouterr().err
        assert "request interrupted" in seen  # while the card prompt is still blocked
        assert box[0].thread.is_alive() and not box[0].code
        box[0].release.set()
        box[0].thread.join(10)
    finally:
        box[0].finish()
    assert box[0].code == [Exit.OK]
    assert _frames(fake_ws, "approval_response") == []  # the late line answered no card
    assert [f["message"] for f in fake_ws.conns[1]["frames"] if f.get("type") == "chat"] == ["next"]
    assert _refreshes(fake_api) == 2  # the expiry's refresh, then the new socket


def test_gone_fires_when_the_close_frame_is_parsed_not_when_the_transport_ends(
    fake_ws, fake_api, cfg_home
) -> None:
    async def on_chat(ws, _frame: dict) -> None:
        await ws.close(4401, _REVOKED)

    fake_ws.on_chat = on_chat

    async def go():
        client = WsClient(fake_ws.url, AccessToken(fake_api.url, "coco_cli_RT"))
        await client.connect()
        loop = asyncio.get_running_loop()
        lost = client._ws.connection_lost
        client._ws.connection_lost = lambda exc: loop.call_later(1.0, lost, exc)  # a slow transport shutdown
        try:
            await client.send({"type": "chat", "message": "hi"})
            await asyncio.wait_for(client.gone.wait(), 0.5)
            return client.first_close
        finally:
            await client.close()

    assert asyncio.run(go()) == (4401, _REVOKED)


def test_revoke_at_an_idle_prompt_ends_the_whole_process_in_time(
    fake_ws, fake_api, one_origin, cfg_home  # noqa: F811
) -> None:
    """Real process on a pty: close -> exit status AUTH and the credentials gone, inside the bound."""
    async def on_chat(ws, _frame: dict) -> None:
        await ws.send(json.dumps(_COMPLETE))

    fake_ws.on_chat = on_chat
    save(one_origin, {"refreshToken": "coco_cli_RT"})
    session = _PtySession(one_origin)
    try:
        session.wait_for(b"> ")
        os.write(session.fd, b"hello\n")
        session.wait_for(b"web: ")  # the turn is over
        while session.output.rfind(b"> ") < session.output.find(b"web: "):
            assert session.read(), session.output  # the prompt is drawn again
        closed_at = time.monotonic()
        fake_ws.close_all(4401, _REVOKED)
        code = session.finish()
        elapsed = time.monotonic() - closed_at
    finally:
        os.close(session.fd)
    assert code == Exit.AUTH, session.output
    assert elapsed <= 2.5
    assert load(one_origin) is None

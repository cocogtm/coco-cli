"""COC-2349: the mode on the screen is the mode of the turn; `/mode` never answers a card."""

from __future__ import annotations

import base64
import json
import threading
import time

import pytest

from coco import repl as repl_mod
from coco.authapi import AccessToken
from coco.config import Exit
from coco.creds import load, save
from coco.repl import Repl

_MODES = ("safe", "ask", "autonomous")
_AUTONOMOUS = (
    "autonomous: CRM updates, lists, notes and drafts run without asking; "
    "sending or launching outreach still asks."
)


class _Backend:
    """The mode rules of the real backend (routes/chat.py, routes/settings.py, ws/proxy.py)."""

    def __init__(self, fake_ws, fake_api) -> None:
        self.account = "autonomous"
        self.saved: dict[str, str] = {}
        self.ran: list[tuple[str, str]] = []  # (chat, the mode the turn really ran in)
        self.frames: list[dict] = []
        self.before_complete = None
        self._new = 0
        payload = base64.urlsafe_b64encode(json.dumps({"sub": "u-1"}).encode()).decode()
        token = f"h.{payload.rstrip('=')}.s"
        fake_api.handlers["/api/auth/cli/refresh"] = lambda _req: (
            200, {"token": token, "expiresIn": 900}
        )
        fake_api.handlers["/api/settings/u-1"] = lambda _req: (200, {"autonomyMode": self.account})
        for chat in ("A", "B", "N1", "N2"):
            fake_api.handlers[f"/api/sessions/{chat}/messages"] = lambda _req: (200, {"messages": []})
            fake_api.handlers[f"/api/conversations/{chat}/autonomy"] = self.autonomy
        fake_ws.on_chat = self.on_chat

    def autonomy(self, req: dict) -> tuple[int, dict]:
        chat = req["path"].split("/")[3]
        if req["method"] == "PUT":
            self.saved[chat] = req["body"]["autonomyMode"]
        override = self.saved.get(chat)
        return 200, {
            "conversationId": chat,
            "autonomyMode": override or self.account,
            "overrideMode": override,
            "accountDefaultMode": self.account,
        }

    async def on_chat(self, ws, frame: dict) -> None:
        self.frames.append(frame)
        chat = frame.get("conversationId")
        if not chat:
            self._new += 1
            chat = f"N{self._new}"
        if frame.get("autonomyMode") in _MODES:
            self.saved[chat] = frame["autonomyMode"]
        self.ran.append((chat, self.saved.get(chat) or self.account))
        if self.before_complete is not None and await self.before_complete(ws):
            return
        await ws.send(json.dumps({"type": "complete", "conversationId": chat, "message": "ok"}))


@pytest.fixture
def backend(fake_ws, fake_api, cfg_home):
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    return _Backend(fake_ws, fake_api)


@pytest.fixture
def chat(backend, fake_ws, fake_api):
    """Run the REPL over typed lines; a callable between them runs at the prompt."""

    def run(*steps, conversation=None, interactive=True) -> int:
        pending = iter([*steps, "/quit"])

        def read_line(_prompt: str) -> str:
            step = next(pending)
            while callable(step):
                step()
                step = next(pending)
            return step

        return Repl(
            fake_ws.url,
            conversation=conversation,
            read_line=read_line,
            access=AccessToken(fake_api.url, "coco_cli_RT"),
            interactive=interactive,
        ).run()

    return run


def _mode_lines(text: str) -> list[str]:
    """Without the hint at the end of the start line; test_help.py has that line."""
    lines = [line for line in text.splitlines() if line.startswith("mode: ")]
    return [line.removesuffix(" | type /help") for line in lines]


def _puts(fake_api) -> list[tuple[str, dict]]:
    return [(r["path"], r["body"]) for r in fake_api.requests if r["method"] == "PUT"]


# --- what the screen shows ---------------------------------------------------------------


def test_the_screen_shows_the_mode_each_turn_really_runs_in(chat, backend, capsys) -> None:
    """The main path: start, choose, /new, /open a chat with a saved mode, /new again."""
    backend.saved["A"] = "safe"
    assert chat("/mode ask", "one", "/new", "two", "/open A", "three", "/new") == Exit.OK
    assert _mode_lines(capsys.readouterr().out) == [
        "mode: autonomous (account default)",
        "mode: ask (chosen in this session)",
        "mode: ask (chosen in this session)",
        "mode: safe (saved for this chat)",
        "mode: ask (chosen in this session)",
    ]
    assert backend.ran == [("N1", "ask"), ("N2", "ask"), ("A", "safe")]


@pytest.mark.parametrize("mode", _MODES)
def test_start_shows_the_account_default(chat, backend, capsys, mode) -> None:
    backend.account = mode
    chat("hello")
    assert _mode_lines(capsys.readouterr().out) == [f"mode: {mode} (account default)"]
    assert backend.ran == [("N1", mode)]


def test_new_without_a_choice_shows_the_account_default_again(chat, backend, capsys) -> None:
    chat(lambda: setattr(backend, "account", "ask"), "/new")
    assert _mode_lines(capsys.readouterr().out) == [
        "mode: autonomous (account default)", "mode: ask (account default)",
    ]


def test_a_mode_does_not_follow_into_an_opened_chat(chat, backend, capsys) -> None:
    backend.account = "ask"
    chat("/mode autonomous", "/open B", "hello")
    assert _mode_lines(capsys.readouterr().out)[-1] == "mode: ask (account default)"
    assert backend.ran == [("B", "ask")]


def test_mode_asks_the_server_again(chat, backend, capsys) -> None:
    """The mode of a chat can change in the web app while the CLI is open."""
    chat("/open A", lambda: backend.saved.update(A="safe"), "/mode")
    assert _mode_lines(capsys.readouterr().out)[-1] == "mode: safe (saved for this chat)"


def test_conversation_at_start_shows_the_saved_mode(chat, backend, capsys) -> None:
    backend.saved["A"] = "ask"
    chat("hello", conversation="A")
    assert _mode_lines(capsys.readouterr().out) == ["mode: ask (saved for this chat)"]
    assert backend.ran == [("A", "ask")]


def test_without_a_terminal_the_mode_is_on_stderr(chat, backend, capsys) -> None:
    backend.saved["A"] = "ask"
    chat("hello", "/mode safe", "/new", conversation="A", interactive=False)
    shown = capsys.readouterr()
    assert _mode_lines(shown.out) == []
    assert _mode_lines(shown.err) == [
        "mode: ask (saved for this chat)",
        "mode: safe (saved for this chat)",
        "mode: safe (chosen in this session)",
    ]


# --- /mode <value> -----------------------------------------------------------------------


@pytest.mark.parametrize("mode", _MODES)
def test_mode_is_saved_at_once_for_an_existing_chat(chat, backend, fake_api, capsys, mode) -> None:
    chat("/open A", f"/mode {mode}", "hello")
    assert _puts(fake_api) == [("/api/conversations/A/autonomy", {"autonomyMode": mode})]
    assert backend.ran == [("A", mode)]
    shown = capsys.readouterr().out
    assert _mode_lines(shown)[-1] == f"mode: {mode} (saved for this chat)"
    assert (_AUTONOMOUS in shown.splitlines()) == (mode == "autonomous")


@pytest.mark.parametrize("mode", _MODES)
def test_a_new_chat_sends_the_mode_with_the_first_message(
    chat, backend, fake_api, capsys, mode
) -> None:
    backend.account = "ask"
    chat(f"/mode {mode}", "one", "/mode", "two")
    assert _puts(fake_api) == []
    assert backend.frames[0]["startNew"] is True
    assert backend.frames[0]["autonomyMode"] == mode
    assert backend.ran == [("N1", mode), ("N1", mode)]
    assert backend.saved == {"N1": mode}
    shown = capsys.readouterr().out
    assert _mode_lines(shown)[-1] == f"mode: {mode} (saved for this chat)"
    assert (_AUTONOMOUS in shown.splitlines()) == (mode == "autonomous")


def test_an_invalid_mode_changes_nothing(chat, backend, capsys) -> None:
    chat("/mode ask", "/mode bogus", "hello")
    assert backend.ran == [("N1", "ask")]
    assert capsys.readouterr().err == "usage: /mode safe|ask|autonomous\n"


# --- failures ----------------------------------------------------------------------------


def test_a_failed_lookup_shows_unknown_and_the_chat_works(chat, backend, fake_api, capsys) -> None:
    fake_api.handlers["/api/settings/u-1"] = lambda _req: (503, {"detail": "Bad day"})
    fake_api.handlers["/api/conversations/A/autonomy"] = lambda _req: (500, {})
    assert chat("one", "/open A", "two") == Exit.OK
    assert _mode_lines(capsys.readouterr().out) == [
        "mode: unknown (HTTP 503: Bad day)", "mode: unknown (HTTP 500)",
    ]
    assert [f.get("autonomyMode") for f in backend.frames] == [None, None]


def test_an_unreadable_answer_is_unknown(chat, fake_api, capsys) -> None:
    fake_api.handlers["/api/settings/u-1"] = lambda _req: (200, {"autonomyMode": "turbo"})
    chat()
    assert _mode_lines(capsys.readouterr().out) == ["mode: unknown (invalid response)"]


def test_a_slow_lookup_does_not_hold_the_prompt(
    chat, backend, fake_api, capsys, monkeypatch
) -> None:
    monkeypatch.setattr(repl_mod, "_MODE_WAIT", 0.2)
    late = threading.Event()
    waited: list[float] = []
    fake_api.handlers["/api/settings/u-1"] = lambda _req: (late.wait(10), (200, {}))[1]
    started = time.monotonic()
    try:
        chat(lambda: waited.append(time.monotonic() - started), "hello")
    finally:
        late.set()
    assert waited[0] < 3
    assert _mode_lines(capsys.readouterr().out) == ["mode: unknown (request timed out)"]
    assert len(backend.ran) == 1


def test_a_dead_login_found_by_the_lookup_ends_at_auth(chat, fake_ws, fake_api, capsys) -> None:
    fake_api.handlers["/api/settings/u-1"] = lambda _req: (401, {"detail": "invalid_grant"})
    assert chat() == Exit.AUTH
    assert "coco login" in capsys.readouterr().err
    assert load(fake_ws.url) is None


@pytest.mark.parametrize("old,new", [("ask", "autonomous"), ("safe", "ask"), ("autonomous", "ask")])
def test_a_failed_save_keeps_the_old_mode(chat, backend, fake_api, capsys, old, new) -> None:
    backend.saved["A"] = old
    read = backend.autonomy
    fake_api.handlers["/api/conversations/A/autonomy"] = lambda req: (
        (500, {}) if req["method"] == "PUT" else read(req)
    )
    chat("/open A", f"/mode {new}", "hello", "/new")
    shown = capsys.readouterr()
    assert shown.err == "could not save the mode: HTTP 500\n"
    assert _mode_lines(shown.out)[1:] == [
        f"mode: {old} (saved for this chat)",
        f"mode: {old} (saved for this chat)",
        "mode: autonomous (account default)",  # the failed choice is not kept for /new
    ]
    assert _AUTONOMOUS not in shown.out
    assert backend.ran == [("A", old)]


def test_a_save_that_landed_without_an_answer_does_not_loosen_the_turn(
    chat, backend, fake_api, capsys
) -> None:
    backend.saved["A"] = "ask"
    read = backend.autonomy
    fake_api.handlers["/api/conversations/A/autonomy"] = lambda req: (
        (read(req), (502, {}))[1] if req["method"] == "PUT" else read(req)
    )
    chat("/open A", "/mode autonomous", "hello")
    assert _mode_lines(capsys.readouterr().out)[-1] == "mode: ask (saved for this chat)"
    assert backend.ran == [("A", "ask")]


# --- the screen and the turn stay the same -----------------------------------------------


@pytest.mark.parametrize("mode", ["safe", "ask"])
def test_a_turn_is_never_less_strict_than_the_screen(chat, backend, mode) -> None:
    """The account default or the saved mode became Autonomous in the web app meanwhile."""
    backend.account = mode
    chat(
        lambda: setattr(backend, "account", "autonomous"), "one",
        lambda: backend.saved.update(N1="autonomous"), "two",
    )
    assert backend.ran == [("N1", mode), ("N1", mode)]


def test_a_stricter_mode_from_the_web_app_is_not_overwritten(chat, backend) -> None:
    chat("/open A", "/mode autonomous", lambda: backend.saved.update(A="ask"), "hello")
    assert backend.ran == [("A", "ask")]


@pytest.mark.parametrize("mode", _MODES)
def test_the_mode_survives_a_reconnect(chat, backend, fake_ws, capsys, mode) -> None:
    backend.account = "ask"
    chat(f"/mode {mode}", "one", lambda: fake_ws.close_all(1001, "going away"), "two", "/mode")
    assert len(fake_ws.conns) == 2
    assert backend.ran == [("N1", mode), ("N1", mode)]
    assert _mode_lines(capsys.readouterr().out)[-1] == f"mode: {mode} (saved for this chat)"


@pytest.mark.parametrize("mode", _MODES)
def test_a_first_message_that_is_cut_off_is_sent_again_in_the_same_mode(
    chat, backend, fake_ws, mode
) -> None:
    backend.account = "ask"

    async def cut(ws) -> bool:
        backend.before_complete = None
        await ws.close(1011, "gone")
        return True

    backend.before_complete = cut
    chat(f"/mode {mode}", "one", "one")
    assert [f.get("startNew") for f in backend.frames] == [True, True]
    assert backend.ran == [("N1", mode), ("N2", mode)]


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

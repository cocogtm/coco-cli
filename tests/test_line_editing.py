"""COC-2374: edit the line, paste several lines and use the history, on a real pty."""

from __future__ import annotations

import fcntl
import json
import os
import pty
import re
import shutil
import signal
import struct
import subprocess
import sys
import termios
import threading
import time

import pytest
from test_pty import _Session, one_origin  # noqa: F401 - one_origin is a fixture

from coco.config import Exit
from coco.creds import load, save

_LEFT, _RIGHT, _UP, _DOWN = b"\x1b[D", b"\x1b[C", b"\x1b[A", b"\x1b[B"
_HOME, _END, _DELETE, _BACKSPACE = b"\x1b[H", b"\x1b[F", b"\x1b[3~", b"\x7f"
_ENTER, _ALT_ENTER, _CTRL_C, _CTRL_D = b"\r", b"\x1b\r", b"\x03", b"\x04"


class _Terminal(_Session):
    """A terminal that marks a paste only while the program asks for it, as real ones do."""

    def __init__(self, app: str) -> None:
        super().__init__(app)
        self.normal = termios.tcgetattr(self.fd)

    def type(self, *keys: bytes | str) -> None:
        for key in keys:
            os.write(self.fd, key if isinstance(key, bytes) else key.encode())
            time.sleep(0.02)  # a person: every key is its own read

    def resize(self, columns: int) -> None:
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", 40, columns, 0, 0))

    def marks_pastes(self) -> bool:
        on, off = (self.output.rfind(b"\x1b[?2004" + end) for end in (b"h", b"l"))
        return on > off

    def paste(self, text: str) -> None:
        data = text.replace("\n", "\r").encode()
        marked = b"\x1b[200~" + data + b"\x1b[201~"
        os.write(self.fd, marked if self.marks_pastes() else data)

    def settle(self, seconds: float = 0.4) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.read()

    def send(self, *keys: bytes | str) -> None:
        """Type a line, press Enter and wait for the end of the turn."""
        self.type(*keys)
        start = len(self.output)
        self.type(_ENTER)
        self.wait_after(start, b"hi there")
        self.settle()

    def wait_after(self, start: int, text: bytes) -> None:
        deadline = time.monotonic() + 15
        while text not in self.output[start:]:
            assert time.monotonic() < deadline, f"never saw {text!r}: {self.output[start:]!r}"
            assert self.read(), f"closed before {text!r}: {self.output!r}"

    def assert_restored(self) -> None:
        assert termios.tcgetattr(self.fd) == self.normal
        assert not self.marks_pastes()
        for on, off in ((b"\x1b[?7h", b"\x1b[?7l"), (b"\x1b[?25h", b"\x1b[?25l")):  # wrap, cursor
            assert self.output.rfind(on) >= self.output.rfind(off)
        assert b"Traceback" not in self.output, self.output


def _frames(fake_ws, kind: str) -> list[dict]:
    return [f for c in fake_ws.conns for f in c["frames"] if f.get("type") == kind]


def _chats(fake_ws) -> list[str]:
    return [f["message"] for f in _frames(fake_ws, "chat")]


def _until(check) -> None:
    deadline = time.monotonic() + 10
    while not check():
        assert time.monotonic() < deadline
        time.sleep(0.01)


@pytest.fixture
def terminal(fake_ws, fake_api, one_origin, cfg_home):  # noqa: F811
    save(one_origin, {"refreshToken": "coco_cli_RT"})
    session = _Terminal(one_origin)
    session.app = one_origin
    try:
        session.wait_for(b"> ")
        yield session
    finally:
        try:
            os.kill(session.pid, signal.SIGKILL)
            os.waitpid(session.pid, 0)
        except (ProcessLookupError, ChildProcessError):
            pass
        os.close(session.fd)


# --- paste and new lines -----------------------------------------------------------------


@pytest.mark.parametrize("end", ["", "\n"], ids=["open-end", "trailing-line-break"])
def test_a_paste_with_three_lines_is_one_message_sent_by_enter(terminal, fake_ws, end) -> None:
    terminal.paste("one\ntwo\nthree" + end)
    terminal.settle()
    assert _chats(fake_ws) == []  # the paste alone sends nothing
    for line in (b"one", b"two", b"three"):
        assert line in terminal.output
    terminal.send()
    assert _chats(fake_ws) == ["one\ntwo\nthree"]


def test_a_paste_while_a_turn_runs_waits_for_enter(terminal, fake_ws) -> None:
    go = threading.Event()

    async def slow(ws, _frame: dict) -> None:
        import asyncio

        await ws.send(json.dumps({"type": "token", "content": "working\n"}))  # a finished line shows at once
        while not go.is_set():
            await asyncio.sleep(0.01)
        await ws.send(json.dumps({"type": "complete", "conversationId": "C1", "message": "x"}))

    fake_ws.on_chat = slow
    terminal.type("first", _ENTER)
    terminal.wait_for(b"working")
    terminal.paste("one\ntwo\n")
    terminal.settle()
    go.set()
    fake_ws.on_chat = None
    terminal.wait_for(b"web: ")
    terminal.settle()
    assert _chats(fake_ws) == ["first"]
    terminal.send()
    assert _chats(fake_ws) == ["first", "one\ntwo"]


def test_a_terminal_that_does_not_mark_a_paste_sends_one_message(terminal, fake_ws) -> None:
    os.write(terminal.fd, b"one\rtwo\rthree")
    terminal.settle()
    assert _chats(fake_ws) == []
    terminal.send()
    assert _chats(fake_ws) == ["one\ntwo\nthree"]


def test_a_long_paste_arrives_whole(terminal, fake_ws) -> None:
    text = "\n".join(f"row {n} with some text" for n in range(400))
    terminal.paste(text)
    terminal.settle(1)
    assert _chats(fake_ws) == []
    terminal.send()
    assert _chats(fake_ws) == [text]


@pytest.fixture
def paste_across_the_end_of_a_turn(terminal, fake_ws):
    """The turn ends between two parts of a paste."""

    def run(*parts: bytes) -> None:
        ready = threading.Event()
        _serve_cards(fake_ws, [], ready)
        terminal.type("go", _ENTER)
        terminal.wait_for(b"working")
        os.write(terminal.fd, b"\x1b[200~" + parts[0])
        terminal.settle()
        ready.set()
        terminal.wait_for(b"web: ")
        fake_ws.on_chat = None
        for part in parts[1:]:
            terminal.settle(0.8)
            os.write(terminal.fd, part)
        terminal.settle(0.8)
        assert _chats(fake_ws) == ["go"]

    return run


def test_a_paste_that_the_system_cuts_is_shown_by_enter(
    terminal, fake_ws, paste_across_the_end_of_a_turn
) -> None:
    """A line above 4 KB that is pasted while a turn runs loses its end, and the end mark."""
    paste_across_the_end_of_a_turn(b"x" * 6000 + b"\x1b[201~")
    start = len(terminal.output)
    terminal.type(_ENTER)
    terminal.wait_after(start, b"xxx")
    terminal.settle()
    assert _chats(fake_ws) == ["go"]
    terminal.send("end")
    assert _chats(fake_ws)[1].startswith("xxx") and _chats(fake_ws)[1].endswith("xend")


def test_ctrl_c_works_after_a_paste_that_the_system_cuts(
    terminal, fake_ws, paste_across_the_end_of_a_turn
) -> None:
    paste_across_the_end_of_a_turn(b"x" * 6000 + b"\x1b[201~")
    terminal.type(_CTRL_C)
    assert terminal.finish() == Exit.OK
    terminal.assert_restored()


def test_a_slow_paste_across_the_end_of_a_turn_is_one_text(
    terminal, fake_ws, paste_across_the_end_of_a_turn
) -> None:
    paste_across_the_end_of_a_turn(b"one\r", b"two\r", b"three\r", b"\x1b[201~")
    terminal.send()
    assert _chats(fake_ws) == ["go", "one\ntwo\nthree"]


def test_a_slow_paste_is_still_one_text(terminal, fake_ws) -> None:
    for part in (b"\x1b[200~", b"one\r", b"two\r", b"\x1b[201~"):
        os.write(terminal.fd, part)
        terminal.settle(0.7)
    assert _chats(fake_ws) == []
    terminal.send()
    assert _chats(fake_ws) == ["one\ntwo"]


@pytest.mark.parametrize("key", [(b"\\", _ENTER), (_ALT_ENTER,)], ids=["backslash", "alt-enter"])
def test_a_new_line_on_purpose(terminal, fake_ws, key) -> None:
    terminal.type("one", *key)
    terminal.settle()
    assert _chats(fake_ws) == []
    terminal.send("two")
    assert _chats(fake_ws) == ["one\ntwo"]


def test_control_characters_in_a_paste_are_not_shown_and_not_sent(terminal, fake_ws) -> None:
    terminal.paste("a\x07b\x1b[31mred\x1b]0;title\x07\x9b2Jc\td\x00\x03\x04")
    terminal.settle()
    for raw in (b"\x07", b"\x1b[31m", b"\x1b]0;", b"\x9b", b"\x00"):
        assert raw not in terminal.output
    terminal.send()
    assert _chats(fake_ws) == ["ab[31mred]0;title2Jc\td"]


# --- keys and history --------------------------------------------------------------------


def test_the_line_can_be_edited(terminal, fake_ws) -> None:
    terminal.send("helo", _LEFT, "l", _END, "!!", _BACKSPACE, _HOME, "X", _DELETE, "H", _RIGHT, "-")
    assert _chats(fake_ws) == ["XHe-llo!"]


def test_umlauts_and_emoji_can_be_edited(terminal, fake_ws) -> None:
    terminal.send("Grüße 🚀🎉 ok", _LEFT, _LEFT, _LEFT, _LEFT, _BACKSPACE, "ä", _HOME, _RIGHT, _DELETE, "R")
    assert _chats(fake_ws) == ["GRüße ä🎉 ok"]


def test_a_line_longer_than_the_terminal_can_be_edited(terminal, fake_ws) -> None:
    fcntl.ioctl(terminal.fd, termios.TIOCSWINSZ, struct.pack("HHHH", 10, 30, 0, 0))
    text = "0123456789" * 9
    os.write(terminal.fd, text.encode())
    terminal.settle()
    terminal.send(_HOME, "A", _END, "Z", *[_LEFT] * 41, "M")
    assert _chats(fake_ws) == ["A" + text[:50] + "M" + text[50:] + "Z"]


@pytest.mark.parametrize(
    "env,text,rows",
    [
        ({}, "word " * 30, b"2"),  # the first row, 120 cells, is now two rows
        ({}, "漢" * 130, b"4"),  # two full rows, each is now two rows: cells count, not characters
        ({"XTERM_VERSION": "XTerm(390)"}, "word " * 30, b""),  # xterm cuts the row: more would erase a chat line
    ],
    ids=["wraps-again", "wide", "cuts"],
)
def test_a_narrower_window_removes_the_old_line(
    fake_ws, fake_api, one_origin, cfg_home, monkeypatch, env, text, rows  # noqa: F811
) -> None:
    for name in ("TMUX", "STY", "XTERM_VERSION"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    save(one_origin, {"refreshToken": "coco_cli_RT"})
    terminal = _Terminal(one_origin)
    try:
        terminal.wait_for(b"> ")
        terminal.resize(120)
        terminal.settle(0.7)
        os.write(terminal.fd, text.encode())
        terminal.settle()
        start = len(terminal.output)
        terminal.resize(60)
        terminal.settle(1)
        ups = re.findall(rb"\x1b\[(\d*)A", terminal.output[start:])
        assert ups[0] == rows
        terminal.send("end")
        assert _chats(fake_ws) == [text + "end"]
        terminal.type(_CTRL_D)
        assert terminal.finish() == Exit.OK
    finally:
        os.close(terminal.fd)


@pytest.mark.skipif(shutil.which("tmux") is None, reason="needs tmux")
@pytest.mark.parametrize("word", ["word ", "wörd 漢字 "], ids=["plain", "wide"])
def test_one_copy_of_the_line_after_each_resize(
    fake_ws, fake_api, one_origin, cfg_home, word  # noqa: F811
) -> None:
    """A real terminal that wraps the old rows again."""
    version = subprocess.run(["tmux", "-V"], capture_output=True, text=True, check=True).stdout
    if not word.isascii() and re.match(r"tmux 3\.(6|7|8$)", version):
        pytest.skip("this tmux counts 3 cells for a wide character when it wraps a row again")
    save(one_origin, {"refreshToken": "coco_cli_RT"})
    env = {**{k: v for k, v in os.environ.items() if k != "TMUX"}, "COCO_APP_URL": one_origin, "LC_ALL": "C.UTF-8"}

    def tmux(*argv: str) -> str:
        command = ["tmux", "-L", f"coco-test-{os.getpid()}", "-f", "/dev/null", *argv]
        return subprocess.run(command, env=env, capture_output=True, text=True, timeout=10, check=True).stdout

    tmux("new-session", "-d", "-x", "120", "-y", "40", sys.executable, "-m", "coco")
    try:
        _until(lambda: "\n>" in tmux("capture-pane", "-p"))
        tmux("send-keys", "/help", "Enter")  # rows above the prompt, so none of its own rows scrolls away
        _until(lambda: "before it.\n>" in tmux("capture-pane", "-p"))
        before = tmux("capture-pane", "-p", "-S", "-").rstrip(">\n").split()
        text = "START " + word * (240 // len(word)) + "END"  # more than two rows
        tmux("send-keys", "-l", text)
        _until(lambda: "END" in tmux("capture-pane", "-p"))
        time.sleep(0.7)
        for columns in (60, 47, 100, 33):
            tmux("resize-window", "-x", str(columns))
            time.sleep(1.2)  # the editor looks at the size each half second
            shown = tmux("capture-pane", "-p", "-J", "-S", "-")
            assert shown.count("START") == shown.count("END") == 1, (columns, shown)
            assert shown.split()[: len(before)] == before, (columns, shown)  # nothing above is lost
    finally:
        tmux("kill-server")


def test_the_history_has_messages_and_commands_and_is_not_on_disk(
    terminal, fake_ws, cfg_home
) -> None:
    terminal.send("first words")
    start = len(terminal.output)
    terminal.type("/mode", _ENTER)
    terminal.wait_after(start, b"mode: ")
    terminal.settle()
    terminal.send(_UP, _UP, " again")
    assert _chats(fake_ws) == ["first words", "first words again"]
    terminal.send(_UP, _UP, _UP, _DOWN, _BACKSPACE, *[_BACKSPACE] * 4, "from /mode")
    assert _chats(fake_ws)[-1] == "from /mode"
    written = [p for p in cfg_home.rglob("*") if p.is_file()]
    assert [p.name for p in written if b"first words" in p.read_bytes()] == []


def test_a_message_with_several_lines_comes_back_whole(terminal, fake_ws) -> None:
    terminal.paste("one\ntwo")
    terminal.send()
    terminal.send(_UP, "!")
    assert _chats(fake_ws) == ["one\ntwo", "one\ntwo!"]


# --- card prompts ------------------------------------------------------------------------


def _needed(task: str) -> dict:
    return {
        "type": "approval_needed", "taskId": task, "toolName": "hubspot_create_note",
        "description": f"Create note {task}", "payload": {"type": "hubspot_write", "body": "hello"},
    }


def _serve_cards(fake_ws, cards: list[dict], ready: threading.Event | None = None) -> None:
    """Send the cards one after the other, each after the answer to the one before."""
    import asyncio

    left = list(cards)

    async def next_card(ws) -> None:
        message = left.pop(0) if left else {
            "type": "complete", "conversationId": "C1", "message": "hi there"
        }
        await ws.send(json.dumps(message))

    async def on_chat(ws, _frame: dict) -> None:
        await ws.send(json.dumps({"type": "token", "content": "working\n"}))  # a finished line shows at once
        while ready is not None and not ready.is_set():
            await asyncio.sleep(0.01)
        await next_card(ws)

    async def on_frame(ws, frame: dict) -> None:
        if str(frame.get("type")).endswith("_response"):
            await next_card(ws)

    fake_ws.on_chat, fake_ws.on_frame = on_chat, on_frame


def _answers(fake_ws) -> list[tuple]:
    return [(f["taskId"], f["approved"]) for f in _frames(fake_ws, "approval_response")]


@pytest.mark.parametrize("marked", [True, False], ids=["marked", "not-marked"])
def test_a_paste_at_a_card_never_answers_more_than_one(terminal, fake_ws, marked) -> None:
    _serve_cards(fake_ws, [_needed("T1"), _needed("T2"), _needed("T3")])
    terminal.type("go", _ENTER)
    terminal.wait_for(b"approve?")
    if marked:
        terminal.paste("y\ny\ny\n")
    else:
        os.write(terminal.fd, b"y\ry\ry\r")
    terminal.settle(1)
    assert _answers(fake_ws) == []
    start = len(terminal.output)
    terminal.type(_ENTER)  # "y y y" is no answer: the card asks again
    terminal.wait_after(start, b"approve?")
    assert _answers(fake_ws) == []
    start = len(terminal.output)
    terminal.type("n", _ENTER)
    terminal.wait_after(start, b"approve?")
    terminal.settle()
    assert _answers(fake_ws) == [("T1", False)]


def test_a_pasted_answer_waits_for_enter(terminal, fake_ws) -> None:
    _serve_cards(fake_ws, [_needed("T1"), _needed("T2")])
    terminal.type("go", _ENTER)
    terminal.wait_for(b"approve?")
    terminal.paste("y\n")
    terminal.settle()
    assert _answers(fake_ws) == []
    start = len(terminal.output)
    terminal.type(_ENTER)
    terminal.wait_after(start, b"approve?")
    terminal.settle()
    assert _answers(fake_ws) == [("T1", True)]


@pytest.mark.parametrize("how", ["typed", "pasted", "no-enter", "paste-not-marked"])
def test_input_from_before_the_card_never_answers_it(terminal, fake_ws, how) -> None:
    ready = threading.Event()
    _serve_cards(fake_ws, [_needed("T1"), _needed("T2")], ready)
    terminal.type("go", _ENTER)
    terminal.wait_for(b"working")
    if how == "typed":
        terminal.type("y", _ENTER, "y", _ENTER)
    elif how == "pasted":
        terminal.paste("y\ny\n")
    elif how == "no-enter":
        terminal.type("y")
    else:
        os.write(terminal.fd, b"y\ry\r")
    terminal.settle()
    ready.set()
    terminal.wait_for(b"approve?")
    terminal.settle()
    assert _answers(fake_ws) == []
    start = len(terminal.output)
    terminal.type(_ENTER)  # an empty line is no answer either
    terminal.wait_after(start, b"approve?")
    assert _answers(fake_ws) == []
    start = len(terminal.output)
    terminal.type("n", _ENTER)
    terminal.wait_after(start, b"approve?")
    assert _answers(fake_ws) == [("T1", False)]


def test_a_card_answer_is_not_in_the_history(terminal, fake_ws) -> None:
    question = {
        "type": "text_question", "cardId": "Q1", "question": {"id": "q", "ask": "Your secret?"}
    }
    _serve_cards(fake_ws, [_needed("T1"), question])
    terminal.type("go", _ENTER)
    terminal.wait_for(b"approve?")
    terminal.type(_UP, "n a note", _ENTER)  # Up does not bring a chat message into a card
    terminal.wait_for(b"answer: ")
    terminal.type("blue", _ENTER)
    terminal.wait_for(b"web: ")
    terminal.settle()
    assert _answers(fake_ws) == [("T1", False)]
    fake_ws.on_chat = fake_ws.on_frame = None
    terminal.send(_UP, "!")
    assert _chats(fake_ws) == ["go", "go!"]


def test_a_paste_at_the_picker_waits_for_enter(terminal, fake_ws, fake_api) -> None:
    fake_api.handlers["/api/conversations"] = lambda _req: (
        200, {"conversations": [{"session_id": "C9", "preview": "First chat"}]}
    )
    terminal.type("/chats", _ENTER)
    terminal.wait_for(b"open chat number")
    terminal.paste("1\nsend this\n")
    terminal.settle()
    assert b"coco?session=C9" not in terminal.output
    terminal.type(_ENTER)
    terminal.wait_for(b"type a number from 1 to 1")
    terminal.type("1", _ENTER)
    terminal.wait_for(b"coco?session=C9")
    assert _chats(fake_ws) == []


def test_waiting_input_does_not_answer_a_card_when_stdout_is_a_file(
    fake_ws, fake_api, one_origin, cfg_home, tmp_path  # noqa: F811
) -> None:
    """`coco > log`: the prompt is plain input(), and the rule for cards is the same."""
    save(one_origin, {"refreshToken": "coco_cli_RT"})
    ready = threading.Event()
    _serve_cards(fake_ws, [_needed("T1")], ready)
    master, slave = pty.openpty()
    log = tmp_path / "log"
    with log.open("wb") as sink:
        process = subprocess.Popen(
            [sys.executable, "-m", "coco"], stdin=slave, stdout=sink, stderr=sink,
            env={**os.environ, "COCO_APP_URL": one_origin},
        )
    try:
        os.write(master, b"go\n")
        _until(lambda: b"working" in log.read_bytes())
        os.write(master, b"y\n")
        time.sleep(0.2)
        ready.set()
        _until(lambda: b"approve?" in log.read_bytes())
        time.sleep(0.5)
        assert _answers(fake_ws) == []
        os.write(master, b"n\n")
        _until(lambda: _answers(fake_ws) == [("T1", False)])
    finally:
        process.kill()
        process.wait()
        os.close(master)
        os.close(slave)


# --- the end of the session --------------------------------------------------------------


def test_ctrl_c_in_the_middle_of_an_edit_ends_the_session(terminal, fake_ws) -> None:
    terminal.type("half a mess", _LEFT, _LEFT, _CTRL_C)
    assert terminal.finish() == Exit.OK
    terminal.assert_restored()
    assert _chats(fake_ws) == []


def test_ctrl_c_at_a_card_cancels_the_turn_only(terminal, fake_ws) -> None:
    async def on_cancel(ws, _frame: dict) -> None:
        await ws.send(json.dumps({"type": "cancelled"}))

    _serve_cards(fake_ws, [_needed("T1")])
    fake_ws.on_cancel = on_cancel
    terminal.type("go", _ENTER)
    terminal.wait_for(b"approve?")
    terminal.type("y", _CTRL_C)
    terminal.wait_for(b"cancelled")
    terminal.settle()
    assert _answers(fake_ws) == []
    fake_ws.on_chat = fake_ws.on_frame = None
    terminal.send("next")
    assert _chats(fake_ws) == ["go", "next"]
    terminal.type(_CTRL_D)
    assert terminal.finish() == Exit.OK
    terminal.assert_restored()


def test_ctrl_d_while_a_turn_runs_ends_the_session_after_it(terminal, fake_ws) -> None:
    ready = threading.Event()
    _serve_cards(fake_ws, [], ready)
    terminal.type("go", _ENTER)
    terminal.wait_for(b"working")
    terminal.type(_CTRL_D)
    terminal.settle()
    ready.set()
    assert terminal.finish() == Exit.OK
    terminal.assert_restored()


def test_a_revoke_while_the_user_types_ends_at_auth(terminal, fake_ws) -> None:
    terminal.type("half a mess")
    terminal.settle()
    fake_ws.close_all(4401, "CLI login revoked")
    assert terminal.finish() == Exit.AUTH
    terminal.assert_restored()
    assert terminal.output.count(b"Run `coco login`") == 1
    assert _chats(fake_ws) == []
    assert load(terminal.app) is None


def test_a_revoke_at_a_card_prompt_sends_no_answer(terminal, fake_ws) -> None:
    _serve_cards(fake_ws, [_needed("T1")])
    terminal.type("go", _ENTER)
    terminal.wait_for(b"approve?")
    terminal.type("y")
    fake_ws.close_all(4401, "CLI login revoked")
    assert terminal.finish() == Exit.AUTH
    terminal.assert_restored()
    assert _answers(fake_ws) == []


def test_an_expiry_while_the_user_types_keeps_the_text(terminal, fake_ws) -> None:
    """COC-2282: the expiry is silent; the chat itself reconnects when the line is sent."""
    terminal.type("half")
    terminal.settle()
    fake_ws.close_all(4401, "Token expired")
    terminal.settle(1.0)
    assert len(fake_ws.conns) == 1  # no reconnect while the user types
    terminal.send(" done")
    assert len(fake_ws.conns) == 2
    assert _chats(fake_ws) == ["half done"]


def test_an_error_while_the_user_types_restores_the_terminal(terminal, fake_ws) -> None:
    terminal.type("half")
    terminal.settle()
    fake_ws.valid_tokens, fake_ws.close_reason = set(), "Token expired"  # the new token fails too
    fake_ws.close_all(4401, "Token expired")
    terminal.settle()
    terminal.type(_ENTER)  # the chat reconnects, and the server refuses the new token
    assert terminal.finish() == Exit.AUTH
    terminal.assert_restored()
    assert b"authentication rejected" in terminal.output


@pytest.mark.parametrize("where", ["prompt", "turn"])
def test_sigterm_restores_the_terminal(terminal, fake_ws, where) -> None:
    if where == "prompt":
        terminal.type("half")
        terminal.settle()
    else:
        _serve_cards(fake_ws, [], threading.Event())
        terminal.type("go", _ENTER)
        terminal.wait_for(b"working")
    os.kill(terminal.pid, signal.SIGTERM)
    assert terminal.finish() == -signal.SIGTERM
    terminal.assert_restored()


def test_a_closed_terminal_ends_the_session(fake_ws, fake_api, one_origin, cfg_home) -> None:  # noqa: F811
    """Also when the hang-up signal is ignored: no busy process stays."""
    save(one_origin, {"refreshToken": "coco_cli_RT"})
    master, slave = pty.openpty()
    process = subprocess.Popen(
        ["/bin/sh", "-c", 'trap "" HUP; exec "$0" -m coco', sys.executable],
        stdin=slave, stdout=slave, stderr=slave, start_new_session=True, env={**os.environ, "COCO_APP_URL": one_origin},
    )
    try:
        os.close(slave)
        seen = b""
        while b"> " not in seen:
            seen += os.read(master, 4096)
        os.close(master)
        process.wait(10)
    finally:
        process.kill()
        process.wait()


def test_sigint_from_outside_ends_an_open_prompt(terminal) -> None:
    terminal.type("half")
    terminal.settle()
    os.kill(terminal.pid, signal.SIGINT)
    assert terminal.finish() == Exit.OK
    terminal.assert_restored()


def test_piped_input_sends_one_message_per_line(fake_ws, fake_api, one_origin, cfg_home) -> None:  # noqa: F811
    save(one_origin, {"refreshToken": "coco_cli_RT"})
    done = subprocess.run(
        [sys.executable, "-m", "coco"], input=b"one\ntwo\\\n/quit\n", capture_output=True,
        env={**os.environ, "COCO_APP_URL": one_origin}, timeout=30, check=False,
    )
    assert done.returncode == Exit.OK
    assert _chats(fake_ws) == ["one", "two\\"]
    assert b"\x1b" not in done.stdout + done.stderr

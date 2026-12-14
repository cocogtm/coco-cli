"""COC-2354: opening a chat shows its last messages; `/chats` lists and picks one."""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from coco import repl as repl_mod
from coco.authapi import AccessToken
from coco.config import Exit
from coco.creds import load, save
from coco.repl import Repl

_PICK = "open chat number (empty cancels): "


def _history(count: int, **extra) -> dict:
    rows = [
        {"role": "user" if i % 2 else "assistant", "content": f"message {i}"}
        for i in range(1, count + 1)
    ]
    return {"messages": rows, "running": False, **extra}


def _shown(capsys) -> SimpleNamespace:
    """The output without the mode lines; those are in test_mode.py."""
    shown = capsys.readouterr()
    return SimpleNamespace(**{
        name: "".join(
            line for line in getattr(shown, name).splitlines(True) if not line.startswith("mode: ")
        )
        for name in ("out", "err")
    })


@pytest.fixture
def chat(fake_ws, fake_api, cfg_home):
    """Run the REPL over typed lines; returns the exit code, the chat frames and the prompts."""
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})

    def run(*lines: str, conversation=None, interactive=True):
        pending = iter([*lines, "/quit"])
        prompts: list[str] = []

        def read_line(prompt: str) -> str:
            prompts.append(prompt)
            return next(pending)

        code = Repl(
            fake_ws.url,
            conversation=conversation,
            read_line=read_line,
            access=AccessToken(fake_api.url, "coco_cli_RT"),
            interactive=interactive,
        ).run()
        frames = [f for c in fake_ws.conns for f in c["frames"] if f.get("type") == "chat"]
        return code, frames, prompts

    return run


def test_open_prints_the_last_messages_then_the_web_link(chat, fake_ws, fake_api, capsys) -> None:
    fake_api.handlers["/api/sessions/A/messages"] = lambda _req: (200, _history(13))
    code, frames, _prompts = chat("/open A", "hello")
    assert code == Exit.OK
    assert frames[0]["conversationId"] == "A"
    shown = _shown(capsys).out.splitlines()
    assert shown[:12] == [
        "(3 older messages not shown; see all: coco chats show A)",
        *[f"{'user' if i % 2 else 'assistant'}: message {i}" for i in range(4, 14)],
        f"web: {fake_ws.url}/coco?session=A",
    ]


@pytest.mark.parametrize("status,detail", [(404, "Session not found"), (400, "Invalid session id")])
def test_a_wrong_id_keeps_the_current_chat_and_its_mode(
    chat, fake_ws, fake_api, capsys, status, detail
) -> None:
    fake_api.handlers["/api/sessions/B/messages"] = lambda _req: (status, {"detail": detail})
    _code, frames, _prompts = chat("/open C9", "/mode ask", "/open B", "hello")
    assert (frames[0]["conversationId"], frames[0]["autonomyMode"]) == ("C9", "ask")
    shown = _shown(capsys)
    assert shown.err == "no such chat: B\n"
    assert "session=B" not in shown.out


def test_a_backend_error_is_not_a_wrong_id(chat, fake_ws, fake_api, capsys) -> None:
    fake_api.handlers["/api/sessions/A/messages"] = lambda _req: (502, {"detail": "Bad day"})
    _code, frames, _prompts = chat("/open A", "hello")
    assert frames[0]["conversationId"] == "A"
    shown = _shown(capsys)
    assert shown.err == "could not load the chat history: HTTP 502: Bad day\n"
    assert f"web: {fake_ws.url}/coco?session=A" in shown.out


def test_a_failed_token_refresh_is_not_a_wrong_id(chat, fake_api, capsys) -> None:
    refresh = fake_api.handlers["/api/auth/cli/refresh"]
    answers = iter([(404, {})])
    fake_api.handlers["/api/auth/cli/refresh"] = lambda req: next(answers, None) or refresh(req)
    _code, frames, _prompts = chat("hello", conversation="C9")
    assert frames[0]["conversationId"] == "C9"
    assert _shown(capsys).err == (
        "could not load the chat history: the login service refused the request\n"
    )


def test_a_slow_answer_still_opens_the_chat(chat, fake_api, capsys, monkeypatch) -> None:
    monkeypatch.setattr(repl_mod, "_LOAD_TIMEOUT", 0.2)
    late = threading.Event()
    fake_api.handlers["/api/sessions/A/messages"] = lambda _req: (late.wait(10), (200, {}))[1]
    try:
        _code, frames, _prompts = chat("/open A", "hello")
    finally:
        late.set()
    assert frames[0]["conversationId"] == "A"
    assert _shown(capsys).err == "could not load the chat history: request timed out\n"


def test_an_empty_chat_says_so(chat, capsys) -> None:
    chat("/open C9")
    assert _shown(capsys).out.startswith("no messages in this chat yet\nweb: ")


def test_a_running_turn_is_reported_and_not_waited_for(chat, fake_api, capsys) -> None:
    fake_api.handlers["/api/sessions/A/messages"] = lambda _req: (200, _history(1, running=True))
    chat("/open A")
    assert _shown(capsys).out.startswith(
        "user: message 1\n"
        "Coco still works on this chat; open it again later to see the answer.\n"
        "web: "
    )


def test_tool_rows_are_left_out_and_server_text_is_cleaned(chat, fake_api, capsys) -> None:
    rows = [
        {"role": "user", "content": "hi \x1b[31mred coco_cli_abc"},
        {"role": "assistant", "content": "", "tool_calls": [{"name": "t", "id": "1"}]},
        {"role": "tool", "content": "raw result", "tool_name": "t"},
        {"role": "assistant", "content": "two\nlines", "reasoning": "private"},
        "junk",
    ]
    fake_api.handlers["/api/sessions/A/messages"] = lambda _req: (200, {"messages": rows})
    chat("/open A")
    assert _shown(capsys).out.startswith("user: hi [31mred ***\nassistant: two\nlines\nweb: ")


@pytest.fixture
def two_chats(fake_api):
    now = datetime.now(UTC)
    rows = [
        {"session_id": "A", "preview": "Find CTOs\nin Berlin",
         "last_updated": (now - timedelta(minutes=5, seconds=5)).isoformat()},
        {"session_id": "B", "preview": "",
         "last_updated": (now - timedelta(days=3, hours=1)).isoformat()},
    ]
    fake_api.handlers["/api/conversations"] = lambda _req: (200, {"conversations": rows})
    for name in ("A", "B"):
        fake_api.handlers[f"/api/sessions/{name}/messages"] = lambda _req: (200, _history(1))
    return "1. Find CTOs in Berlin  (5 min ago)\n2. (no title)  (3 d ago)\n"


@pytest.mark.parametrize("command", ["/chats", "/open"])
def test_the_picker_opens_the_chosen_chat(chat, fake_api, two_chats, capsys, command) -> None:
    _code, frames, prompts = chat(command, "2", "hello")
    assert frames[0]["conversationId"] == "B"
    assert prompts[:3] == ["> ", _PICK, "> "]
    assert _shown(capsys).out.startswith(two_chats + "user: message 1\nweb: ")
    assert any(r["path"] == "/api/conversations?limit=10" for r in fake_api.requests)


def test_an_empty_answer_cancels_the_picker(chat, two_chats, capsys) -> None:
    _code, frames, _prompts = chat("/open C9", "/mode ask", "/chats", "", "hello")
    assert (frames[0]["conversationId"], frames[0]["autonomyMode"]) == ("C9", "ask")


def test_a_number_that_is_not_in_the_list_is_asked_again(chat, two_chats, capsys) -> None:
    _code, frames, prompts = chat("/chats", "0", "3", "x", "1", "hello")
    assert frames[0]["conversationId"] == "A"
    assert prompts.count(_PICK) == 4
    assert _shown(capsys).err == "type a number from 1 to 2\n" * 3


def test_without_a_terminal_the_list_is_printed_and_nothing_is_asked(
    chat, two_chats, capsys
) -> None:
    _code, frames, prompts = chat("/chats", "hello", interactive=False)
    assert _PICK not in prompts
    assert frames[0]["startNew"] is True
    assert _shown(capsys).out.startswith(two_chats + "hi there")


@pytest.mark.parametrize(
    "answer,out,err",
    [
        ((200, {"conversations": []}), "no chats yet\n", ""),
        ((502, {}), "", "could not load the chats: HTTP 502\n"),
    ],
)
def test_no_list_means_no_question(chat, fake_api, capsys, answer, out, err) -> None:
    fake_api.handlers["/api/conversations"] = lambda _req: answer
    _code, _frames, prompts = chat("/chats")
    assert prompts == ["> ", "> "]
    shown = _shown(capsys)
    assert (shown.out, shown.err) == (out, err)


def test_conversation_at_start_prints_the_history_before_the_prompt(
    chat, fake_ws, fake_api, capsys
) -> None:
    fake_api.handlers["/api/sessions/A/messages"] = lambda _req: (200, _history(2))
    code, frames, _prompts = chat("hello", conversation="A", interactive=False)
    assert (code, frames[0]["conversationId"]) == (Exit.OK, "A")
    assert _shown(capsys).out.startswith(
        f"user: message 1\nassistant: message 2\nweb: {fake_ws.url}/coco?session=A\n"
    )


def test_a_wrong_conversation_at_start_ends_a_script(chat, fake_ws, capsys) -> None:
    code, frames, prompts = chat("hello", conversation="nope", interactive=False)
    assert (code, frames, prompts) == (Exit.BACKEND, [], [])
    assert _shown(capsys).err == "no such chat: nope\n"
    assert fake_ws.conns == []


def test_a_wrong_conversation_at_start_gives_a_person_a_new_chat(chat, capsys) -> None:
    code, frames, _prompts = chat("hello", conversation="nope")
    assert (code, frames[0]["startNew"]) == (Exit.OK, True)
    assert "conversationId" not in frames[0]
    shown = _shown(capsys)
    assert shown.err == "no such chat: nope\n"
    assert shown.out.startswith("new conversation\n")


def test_a_network_error_at_start_still_opens_the_chat(chat, fake_api, capsys) -> None:
    fake_api.handlers["/api/sessions/A/messages"] = lambda _req: (503, {})
    _code, frames, _prompts = chat("hello", conversation="A", interactive=False)
    assert frames[0]["conversationId"] == "A"
    assert _shown(capsys).err == "could not load the chat history: HTTP 503\n"


def test_a_dead_login_found_while_loading_ends_at_auth(chat, fake_ws, fake_api, capsys) -> None:
    fake_api.handlers["/api/sessions/A/messages"] = lambda _req: (401, {"detail": "invalid_grant"})
    code, _frames, _prompts = chat("/open A")
    assert code == Exit.AUTH
    assert "coco login" in _shown(capsys).err
    assert load(fake_ws.url) is None


@pytest.mark.parametrize(
    "reason,code,conns", [("CLI login revoked", Exit.AUTH, 1), ("Token expired", Exit.OK, 2)]
)
def test_the_socket_is_watched_while_the_history_loads(
    chat, fake_ws, fake_api, reason, code, conns
) -> None:
    """A revoke ends the run and an expiry reconnects, both before the slow answer arrives."""
    late = threading.Event()
    seen: list[int] = []

    def slow(_req: dict) -> tuple[int, dict]:
        fake_ws.close_all(4401, reason)
        deadline = time.monotonic() + 5
        while not late.is_set() and len(fake_ws.conns) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        seen.append(len(fake_ws.conns))
        return 200, _history(1)

    fake_api.handlers["/api/sessions/A/messages"] = slow
    started = time.monotonic()
    try:
        result, _frames, _prompts = chat("/open A")
    finally:
        late.set()
    assert result == code
    assert time.monotonic() - started < 4
    assert len(fake_ws.conns) == conns
    if conns == 2:
        assert seen == [2]

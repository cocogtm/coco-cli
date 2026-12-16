"""COC-2376: `coco ask` sends one message from a script and prints only the answer; exit codes say how it ended."""

from __future__ import annotations

import io
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from test_attach import _wire
from test_mode import backend  # noqa: F401 - a fixture
from test_pty import one_origin  # noqa: F401 - a fixture

from coco.__main__ import main
from coco.config import Exit
from coco.creds import save

_TOKENS = ({"type": "token", "content": "hi "}, {"type": "token", "content": "there"})
_DONE = {"type": "complete", "conversationId": "N1", "message": "hi there"}
_WRITE = {
    "type": "approval_needed", "taskId": "T1", "toolName": "hubspot_create_note", "description": "d",
    "payload": {"type": "hubspot_write"},
}
_QUESTION = {
    "type": "choice_card", "cardId": "K1",
    "question": {"id": "q1", "ask": "Which one?", "choices": [{"id": "a", "label": "A"}]},
}
_README = Path(__file__).resolve().parents[1] / "README.md"


class _Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


@pytest.fixture
def ask(backend, one_origin, monkeypatch, capsys):  # noqa: F811
    """`coco ask ...` in this process; returns (exit code, stdout, stderr)."""
    save(one_origin, {"refreshToken": "coco_cli_RT"})

    def run(*argv: str, stdin: str = "", tty: bool = False, before: tuple[str, ...] = ()):
        monkeypatch.setattr(sys, "stdin", (_Terminal if tty else io.StringIO)(stdin))
        code = main([*before, "ask", *argv, "--app", one_origin])
        shown = capsys.readouterr()
        return code, shown.out, shown.err

    return run


def _answer(fake_ws, *frames: dict, close: bool = False) -> None:
    async def on_chat(ws, _frame: dict) -> None:
        for frame in frames:
            await ws.send(json.dumps(frame))
        if close:
            await ws.close(1011, "gone")

    fake_ws.on_chat = on_chat


def _sent(fake_ws) -> list[dict]:
    return [f for c in fake_ws.conns for f in c["frames"] if f["type"] not in ("session_ready", "resume")]


def _chats(fake_ws) -> list[dict]:
    return [f for f in _sent(fake_ws) if f["type"] == "chat"]


# --- one message, only the answer ----------------------------------------------------------


def test_ask_prints_only_the_answer(ask, fake_ws) -> None:
    tool = {"type": "tool_start", "toolName": "web_search", "description": "look"}
    _answer(fake_ws, _TOKENS[0], tool, _TOKENS[1], _DONE)
    code, out, err = ask("What is new?")
    assert code == Exit.OK, err
    assert out == "hi there\n"
    assert "mode: autonomous (account default)" in err
    assert "/coco?session=N1" in err
    assert "> web_search: look" in err
    assert [(f["message"], f.get("startNew")) for f in _chats(fake_ws)] == [("What is new?", True)]


def test_an_answer_that_is_not_streamed_comes_from_the_end_frame(ask, fake_ws) -> None:
    _answer(fake_ws, _DONE)
    assert ask("hello")[:2] == (Exit.OK, "hi there\n")


def test_the_question_can_come_on_stdin_as_one_message(ask, fake_ws) -> None:
    _answer(fake_ws, *_TOKENS, _DONE)
    code, out, _err = ask(stdin="first line\nsecond line\n")
    assert (code, out) == (Exit.OK, "hi there\n")
    assert [f["message"] for f in _chats(fake_ws)] == ["first line\nsecond line"]


def test_an_argument_wins_over_stdin(ask, fake_ws) -> None:
    _answer(fake_ws, _DONE)
    assert ask("from the argument", stdin="from stdin\n")[0] == Exit.OK
    assert [f["message"] for f in _chats(fake_ws)] == ["from the argument"]


@pytest.mark.parametrize(
    "argv,stdin,tty", [((), "", False), ((), " \n\n", False), (("  ",), "", False), ((), "", True)],
    ids=["empty-stdin", "blank-stdin", "blank-argument", "no-question-on-a-terminal"],
)
def test_no_question_sends_nothing(ask, fake_ws, argv, stdin, tty) -> None:
    code, out, err = ask(*argv, stdin=stdin, tty=tty)
    assert code == Exit.USAGE
    assert out == ""
    assert "question" in err
    assert fake_ws.conns == []


def test_server_text_is_cleaned_and_redacted(ask, fake_ws) -> None:
    secret = "coco_cli_abcdef123456"
    _answer(fake_ws, {"type": "token", "content": f"\x1b[31mkey {secret}\x07"}, _DONE)
    _code, out, err = ask("hello")
    assert secret not in out + err
    assert "\x1b" not in out and "\x07" not in out
    _answer(fake_ws, {**_DONE, "message": f"\x1b[2Jkey {secret}"})
    _code, out, err = ask("hello", "--json")
    assert secret not in out + err
    answer = json.loads(out)["answer"]
    assert "\x1b" not in answer and answer.endswith("key ***")


# --- --json --------------------------------------------------------------------------------


def test_json_has_the_answer_the_chat_and_the_files(ask, fake_ws) -> None:
    made = {"fileId": "F7", "displayName": "leads.csv", "kind": "csv", "sizeBytes": 20}
    _answer(fake_ws, *_TOKENS, {"type": "artifact_ready", "conversationId": "N1", "file": made}, _DONE)
    code, out, err = ask("make a list", "--json")
    assert code == Exit.OK, err
    assert json.loads(out) == {
        "answer": "hi there",
        "conversationId": "N1",
        "files": [{**made, "name": "leads.csv"}],
        "status": "complete",
    }


@pytest.mark.parametrize(
    "end,code,status",
    [({"type": "error", "message": "model overloaded"}, Exit.BACKEND, "error"),
     ({"type": "cancelled"}, Exit.STOPPED, "stopped"),
     (None, Exit.STOPPED, "stopped")],
    ids=["error", "stopped", "connection-lost"],
)
def test_json_says_how_a_failed_answer_ended(ask, fake_ws, end, code, status) -> None:
    _answer(fake_ws, {"type": "token", "content": "half"}, *([end] if end else []), close=end is None)
    shown, out, _err = ask("hello", "--json")
    assert shown == code
    assert json.loads(out) == {"answer": "half", "conversationId": None, "files": [], "status": status}


def test_json_after_a_protocol_error_keeps_its_exit_code(ask, fake_ws) -> None:
    async def on_chat(ws, _frame: dict) -> None:
        await ws.send(json.dumps({"type": "token", "content": "half"}))
        await ws.send("{not json")

    fake_ws.on_chat = on_chat
    code, out, _err = ask("hello", "--json")
    assert code == Exit.PROTOCOL
    assert json.loads(out) == {"answer": "half", "conversationId": None, "files": [], "status": "error"}


def test_no_json_when_no_message_was_sent(ask, backend) -> None:  # noqa: F811
    assert ask("hello", "--conversation", "nope", "--json")[:2] == (Exit.BACKEND, "")


# --- --conversation, --mode, --attach ------------------------------------------------------


def test_conversation_mode_and_attach_go_with_the_message(ask, backend, fake_api, tmp_path) -> None:  # noqa: F811
    _wire(fake_api)
    path = tmp_path / "leads.csv"
    path.write_bytes(b"email\na@example.com\n")
    code, out, err = ask("go on", "--conversation", "A", "--mode", "safe", "--attach", str(path))
    assert (code, out) == (Exit.OK, "ok\n"), err
    frame = backend.frames[0]
    assert frame["conversationId"] == "A" and "startNew" not in frame
    assert frame["autonomyMode"] == "safe"
    assert [item["fileId"] for item in frame["attachments"]] == ["F1"]
    assert backend.ran == [("A", "safe")]


def test_the_global_conversation_option_works_too(ask, backend) -> None:  # noqa: F811
    assert ask("go on", before=("--conversation", "A"))[0] == Exit.OK
    assert backend.ran == [("A", "autonomous")]


@pytest.mark.parametrize("mode", ["safe", "ask", "autonomous"])
def test_a_new_chat_runs_in_the_chosen_mode(ask, backend, mode) -> None:  # noqa: F811
    backend.account = "ask" if mode == "autonomous" else "autonomous"
    code, _out, err = ask("hello", "--mode", mode)
    assert code == Exit.OK
    assert backend.frames[0]["startNew"] is True
    assert backend.frames[0]["autonomyMode"] == mode
    assert backend.ran == [("N1", mode)]
    assert f"mode: {mode} (chosen in this session)" in err


def test_a_mode_that_cannot_be_saved_sends_nothing(ask, backend, fake_api) -> None:  # noqa: F811
    backend.saved["A"] = "ask"
    read = backend.autonomy
    fake_api.handlers["/api/conversations/A/autonomy"] = lambda req: (
        (500, {}) if req["method"] == "PUT" else read(req)
    )
    code, out, err = ask("hello", "--conversation", "A", "--mode", "autonomous")
    assert code == Exit.BACKEND
    assert (out, backend.frames) == ("", [])
    assert "could not save the mode" in err


@pytest.mark.parametrize("failure,code", [("auth", Exit.AUTH), ("server", Exit.BACKEND), ("timeout", Exit.TIMEOUT)])
def test_a_mode_save_failure_keeps_its_exit_code(
    ask, backend, fake_api, monkeypatch, failure, code  # noqa: F811
) -> None:
    from coco import repl as repl_mod

    monkeypatch.setattr(repl_mod, "_LOAD_TIMEOUT", 0.3)
    backend.saved["A"] = "ask"
    read = backend.autonomy
    answers = {"auth": (401, {"detail": "invalid token"}), "server": (500, {}), "timeout": None}

    def put(req: dict) -> tuple[int, dict]:
        if req["method"] != "PUT":
            return read(req)
        if answers[failure] is None:
            time.sleep(1)
            return 200, {}
        return answers[failure]

    fake_api.handlers["/api/conversations/A/autonomy"] = put
    shown, out, err = ask("hello", "--conversation", "A", "--mode", "autonomous")
    assert shown == code, err
    assert (out, backend.frames) == ("", [])
    assert "No message was sent." in err


def test_a_file_that_cannot_be_attached_sends_nothing(ask, backend, fake_api, tmp_path) -> None:  # noqa: F811
    _wire(fake_api)
    good = tmp_path / "good.csv"
    good.write_bytes(b"a\n1\n")
    code, out, err = ask("hello", "--attach", str(good), "--attach", str(tmp_path / "missing.csv"))
    assert code == Exit.CONFIG
    assert (out, backend.frames) == ("", [])
    assert "cannot attach" in err
    assert not [r for r in fake_api.requests if r["path"].startswith("/api/files")]  # checked before uploads


def test_a_path_from_the_shell_is_attached_as_it_is(ask, backend, fake_api, tmp_path) -> None:  # noqa: F811
    _wire(fake_api)
    path = tmp_path / "leads\\2026.csv"  # the shell already read the quotes: this backslash is part of the name
    path.write_bytes(b"a\n1\n")
    code, _out, err = ask("hello", "--attach", str(path))
    assert code == Exit.OK, err
    uploads = [r for r in fake_api.requests if r["path"] == "/api/files/uploads"]
    assert [r["body"]["filename"] for r in uploads] == ["leads\\2026.csv"]


@pytest.mark.parametrize("status,code", [(401, Exit.AUTH), (500, Exit.BACKEND)])
def test_an_upload_that_fails_on_the_server_keeps_its_exit_code(
    ask, backend, fake_api, tmp_path, status, code  # noqa: F811
) -> None:
    _wire(fake_api, fail_upload=status)
    path = tmp_path / "leads.csv"
    path.write_bytes(b"a\n1\n")
    shown, out, err = ask("hello", "--attach", str(path))
    assert shown == code
    assert (out, backend.frames) == ("", [])
    assert "cannot attach" in err


def test_an_unknown_conversation_sends_nothing(ask, backend) -> None:  # noqa: F811
    code, out, err = ask("hello", "--conversation", "nope")
    assert code == Exit.BACKEND
    assert (out, backend.frames) == ("", [])
    assert "no such chat" in err


@pytest.mark.parametrize("argv", [["--mode", "turbo"], ["--bogus"]])
def test_a_wrong_option_is_a_usage_error(ask, fake_ws, argv) -> None:
    with pytest.raises(SystemExit) as stop:
        ask("hello", *argv)
    assert stop.value.code == Exit.USAGE
    assert fake_ws.conns == []


# --- how it ended ----------------------------------------------------------------------------


def test_an_error_of_coco_is_not_exit_0(ask, fake_ws) -> None:
    _answer(fake_ws, {"type": "error", "message": "model overloaded", "code": "busy"})
    code, out, err = ask("hello")
    assert code == Exit.BACKEND
    assert out == ""
    assert "error: model overloaded (busy)" in err


def test_a_stop_in_the_web_app_is_not_exit_0(ask, fake_ws) -> None:
    _answer(fake_ws, {"type": "token", "content": "half"}, {"type": "cancelled"})
    code, out, err = ask("hello")
    assert code == Exit.STOPPED
    assert out == "half\n"
    assert "cancelled" in err


def test_a_lost_connection_in_the_answer_is_not_exit_0(ask, fake_ws) -> None:
    _answer(fake_ws, {"type": "token", "content": "half"}, close=True)
    code, out, _err = ask("hello")
    assert code == Exit.STOPPED
    assert out == "half\n"


@pytest.mark.parametrize("tty", [False, True], ids=["pipe", "terminal"])
def test_a_write_card_is_refused_and_never_approved(ask, fake_ws, tty) -> None:
    async def on_frame(ws, frame: dict) -> None:
        if frame["type"] == "approval_response":
            await ws.send(json.dumps({**_DONE, "message": "I did not write the note."}))

    _answer(fake_ws, _WRITE)
    fake_ws.on_frame = on_frame
    code, out, err = ask("write a note", stdin="y\ny\n", tty=tty)
    assert code == Exit.REFUSED
    assert [f for f in _sent(fake_ws) if f["type"] != "chat"] == [
        {"type": "approval_response", "taskId": "T1", "approved": False}
    ]
    assert out == "I did not write the note.\n"
    assert "rejected" in err and "/coco" in err


@pytest.mark.parametrize("card", [_QUESTION, {"type": "scrape_confirm", "cardId": "S1", "url": "https://x.example"}])
def test_a_question_for_a_person_stops_the_answer(ask, fake_ws, card) -> None:
    async def on_cancel(ws, _frame: dict) -> None:
        await ws.send(json.dumps({"type": "cancelled"}))

    _answer(fake_ws, card)
    fake_ws.on_cancel = on_cancel
    code, out, err = ask("hello", stdin="1\n", tty=True)
    assert code == Exit.REFUSED
    assert [f["type"] for f in _sent(fake_ws)] == ["chat", "cancel"]
    assert out == ""
    assert "open in web" in err


# --- exit codes and help ---------------------------------------------------------------------


def test_not_signed_in_and_a_wrong_option_have_different_codes(cfg_home, capsys) -> None:
    assert main(["ask", "hello", "--app", "https://app.example"]) == Exit.AUTH
    assert "not signed in" in capsys.readouterr().err
    with pytest.raises(SystemExit) as stop:
        main(["whoami", "--bogus"])
    assert stop.value.code == Exit.USAGE != Exit.AUTH


def test_the_readme_lists_every_exit_code() -> None:
    section = _README.read_text().split("## Exit codes", 1)[1].split("\n## ", 1)[0]
    for code in [*Exit, 130]:
        assert re.search(rf"^\| `{int(code)}` \|", section, re.MULTILINE), code


def test_ask_help_names_stdin_json_and_the_exit_codes(capsys) -> None:
    with pytest.raises(SystemExit):
        main(["ask", "--help"])
    text = " ".join(capsys.readouterr().out.split())
    for word in ("stdin", "--json", "--conversation", "--mode", "--attach", "exit code"):
        assert word in text, word


# --- the real process in a pipe ---------------------------------------------------------------


def _coco(one_origin, *argv: str, **kwargs):  # noqa: F811
    env = {**os.environ, "COCO_APP_URL": one_origin, "PYTHONDONTWRITEBYTECODE": "1"}
    return subprocess.run(
        [sys.executable, "-m", "coco", *argv], env=env, capture_output=True, text=True, timeout=30,
        check=False, **kwargs,
    )


def test_a_piped_chat_has_no_prompt_on_stdout(fake_ws, fake_api, one_origin, cfg_home) -> None:  # noqa: F811
    save(one_origin, {"refreshToken": "coco_cli_RT"})
    done = _coco(one_origin, input="hello\nagain\n")
    assert done.returncode == 0, done.stderr
    assert "> " not in done.stdout
    assert done.stdout.startswith("hi there\n")
    assert len(_chats(fake_ws)) == 2


def test_ask_in_a_pipe(fake_ws, fake_api, one_origin, cfg_home) -> None:  # noqa: F811
    save(one_origin, {"refreshToken": "coco_cli_RT"})
    done = _coco(one_origin, "ask", input="hello\n")
    assert done.returncode == 0, done.stderr
    assert done.stdout == "hi there\n"


@pytest.mark.parametrize("wait", ["connect", "mode-lookup"])
def test_ctrl_c_before_the_message_sends_nothing(fake_ws, fake_api, one_origin, cfg_home, wait) -> None:  # noqa: F811
    import asyncio
    import base64
    import threading

    waiting, late = threading.Event(), threading.Event()
    payload = base64.urlsafe_b64encode(b'{"sub": "u-1"}').decode().rstrip("=")
    fake_api.handlers["/api/auth/cli/refresh"] = lambda _req: (200, {"token": f"h.{payload}.s", "expiresIn": 900})
    fake_api.handlers["/api/settings/u-1"] = lambda _req: (200, {"autonomyMode": "ask"})
    if wait == "connect":
        async def on_session(_ws, _frame: dict) -> None:
            waiting.set()
            await asyncio.sleep(15)

        fake_ws.on_session = on_session
    else:
        def slow(_req: dict) -> tuple[int, dict]:
            waiting.set()
            late.wait(15)
            return 200, {"autonomyMode": "ask"}

        fake_api.handlers["/api/settings/u-1"] = slow
    save(one_origin, {"refreshToken": "coco_cli_RT"})
    env = {**os.environ, "COCO_APP_URL": one_origin, "PYTHONDONTWRITEBYTECODE": "1"}
    child = subprocess.Popen(
        [sys.executable, "-m", "coco", "ask", "hello"], env=env, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        assert waiting.wait(15)
        time.sleep(0.2)
        child.send_signal(signal.SIGINT)
        out, err = child.communicate(timeout=20)
    finally:
        late.set()
        if child.poll() is None:
            child.kill()
            child.communicate()
    assert child.returncode == 130, err
    assert out == ""
    assert _chats(fake_ws) == []
    assert "No message was sent." in err
    assert "Traceback" not in err


@pytest.mark.parametrize("refused", [False, True], ids=["answer", "after-a-refused-card"])
def test_ctrl_c_stops_the_answer_with_130(fake_ws, fake_api, one_origin, cfg_home, refused) -> None:  # noqa: F811
    async def on_cancel(ws, _frame: dict) -> None:
        await ws.send(json.dumps({"type": "cancelled"}))

    async def on_frame(ws, frame: dict) -> None:
        if frame["type"] == "approval_response":
            await ws.send(json.dumps({"type": "token", "content": "half"}))

    _answer(fake_ws, _WRITE if refused else {"type": "token", "content": "half"})
    fake_ws.on_frame = on_frame
    fake_ws.on_cancel = on_cancel
    save(one_origin, {"refreshToken": "coco_cli_RT"})
    env = {**os.environ, "COCO_APP_URL": one_origin, "PYTHONDONTWRITEBYTECODE": "1"}
    child = subprocess.Popen(
        [sys.executable, "-m", "coco", "ask", "hello"], env=env, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        deadline = time.monotonic() + 15
        while not _chats(fake_ws) or (refused and len(_sent(fake_ws)) < 2):
            assert time.monotonic() < deadline, "the question was never sent"
            time.sleep(0.05)
        time.sleep(0.3)
        child.send_signal(signal.SIGINT)
        out, err = child.communicate(timeout=15)
    finally:
        if child.poll() is None:
            child.kill()
            child.communicate()
    assert child.returncode == 130, err
    assert out == "half\n"
    assert "cancel" in [f["type"] for f in _sent(fake_ws)]
    assert "Traceback" not in err


def test_a_secret_split_over_two_chunks_is_redacted(ask, fake_ws) -> None:
    tokens = ["key coco_cli_", "SECRET123 end\nnext coco_", "cli_TAIL"]
    _answer(fake_ws, *({"type": "token", "content": token} for token in tokens), _DONE)
    code, out, err = ask("hello")
    assert code == Exit.OK, err
    assert "SECRET123" not in out + err and "TAIL" not in out + err
    assert out == "key *** end\nnext ***\n"


def test_an_answer_that_stops_mid_line_shows_its_rest_redacted(ask, fake_ws) -> None:
    tokens = ["partial coco_", "cli_TAIL"]
    _answer(fake_ws, *({"type": "token", "content": token} for token in tokens), {"type": "error", "message": "boom"})
    _code, out, err = ask("hello")
    assert "TAIL" not in out + err
    assert out == "partial ***\n"


def test_the_open_answer_line_comes_before_a_later_error(ask, fake_ws, monkeypatch) -> None:
    both = io.StringIO()  # stdout and stderr in one stream, as on a terminal
    _answer(fake_ws, {"type": "token", "content": "half a line"}, {"type": "error", "message": "boom"})
    monkeypatch.setattr(sys, "stdout", both)
    monkeypatch.setattr(sys, "stderr", both)
    ask("hello")
    shown = both.getvalue()
    assert shown.index("half a line") < shown.index("error: boom")

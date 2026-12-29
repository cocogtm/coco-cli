"""COC-2375: local help, no paid turn for a wrong command, the start line, and the small outputs."""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from test_line_editing import _ENTER, _Terminal, terminal  # noqa: F401 - a fixture
from test_mode import backend, chat  # noqa: F401 - fixtures
from test_pty import one_origin  # noqa: F401 - a fixture

from coco import slash
from coco.__main__ import main
from coco.config import Exit
from coco.creds import save

_COMMANDS = (
    "/help", "/new", "/chats", "/open", "/mode", "/model", "/attach", "/download", "/review", "/credits",
    "/retry", "/stop-run", "/quit",
)
_COCO_WORDS = ("/strategy", "/research", "/clear")  # SLASH_COMMANDS in ChatInput.tsx
_START = "mode: autonomous (account default) | type /help"


def _sent(backend) -> list[str]:  # noqa: F811
    return [frame["message"] for frame in backend.frames]


# --- /help -------------------------------------------------------------------------------


def test_help_is_printed_without_a_request(chat, backend, fake_ws, fake_api, capsys) -> None:  # noqa: F811
    counts: list[int] = []

    def count() -> None:
        counts.append(len(fake_api.requests) + sum(len(c["frames"]) for c in fake_ws.conns))

    shown: list[str] = []
    assert chat(
        lambda: capsys.readouterr(), count, "/help", count,
        lambda: shown.append(capsys.readouterr().out), interactive=False,
    ) == Exit.OK
    assert counts[0] == counts[1]
    assert _sent(backend) == []
    for word in (*_COMMANDS, *_COCO_WORDS):
        assert re.search(rf"^  {word}\b.*  \S", shown[0], re.MULTILINE), word
    for key in ("Alt+Enter", "Ctrl-C", "Ctrl-D"):
        assert key in shown[0]
    assert "/Users/me/file.csv" in shown[0]  # the rule, with its example


@pytest.mark.parametrize("columns", [160, 120, 80, 60, 40])
def test_help_wraps_between_words(terminal, columns) -> None:  # noqa: F811
    terminal.resize(columns)
    terminal.settle(0.7)
    start = len(terminal.output)
    terminal.type("/help", _ENTER)
    terminal.wait_after(start, b"/api/v1")
    terminal.settle()
    text = terminal.output[start:].decode().replace("\r\n", "\n")
    shown = re.search(r"Chat commands.*before\s+it\.", text, re.DOTALL)[0]
    assert max(map(len, shown.split("\n"))) <= columns
    assert shown.split() == slash.help_text().split()  # no word is cut


# --- the rule: what is a command, and what goes to Coco ----------------------------------


@pytest.mark.parametrize("interactive", [True, False], ids=["terminal", "piped"])
@pytest.mark.parametrize(
    "line,hint",
    [
        ("/moed ask", "/mode"), ("/hlep", "/help"), ("/atach a.csv", "/attach"), ("/stop", "/stop-run"),
        ("/Research Acme", "/research"), ("/zzzz", "/help"), ("/", "/help"), ("/ what", "/help"),
        ("/moed\nask", "/mode"),
    ],
)
def test_an_unknown_command_is_not_sent(chat, backend, capsys, line, hint, interactive) -> None:  # noqa: F811
    assert chat(line, interactive=interactive) == Exit.OK
    assert _sent(backend) == []
    shown = [x for x in capsys.readouterr().err.splitlines() if not x.startswith("mode: ")]
    assert len(shown) == 1
    assert "Nothing was sent." in shown[0]
    assert re.search(rf"{hint}(?![\w-])", shown[0].split(". ", 1)[1])


@pytest.mark.parametrize("interactive", [True, False], ids=["terminal", "piped"])
@pytest.mark.parametrize(
    "line",
    [
        "/strategy", "/research Acme Inc", "/clear", "/strategy\nfor Acme",
        "/Users/me/file.csv please read", "/api/v1 gives 500", "/tmp/", "//server/share is slow",
        "what does /moed do?", "and/or",
    ],
)
def test_words_for_coco_and_paths_are_sent(chat, backend, line, interactive) -> None:  # noqa: F811
    assert chat(line, interactive=interactive) == Exit.OK
    assert _sent(backend) == [line]


@pytest.mark.parametrize("command", ["/new", "/chats", "/review", "/stop-run", "/quit"])
def test_text_after_a_command_without_arguments_is_not_lost_or_sent(
    chat, backend, capsys, command  # noqa: F811
) -> None:
    assert chat(f"{command} hello", "next") == Exit.OK
    assert _sent(backend) == ["next"]  # /quit did not end the session either
    assert f"{command} takes no text after it. Nothing was sent." in capsys.readouterr().err


def test_piped_lines_follow_the_same_rule(fake_ws, fake_api, one_origin, cfg_home) -> None:  # noqa: F811
    save(one_origin, {"refreshToken": "coco_cli_RT"})
    done = subprocess.run(
        [sys.executable, "-m", "coco"],
        input="/help\n/moed ask\n/api/v1 gives 500\n",
        env={**os.environ, "COCO_APP_URL": one_origin},
        capture_output=True, text=True, timeout=30, check=False,
    )
    assert done.returncode == 0, done.stderr
    sent = [f["message"] for c in fake_ws.conns for f in c["frames"] if f["type"] == "chat"]
    assert sent == ["/api/v1 gives 500"]
    assert "Did you mean /mode?" in done.stderr


@pytest.mark.parametrize("line", [*slash.COMMANDS, "/quit now", "/chats now"])
def test_a_command_at_a_question_is_never_the_answer(drive, line) -> None:
    card = {"type": "text_question", "cardId": "T1", "question": {"id": "q", "prompt": "Why?"}}
    _c, frames, _p, _s = drive([card], [line])
    assert "text_response" not in [f["type"] for f in frames]


# --- the start line ----------------------------------------------------------------------


def _settings(fake_api, **fields) -> None:
    fake_api.handlers["/api/settings/u-1"] = lambda _req: (200, {"autonomyMode": "autonomous", **fields})


def test_start_says_company_mode_and_help_once(chat, backend, fake_api, capsys) -> None:  # noqa: F811
    _settings(fake_api, companyName="Acme Inc")
    chat("/mode")
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == f"company: Acme Inc | {_START}"
    assert [x for x in lines if "mode: " in x][1:] == ["mode: autonomous (account default)"]
    assert "type /help" not in "\n".join(lines[1:])


def test_the_start_line_asks_only_for_the_settings_and_the_workspaces(chat, backend, fake_api) -> None:  # noqa: F811
    _settings(fake_api, companyName="Acme Inc")
    before: list[list[str]] = []
    chat(lambda: before.append([r["path"] for r in fake_api.requests]))
    beside = ("/pending", "/api/credits/")  # the review count and the balance run beside the prompt
    setup = "/api/users/u-1/status"  # the onboarding check, before the connect, as the web app at the start
    own = [p for p in before[0] if not any(part in p for part in beside) and p != setup]
    assert sorted(own) == ["/api/auth/cli/refresh", "/api/settings/u-1", "/api/workspaces"]


@pytest.mark.parametrize("name", [None, "", "  ", 7, ["x"]])
def test_start_without_a_company_name(chat, backend, fake_api, capsys, name) -> None:  # noqa: F811
    _settings(fake_api, companyName=name)
    chat()
    assert capsys.readouterr().out.splitlines()[0] == _START


def test_the_company_name_is_one_clean_short_line(chat, backend, fake_api, capsys) -> None:  # noqa: F811
    _settings(fake_api, companyName="A\x1b[31m\nmode: safe coco_cli_secret " + "x" * 500)
    chat()
    first = capsys.readouterr().out.splitlines()[0]
    assert first.endswith(_START)
    assert "\x1b" not in first and "coco_cli_secret" not in first
    assert len(first) < 150


def test_a_script_gets_only_the_mode_on_stderr(chat, backend, fake_api, capsys) -> None:  # noqa: F811
    _settings(fake_api, companyName="Acme Inc")
    chat(interactive=False)
    shown = capsys.readouterr()
    assert shown.out == ""
    assert shown.err == "mode: autonomous (account default)\n"


def test_the_first_screen_on_a_real_terminal(fake_ws, fake_api, one_origin, cfg_home) -> None:  # noqa: F811
    save(one_origin, {"refreshToken": "coco_cli_RT"})
    terminal = _Terminal(one_origin)  # noqa: F811
    try:
        terminal.wait_for(b"| type /help")
        terminal.wait_for(b"> ")
        start = len(terminal.output)
        terminal.type("/help", _ENTER)
        terminal.wait_after(start, b"/stop-run")
        terminal.settle()
        terminal.type("/quit", _ENTER)
        assert terminal.finish() == 0
    finally:
        os.close(terminal.fd)
    assert terminal.output.count(b"mode: ") == 1
    assert [f for c in fake_ws.conns for f in c["frames"] if f["type"] == "chat"] == []


# --- coco --help -------------------------------------------------------------------------


def _parsers(parser: argparse.ArgumentParser, name: str = "coco"):
    yield name, parser
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for word, child in action.choices.items():
                yield from _parsers(child, f"{name} {word}")


def test_every_command_and_option_has_a_help_text() -> None:
    from coco.__main__ import build_parser

    missing = []
    for name, parser in _parsers(build_parser()):
        if not parser.description:
            missing.append(name)
        for action in parser._actions:
            if isinstance(action, argparse._SubParsersAction):
                texts = {a.dest: a.help for a in action._choices_actions}
                missing += [f"{name} {word} (list)" for word in action.choices if not texts.get(word)]
            elif not action.help or action.help == argparse.SUPPRESS:
                missing.append(f"{name}: {action.option_strings or action.dest}")
        parser.format_help()  # a lone % in a text breaks here
    assert missing == []


def test_help_explains_each_command(capsys) -> None:
    with pytest.raises(SystemExit) as stop:
        main(["--help"])
    assert stop.value.code == 0
    text = capsys.readouterr().out
    for word in (
        "login", "logout", "whoami", "open", "strategies", "tasks", "pending", "chats", "files",
        "credits",
    ):
        assert re.search(rf"^ +{word} +[A-Z]", text, re.MULTILINE), word
    assert "/help" in text


# --- small outputs -----------------------------------------------------------------------


def test_attach_without_a_file_says_how_to_use_it(chat, backend, capsys) -> None:  # noqa: F811
    chat("/attach")
    assert "usage: /attach <file.csv>" in capsys.readouterr().out
    assert _sent(backend) == []


_LISTS = [
    (["strategies", "list"], "/api/strategies", [], "no strategies found"),
    (["tasks", "list"], "/api/tasks", {"tasks": []}, "no tasks found"),
    (["chats", "list"], "/api/conversations", {"conversations": []}, "no chats found"),
    (["chats", "show", "C9"], "/api/sessions/C9/messages", {"messages": []},
     "no messages in this chat yet"),
]


@pytest.mark.parametrize("argv,path,payload,line", _LISTS, ids=[" ".join(x[0]) for x in _LISTS])
def test_an_empty_list_prints_one_line_on_a_terminal(
    fake_api, cfg_home, capsys, monkeypatch, argv, path, payload, line
) -> None:
    save(fake_api.url, {"refreshToken": "coco_cli_RT"})
    fake_api.handlers[path] = lambda _req: (200, payload)
    argv = [*argv, "--app", fake_api.url]
    assert main(argv) == Exit.OK
    assert capsys.readouterr().out == ""  # a script that counts lines still sees none
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
    assert main(argv) == Exit.OK
    assert capsys.readouterr().out == line + "\n"
    assert main([*argv, "--json"]) == Exit.OK
    assert json.loads(capsys.readouterr().out) == payload


# --- coco open, coco whoami --json -------------------------------------------------------

_MENU = (  # Layout.tsx: the rail and its second list, without the staff page /admin
    "coco", "tasks", "runs", "chats", "strategies", "dashboard", "assets", "insights", "integrations",
    "marketplace", "members", "relationships", "notifications", "account",
)


@pytest.mark.parametrize("page", _MENU)
def test_open_knows_each_page_of_the_web_menu(page, capsys, monkeypatch) -> None:
    opened: list[str] = []
    monkeypatch.setattr("coco.openpage.open_page.__defaults__", (opened.append,))
    assert main(["open", page, "--app", "https://app.example"]) == Exit.OK
    assert opened == [f"https://app.example/{page}"]


@pytest.mark.parametrize("page", ["rnus", "https://evil.example", ""])
def test_an_unknown_page_lists_the_pages(page, capsys) -> None:
    assert main(["open", page, "--app", "https://app.example"]) == Exit.CONFIG
    shown = capsys.readouterr()
    assert shown.out == ""
    for name in _MENU:
        assert re.search(rf"\b{name}\b", shown.err), name


def _whoami(fake_api, settings: tuple[int, dict]) -> None:
    payload = base64.urlsafe_b64encode(json.dumps({"sub": "u-1", "org_id": "o-1"}).encode())
    token = f"h.{payload.decode().rstrip('=')}.s"
    fake_api.handlers["/api/auth/cli/refresh"] = lambda _req: (200, {"token": token, "expiresIn": 900})
    fake_api.handlers["/api/settings/u-1"] = lambda _req: settings
    save(fake_api.url, {"refreshToken": "coco_cli_RT"})


def test_whoami_json(fake_api, cfg_home, capsys) -> None:
    _whoami(fake_api, (200, {"name": "Ada", "email": "ada@example.com", "companyName": "Acme"}))
    assert main(["whoami", "--json", "--app", fake_api.url]) == Exit.OK
    assert json.loads(capsys.readouterr().out) == {
        "app": fake_api.url, "name": "Ada", "email": "ada@example.com", "company": "Acme",
        "sub": "u-1", "org_id": "o-1",
    }


def test_whoami_json_without_a_profile_or_a_login(fake_api, cfg_home, capsys) -> None:
    assert main(["whoami", "--json", "--app", fake_api.url]) == Exit.AUTH
    assert capsys.readouterr().out == ""
    _whoami(fake_api, (500, {}))
    assert main(["whoami", "--json", "--app", fake_api.url]) == Exit.OK
    assert json.loads(capsys.readouterr().out) == {"app": fake_api.url, "sub": "u-1", "org_id": "o-1"}


@pytest.mark.skipif(not os.environ.get("COCO_WEB_REPO"), reason="needs the web code")
def test_the_words_for_coco_are_those_of_the_web_app() -> None:
    source = Path(os.environ["COCO_WEB_REPO"]) / "cocoai-interface-main/src/components/ChatInput.tsx"
    assert tuple(re.findall(r"cmd: '(/[\w-]+)'", source.read_text())) == _COCO_WORDS



def test_readme_names_the_mac_setting_for_option_enter() -> None:
    from pathlib import Path

    text = (Path(__file__).parent.parent / "README.md").read_text(encoding="utf-8")
    assert "Use Option as Meta key" in text and "Terminal.app" in text
    assert "Esc+" in text and "iTerm2" in text
    assert "`\\` then Enter always works" in text

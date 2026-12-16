"""COC-2378: Coco's markdown answer is formatted on a terminal and stays plain everywhere else."""

from __future__ import annotations

import io
import json
import re
import sys
import unicodedata

import pytest
from test_ask import _answer, ask  # noqa: F401 - a fixture
from test_mode import backend  # noqa: F401 - a fixture
from test_pty import one_origin  # noqa: F401 - a fixture

from coco import output
from coco.authapi import AccessToken
from coco.config import Exit
from coco.creds import save
from coco.repl import Repl

_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_WIDTH = 60

_PARAGRAPH = (
    "Coco checked the configuration of every connected account and found that the "
    "pipeline sync for the outbound sequence stopped after the last credential rotation."
)
_ANSWER = (
    "# Weekly report\n"
    "\n"
    f"{_PARAGRAPH}\n"
    "\n"
    "Status is **blocked** and the fix is `coco open integrations`.\n"
    "\n"
    "- first item\n"
    "1. numbered item\n"
    "\n"
    "```\n"
    "SELECT * FROM leads;\n"
    "```\n"
    "\n"
    "| Company | Contact person | Stage of the deal | Next step for us | Owner |\n"
    "|---|---|---|---|---|\n"
    "| Acme Corporation | Jane Example | Negotiation | Send the revised proposal | Tomi |\n"
    "| Beta Industries | John Sample | Discovery | Book a second call | Ana |\n"
    "\n"
    "Done.\n"
)


class _Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


def _visible(text: str) -> str:
    return _ANSI.sub("", text)


def _cells(line: str) -> int:
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in _visible(line))


@pytest.fixture
def terminal(monkeypatch):
    """Call it in the test (pytest puts its own stdout back after the fixtures): one 60-column screen."""
    monkeypatch.setattr(output, "columns", lambda: _WIDTH)
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")

    def on() -> _Terminal:
        screen = _Terminal()
        monkeypatch.setattr(sys, "stdout", screen)
        monkeypatch.setattr(sys, "stderr", screen)
        return screen

    return on


def _chat(fake_ws, fake_api, chunks: list[str]) -> None:
    """One REPL turn; the server streams `chunks` as tokens."""
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})

    async def on_chat(ws, _frame: dict) -> None:
        for chunk in chunks:
            await ws.send(json.dumps({"type": "token", "content": chunk}))
        await ws.send(json.dumps({"type": "complete", "conversationId": "C1", "message": "".join(chunks)}))

    fake_ws.on_chat = on_chat
    lines = iter(["hello", "/quit"])
    code = Repl(
        fake_ws.url, read_line=lambda _p: next(lines), access=AccessToken(fake_api.url, "coco_cli_RT"),
        interactive=False,
    ).run()
    assert code == 0


def _split(text: str, size: int = 7) -> list[str]:
    """Tokens that cut words and lines at odd places, like a real stream."""
    return [text[i:i + size] for i in range(0, len(text), size)]


# --- the chat on a 60-column terminal -------------------------------------------------------


def test_a_terminal_answer_wraps_between_words_and_formats_markdown(fake_ws, fake_api, cfg_home, terminal) -> None:
    screen = terminal()
    _chat(fake_ws, fake_api, _split(_ANSWER))
    screen = screen.getvalue()
    shown = _visible(screen)
    for line in shown.splitlines():
        assert _cells(line) <= _WIDTH, line
    words = " ".join(shown.split())
    assert _PARAGRAPH in words  # no word was cut at the edge
    assert "**" not in shown and "# Weekly" not in shown and "```" not in shown and "`coco" not in shown
    assert "\x1b[1m" in screen  # bold and the heading
    assert "• first item" in shown and "1. numbered item" in shown
    assert "SELECT * FROM leads;" in shown


def test_a_table_too_wide_for_the_terminal_prints_label_value_rows(fake_ws, fake_api, cfg_home, terminal) -> None:
    screen = terminal()
    _chat(fake_ws, fake_api, _split(_ANSWER))
    shown = _visible(screen.getvalue())
    assert "|" not in shown
    lines = [line.strip() for line in shown.splitlines()]
    for row in (
        "Company: Acme Corporation", "Contact person: Jane Example", "Stage of the deal: Negotiation",
        "Owner: Tomi", "Company: Beta Industries", "Next step for us: Book a second call",
    ):
        assert row in lines, shown


def test_a_table_that_fits_stays_a_table() -> None:
    from coco.markdown import Markdown

    shown = _visible(Markdown(lambda: _WIDTH).feed("| A | B |\n|---|---|\n| 1 | 22 |\nafter\n"))
    assert shown.splitlines()[:3] == ["A  B", "─  ──", "1  22"]
    assert shown.splitlines()[3] == "after"


def test_text_appears_per_finished_line_while_coco_writes() -> None:
    from coco.markdown import Markdown

    md = Markdown(lambda: _WIDTH)
    assert md.feed("first **line**\nsecond li") == "first \x1b[1mline\x1b[22m\n"
    assert md.feed("ne\n") == "second line\n"
    assert md.feed("| a | b |\n|---|---|\n| 1 | 2 |\n") == ""  # a table waits for its last row
    assert _visible(md.finish()) == "a  b\n─  ─\n1  2"


def test_a_tool_line_in_the_answer_keeps_the_order(terminal) -> None:
    screen = terminal()
    output.answer("Let me check", end="")
    output.notice("tool_start", "> web_search")
    output.answer(" done\n", end="")
    output.answer("", end="\n")
    shown = _visible(screen.getvalue())
    assert shown == "Let me check\n> web_search\ndone\n\n"


def test_server_text_is_cleaned_and_redacted_before_it_is_formatted(fake_ws, fake_api, cfg_home, terminal) -> None:
    screen = terminal()
    _chat(fake_ws, fake_api, ["key coco_cli_", "SECRET123 and \x1b[31mred **x**\n"])
    screen = screen.getvalue()
    assert "SECRET123" not in screen and "coco_cli_" not in screen
    assert "\x1b[31m" not in screen
    assert "key *** and [31mred \x1b[1mx\x1b[22m" in screen


# --- plain text everywhere else -------------------------------------------------------------


def test_piped_output_stays_the_raw_text(fake_ws, fake_api, cfg_home, capsys) -> None:
    _chat(fake_ws, fake_api, _split(_ANSWER))
    assert _ANSWER in capsys.readouterr().out


def test_no_color_stays_the_raw_text(fake_ws, fake_api, cfg_home, terminal, monkeypatch) -> None:
    screen = terminal()
    monkeypatch.setenv("NO_COLOR", "1")
    _chat(fake_ws, fake_api, _split(_ANSWER))
    screen = screen.getvalue()
    assert _ANSWER in screen and "\x1b[" not in screen


def test_a_dumb_terminal_stays_the_raw_text(fake_ws, fake_api, cfg_home, terminal, monkeypatch) -> None:
    screen = terminal()
    monkeypatch.setenv("TERM", "dumb")
    _chat(fake_ws, fake_api, _split(_ANSWER))
    assert _ANSWER in screen.getvalue()


def test_coco_ask_on_a_terminal_prints_the_answer_byte_for_byte(ask, fake_ws, monkeypatch) -> None:  # noqa: F811
    screen = _Terminal()
    monkeypatch.setattr(output, "columns", lambda: _WIDTH)
    monkeypatch.delenv("NO_COLOR", raising=False)
    tokens = [{"type": "token", "content": chunk} for chunk in _split(_ANSWER)]
    _answer(fake_ws, *tokens, {"type": "complete", "conversationId": "N1", "message": _ANSWER})
    monkeypatch.setattr(sys, "stdout", screen)
    code, _out, err = ask("report")
    assert code == Exit.OK, err
    assert screen.getvalue() == _ANSWER + "\n"  # the end of the answer adds its line break, as before


def test_coco_ask_json_keeps_the_raw_answer(ask, fake_ws, monkeypatch) -> None:  # noqa: F811
    tokens = [{"type": "token", "content": chunk} for chunk in _split(_ANSWER)]
    _answer(fake_ws, *tokens, {"type": "complete", "conversationId": "N1", "message": _ANSWER})
    code, out, err = ask("report", "--json")
    assert code == Exit.OK, err
    assert json.loads(out)["answer"] == _ANSWER


def test_markers_that_are_not_markdown_stay() -> None:
    from coco.markdown import Markdown

    shown = Markdown(lambda: _WIDTH).feed("token *** and snake_case_name and 2 * 3 * 4\n")
    assert shown == "token *** and snake_case_name and 2 * 3 * 4\n"


def test_wide_characters_count_two_columns() -> None:
    from coco.markdown import Markdown

    shown = Markdown(lambda: 20).feed("日本語 日本語 日本語 日本語\n")
    assert shown == "日本語 日本語 日本語\n日本語\n"
    assert all(_cells(line) <= 20 for line in shown.splitlines())


def test_a_tool_line_in_a_code_block_keeps_the_block(terminal) -> None:
    screen = terminal()
    output.answer("```python\ndef f():\n", end="")
    output.notice("tool_start", "> run_code")
    output.answer("    return 1\n```\nNormal **text**\n", end="")
    output.answer("", end="\n")
    shown = screen.getvalue()
    assert _visible(shown).splitlines()[:4] == ["  def f():", "> run_code", "      return 1", "Normal text"]
    assert "\x1b[1mtext\x1b[22m" in shown


def test_the_next_turn_starts_outside_a_code_block(terminal) -> None:
    screen = terminal()
    output.answer("```\nstopped code\n", end="")
    output.end_answer()
    output.answer("**new** answer\n", end="\n")
    assert "\x1b[1mnew\x1b[22m answer" in screen.getvalue()


def test_inline_code_keeps_its_spaces() -> None:
    from coco.markdown import Markdown

    shown = _visible(Markdown(lambda: 20).feed('Run `printf "a  b"` now and `x\ty` too\n'))
    assert 'printf "a  b"' in shown and "x\ty" in shown
    assert "\x00" not in shown and "\x01" not in shown


def test_an_indented_code_block_keeps_its_spaces() -> None:
    from coco.markdown import Markdown

    shown = _visible(Markdown(lambda: _WIDTH).feed('Code:\n\n    def f():\n        return "a  b"\n\nAfter\n'))
    assert shown.splitlines() == ["Code:", "", "  def f():", '      return "a  b"', "", "After"]


def test_an_indented_list_item_is_not_code() -> None:
    from coco.markdown import Markdown

    shown = _visible(Markdown(lambda: _WIDTH).feed("- top\n\n    - nested\n"))
    assert shown.splitlines() == ["• top", "", "    • nested"]


def test_a_heading_keeps_its_inline_code_and_bold() -> None:
    from coco.markdown import Markdown

    shown = Markdown(lambda: _WIDTH).feed("# Using `**kwargs` and **bold** here\n")
    assert "**kwargs" in shown and "Using" in shown
    assert shown.endswith("\x1b[1mbold\x1b[22m\x1b[1m here\x1b[22m\n")


def test_a_code_span_inside_bold_keeps_its_stars() -> None:
    from coco.markdown import Markdown

    shown = Markdown(lambda: _WIDTH).feed("**Calculate `2**3` now** and `a*b*c`\n")
    assert _visible(shown) == "Calculate 2**3 now and a*b*c\n"
    assert shown.startswith("\x1b[1mCalculate \x1b[36m2**3\x1b[39m now\x1b[22m")


def test_an_indented_fence_inside_code_is_code() -> None:
    from coco.markdown import Markdown

    shown = _visible(Markdown(lambda: _WIDTH).feed("```\n    ```\n    a  b\n```\nAfter **x**\n"))
    assert shown.splitlines() == ["      ```", "      a  b", "After x"]


def test_the_session_end_shows_a_waiting_answer_line(terminal, monkeypatch) -> None:
    monkeypatch.setattr("coco.herdr.release", lambda: None)
    screen = terminal()
    output.answer("last line without a break", end="")
    repl = Repl.__new__(Repl)
    repl._editor = None
    repl._finish_session = lambda code: code
    assert repl._finish(0) == 0
    assert _visible(screen.getvalue()) == "last line without a break\n"


# --- COC-2429: code spans next to longer backtick runs (CommonMark) ---------------------------


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("Type `` Use ``` to start `` now", "Use ``` to start"),
        ("A ``` `` ``` span", "``"),
        ("A `` foo ` bar `` span", "foo ` bar"),
        ("`foo``bar``", "bar"),
    ],
)
def test_a_code_span_closes_only_on_a_backtick_run_of_its_own_length(text: str, code: str) -> None:
    from coco.markdown import CODE, CODE_OFF, Markdown

    shown = Markdown(lambda: _WIDTH).feed(text + "\n")
    assert f"{CODE}{code}{CODE_OFF}" in shown
    assert shown.count(CODE) == 1


@pytest.mark.parametrize("text", ["a ```foo`` stays", "`foo stays", "a `` b ` c"])
def test_a_backtick_run_with_no_closing_run_of_its_length_stays_text(text: str) -> None:
    from coco.markdown import CODE, Markdown

    shown = Markdown(lambda: _WIDTH).feed(text + "\n")
    assert shown == text + "\n" and CODE not in shown


# --- COC-2429: a secret split over two chunks of a plain answer ------------------------------

_SPLIT = ["key coco_cli_", "SECRET123 and more\n", "next coco_", "cli_TAIL"]


def test_a_piped_answer_redacts_a_secret_split_over_two_chunks(fake_ws, fake_api, cfg_home, capsys) -> None:
    _chat(fake_ws, fake_api, _SPLIT)
    shown = capsys.readouterr().out
    assert "SECRET123" not in shown and "TAIL" not in shown and "coco_cli_" not in shown
    assert "key *** and more\nnext ***\n" in shown


def test_a_no_color_answer_redacts_a_secret_split_over_two_chunks(
    fake_ws, fake_api, cfg_home, terminal, monkeypatch
) -> None:
    screen = terminal()
    monkeypatch.setenv("NO_COLOR", "1")
    _chat(fake_ws, fake_api, _SPLIT)
    shown = screen.getvalue()
    assert "SECRET123" not in shown and "TAIL" not in shown and "coco_cli_" not in shown
    assert "key *** and more\nnext ***\n" in shown


def test_a_piped_answer_still_streams_each_finished_line(capsys) -> None:
    output.answer("first line\nsecond coco_cli_", end="")
    assert capsys.readouterr().out == "first line\n"  # shown now; the open line waits for its end
    output.answer("SECRET rest", end="")
    output.answer("", end="\n")
    assert capsys.readouterr().out == "second *** rest\n"


def test_a_stopped_piped_answer_still_shows_its_open_line(capsys) -> None:
    output.answer("half a line coco_cli_", end="")
    output.answer("SECRET", end="")
    output.end_answer()
    assert capsys.readouterr().out == "half a line ***\n"


@pytest.mark.parametrize(
    "chunks",
    [
        ['{"session_token":\n"SECRET123"}\n'],
        ['{"session_token": "SEC\n', 'RET123"}\nafter\n'],
        ["Authorization:\n", "\n", "Bearer SECRET123\nafter\n"],
    ],
)
def test_a_piped_answer_redacts_a_field_whose_value_is_on_the_next_line(chunks: list[str], capsys) -> None:
    for chunk in chunks:
        output.answer(chunk, end="")
    output.answer("", end="\n")
    shown = capsys.readouterr().out
    assert "SECRET123" not in shown and "SEC" not in shown.replace("session_token", "")

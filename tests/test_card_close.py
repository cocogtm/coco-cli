"""Card turns share the turn's one close choke point: no second close logic, no auto-resend."""

from __future__ import annotations

import json
import time

import pytest

from coco.authapi import AccessToken
from coco.config import Exit
from coco.creds import load, save
from coco.repl import Repl

_CARD = {
    "type": "approval_needed",
    "taskId": "T1",
    "toolName": "hubspot_create_note",
    "description": "Create a note",
    "payload": {"type": "hubspot_write", "body": "hello"},
}


def _run(fake_ws, fake_api, lines, *, delay=0.0):
    it = iter(lines)

    def read_line(prompt: str) -> str:
        if prompt.startswith("approve?"):
            time.sleep(delay)
        return next(it)

    return Repl(
        fake_ws.url,
        read_line=read_line,
        access=AccessToken(fake_api.url, "coco_cli_RT"),
        interactive=True,
    ).run()


def _answers(fake_ws) -> list:
    return [f for c in fake_ws.conns for f in c["frames"] if f.get("type") == "approval_response"]


def _card_then_close(code: int, reason: str, *, on_answer: bool):
    async def on_chat(ws, _frame: dict) -> None:
        await ws.send(json.dumps(_CARD))
        if not on_answer:
            await ws.close(code, reason)

    async def on_frame(ws, frame: dict) -> None:
        if on_answer and frame.get("type") == "approval_response":
            await ws.close(code, reason)

    return on_chat, on_frame


def test_close_after_card_answer_hints_reconnects_fresh_never_resends(
    fake_ws, fake_api, cfg_home, capsys
) -> None:
    fake_ws.on_chat, fake_ws.on_frame = _card_then_close(1012, "restart", on_answer=True)
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    assert _run(fake_ws, fake_api, ["hello", "y", "/quit"]) == Exit.OK
    assert len(_answers(fake_ws)) == 1  # the answer is never resent
    assert len(fake_ws.conns) == 1  # no reconnect at the prompt, so never a resume
    assert "request interrupted" in capsys.readouterr().err


def test_close_while_card_prompt_waits_never_answers_on_a_new_socket(
    fake_ws, fake_api, cfg_home, capsys
) -> None:
    fake_ws.on_chat, fake_ws.on_frame = _card_then_close(1012, "restart", on_answer=False)
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    assert _run(fake_ws, fake_api, ["hello", "y", "/quit"], delay=0.5) == Exit.OK
    assert len(fake_ws.conns) <= 2
    assert [c for c in fake_ws.conns[1:] for f in c["frames"] if f.get("type") == "approval_response"] == []
    assert "request interrupted" in capsys.readouterr().err


def test_revoked_close_during_card_turn_deletes_creds_and_exits_auth(
    fake_ws, fake_api, cfg_home, capsys
) -> None:
    fake_ws.on_chat, fake_ws.on_frame = _card_then_close(4401, "CLI login revoked", on_answer=True)
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    assert _run(fake_ws, fake_api, ["hello", "y", "again"]) == Exit.AUTH
    assert load(fake_ws.url) is None
    assert len(_answers(fake_ws)) == 1
    assert "coco login" in capsys.readouterr().err


def test_each_answer_goes_to_the_card_shown(fake_ws, fake_api, cfg_home) -> None:
    second = {**_CARD, "taskId": "T2"}

    async def on_chat(ws, _frame: dict) -> None:
        await ws.send(json.dumps(_CARD))
        await ws.send(json.dumps(second))

    async def on_frame(ws, frame: dict) -> None:
        if len(_answers(fake_ws)) >= 2:
            await ws.send(json.dumps({"type": "complete", "conversationId": "C1", "message": "ok"}))

    fake_ws.on_chat, fake_ws.on_frame = on_chat, on_frame
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    assert _run(fake_ws, fake_api, ["hello", "y", "n", "/quit"]) == Exit.OK
    got = {a["taskId"]: a["approved"] for a in _answers(fake_ws)}
    assert got == {"T1": True, "T2": False}


def _cancelled_card_line(typed: str, *, before_prompt: bool, capsys) -> tuple[str, list[str], str]:
    """Ctrl-C at the card prompt, the user types `typed`, then `chat line` at the next `> `."""
    import asyncio
    import threading

    gate, reading = threading.Event(), threading.Event()
    calls: list[str] = []

    def read_line(prompt: str) -> str:
        calls.append(prompt)
        if len(calls) == 1:
            reading.set()
            gate.wait(5)
            return typed
        return "chat line"

    repl = Repl("http://127.0.0.1:1", read_line=read_line, interactive=True)

    async def scenario() -> str:
        task = asyncio.ensure_future(repl._card("approval_needed", _CARD))
        while not reading.is_set():
            await asyncio.sleep(0.01)
        task.cancel()  # Ctrl-C at the card prompt
        try:
            await task
        except asyncio.CancelledError:
            pass
        if before_prompt:
            gate.set()  # typed before the chat prompt exists: carried
            await asyncio.sleep(0.1)
        waiter = asyncio.ensure_future(repl._prompt())
        await asyncio.sleep(0.05)
        gate.set()  # typed while the chat prompt waits on the stale reader
        return await asyncio.wait_for(waiter, 3)

    capsys.readouterr()
    sent = asyncio.run(scenario())
    captured = capsys.readouterr()
    return sent, calls, captured.err + captured.out


@pytest.mark.parametrize("before_prompt", [False, True])
def test_line_typed_at_a_cancelled_card_prompt_is_never_sent_as_chat(
    cfg_home, capsys, before_prompt
) -> None:
    sent, calls, shown = _cancelled_card_line("n", before_prompt=before_prompt, capsys=capsys)
    assert sent == "chat line"  # the card answer is not chat; the next line typed at `> ` is
    assert calls[1:] == ["> "]  # the stale card reader, then exactly one real `> ` prompt
    assert '"n" was not sent' in shown  # the user is told, not silently dropped
    if not before_prompt:  # the dead card prompt is still on screen: say what happened
        assert "card closed; type a line to continue" in shown


def test_ctrl_c_during_the_herdr_report_never_shows_the_card_prompt(cfg_home) -> None:
    import asyncio
    import threading

    in_report, release = threading.Event(), threading.Event()
    prompts: list[str] = []

    def read_line(prompt: str) -> str:
        prompts.append(prompt)
        return "typed at the chat prompt"

    repl = Repl("http://127.0.0.1:1", read_line=read_line, interactive=True)

    def slow_report(state: str) -> None:
        in_report.set()
        release.wait(5)

    repl._report = slow_report  # type: ignore[method-assign]

    async def scenario() -> str:
        task = asyncio.ensure_future(repl._card("approval_needed", _CARD))
        while not in_report.is_set():
            await asyncio.sleep(0.01)
        task.cancel()  # Ctrl-C while the report runs, before any prompt is drawn
        try:
            await task
        except asyncio.CancelledError:
            pass
        waiter = asyncio.ensure_future(repl._prompt())
        await asyncio.sleep(0.05)
        release.set()
        return await asyncio.wait_for(waiter, 3)

    assert asyncio.run(scenario()) == "typed at the chat prompt"
    assert prompts == ["> "]  # the stale card prompt was never drawn


def test_empty_line_at_a_cancelled_card_prompt_prints_no_not_sent_notice(cfg_home, capsys) -> None:
    sent, _calls, shown = _cancelled_card_line("", before_prompt=True, capsys=capsys)
    assert sent == "chat line"
    assert "was not sent" not in shown


_OPTIONS = {
    "type": "strategy_options", "cardId": "O1", "prompt": "Pick the first GTM strategy",
    "options": [{"id": "a", "name": "Alpha", "tagline": "t"}],
}


def test_enter_skips_an_optional_strategy_card_and_the_answer_shows(fake_ws, fake_api, cfg_home, capsys) -> None:
    async def on_chat(ws, _frame: dict) -> None:
        await ws.send(json.dumps(_OPTIONS))
        await ws.send(json.dumps({"type": "token", "content": "the answer"}))
        await ws.send(json.dumps({"type": "complete", "conversationId": "C1", "message": "the answer"}))

    fake_ws.on_chat = on_chat
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    assert _run(fake_ws, fake_api, ["hello", "", "/quit"]) == Exit.OK
    assert "the answer" in capsys.readouterr().out
    assert [f for c in fake_ws.conns for f in c["frames"] if f.get("type") == "strategy_pick"] == []


def test_reconnect_in_a_started_chat_sends_new_chat_so_no_picker_returns(fake_ws, fake_api, cfg_home) -> None:
    import asyncio

    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    repl = Repl(fake_ws.url, read_line=lambda _p: "", access=AccessToken(fake_api.url, "coco_cli_RT"))
    repl.conversation_id = "C1"

    async def go():
        try:
            await repl._open()
        finally:
            await repl._drop()

    asyncio.run(go())
    assert fake_ws.conns[0]["frames"][0].get("newChat") is True

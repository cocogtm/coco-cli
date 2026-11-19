"""Card turns share the turn's one close choke point: no second close logic, no auto-resend."""

from __future__ import annotations

import json
import time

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
    assert len(fake_ws.conns) == 2
    assert fake_ws.conns[1]["frames"][0]["type"] == "session_ready"  # fresh, no resume
    assert not any(f.get("type") == "resume" for f in fake_ws.conns[1]["frames"])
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


def test_line_typed_at_a_cancelled_card_prompt_reaches_the_next_prompt(cfg_home) -> None:
    import asyncio
    import threading

    gate = threading.Event()
    reading = threading.Event()

    calls: list[str] = []

    def read_line(prompt: str) -> str:
        calls.append(prompt)
        reading.set()
        gate.wait(5)
        return "hello after ctrl-c"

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
        waiter = asyncio.ensure_future(repl._prompt())
        await asyncio.sleep(0.05)
        gate.set()  # the user now types the next line
        return await asyncio.wait_for(waiter, 3)

    assert asyncio.run(scenario()) == "hello after ctrl-c"
    assert len(calls) == 1  # one stdin reader, never two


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


def test_line_typed_at_a_cancelled_card_prompt_is_echoed_behind_the_chat_prompt(cfg_home, capsys) -> None:
    import asyncio
    import threading

    gate, reading = threading.Event(), threading.Event()

    def read_line(prompt: str) -> str:
        reading.set()
        gate.wait(5)
        return "n"

    repl = Repl("http://127.0.0.1:1", read_line=read_line, interactive=True)

    async def scenario() -> str:
        task = asyncio.ensure_future(repl._card("approval_needed", _CARD))
        while not reading.is_set():
            await asyncio.sleep(0.01)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        waiter = asyncio.ensure_future(repl._prompt())
        await asyncio.sleep(0.05)
        gate.set()
        return await asyncio.wait_for(waiter, 3)

    capsys.readouterr()
    assert asyncio.run(scenario()) == "n"
    assert "> n" in capsys.readouterr().out  # the user sees `> ` and what goes out as chat

"""Approval cards: one explicit answer per card, never a default, never auto."""

from __future__ import annotations


def _needed(task="T1", tool="hubspot_create_note", ptype="hubspot_write", **extra) -> dict:
    card = {
        "type": "approval_needed",
        "taskId": task,
        "toolName": tool,
        "description": "Create a note",
        "payload": {"type": ptype, "body": "hello"},
    }
    card.update(extra)
    return card


def _replies(frames: list[dict]) -> list[dict]:
    return [f for f in frames if f["type"] not in ("chat", "cancel")]


def test_approve_sends_exact_frame(drive, capsys) -> None:
    code, frames, _p, _s = drive([_needed()], ["y"])
    assert code == 0
    assert _replies(frames) == [{"type": "approval_response", "taskId": "T1", "approved": True}]
    shown = capsys.readouterr().out
    assert "APPROVAL  hubspot_create_note" in shown
    assert "Create a note" in shown


def test_reject_with_note_cancels_after_response(drive) -> None:
    _c, frames, _p, _s = drive([_needed()], ["n too risky"])
    assert _replies(frames) == [
        {
            "type": "approval_response",
            "taskId": "T1",
            "approved": False,
            "responseText": "too risky",
            "cancelAfterResponse": True,
        }
    ]


def test_no_default_answer_reprompts(drive) -> None:
    _c, frames, prompts, _s = drive([_needed()], ["", "maybe", "y"])
    assert _replies(frames) == [{"type": "approval_response", "taskId": "T1", "approved": True}]
    assert len([p for p in prompts if p.startswith("approve?")]) == 3


def test_eof_never_approves(drive) -> None:
    _c, frames, _p, _s = drive([_needed()], [])
    assert [f["type"] for f in frames if f["type"] != "chat"] == ["cancel"]


def test_eof_at_a_card_ends_within_the_drain_when_the_server_never_acks(
    fake_ws, fake_api, cfg_home, monkeypatch
) -> None:
    import asyncio
    import json
    import time

    from coco import repl as repl_mod
    from coco.authapi import AccessToken
    from coco.creds import save
    from coco.repl import Repl

    async def on_chat(ws, _frame: dict) -> None:
        await ws.send(json.dumps(_needed()))

    async def on_cancel(_ws, _frame: dict) -> None:
        pass  # a server that never acknowledges the cancel

    monkeypatch.setattr(repl_mod, "_DRAIN", 0.3)
    fake_ws.on_chat, fake_ws.on_cancel = on_chat, on_cancel
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    repl = Repl(
        fake_ws.url,
        read_line=lambda _p: (_ for _ in ()).throw(EOFError),
        access=AccessToken(fake_api.url, "coco_cli_RT"),
        interactive=True,
    )

    async def go():
        try:
            return await asyncio.wait_for(repl._turn("hello"), 3)
        finally:
            await repl._drop()

    started = time.monotonic()
    assert asyncio.run(go()) is None
    assert time.monotonic() - started < 2.5
    assert [f["type"] for c in fake_ws.conns for f in c["frames"] if f["type"] == "cancel"] == ["cancel"]


def test_clarify_choice_and_free_text(drive) -> None:
    card = {
        "type": "approval_needed",
        "taskId": "T9",
        "toolName": "clarify",
        "description": "Which list?",
        "toolArgs": {"choices": ["a", "b"]},
    }
    _c, frames, _p, _s = drive([card], ["2"])
    assert _replies(frames) == [
        {"type": "approval_response", "taskId": "T9", "approved": True, "responseText": "b"}
    ]
    _c, frames, _p, _s = drive([card], ["something else"])
    assert _replies(frames)[0]["responseText"] == "something else"
    assert "cancelAfterResponse" not in _replies(frames)[0]


def test_clarify_skip_rejects_without_cancel(drive) -> None:
    card = {"type": "approval_needed", "taskId": "T9", "toolName": "clarify", "description": "q"}
    _c, frames, _p, _s = drive([card], ["/skip"])
    assert _replies(frames) == [{"type": "approval_response", "taskId": "T9", "approved": False}]


def test_unknown_type_can_only_reject(drive) -> None:
    _c, frames, _p, _s = drive([_needed(ptype="mystery")], ["y", "n"])
    assert _replies(frames) == [
        {"type": "approval_response", "taskId": "T1", "approved": False, "cancelAfterResponse": True}
    ]


def test_missing_payload_can_only_reject(drive) -> None:
    card = _needed()
    del card["payload"]
    _c, frames, _p, _s = drive([card], ["yes", "n"])
    assert [f["approved"] for f in _replies(frames)] == [False]


def test_payload_secrets_are_redacted(drive, capsys) -> None:
    card = _needed(
        payload={
            "type": "api_call",
            "api_key": "sk-x",
            "headers": "Authorization: Bearer abc123",
            "nested": {"password": "hunter2", "note": "token=zzz9"},
        }
    )
    drive([card], ["n"])
    shown = capsys.readouterr().out
    for secret in ("sk-x", "abc123", "hunter2", "zzz9"):
        assert secret not in shown


def test_control_chars_stripped_from_server_text(drive, capsys) -> None:
    card = _needed(description="a\x1b[2Jb\x07c\x9bd\tok")
    drive([card], ["n"])
    shown = capsys.readouterr().out
    assert "\x1b" not in shown and "\x07" not in shown and "\x9b" not in shown
    assert "\tok" in shown


def test_replayed_card_is_answered_once(drive) -> None:
    _c, frames, prompts, _s = drive([_needed(), _needed()], ["y"], replies=1)
    assert len(_replies(frames)) == 1
    assert len([p for p in prompts if p.startswith("approve?")]) == 1


def test_herdr_blocked_while_prompting(drive) -> None:
    _c, _f, _p, states = drive([_needed()], ["y"])
    assert "blocked" in states
    assert states.index("blocked") < len(states) - 1 - states[::-1].index("working")


def _batch(*ids, extra=None) -> list[dict]:
    cards = [_needed(task=i, batchId="B1") for i in ids]
    if extra:
        cards = extra
    return [*cards, {"type": "approval_batch_ready", "batchId": "B1", "taskIds": list(ids)}]


def test_batch_prompts_once_after_ready(drive, capsys) -> None:
    _c, frames, prompts, _s = drive(_batch("T1", "T2"), ["y"], replies=2)
    assert [(f["taskId"], f["approved"]) for f in _replies(frames)] == [("T1", True), ("T2", True)]
    assert len([p for p in prompts if "batch" in p]) == 1
    shown = capsys.readouterr().out
    assert shown.count("APPROVAL") == 2


def test_batch_deny_cancels_on_last_only(drive) -> None:
    _c, frames, _p, _s = drive(_batch("T1", "T2"), ["n"], replies=2)
    replies = _replies(frames)
    assert [f.get("cancelAfterResponse") for f in replies] == [None, True]
    assert all(f["approved"] is False for f in replies)


def test_batch_deny_with_clarify_member_never_cancels(drive) -> None:
    clar = {"type": "approval_needed", "taskId": "T2", "toolName": "clarify",
            "description": "q", "batchId": "B1"}
    cards = [_needed(task="T1", batchId="B1"), clar,
             {"type": "approval_batch_ready", "batchId": "B1", "taskIds": ["T1", "T2"]}]
    _c, frames, _p, _s = drive(cards, ["n"], replies=2)
    assert all("cancelAfterResponse" not in f for f in _replies(frames))


def test_batch_expired_member_skipped(drive, capsys) -> None:
    cards = [
        _needed(task="T1", batchId="B1"),
        _needed(task="T2", batchId="B1"),
        {"type": "approval_expired", "taskId": "T2", "reason": "gone"},
        {"type": "approval_batch_ready", "batchId": "B1", "taskIds": ["T1", "T2"]},
    ]
    _c, frames, _p, _s = drive(cards, ["y"], replies=1)
    assert [f["taskId"] for f in _replies(frames)] == ["T1"]
    assert "expired" in capsys.readouterr().out


def test_batch_unknown_member_is_reject_only(drive) -> None:
    cards = [_needed(task="T1", batchId="B1"), _needed(task="T2", batchId="B1", ptype="zzz"),
             {"type": "approval_batch_ready", "batchId": "B1", "taskIds": ["T1", "T2"]}]
    _c, frames, _p, _s = drive(cards, ["y", "n"], replies=2)
    assert [f["approved"] for f in _replies(frames)] == [False, False]


def test_batch_member_not_received_is_reject_only(drive) -> None:
    cards = [_needed(task="T1", batchId="B1"),
             {"type": "approval_batch_ready", "batchId": "B1", "taskIds": ["T1", "T9"]}]
    _c, frames, _p, _s = drive(cards, ["y", "n"], replies=1)
    assert [(f["taskId"], f["approved"]) for f in _replies(frames)] == [("T1", False)]


def test_no_idle_report_right_after_blocked(drive) -> None:
    # S4 r2 (P3-c): a turn that ends while blocked must not flip herdr to idle
    _c, _f, _p, states = drive([_needed()], [], replies=1)
    assert "blocked" in states
    tail = states[states.index("blocked") + 1 :]
    assert tail[:1] != ["idle"]


def test_description_reflection_and_json_preview_redacted(drive, capsys) -> None:
    card = _needed(
        description="login with password=hunter2zz",
        reflection="api_key: sk-reflect99",
    )
    card["payload"]["full_arguments_preview"] = '{"password": "jsonpw77", "to": "a@b.co"}'
    drive([card], ["n"])
    shown = capsys.readouterr().out
    for secret in ("hunter2zz", "sk-reflect99", "jsonpw77"):
        assert secret not in shown
    assert "a@b.co" in shown


def test_non_tty_approval_rejects_with_web_link(drive, capsys) -> None:
    _c, frames, prompts, _s = drive([_needed()], [], interactive=False)
    assert _replies(frames) == [
        {"type": "approval_response", "taskId": "T1", "approved": False, "cancelAfterResponse": True}
    ]
    assert "approve? [y]es / [n]o (+note): " not in prompts
    assert "interactive terminal" in capsys.readouterr().out


def test_non_tty_clarify_skips_and_batch_rejects(drive) -> None:
    clar = {"type": "approval_needed", "taskId": "T9", "toolName": "clarify", "description": "q"}
    _c, frames, _p, _s = drive([clar], [], interactive=False)
    assert _replies(frames) == [{"type": "approval_response", "taskId": "T9", "approved": False}]
    _c, frames, _p, _s = drive(_batch("T1", "T2"), [], replies=2, interactive=False)
    assert [f["approved"] for f in _replies(frames)] == [False, False]


def test_batch_approve_all_asks_clarify_individually(drive) -> None:
    clar = {"type": "approval_needed", "taskId": "T2", "toolName": "clarify",
            "description": "which?", "batchId": "B1"}
    cards = [_needed(task="T1", batchId="B1"), clar,
             {"type": "approval_batch_ready", "batchId": "B1", "taskIds": ["T1", "T2"]}]
    _c, frames, prompts, _s = drive(cards, ["y", "the blue one"], replies=2)
    assert _replies(frames) == [
        {"type": "approval_response", "taskId": "T1", "approved": True},
        {"type": "approval_response", "taskId": "T2", "approved": True, "responseText": "the blue one"},
    ]
    assert any(p.startswith("answer") for p in prompts)


def test_failed_send_leaves_card_unanswered(cfg_home) -> None:
    import asyncio

    import pytest

    from coco.repl import Repl
    from coco.ws_client import WsClosed

    class Stub:
        gone = asyncio.Event()
        first_close = None

        def close_error(self):
            return None

        async def send(self, _frame: dict) -> None:
            raise WsClosed("gone")

    repl = Repl("http://127.0.0.1:1", read_line=lambda _p: "y")
    repl._client = Stub()  # type: ignore[assignment]
    with pytest.raises(WsClosed):
        asyncio.run(repl._card("approval_needed", _needed()))
    assert "T1" not in repl._turn_state.answered


def test_stale_card_reader_never_reads_after_cancel(cfg_home) -> None:
    import pytest

    from coco import cards
    from coco.repl import Repl

    lines: list[str] = []
    repl = Repl("http://127.0.0.1:1", read_line=lambda p: lines.append(p) or "y")
    state = repl._turn_state
    repl._turn_state = cards.Turn()  # a newer turn started
    with pytest.raises(cards.Abort):
        repl._ask(state, "approve? ")
    assert lines == []
    repl._cancelling = True
    with pytest.raises(cards.Abort):
        repl._ask(repl._turn_state, "approve? ")
    assert lines == []


def test_strategy_draft_fields_redacted(drive, capsys) -> None:
    card = {"type": "strategy_draft", "taskId": "D1", "strategyId": "S", "version": 1,
            "draft": {"title": "t", "objective": "use password=draftpw1", "risks": ["token: abc123xyz"]}}
    drive([card], ["n"])
    shown = capsys.readouterr().out
    assert "draftpw1" not in shown and "abc123xyz" not in shown


def test_clarify_choices_redacted(drive, capsys) -> None:
    card = {"type": "approval_needed", "taskId": "T9", "toolName": "clarify", "description": "q",
            "toolArgs": {"choices": ["use password=hunter9yy", "b"]}}
    drive([card], ["2"])
    assert "hunter9yy" not in capsys.readouterr().out


def test_clarify_only_batch_asks_never_silently_declines(drive) -> None:
    clar = {"type": "approval_needed", "taskId": "T2", "toolName": "clarify",
            "description": "which?", "batchId": "B1"}
    cards = [clar, {"type": "approval_batch_ready", "batchId": "B1", "taskIds": ["T2"]}]
    _c, frames, prompts, _s = drive(cards, ["blue"], replies=1)
    assert _replies(frames) == [
        {"type": "approval_response", "taskId": "T2", "approved": True, "responseText": "blue"}
    ]
    assert any(p.startswith("answer") for p in prompts)


def test_batch_replay_reasks_unsent_members(cfg_home) -> None:
    import asyncio

    import pytest

    from coco.repl import Repl
    from coco.ws_client import WsClosed

    sent: list[dict] = []

    class Stub:
        fail = True
        first_close = None

        def close_error(self):
            return None

        @property
        def gone(self) -> asyncio.Event:  # a loop per card here: a fresh event each time
            return asyncio.Event()

        async def send(self, frame: dict) -> None:
            if self.fail and sent:
                raise WsClosed("gone")
            sent.append(frame)

    stub = Stub()
    repl = Repl("http://127.0.0.1:1", read_line=lambda _p: "y")
    repl._client = stub  # type: ignore[assignment]
    for tid in ("T1", "T2"):
        asyncio.run(repl._card("approval_needed", _needed(task=tid, batchId="B1")))
    ready = {"type": "approval_batch_ready", "batchId": "B1", "taskIds": ["T1", "T2"]}
    with pytest.raises(WsClosed):
        asyncio.run(repl._card("approval_batch_ready", ready))
    stub.fail = False
    asyncio.run(repl._card("approval_batch_ready", ready))  # replay alone
    assert [f["taskId"] for f in sent] == ["T1", "T2"]


def test_card_reader_dies_when_await_is_cancelled(cfg_home) -> None:
    import asyncio
    import threading

    from coco.repl import Repl

    gate = threading.Event()
    reads: list[str] = []

    def read_line(prompt: str) -> str:
        reads.append(prompt)
        gate.wait(5)
        return "maybe"  # not a valid answer: the handler would prompt again

    repl = Repl("http://127.0.0.1:1", read_line=read_line, interactive=True)

    async def scenario() -> None:
        task = asyncio.ensure_future(repl._card("approval_needed", _needed()))
        while not reads:
            await asyncio.sleep(0.01)
        task.cancel()  # Ctrl-C path: nothing sets _cancelling
        try:
            await task
        except asyncio.CancelledError:
            pass
        gate.set()
        await asyncio.sleep(0.3)

    asyncio.run(scenario())
    assert len(reads) == 1


def test_clarify_choice_json_credential_redacted(drive, capsys) -> None:
    card = {"type": "approval_needed", "taskId": "T9", "toolName": "clarify", "description": "q",
            "toolArgs": {"choices": ['{"password": "jsonhunter9"}', "b"]}}
    drive([card], ["2"])
    assert "jsonhunter9" not in capsys.readouterr().out


def test_quit_at_clarify_cancels_the_turn_never_answers(drive, capsys) -> None:
    card = {"type": "approval_needed", "taskId": "T9", "toolName": "clarify", "description": "q"}
    _c, frames, _p, _s = drive([card], ["/quit"])
    assert [f["type"] for f in frames if f["type"] != "chat"] == ["cancel"]
    assert "type /quit at the > prompt" in capsys.readouterr().err

"""Readable one-line output for activity and info frames (COC-2353)."""

from __future__ import annotations

import json

import pytest

from coco.authapi import AccessToken
from coco.creds import save
from coco.output import describe
from coco.repl import Repl

URL = "https://app.example/coco?session=C1"

FRAMES = [
    ({"type": "tool_start", "toolName": "web_search", "description": "Searching"}, "> web_search: Searching"),
    ({"type": "tool_progress", "toolName": "web_search", "line": "3 hits"}, "  web_search: 3 hits"),
    ({"type": "tool_result", "toolName": "web_search", "result": "found it\nsecond line"}, "ok web_search: found it"),
    ({"type": "assistant_status", "content": "Rate limited", "resetsAt": "12:00"}, "Rate limited (resets 12:00)"),
    ({"type": "credit_estimate", "estimatedCredits": 5, "description": "Enrich 5 rows"}, "~5 credits: Enrich 5 rows"),
    ({"type": "balance_update", "balance": 999999966}, "Available credits: 999,999,966"),
    (
        {"type": "artifact_ready", "file": {"fileId": "f", "displayName": "leads.csv", "kind": "artifact", "sizeBytes": 2048}},
        f"File ready: leads.csv (artifact, 2.0 KB) - open in web: {URL}",
    ),
    (
        {"type": "onboarding_progress", "phase": 1, "questionsAnswered": 2, "totalQuestions": 5, "percentComplete": 40},
        "Onboarding step 1: 2/5 (40%)",
    ),
    ({"type": "onboarding_complete", "tier": "pro", "creditBalance": 1500}, "Onboarding complete: pro, 1,500 credits"),
    ({"type": "crm_write_decision", "taskId": "t1", "state": "denied"}, "CRM write denied"),
    ({"type": "activity_event", "eventType": "x", "title": "Synced", "description": "10 rows"}, "Synced: 10 rows"),
    ({"type": "activity_event", "eventType": "x", "title": "Synced", "description": None}, "Synced"),
]


@pytest.mark.parametrize(("frame", "line"), FRAMES)
def test_each_frame_type_has_a_readable_line(frame, line) -> None:
    assert describe(frame, URL) == line


def test_long_tool_result_is_cut_to_one_short_line() -> None:
    line = describe({"type": "tool_result", "toolName": "t", "result": "x" * 500})
    assert line is not None and len(line) < 130 and line.endswith("...")


@pytest.mark.parametrize("frame", [{"type": t} for t in (f["type"] for f, _ in FRAMES)] + [
    {"type": "artifact_ready", "file": "nope"},
    {"type": "balance_update", "balance": "lots"},
    {"type": "balance_update", "balance": True},
    {"type": "credit_estimate", "estimatedCredits": "5"},
    {"type": "onboarding_progress", "phase": "icp"},
    {"type": "onboarding_progress", "phase": True},
    {"type": "crm_write_decision", "state": "maybe"},
])
def test_malformed_frame_gives_none_so_caller_falls_back(frame) -> None:
    assert describe(frame, URL) is None


def test_numeric_fields_follow_the_contract() -> None:
    assert describe({"type": "onboarding_progress", "phase": 1.0, "questionsAnswered": True, "totalQuestions": 10, "percentComplete": "40"}) == "Onboarding step 1.0"
    assert describe({"type": "balance_update", "balance": 1.5}) == "Available credits: 1.5"
    assert describe({"type": "onboarding_complete", "tier": "pro", "creditBalance": True}) == "Onboarding complete: pro"
    frame = {"type": "artifact_ready", "file": {"displayName": "a", "sizeBytes": 2048.0}}
    assert describe(frame) == "File ready: a (2.0 KB)"
    assert describe({**frame, "file": {"displayName": "a", "sizeBytes": True}}) == "File ready: a"


SECRETS = [
    ({"type": "tool_result", "toolName": "t", "result": "access_token=abc123secret"}, "abc123secret"),
    ({"type": "tool_result", "toolName": "t", "result": '{"password": "hunter2xyz", "ok": 1}'}, "hunter2xyz"),
    ({"type": "tool_progress", "toolName": "t", "line": "password=hunter2xyz"}, "hunter2xyz"),
    ({"type": "tool_start", "toolName": "t", "description": "api_key=hunter2xyz"}, "hunter2xyz"),
    ({"type": "assistant_status", "content": "token=hunter2xyz"}, "hunter2xyz"),
    ({"type": "credit_estimate", "estimatedCredits": 1, "description": "secret=hunter2xyz"}, "hunter2xyz"),
    ({"type": "activity_event", "title": "password=hunter2xyz", "description": "secret=hunter2xyz"}, "hunter2xyz"),
    ({"type": "artifact_ready", "file": {"displayName": "password=hunter2xyz"}}, "hunter2xyz"),
]


@pytest.mark.parametrize(("frame", "secret"), SECRETS)
def test_server_text_is_redacted(frame, secret) -> None:
    line = describe(frame)
    assert line is not None and secret not in line and "[redacted]" in line


def test_info_frames_print_a_line_and_never_ask_to_answer_in_web(fake_ws, fake_api, cfg_home, capsys) -> None:
    import asyncio

    async def on_chat(ws, _frame: dict) -> None:
        for frame in (
            {"type": "crm_write_decision", "taskId": "t1", "state": "approved"},
            {"type": "activity_event", "eventType": "x", "title": "Synced", "description": None},
            {"type": "activity_event"},
        ):
            await ws.send(json.dumps(frame))
        await ws.send(json.dumps({"type": "complete", "conversationId": "C1", "message": "done"}))

    fake_ws.on_chat = on_chat
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    repl = Repl(fake_ws.url, read_line=lambda _p: "", access=AccessToken(fake_api.url, "coco_cli_RT"))

    async def go():
        try:
            await asyncio.wait_for(repl._turn("hi"), 5)
        finally:
            await repl._drop()

    asyncio.run(go())
    captured = capsys.readouterr()
    assert "CRM write approved" in captured.err
    assert "Synced" in captured.err
    assert "[activity_event]" in captured.err  # malformed: old dim label
    assert "in web" not in captured.out + captured.err


def test_tool_and_info_lines_start_on_a_new_line_after_streamed_text(fake_ws, fake_api, cfg_home, capsys) -> None:
    import asyncio

    async def on_chat(ws, _frame: dict) -> None:
        for frame in (
            {"type": "token", "content": 'Done - created the task "x".'},
            {"type": "tool_start", "toolName": "todo", "description": "updating 1 task(s)"},
            {"type": "token", "content": "More text\n"},
            {"type": "activity_event", "eventType": "x", "title": "Synced", "description": None},
            {"type": "complete", "conversationId": "C1", "message": "done"},
        ):
            await ws.send(json.dumps(frame))

    fake_ws.on_chat = on_chat
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    repl = Repl(fake_ws.url, read_line=lambda _p: "", access=AccessToken(fake_api.url, "coco_cli_RT"))

    async def go():
        try:
            await asyncio.wait_for(repl._turn("hi"), 5)
        finally:
            await repl._drop()

    asyncio.run(go())
    captured = capsys.readouterr()
    assert captured.out.startswith('Done - created the task "x".\nMore text\n')  # one break, no blank line
    assert "> todo: updating 1 task(s)" in captured.err

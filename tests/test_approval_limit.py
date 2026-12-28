"""The time limit on an approval card (COC-2436)."""

from __future__ import annotations

from test_crm_cards import ROOT, _card, _partial

LIMIT = "Answer within 45 seconds. After that the request expires and does not run."
TASK = "coco-mcp-write-abc"  # the server gives this prefix to each card with the limit


def _create() -> dict:
    return _partial("Create contact", "POST", f"{ROOT}/contacts", {"name": "Ada"})


def test_a_crm_card_shows_its_time_limit_above_the_question(drive, capsys) -> None:
    _c, frames, prompts, _s = drive([_card(_create(), TASK)], ["v", "y"])
    shown = capsys.readouterr().out
    assert shown.count(LIMIT) == 1  # [v]iew comes later: the limit is not said again as if it were new
    assert shown.index("Create contact: Ada") < shown.index(LIMIT)
    assert sum(prompt.startswith("approve?") for prompt in prompts) == 2
    assert [f["approved"] for f in frames if f["type"] == "approval_response"] == [True]


def test_a_batch_shows_the_time_limit_once(drive, capsys) -> None:
    tasks = [TASK + "1", TASK + "2"]
    drive([*(_card(_create(), task, batchId="B1") for task in tasks),
           {"type": "approval_batch_ready", "batchId": "B1", "taskIds": tasks}], ["n"], replies=2)
    assert capsys.readouterr().out.count(LIMIT) == 1


def test_a_card_with_another_limit_shows_none(drive, capsys) -> None:
    drive([{**_card(_create(), "T1"), "payload": {"type": "api_call", "host": "example.test"}}], ["n"])
    assert "Answer within" not in capsys.readouterr().out


def test_a_card_that_is_rejected_without_a_terminal_shows_no_limit(drive, capsys) -> None:
    drive([_card(_create(), TASK)], [], interactive=False)
    assert "Answer within" not in capsys.readouterr().out

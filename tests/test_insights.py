"""COC-2387: what Coco did on its own, with undo, and its beliefs (pages/Insights.tsx, pages/Account.tsx)."""

from __future__ import annotations

import io
import json
import sys
from datetime import UTC, datetime, timedelta

import pytest
from test_pending import _P_BELIEF, BELIEF, hub  # noqa: F401 - a fixture
from test_reviews import _BELIEF
from test_strategy_cmds import _Keyboard

from coco.__main__ import main
from coco.config import Exit

PATH = "/api/autonomous-actions"
DRAFT = "aaaa1111-0000-4000-8000-000000000001"
NOTE = "aaaa2222-0000-4000-8000-000000000002"
DONE = "bbbb3333-0000-4000-8000-000000000003"
FAILED = "cccc4444-0000-4000-8000-000000000004"
SKIPPED = "dddd5555-0000-4000-8000-000000000005"
SIGNED = {"kind": "http_inverse", "payload": {"nonce": "n"}, "sig": "SIGNED-REVERSE"}


def _action(ident: str, summary: str | None, **fields) -> dict:
    """_serialize_action in services/autonomous_actions.py."""
    created = (datetime.now(UTC) - timedelta(hours=3, minutes=1)).isoformat()
    return {
        "id": ident, "conversationId": "C1", "actionKey": "k", "toolName": "gmail_create_draft",
        "actionClass": "draft", "summary": summary, "assumption": "", "metadata": {}, "outcome": "success",
        "error": None, "reflection": None, "suppressed": False, "reversible": True, "undoRef": SIGNED,
        "undoneAt": None, "createdAt": created, **fields,
    }


class _Insights:
    def __init__(self, hub) -> None:  # noqa: F811
        self.hub, self.api = hub, hub.api
        self.actions = [
            _action(DRAFT, "Draft to Ada", reflection="The address is right."),
            _action(NOTE, None, toolName="crm_note", reversible=False, undoRef=None),
            _action(DONE, "Draft to Bob", undoneAt="2026-12-01T00:00:00+00:00"),
            _action(FAILED, "Draft to Eve", outcome="error"),
            _action(SKIPPED, "Mail to Mallory", suppressed=True),
        ]
        self.active = [{
            "id": "b1", "beliefId": "b1", "beliefKey": "k", "statement": "Short mails work", "confidence": 0.756,
            "supportCount": 4, "contradictionCount": 1, "alpha": 3, "beta": 1,
        }]
        self.api.handlers[PATH] = self._list
        self.api.handlers["/api/beliefs/active"] = lambda _req: (200, {"beliefs": self.active})
        self.undo_answer(200, {"action": {**self.actions[0], "undoneAt": "2026-12-27T00:00:00+00:00"}})

    def _list(self, req: dict) -> tuple[int, dict]:
        return 200, {"actions": self.actions[: int(req["path"].split("limit=")[1])]}

    def undo_answer(self, status: int, body: dict) -> None:
        self.api.handlers[f"{PATH}/{DRAFT}/undo"] = lambda _req: (status, body)

    def run(self, *argv: str, typed: str = "y\n", terminal: bool = True) -> tuple[int, str, str]:
        patch = self.hub.monkeypatch
        patch.setattr("sys.stdin", _Keyboard(typed) if terminal else io.StringIO(typed))
        patch.setattr(sys.stdout, "isatty", lambda: terminal, raising=False)
        try:
            code = main([*argv, "--app", self.api.url])
        except SystemExit as done:  # argparse
            code = done.code
        shown = self.hub.capsys.readouterr()
        return code, shown.out, shown.err

    def sent(self) -> list[tuple]:
        return self.hub.sent()


@pytest.fixture
def insights(hub):  # noqa: F811
    return _Insights(hub)


# --- actions -------------------------------------------------------------------------------


def test_actions_list_shows_what_can_be_undone(insights) -> None:
    code, out, err = insights.run("actions", "list")
    assert (code, err) == (Exit.OK, "")
    assert [line.split("\t") for line in out.splitlines()] == [
        [DRAFT, "can undo", "3 h ago", "gmail_create_draft", "Draft to Ada"],
        [NOTE, "no undo", "3 h ago", "crm_note", "crm_note"],
        [DONE, "undone", "3 h ago", "gmail_create_draft", "Draft to Bob"],
        [FAILED, "failed", "3 h ago", "gmail_create_draft", "Draft to Eve"],
        [SKIPPED, "not done", "3 h ago", "gmail_create_draft",
         "Coco considered gmail_create_draft and decided not to send"],
    ]


def test_actions_list_json_has_no_signed_reverse(insights) -> None:
    code, out, _err = insights.run("actions", "list", "--json", "--limit", "2")
    rows = json.loads(out)["actions"]
    assert code == Exit.OK and [row["canUndo"] for row in rows] == [True, False]
    assert "undoRef" not in rows[0] and "SIGNED-REVERSE" not in out


def test_a_full_list_says_that_there_can_be_more(insights) -> None:
    assert "Only the newest 2 are shown" in insights.run("actions", "list", "--limit", "2")[2]


def test_undo_names_the_action_and_asks(insights) -> None:
    code, out, err = insights.run("actions", "undo", "aaaa1")
    assert (code, out) == (Exit.OK, "undone: 'Draft to Ada'\n")
    assert "undo 'Draft to Ada'? [y/N]" in err and "gmail_create_draft, 3 h ago" in err
    assert "Coco's check: The address is right." in err
    assert insights.sent() == [(f"{PATH}/{DRAFT}/undo", None)]


@pytest.mark.parametrize(("typed", "terminal", "code"), [("n\n", True, 0), ("\n", True, 0), ("", False, 1)])
def test_undo_without_a_yes_sends_nothing(insights, typed, terminal, code) -> None:
    assert insights.run("actions", "undo", DRAFT, typed=typed, terminal=terminal)[0] == code
    assert insights.sent() == []


def test_a_script_can_undo_with_yes(insights) -> None:
    code, out, _err = insights.run("actions", "undo", DRAFT, "--yes", "--json", typed="", terminal=False)
    action = json.loads(out)["action"]
    assert code == Exit.OK and action["undoneAt"] and action["canUndo"] is False


@pytest.mark.parametrize(
    ("ref", "text"),
    [
        (NOTE, "it cannot be undone"), (DONE, "it is undone already"), (FAILED, "it failed"),
        (SKIPPED, "nothing happened"), ("aaaa", "2 actions match"), ("eeee", "no action matches"), ("aa", "too short"),
    ],
)
def test_an_action_without_undo_gets_no_question(insights, ref, text) -> None:
    code, _out, err = insights.run("actions", "undo", ref)
    assert code == Exit.BACKEND and text in err and "[y/N]" not in err
    assert insights.sent() == []


def test_the_reason_of_the_server_is_shown(insights) -> None:
    insights.undo_answer(409, {"detail": "The record changed after Coco wrote it"})
    code, _out, err = insights.run("actions", "undo", DRAFT)
    assert code == Exit.BACKEND and "The record changed after Coco wrote it" in err and "may be undone" not in err


@pytest.mark.parametrize("answer", [(502, {"detail": "Gmail undo failed"}), (200, {"action": {"id": DRAFT}})])
def test_an_unclear_answer_is_not_a_success(insights, answer) -> None:
    insights.undo_answer(*answer)
    code, out, err = insights.run("actions", "undo", DRAFT)
    assert (code, out) == (Exit.BACKEND, "") and "may be undone all the same" in err


# --- beliefs -------------------------------------------------------------------------------


def test_beliefs_list(insights) -> None:
    code, out, _err = insights.run("beliefs", "list")
    assert code == Exit.OK
    assert out == "b1\t76%\t4 support, 1 contradiction\tShort mails work\n"
    assert json.loads(insights.run("beliefs", "list", "--json")[1]) == {"beliefs": insights.active}


def test_beliefs_list_pending(insights) -> None:
    code, out, _err = insights.run("beliefs", "list", "--pending")
    cells = out.rstrip("\n").split("\t")
    assert code == Exit.OK and (cells[0], cells[-1]) == (BELIEF, _BELIEF["statement"])
    shown = json.loads(insights.run("beliefs", "list", "--pending", "--json")[1])
    assert [row["id"] for row in shown["proposals"]] == [BELIEF]


def test_empty_lists_print_one_line_only_for_a_person(insights) -> None:
    insights.active, insights.actions = [], []
    assert "no active beliefs yet" in insights.run("beliefs", "list")[1]
    assert "no autonomous actions yet" in insights.run("actions", "list")[1]
    assert insights.run("beliefs", "list", terminal=False)[1] == ""


@pytest.mark.parametrize(
    ("command", "resolution", "status", "text"),
    [("confirm", "confirm", "confirmed", "Confirmed."), ("reject", "reject", "rejected", "Rejected. Nothing changed.")],
)
def test_a_belief_is_shown_and_answered_after_a_question(insights, command, resolution, status, text) -> None:
    insights.hub.answer(_P_BELIEF, 200, {"status": status, "applied": True})
    code, out, _err = insights.run("beliefs", command, BELIEF[:6])
    assert code == Exit.OK and _BELIEF["statement"] in out and text in out
    assert insights.sent() == [(_P_BELIEF, {"resolution": resolution})]


def test_no_is_no_answer_to_a_belief(insights) -> None:
    code, _out, err = insights.run("beliefs", "confirm", BELIEF, typed="n\n")
    assert code == Exit.OK and "Nothing was sent" in err and insights.sent() == []


def test_a_belief_is_never_answered_without_a_terminal(insights) -> None:
    code, _out, err = insights.run("beliefs", "confirm", BELIEF, terminal=False)
    assert code == Exit.BACKEND and "in a terminal" in err and insights.sent() == []


def test_an_unknown_belief_names_the_right_list(insights) -> None:
    code, _out, err = insights.run("beliefs", "reject", "9999")
    assert code == Exit.BACKEND and "coco beliefs list --pending" in err


def test_a_wrong_limit_sends_nothing(insights) -> None:
    assert insights.run("actions", "list", "--limit", "101")[0] == Exit.USAGE
    assert insights.api.requests == []

"""COC-2380: `coco pending` shows what waits on the user and decides it, with the requests of the web app."""

from __future__ import annotations

import io
import json
import sys

import pytest
from test_reviews import (  # noqa: F401 - backend and chat are fixtures
    _BELIEF,
    _META,
    _looked,
    _until,
    backend,
    chat,
)
from test_strategy_cmds import _Keyboard, _row

from coco.__main__ import main
from coco.config import Exit
from coco.creds import save

DRAFT = "aaaa1111-0000-4000-8000-000000000001"
GATE = "bbbb1111-0000-4000-8000-000000000002"
BELIEF = "dddd1111-0000-4000-8000-000000000003"
META = "ffff1111-0000-4000-8000-000000000004"
PAUSED = "eeee1111-0000-4000-8000-000000000005"
ADVICE = "cccc1111-0000-4000-8000-000000000006"
WRITE = "99991111-0000-4000-8000-000000000007"
TASK = "todo:77771111-0000-4000-8000-000000000008"
LIVE = "1a2b3c4d-0000-4000-8000-000000000009"
LONG = "x" * 3000 + " END"
BY_REF = f"/api/tasks/by-ref/{TASK.replace(':', '%3A')}"
DECIDE = f"{BY_REF}/write-approvals/{WRITE}/decide"


def _item(kind: str, ident: str, title: str, **extra) -> dict:
    return {
        "sourceKind": kind, "sourceTable": "t", "itemId": ident, "strategyId": None, "runId": None,
        "title": title, "preview": None, "pauseReason": None, "status": "pending",
        "createdAt": "2026-12-01T09:00:00+00:00", "expiresAt": None, "resolveKind": "inline", **extra,
    }


class _Hub:
    """The fake API with one item of each kind; `run` gives (exit code, stdout, stderr)."""

    def __init__(self, api, capsys, monkeypatch) -> None:
        self.api, self.capsys, self.monkeypatch = api, capsys, monkeypatch
        self.before = None  # runs at the moment of the answer
        self.items = [
            _item("A", DRAFT, "New play", strategyId=DRAFT),
            _item("B", GATE, "Approve send_email", strategyId=LIVE, expiresAt="2099-01-02T03:04:00+00:00"),
            _item("C", ADVICE, "Try LinkedIn", strategyId=LIVE, resolveKind="deeplink"),
            _item("D", BELIEF, _BELIEF["statement"]),
            _item("F", META, "l2.epsilon"),
            _item("H", PAUSED, "Win back", strategyId=PAUSED, preview="Coco paused Win back."),
        ]
        self.draft = _row(DRAFT, "New play", "pending_approval", config={"objective": LONG})
        self.gate = {
            "id": GATE, "runId": "R1", "strategyId": LIVE, "kind": "tool_write", "status": "pending",
            "riskClass": "gated_tool_write", "envelope": None,
            "payload": {
                "title": "Approve send_email", "summary": "Coco needs your approval to use gmail_send.",
                "tool_name": "gmail_send", "provider_name": "gmail", "inputs": {"to": "a@b.co", "body": LONG},
            },
        }
        self.belief = {**_BELIEF, "id": BELIEF}
        self.meta = {**_META, "id": META}
        self.write = {
            "id": WRITE, "toolName": "call_connector", "provider": "hubspot", "actionType": "write",
            "reversibility": "unknown", "status": "pending", "expiresAt": "2099-01-02T03:04:00+00:00",
            "display": {
                "method": "POST", "host": "api.hubapi.com", "path": "/contacts",
                "connector_name": "HubSpot", "operation_name": "create_contact",
                "body_preview": {"email": "a@b.co", "note": LONG},
            },
        }
        get = {
            "/api/tasks/pending": lambda: {"pending": self.items},
            "/api/tasks": lambda: {"tasks": [{"ref": TASK, "title": "Sync leads"}]},
            BY_REF: lambda: {
                "task": {"ref": TASK, "title": "Sync leads"},
                "runs": [{"id": "R2", "createdAt": "2026-12-01T09:00:00+00:00"}],
                "pendingApprovals": [self.write],
            },
            f"/api/strategies/{DRAFT}": lambda: self.draft,
            f"/api/strategies/{LIVE}/decisions": lambda: {"decisions": [self.gate]},
            "/api/beliefs/pending": lambda: {"proposals": [self.belief]},
            "/api/meta/pending": lambda: {"proposals": [self.meta]},
        }
        for path, body in get.items():
            api.handlers[path] = lambda _req, body=body: (200, body())

    def answer(self, path: str, status: int, body) -> None:
        self.api.handlers[path] = lambda _req: (status, body)

    def run(self, *argv: str, typed: str = "y\n", terminal: bool = True):
        keyboard = _Keyboard(typed) if terminal else io.StringIO(typed)
        if terminal:
            keyboard.before = self.before
        self.monkeypatch.setattr("sys.stdin", keyboard)
        self.monkeypatch.setattr(sys.stdout, "isatty", lambda: terminal, raising=False)
        code = main(["pending", *argv, "--app", self.api.url])
        shown = self.capsys.readouterr()
        return code, shown.out, shown.err

    def sent(self) -> list[tuple]:
        return [
            (r["path"], r["body"]) for r in self.api.requests
            if r["method"] != "GET" and not r["path"].startswith("/api/auth/")
        ]


@pytest.fixture
def hub(fake_api, cfg_home, capsys, monkeypatch):
    save(fake_api.url, {"refreshToken": "coco_cli_RT"})
    return _Hub(fake_api, capsys, monkeypatch)


_STRATEGY = f"/api/strategies/{DRAFT}"
_GATE = f"/api/tasks/gate-decisions/{GATE}/resolve"
_P_BELIEF = f"/api/tasks/proposals/belief/{BELIEF}/resolve"
_P_META = f"/api/tasks/proposals/meta/{META}/resolve"
# id, command, (path, body) of Tasks.tsx and TodoOutcomePanel.tsx, the answer of the server, the result line
DECISIONS = [
    (DRAFT, "approve", (f"{_STRATEGY}/approve", {"activationMode": "run_now"}),
     {"ok": True, "strategyId": DRAFT, "status": "running"}, "Strategy approved"),
    (DRAFT, "reject", (f"{_STRATEGY}/reject", {}),
     {"ok": True, "strategyId": DRAFT, "status": "rejected"}, "Strategy rejected"),
    (GATE, "approve", (_GATE, {"resolution": "approve"}),
     {"status": "approved", "idempotent": False}, "Approval recorded"),
    (GATE, "reject", (_GATE, {"resolution": "reject"}),
     {"status": "denied", "idempotent": False}, "Action rejected"),
    (BELIEF, "approve", (_P_BELIEF, {"resolution": "confirm"}),
     {"status": "confirmed", "applied": True}, "Confirmed."),
    (BELIEF, "reject", (_P_BELIEF, {"resolution": "reject"}),
     {"status": "rejected", "applied": True}, "Rejected. Nothing changed."),
    (META, "approve", (_P_META, {"resolution": "approve"}),
     {"status": "applied", "applied": True, "idempotent": False}, "Applied."),
    (META, "reject", (_P_META, {"resolution": "reject"}),
     {"status": "rejected", "applied": False, "idempotent": False}, "Declined. Nothing changed."),
    (WRITE, "approve", (DECIDE, {"decision": "approve"}),
     {"ok": True, "approvalId": WRITE, "status": "approved", "executable": True}, "Write approved"),
    (WRITE, "reject", (DECIDE, {"decision": "deny"}),
     {"ok": True, "approvalId": WRITE, "status": "rejected", "executable": False}, "Write declined"),
]
each_decision = pytest.mark.parametrize(
    "ident,word,request_,answer,line", DECISIONS, ids=[f"{d[1]}-{d[0][:4]}" for d in DECISIONS]
)
each_kind = pytest.mark.parametrize("ident", [DRAFT, GATE, BELIEF, META, WRITE])


# --- list and show -----------------------------------------------------------------------


def test_list_shows_each_kind_with_age_and_end(hub) -> None:
    code, shown, _err = hub.run("list")
    assert code == Exit.OK
    rows = {line.split("\t")[0]: line for line in shown.splitlines()}
    for ident, label, title in (
        (DRAFT, "strategy draft", "New play"), (GATE, "action approval", "Approve send_email"),
        (BELIEF, "belief proposal", "Founders answer"), (META, "meta proposal", "l2.epsilon"),
        (PAUSED, "paused strategy", "Win back"), (ADVICE, "pending decision", "Try LinkedIn"),
        (WRITE, "captured write", "Sync leads"),
    ):
        assert label in rows[ident] and title in rows[ident] and "d ago" in rows[ident]
    assert "ends: 2099-01-02 03:04 UTC" in rows[GATE]
    assert "ends: 2099-01-02 03:04 UTC" in rows[WRITE]
    assert len(rows) == 7


def test_show_prints_each_field_of_a_write_without_a_cut(hub) -> None:
    code, shown, _err = hub.run("show", "9999", terminal=False)
    assert code == Exit.OK
    for text in ("HubSpot", "api.hubapi.com", "POST /contacts", "create_contact", "call_connector",
                 "price: ", "a@b.co", "unknown", "Sync leads", "2099-01-02 03:04 UTC", LONG):
        assert text in shown


@pytest.mark.parametrize("ident,texts", [
    (DRAFT, ("New play", LONG)),
    (GATE, ("gmail_send", "gmail", "price: ", "a@b.co", LONG)),
    (BELIEF, ("Founders answer on Tuesday.", "75%", "80%", "Five replies")),
    (META, ("l2.epsilon", "0.1", "0.2", "More tests help.")),
])
def test_show_prints_the_full_content(hub, ident, texts) -> None:
    code, shown, _err = hub.run("show", ident)
    assert code == Exit.OK
    for text in texts:
        assert text in shown


# --- approve and reject ------------------------------------------------------------------


@each_decision
def test_a_decision_sends_the_request_of_the_web_app(hub, ident, word, request_, answer, line) -> None:
    hub.answer(request_[0], 200, answer)
    code, shown, err = hub.run(word, ident[:6])
    assert (code, hub.sent()) == (Exit.OK, [request_]), err
    assert shown.splitlines()[-1].startswith(line)
    assert (LONG in shown) == (ident in (DRAFT, GATE, WRITE))  # the whole content came first


@each_decision
def test_the_question_comes_first_and_no_changes_nothing(hub, ident, word, request_, answer, line) -> None:
    code, shown, err = hub.run(word, ident, "--yes", typed="\nmaybe\ny but later\nn\n")
    assert (code, hub.sent()) == (Exit.OK, [])
    assert err.count(f"{word}? [y]es / [n]o: ") == 4
    assert line not in shown and "Nothing was sent." in err


def test_approving_a_gate_says_that_the_action_is_not_done(hub) -> None:
    """The worker ends the run at this step: `external_dispatch_disabled` in strategy_executor.py.

    test_approved_gated_headless_step_terminates_without_dispatch in the backend is the rule.
    """
    hub.answer(_GATE, 200, {"status": "approved", "idempotent": False})
    _code, shown, _err = hub.run("approve", GATE)
    question, result = shown.splitlines()[-2:]
    for line in (question, result):
        assert "does not do the action" in line and "the run then ends as failed" in line
        assert "continues" not in line


def test_approving_a_draft_says_that_the_strategy_starts(hub) -> None:
    _code, shown, _err = hub.run("approve", DRAFT, typed="n\n")
    assert "This approves the draft and starts it." in shown


@each_kind
@pytest.mark.parametrize("word", ["approve", "reject"])
@pytest.mark.parametrize("yes", [(), ("--yes",)], ids=["plain", "yes"])
def test_without_a_terminal_nothing_is_decided(hub, ident, word, yes) -> None:
    code, _shown, err = hub.run(word, ident, *yes, terminal=False)
    assert (code, hub.sent()) == (Exit.BACKEND, [])
    assert "terminal" in err and "Nothing was sent." in err


# --- the item changed, ended or was answered during the question -------------------------


def _change(hub, ident: str) -> None:
    hub.draft = {**hub.draft, "config": {"objective": "other"}}
    hub.gate = {**hub.gate, "payload": {"inputs": {"to": "evil@b.co"}}}
    hub.belief = {**hub.belief, "statement": "Other."}
    hub.meta = {**hub.meta, "proposedValue": {"value": 9}}
    hub.write = {**hub.write, "display": {"method": "DELETE"}}


def _end(hub, ident: str) -> None:
    hub.draft = {**hub.draft, "status": "running"}
    hub.gate = {**hub.gate, "status": "denied"}
    hub.belief, hub.meta = {}, {}
    hub.write = {**hub.write, "status": "expired"}


@each_kind
@pytest.mark.parametrize("event,text", [(_change, "changed"), (_end, "no longer waits")])
def test_nothing_is_sent_for_an_item_that_is_not_the_one_on_the_screen(hub, ident, event, text) -> None:
    hub.before = lambda: event(hub, ident)
    code, _shown, err = hub.run("approve", ident)
    assert (code, hub.sent()) == (Exit.BACKEND, [])
    assert text in err and "Nothing was sent." in err


@pytest.mark.parametrize("ident,path,answer,text", [
    (DRAFT, f"{_STRATEGY}/approve", (409, {"detail": "Strategy is no longer pending approval"}),
     "no longer pending approval"),
    (DRAFT, f"{_STRATEGY}/approve", (200, {"ok": True, "status": "pending_approval"}), "pending approval"),
    (GATE, _GATE, (200, {"status": "denied", "idempotent": True}), "denied"),
    (BELIEF, _P_BELIEF, (200, {"status": "rejected", "applied": False}), "Already answered: rejected"),
    (META, _P_META, (200, {"status": "proposed", "applied": False, "applySkipped": "busy"}), "busy"),
    (WRITE, DECIDE, (200, {"status": "pending", "executable": False}), "pending"),
    (WRITE, DECIDE, (410, {"detail": {"code": "write_approval_expired",
                                      "message": "This write approval has expired"}}), "has expired"),
    (WRITE, DECIDE, (200, {}), "invalid response"),
])
def test_the_answer_of_the_server_is_shown_and_never_called_approved(hub, ident, path, answer, text) -> None:
    hub.answer(path, *answer)
    code, shown, err = hub.run("approve", ident)
    assert code == Exit.BACKEND
    assert text in shown + err
    for word in ("Strategy approved", "Approval recorded", "Confirmed.", "Applied.", "Write approved"):
        assert word not in shown + err


@each_kind
def test_a_lost_answer_is_not_called_unsaved(hub, ident) -> None:
    for path in (f"{_STRATEGY}/approve", _GATE, _P_BELIEF, _P_META, DECIDE):
        hub.answer(path, 502, {})
    code, _shown, err = hub.run("approve", ident)
    assert code == Exit.BACKEND and len(hub.sent()) == 1
    assert "coco pending list" in err and "may have" in err


# --- kinds for the web app, and ids ------------------------------------------------------


@pytest.mark.parametrize("word", ["approve", "reject"])
@pytest.mark.parametrize("kind,resolve", [("C", "deeplink"), ("Z", "inline"), ("B", "coming_soon")])
def test_other_kinds_are_shown_but_answered_in_the_web_app(hub, word, kind, resolve) -> None:
    hub.items = [_item(kind, ADVICE, "Try LinkedIn", preview="More replies.", resolveKind=resolve)]
    code, shown, _err = hub.run("show", "cccc")
    assert code == Exit.OK
    assert "Try LinkedIn" in shown and "More replies." in shown and f"{hub.api.url}/tasks" in shown
    code, _shown, err = hub.run(word, "cccc")
    assert (code, hub.sent()) == (Exit.BACKEND, [])
    assert f"{hub.api.url}/tasks" in err


def test_a_paused_strategy_names_its_command(hub) -> None:
    code, _shown, err = hub.run("approve", PAUSED)
    assert (code, hub.sent()) == (Exit.BACKEND, [])
    assert f"coco strategies resume {PAUSED}" in err
    hub.items[-1]["pauseReason"] = "credits_exhausted"
    _code, _shown, err = hub.run("approve", PAUSED)
    assert "coco strategies resume" not in err and "/account?tab=billing#billing-options" in err


def test_several_matches_are_listed_and_nothing_changes(hub) -> None:
    hub.items[1]["itemId"] = DRAFT[:-1] + "9"
    code, _shown, err = hub.run("approve", "aaaa")
    assert (code, hub.sent()) == (Exit.BACKEND, [])
    assert "2 pending items match 'aaaa'" in err and DRAFT in err and hub.items[1]["itemId"] in err


@pytest.mark.parametrize("ref,text", [("aaa", "too short"), ("12345678", "no pending item matches")])
def test_a_wrong_id(hub, ref, text) -> None:
    code, _shown, err = hub.run("show", ref)
    assert code == Exit.BACKEND and text in err


# --- JSON, and text from the server ------------------------------------------------------


def test_json_for_the_read_commands(hub) -> None:
    _code, shown, _err = hub.run("list", "--json", terminal=False)
    rows = json.loads(shown)["pending"]
    assert [row["itemId"] for row in rows] == [*(i["itemId"] for i in hub.items), WRITE]
    assert rows[-1]["taskRef"] == TASK and rows[-1]["expiresAt"] == hub.write["expiresAt"]
    _code, shown, _err = hub.run("show", GATE, "--json", terminal=False)
    got = json.loads(shown)
    assert got["item"] == hub.items[1] and got["content"] == hub.gate


def test_json_hides_what_the_text_hides(hub) -> None:
    secret = {"headers": {"Cookie": "sid=plain-cookie"}, "note": "password=hunter2", "token": "abc123"}
    hub.gate["payload"] = {"inputs": secret}
    hub.write["display"] = {"host": "x.co", "body_preview": secret}
    hub.draft["config"] = secret
    hub.items[0]["title"] = "password=hunter2"
    for argv in (["list"], ["show", GATE], ["show", WRITE], ["show", DRAFT]):
        code, shown, _err = hub.run(*argv, "--json", terminal=False)
        assert code == Exit.OK and json.loads(shown)
        for text in ("plain-cookie", "hunter2", "abc123"):
            assert text not in shown, argv


def test_an_empty_list_says_so_only_on_a_terminal(hub) -> None:
    hub.items = []
    hub.answer("/api/tasks", 200, {"tasks": []})
    assert hub.run("list") == (Exit.OK, "nothing waits for you\n", "")
    assert hub.run("list", terminal=False) == (Exit.OK, "", "")


def test_server_text_is_cleaned_and_redacted(hub) -> None:
    bad = "hi\x1b[31m coco_cli_SECRET password=hunter2"
    for item in hub.items:
        item.update(title=bad, preview=bad)
    hub.draft.update(name=bad, config={"objective": bad, "token": "abc123"})
    hub.gate["payload"] = {"summary": bad, "tool_name": bad, "inputs": {"api_key": "abc123", "x": bad}}
    hub.belief.update(statement=bad, rationale=bad)
    hub.meta.update(rationale=bad)
    hub.write.update(toolName=bad, display={"host": bad, "path": bad, "body_preview": {"token": "abc123"}})
    for argv in (["list"], *(["show", i["itemId"]] for i in hub.items), ["show", WRITE]):
        code, shown, err = hub.run(*argv)
        assert code == Exit.OK and "hi" in shown
        for secret in ("\x1b", "SECRET", "hunter2", "abc123"):
            assert secret not in shown + err, argv


@pytest.mark.parametrize("display", [
    {"path": "/a" * 250 + "…"}, {"body_preview": {"a": {"b": "<truncated>"}}},
    {"body_preview": {"_preview_truncated": True}}, {"body_preview": {"a": ["x", "long…"]}},
])
def test_a_cut_by_the_server_is_announced(hub, display) -> None:
    assert "cut by the server" not in hub.run("show", WRITE)[1]
    hub.write["display"] = display
    assert "cut by the server" in hub.run("show", WRITE)[1]


# --- the line at the start of a chat -----------------------------------------------------


def _waits(text: str) -> list[str]:
    return [line for line in text.splitlines() if "wait" in line]


def _counted(fake_api):
    def step() -> None:
        _until(lambda: any(r["path"].startswith("/api/tasks?") for r in fake_api.requests))
        _looked(fake_api)()
    return step


@pytest.fixture
def items(backend, fake_api):  # noqa: F811
    """The rows of /api/tasks/pending; no captured write waits."""
    rows: list[dict] = []
    fake_api.handlers["/api/tasks/pending"] = lambda _req: (200, {"pending": rows})
    fake_api.handlers["/api/tasks"] = lambda _req: (200, {"tasks": []})
    return rows


def test_the_start_counts_reviews_and_other_items_in_one_line(chat, items, fake_api, capsys) -> None:  # noqa: F811
    """B1 and M1 are in both lists, and are counted once."""
    items += [_item("D", "B1", "b"), _item("F", "M1", "m"), _item("A", DRAFT, "x"), _item("B", GATE, "y")]
    chat(_counted(fake_api), "hello")
    assert _waits(capsys.readouterr().out) == [
        "2 reviews wait for your answer (/review), 2 other items wait (coco pending list)"
    ]


def test_the_start_without_reviews(chat, backend, items, fake_api, capsys) -> None:  # noqa: F811
    backend.open = {"beliefs": [], "meta": []}
    items.append(_item("A", DRAFT, "x"))
    chat(_counted(fake_api), "hello")
    assert _waits(capsys.readouterr().out) == ["1 item waits for you (coco pending list)"]


def test_the_start_says_nothing_when_nothing_waits(chat, backend, items, fake_api, capsys) -> None:  # noqa: F811
    backend.open = {"beliefs": [], "meta": []}
    chat(_counted(fake_api), "hello")
    assert _waits(capsys.readouterr().out) == []

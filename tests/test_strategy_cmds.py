"""COC-2381: the strategies commands offer what the web app offers, and say what they do."""

from __future__ import annotations

import io
import json
from urllib.parse import parse_qs, urlsplit

import pytest

from coco.__main__ import main
from coco.config import Exit
from coco.creds import save

LIVE = "1a2b3c4d-0000-4000-8000-000000000001"
DRAFT = "1a2b9999-0000-4000-8000-000000000002"
PAUSED = "5e6f7a8b-0000-4000-8000-000000000003"
DONE = "7c7c7c7c-0000-4000-8000-000000000004"
OLD = "9d9d9d9d-0000-4000-8000-000000000005"
COPY = "c0c0c0c0-0000-4000-8000-000000000006"
JWT = "eyJhbGciOi.eyJzdWIiOi.c2lnbmF0dXJl"
APPROVES = "This approves the draft and starts it."


def _row(ident: str, name: str, status: str, **extra) -> dict:
    config = {"title": "Old title", "type": "outbound", "_version": 3, **extra.pop("config", {})}
    return {
        "id": ident, "name": name, "type": "outbound", "status": status, "config": config,
        "schedule_expr": None, "next_run_at": None, "archived_at": None, "act_on_schedule": False,
        **extra,
    }


class _Keyboard(io.StringIO):
    """Typed lines on a terminal; `before` runs at the moment of the answer."""

    before = None

    def isatty(self) -> bool:
        return True

    def readline(self, *args):
        if self.before is not None:
            self.before()
        return super().readline(*args)


class _Hub:
    """The fake API with five strategies; `run` gives (exit code, stdout, stderr)."""

    def __init__(self, api, capsys, monkeypatch) -> None:
        self.api, self.capsys, self.monkeypatch = api, capsys, monkeypatch
        self.before = None
        self.rows = [
            _row(LIVE, "Warm leads", "monitored", schedule_expr="0 9 * * 1",
                 next_run_at="2026-12-21T09:00:00+00:00", last_run_at="2026-12-14T09:00:05+00:00"),
            _row(DRAFT, "New play", "pending_approval"),
            _row(PAUSED, "Win back", "paused", schedule_expr="0 9 * * *",
                 next_run_at="2026-12-15T09:00:00+00:00"),
            _row(DONE, "Old play", "stopped"),
            _row(OLD, "Shelf", "monitored", archived_at="2026-12-01T00:00:00+00:00"),
        ]
        api.handlers["/api/strategies"] = lambda _req: (200, self.rows)
        for row in self.rows:
            self.answer(row["id"], "", 200, row)
            for action in ("pause", "resume", "stop", "rename", "archive", "unarchive"):
                self.answer(row["id"], "/" + action, 200, {"ok": True, "strategyId": row["id"]})
            self.answer(row["id"], "/duplicate", 200, {"ok": True, "strategyId": COPY})
            self.answer(row["id"], "/run-now", 200, {"ok": True, "runId": "RUN1"})
            self.answer(row["id"], "/schedule", 200, row)
            self.answer(row["id"], "/versions/2/restore", 200, {"success": True})

    def row(self, ident: str) -> dict:
        return next(row for row in self.rows if row["id"] == ident)

    def answer(self, ident: str, action: str, status: int, body) -> None:
        self.api.handlers[f"/api/strategies/{ident}{action}"] = lambda _req: (status, body)

    def run(self, *argv: str, typed: str = "y\n", terminal: bool = True):
        keyboard = _Keyboard(typed) if terminal else io.StringIO(typed)
        if terminal:
            keyboard.before = self.before
        self.monkeypatch.setattr("sys.stdin", keyboard)
        code = main(["strategies", *argv, "--app", self.api.url])
        shown = self.capsys.readouterr()
        return code, shown.out, shown.err

    def writes(self) -> list[tuple]:
        return [
            (row["method"], row["path"].removeprefix("/api/strategies/"), row["body"])
            for row in self.api.requests
            if row["method"] != "GET" and row["path"].startswith("/api/strategies")
        ]


@pytest.fixture
def hub(fake_api, cfg_home, capsys, monkeypatch):
    save(fake_api.url, {"refreshToken": "coco_cli_RT"})
    return _Hub(fake_api, capsys, monkeypatch)


# argv, question, result, write, a strategy whose status does not permit it (None: each does)
ACTIONS = [
    (("run", LIVE), "run strategy 'Warm leads' now?", "queued a run of strategy 'Warm leads'",
     ("POST", "/run-now", {}), PAUSED),
    (("pause", LIVE), "pause strategy 'Warm leads'?", "paused strategy 'Warm leads'",
     ("POST", "/pause", {}), PAUSED),
    (("resume", PAUSED), "resume strategy 'Win back'?", "resumed strategy 'Win back'",
     ("POST", "/resume", {}), LIVE),
    (("stop", PAUSED), "This cannot be undone: stop strategy 'Win back'?",
     "stopped strategy 'Win back'", ("POST", "/stop", {}), DRAFT),
    (("rename", LIVE, " Hot leads "), "rename strategy 'Warm leads' to 'Hot leads'?",
     "renamed strategy 'Warm leads' to 'Hot leads'", ("POST", "/rename", {"name": "Hot leads"}), OLD),
    (("duplicate", DONE), "duplicate strategy 'Old play' as a draft?",
     f"duplicated strategy 'Old play' as a draft: {COPY}", ("POST", "/duplicate", {}), None),
    (("archive", LIVE),
     "archive strategy 'Warm leads' (scheduled runs stop until you unarchive it)?",
     "archived strategy 'Warm leads'", ("POST", "/archive", {}), OLD),
    (("unarchive", OLD), "unarchive strategy 'Shelf'?", "unarchived strategy 'Shelf'",
     ("POST", "/unarchive", {}), LIVE),
    (("schedule", LIVE, "--cron", "0 9 * * 1-5"),
     "change the schedule of strategy 'Warm leads': from 0 9 * * 1 to 0 9 * * 1-5 (time zone: UTC)?",
     "changed the schedule of strategy 'Warm leads'",
     ("PATCH", "/schedule", {"expectedVersion": 3, "scheduleExpr": "0 9 * * 1-5"}), PAUSED),
    (("restore", DRAFT, "v2"), "restore version 2 of strategy 'New play'?",
     "restored version 2 of strategy 'New play'", ("POST", "/versions/2/restore", {}), LIVE),
]
each_action = pytest.mark.parametrize(
    "argv,question,result,write,wrong", ACTIONS, ids=[a[0][0] for a in ACTIONS]
)


# --- each write ----------------------------------------------------------------------------


@each_action
def test_a_write_asks_with_the_title_and_is_sent_once(
    hub, argv, question, result, write, wrong
) -> None:
    method, action, body = write
    assert hub.run(*argv) == (0, result + "\n", f"{question} [y/N] ")
    assert hub.writes() == [(method, argv[1] + action, body)]


@each_action
def test_a_refused_question_sends_nothing(hub, argv, question, result, write, wrong) -> None:
    code, out, err = hub.run(*argv, "--yes", typed="n\n")  # a terminal always asks
    assert (code, out) == (0, "")
    assert err == f"{question} [y/N] cancelled\n"
    assert hub.writes() == []


@each_action
def test_without_a_terminal_a_write_needs_yes(hub, argv, question, result, write, wrong) -> None:
    code, out, err = hub.run(*argv, typed="", terminal=False)
    assert (code, out) == (1, "")
    assert "confirmation required; pass --yes" in err
    assert hub.writes() == []
    assert hub.run(*argv, "--yes", typed="", terminal=False) == (
        0, result + "\n", "--yes: skipping confirmation\n"
    )
    assert len(hub.writes()) == 1


@pytest.mark.parametrize(
    "argv,wrong", [(a[0], a[4]) for a in ACTIONS if a[4]], ids=[a[0][0] for a in ACTIONS if a[4]]
)
def test_a_wrong_status_is_refused_before_the_question(hub, argv, wrong) -> None:
    code, out, err = hub.run(argv[0], wrong, *argv[2:])
    assert (code, out) == (1, "")
    assert err.startswith(f"'{hub.row(wrong)['name']}' is ")
    assert "[y/N]" not in err
    assert hub.writes() == []


@each_action
def test_the_answer_of_the_server(hub, argv, question, result, write, wrong) -> None:
    hub.answer(argv[1], write[1], 200, {"ok": True, "status": "x"})
    code, out, _err = hub.run(*argv, "--json")
    assert (code, json.loads(out)) == (0, {"ok": True, "status": "x"})

    hub.answer(argv[1], write[1], 409, {"detail": "Cannot do this to an archived strategy"})
    code, out, err = hub.run(*argv)  # the status changed after the question
    assert (code, out) == (1, "")
    assert err.endswith("Cannot do this to an archived strategy\n")


def test_an_archived_strategy_can_only_be_unarchived_or_duplicated(hub) -> None:
    more = {"rename": ["x"], "restore": ["2"], "schedule": ["--cron", "0 1 * * *"]}
    for sub in ("run", "pause", "resume", "stop", "rename", "schedule", "restore", "archive"):
        code, _out, err = hub.run(sub, OLD, *more.get(sub, []))
        assert (code, err) == (1, "'Shelf' is archived; you can only unarchive or duplicate it\n")
    assert hub.writes() == []


@pytest.mark.parametrize(
    "name,reason",
    [("  ", "Name is required"), ("x" * 201, "Name must be 200 characters or fewer")],
)
def test_rename_checks_the_name_as_the_web_app_does(hub, name, reason) -> None:
    assert hub.run("rename", LIVE, name) == (1, "", reason + "\n")
    assert hub.writes() == []


# --- run on a draft ------------------------------------------------------------------------


def test_run_on_a_draft_says_that_it_approves(hub) -> None:
    code, out, err = hub.run("run", DRAFT)
    assert err == f"{APPROVES} Run strategy 'New play' now? [y/N] "
    assert (code, out) == (0, "approved the draft and queued a run of strategy 'New play'\n")
    assert hub.writes() == [("POST", DRAFT + "/run-now", {})]


def test_a_refused_draft_is_not_approved(hub) -> None:
    code, out, err = hub.run("run", DRAFT, "--yes", typed="n\n")
    assert (code, out) == (0, "")
    assert err.startswith(APPROVES) and err.endswith("cancelled\n")
    assert hub.writes() == []


@pytest.mark.parametrize("flags", [(), ("--yes",)])
def test_without_a_terminal_a_draft_is_never_approved(hub, flags) -> None:
    code, out, err = hub.run("run", DRAFT, *flags, typed="y\n", terminal=False)
    assert (code, out) == (1, "")
    assert "'New play' is a draft" in err and "terminal" in err
    assert hub.writes() == []


def test_the_question_uses_the_status_that_the_server_has_now(hub) -> None:
    """The list is a little older than the strategy itself: the strategy decides."""
    stale = [{**row, "status": "monitored"} for row in hub.rows]
    hub.api.handlers["/api/strategies"] = lambda _req: (200, stale)
    _code, _out, err = hub.run("run", DRAFT[:8], typed="n\n")
    assert err.startswith(APPROVES)


@pytest.mark.parametrize("change", [{"status": "rejected"}, {"config": {"title": "Other plan"}}])
def test_a_draft_that_changed_during_the_question_is_not_approved(hub, change) -> None:
    hub.before = lambda: hub.row(DRAFT).update(change)
    code, out, err = hub.run("run", DRAFT)
    assert (code, out) == (1, "")
    assert "'New play' changed while the question was open. Nothing was started." in err
    assert hub.writes() == []


# --- schedule ------------------------------------------------------------------------------


def test_schedule_shows_the_schedule(hub) -> None:
    trigger = {"type": "scheduled", "schedule_expr": "0 9 * * 1", "timezone": "Europe/Berlin"}
    hub.row(LIVE)["config"]["triggers"] = [trigger]
    code, out, err = hub.run("schedule", LIVE)
    assert (code, err) == (0, "")
    assert out.splitlines() == [
        "strategy: Warm leads (monitored)",
        "schedule: 0 9 * * 1 (Mondays at 09:00), time zone: Europe/Berlin",
        "next run: 2026-12-21 09:00 UTC",
        "scheduled actions: off (monitoring only)",
    ]
    assert json.loads(hub.run("schedule", LIVE, "--json")[1]) == hub.row(LIVE)
    assert "schedule: Not scheduled\nnext run: -\n" in hub.run("schedule", DRAFT)[1]


def test_schedule_changes_the_scheduled_actions(hub) -> None:
    code, _out, err = hub.run("schedule", LIVE, "--scheduled-actions", "on")
    assert code == 0
    assert err == "change the schedule of strategy 'Warm leads': scheduled actions on? [y/N] "
    assert hub.writes() == [
        ("PATCH", LIVE + "/schedule", {"expectedVersion": 3, "actOnSchedule": True})
    ]


def test_a_version_conflict_is_one_sentence_and_no_second_try(hub) -> None:
    detail = "config version mismatch: expected 3, found 4"
    hub.answer(LIVE, "/schedule", 409, {"detail": detail})
    code, out, err = hub.run("schedule", LIVE, "--cron", "0 8 * * *", "--yes", terminal=False)
    assert (code, out) == (1, "")
    assert err == (
        "--yes: skipping confirmation\n"
        "The strategy changed in the meantime, so the schedule was not changed. "
        "Look at it with `coco strategies schedule`, then try again.\n"
    )
    assert len(hub.writes()) == 1


def test_the_same_schedule_is_not_written_again(hub) -> None:
    code, out, err = hub.run("schedule", LIVE, "--cron", "0 9 * * 1", "--scheduled-actions", "off")
    assert (code, err) == (0, "The schedule is already like this; nothing was changed.\n")
    assert "schedule: 0 9 * * 1 " in out
    assert hub.writes() == []


def test_a_wrong_cron_expression_gives_the_sentence_of_the_server(hub) -> None:
    hub.answer(LIVE, "/schedule", 400, {"detail": "Invalid cron schedule: hourly"})
    code, _out, err = hub.run("schedule", LIVE, "--cron", "hourly")
    assert code == 1
    assert "Invalid cron schedule: hourly" in err
    assert hub.run("schedule", LIVE, "--cron", " ")[0] == 1
    assert len(hub.writes()) == 1


# --- list, show, runs, versions ------------------------------------------------------------


def test_list_shows_schedule_last_run_and_next_run(hub) -> None:
    code, out, _err = hub.run("list", "--include-archived")
    assert code == 0
    assert out.splitlines() == [
        (f"{LIVE}\tmonitored\tWarm leads\t0 9 * * 1\tlast run: 2026-12-14 09:00 UTC"
         "\tnext run: 2026-12-21 09:00 UTC"),
        f"{DRAFT}\tpending_approval\tNew play\tNot scheduled\tlast run: never\tnext run: -",
        # the server keeps the old date of a paused strategy, but this run does not start
        f"{PAUSED}\tpaused\tWin back\t0 9 * * *\tlast run: never\tnext run: -",
        f"{DONE}\tstopped\tOld play\tNot scheduled\tlast run: never\tnext run: -",
        f"{OLD}\tmonitored, archived\tShelf\tNot scheduled\tlast run: never\tnext run: -",
    ]


def test_show_prints_the_plan_as_text_and_announces_each_cut(hub) -> None:
    step = {"step_id": "s1", "name": "Find leads", "description": "d" * 300 + "END",
            "inputs": {"api_key": "sk-secret"}}
    hub.row(LIVE)["config"].update(
        objective=f"Win \x1b[2Jback {JWT[:12]}\x07{JWT[12:]}", execution_steps=[step],
        risks=["password=hunter2"], fallback_path="Ask Ada",
    )
    code, out, _err = hub.run("show", LIVE)
    lines = out.splitlines()
    assert code == 0
    assert lines[:5] == [
        "STRATEGY  Warm leads  (outbound, v3)", f"id: {LIVE}", "status: monitored",
        "schedule: 0 9 * * 1 (Mondays at 09:00), time zone: UTC", "next run: 2026-12-21 09:00 UTC",
    ]
    assert "objective: Win [2Jback ***" in lines
    assert any(line.startswith("  - Find leads; step_id: s1") for line in lines)
    assert any("cut here, hidden characters: " in line for line in lines)
    assert "not shown: fallback_path" in lines
    assert lines[-1] == f"see all: coco strategies show {LIVE} --full"

    full = hub.run("show", LIVE, "--full")[1]
    assert "END" in full and "fallback_path: Ask Ada" in full
    assert "cut here" not in full and "not shown" not in full and "see all" not in full
    for text in (out, full):
        assert "sk-secret" not in text and "hunter2" not in text and JWT not in text
        assert "\x1b" not in text and "\x07" not in text and "_version" not in text
        assert '{"' not in text.splitlines()[0]
    assert json.loads(hub.run("show", LIVE, "--json")[1])["config"]["fallback_path"] == "Ask Ada"


@pytest.mark.parametrize("config", [None, {}, {"execution_steps": None}, {"triggers": "x"}])
def test_show_without_a_plan(hub, config) -> None:
    hub.row(DRAFT)["config"] = config
    code, out, _err = hub.run("show", DRAFT)
    assert code == 0
    assert out.splitlines()[2] == "status: pending approval"
    assert "No plan steps yet." in out.splitlines()


def test_runs_lists_the_runs_and_says_that_there_are_more(hub) -> None:
    runs = [
        {"id": "R2", "status": "queued", "triggerSource": "manual", "error": None,
         "createdAt": "2026-12-14T11:00:00+00:00", "startedAt": None, "finishedAt": None},
        {"id": "R1", "status": "stopped", "triggerSource": "scheduled",
         "error": {"code": "strategy_paused", "api_key": "sk-secret", "reason": "credits"},
         "startedAt": "2026-12-14T09:00:05+00:00", "finishedAt": "2026-12-14T10:30:00+01:00"},
    ]
    hub.answer(LIVE, "/runs", 200, {"runs": runs, "nextOffset": 2})
    code, out, err = hub.run("runs", LIVE, "--limit", "2", "--offset", "0")
    assert code == 0
    assert out.splitlines() == [
        "R2\tqueued\tmanual\tcreated: 2026-12-14 11:00 UTC\tfinished: -",
        ("R1\tstopped\tscheduled\tstarted: 2026-12-14 09:00 UTC\tfinished: 2026-12-14 09:30 UTC"
         "\terror: strategy_paused; api_key=[redacted]; reason: credits"),
    ]
    assert err == "There are more runs; see them with --offset 2\n"
    assert parse_qs(urlsplit(hub.api.requests[-1]["path"]).query) == {"limit": ["2"], "offset": ["0"]}
    assert json.loads(hub.run("runs", LIVE, "--json")[1])["nextOffset"] == 2


def test_versions_lists_the_versions(hub) -> None:
    versions = [
        {"version": 2, "change_type": "edit", "author": "agent", "snapshot": {"config": {}},
         "captured_at": "2026-12-14T09:00:00+00:00"},
        {"version": 1, "change_type": "create", "author": "user", "snapshot": {},
         "created_at": "2026-12-13T09:00:00+00:00"},
    ]
    hub.answer(DRAFT, "/versions", 200, {"versions": versions})
    code, out, _err = hub.run("versions", DRAFT)
    assert code == 0
    assert out.splitlines() == [
        "v2\tedit\tagent\t2026-12-14 09:00 UTC", "v1\tcreate\tuser\t2026-12-13 09:00 UTC",
    ]
    assert json.loads(hub.run("versions", DRAFT, "--json")[1]) == {"versions": versions}


def test_restore_takes_only_a_version_number(hub) -> None:
    with pytest.raises(SystemExit) as stopped:
        hub.run("restore", DRAFT, "latest")
    assert stopped.value.code == Exit.USAGE
    assert hub.writes() == []


# --- short id ------------------------------------------------------------------------------


@each_action
def test_a_short_id_finds_the_one_strategy(hub, argv, question, result, write, wrong) -> None:
    sub, ident, *rest = argv
    for short in (ident[:5], ident[:13].upper()):
        assert hub.run(sub, short, *rest) == (0, result + "\n", f"{question} [y/N] ")
    assert [path for _m, path, _b in hub.writes()] == [ident + write[1]] * 2


@each_action
def test_several_matches_are_listed_and_nothing_changes(
    hub, argv, question, result, write, wrong
) -> None:
    code, out, err = hub.run(argv[0], "1a2b", *argv[2:])
    assert (code, out) == (1, "")
    assert err.splitlines() == [
        "2 strategies match '1a2b'; type more characters of the id:",
        f"{LIVE}\tmonitored\tWarm leads", f"{DRAFT}\tpending_approval\tNew play",
    ]
    assert hub.writes() == []


@pytest.mark.parametrize(
    "ident,reason",
    [
        ("ffff", "no strategy matches 'ffff'; see `coco strategies list`"),
        ("1a2", "'1a2' is too short; use at least 4 characters of the strategy id"),
    ],
)
def test_an_id_without_a_match_gives_a_sentence(hub, ident, reason) -> None:
    for argv in (("show", ident), ("stop", ident), ("runs", ident)):
        assert hub.run(*argv) == (1, "", reason + "\n")
    assert hub.writes() == []


def test_a_title_cannot_print_controls_or_tokens(hub) -> None:
    for row in hub.rows[:2]:
        row["name"] = f"A\x1b[2J\nB {JWT[:12]}\x07{JWT[12:]}"
    for argv in (("pause", LIVE), ("pause", "1a2b"), ("schedule", LIVE), ("list",)):
        _code, out, err = hub.run(*argv)
        shown = out + err
        assert "\x1b" not in shown and "\x07" not in shown
        assert JWT not in shown and "A[2J B ***" in shown

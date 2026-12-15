"""COC-2357: finish, decline, hand over, pause, resume, delete and repeat a task."""

from __future__ import annotations

import io
import json
from urllib.parse import quote

import pytest

from coco.__main__ import main
from coco.config import Exit
from coco.creds import save

OPEN = "todo:1a2b3c4d-0000-4000-8000-000000000001"
TWIN = "todo:1a2b9999-0000-4000-8000-000000000002"
DAILY = "todo:5e6f7a8b-0000-4000-8000-000000000003"
CRON = "cron:9c9c9c9c-0000-4000-8000-000000000004"
JWT = "eyJhbGciOi.eyJzdWIiOi.c2lnbmF0dXJl"


def _task(ref: str, title: str, *, repeats: bool = False, **extra) -> dict:
    return {
        "ref": ref, "source": ref.split(":")[0], "title": title, "boardStatus": "open",
        "owner": "coco", "isScheduled": repeats, **extra,
    }


def _by_ref(ref: str, action: str = "") -> str:
    return f"/api/tasks/by-ref/{quote(ref, safe='')}{action}"


class _Board:
    """The fake API with four tasks; `run` gives (exit code, stdout, stderr)."""

    def __init__(self, api, capsys, monkeypatch) -> None:
        self.api, self.capsys, self.monkeypatch = api, capsys, monkeypatch
        self.tasks = [
            _task(OPEN, "Call Ada"), _task(TWIN, "Call Bob"),
            _task(DAILY, "Daily review", repeats=True), _task(CRON, "Digest", repeats=True),
        ]
        api.handlers["/api/tasks"] = lambda _req: (200, {"tasks": self.tasks})
        for task in self.tasks:
            api.handlers[_by_ref(task["ref"])] = lambda req, task=task: (
                200, {"deletedRef": task["ref"]} if req["method"] == "DELETE" else {"task": task}
            )
            for action in ("transition", "owner", "pause-schedule", "resume-schedule"):
                self.answer(task["ref"], "/" + action, 200, {"task": task})
            self.answer(task["ref"], "/execute", 200, {"runId": "RUN1", "status": "queued"})

    def answer(self, ref: str, action: str, status: int, body: dict) -> None:
        self.api.handlers[_by_ref(ref, action)] = lambda _req: (status, body)

    def run(self, *argv: str, typed: str = "y\n"):
        self.monkeypatch.setattr("sys.stdin", io.StringIO(typed))
        code = main(["tasks", *argv, "--app", self.api.url])
        shown = self.capsys.readouterr()
        return code, shown.out, shown.err

    def writes(self) -> list[tuple]:
        return [
            (row["method"], row["path"], row["body"])
            for row in self.api.requests
            if row["method"] != "GET" and row["path"].startswith("/api/tasks")
        ]


@pytest.fixture
def board(fake_api, cfg_home, capsys, monkeypatch):
    save(fake_api.url, {"refreshToken": "coco_cli_RT"})
    return _Board(fake_api, capsys, monkeypatch)


ACTIONS = [
    (("done", OPEN), "mark task 'Call Ada' done?", "marked task 'Call Ada' done",
     ("POST", "/transition", {"toStatus": "completed"})),
    (("decline", OPEN), "decline task 'Call Ada'?", "declined task 'Call Ada'",
     ("POST", "/transition", {"toStatus": "cancelled"})),
    (("owner", OPEN, "user"), "change the owner of task 'Call Ada' to User?",
     "changed the owner of task 'Call Ada' to User", ("POST", "/owner", {"owner": "user"})),
    (("owner", OPEN, "coco"), "change the owner of task 'Call Ada' to Coco?",
     "changed the owner of task 'Call Ada' to Coco", ("POST", "/owner", {"owner": "coco"})),
    (("pause", DAILY), "pause the schedule of task 'Daily review'?",
     "paused the schedule of task 'Daily review'", ("POST", "/pause-schedule", {})),
    (("resume", DAILY), "resume the schedule of task 'Daily review'?",
     "resumed the schedule of task 'Daily review'", ("POST", "/resume-schedule", {})),
    (("delete", DAILY),
     "This cannot be undone: delete task 'Daily review', its schedule and its run history?",
     "deleted task 'Daily review'", ("DELETE", "", None)),
    (("execute", OPEN), "execute task 'Call Ada'?", "queued run RUN1", ("POST", "/execute", {})),
]
each_action = pytest.mark.parametrize(
    "argv,question,result,write", ACTIONS, ids=[f"{a[0][0]}-{a[0][-1][:4]}" for a in ACTIONS]
)


# --- each command --------------------------------------------------------------------------


@each_action
def test_a_command_asks_with_the_title_and_sends_one_write(
    board, argv, question, result, write
) -> None:
    method, action, body = write
    assert board.run(*argv) == (0, result + "\n", f"{question} [y/N] ")
    assert board.writes() == [(method, _by_ref(argv[1], action), body)]


@each_action
def test_a_refused_question_sends_nothing(board, argv, question, result, write) -> None:
    code, out, err = board.run(*argv, typed="n\n")
    assert (code, out) == (0, "")
    assert err.endswith("cancelled\n")
    assert board.writes() == []


@each_action
def test_without_a_terminal_a_write_needs_yes(board, argv, question, result, write) -> None:
    code, out, err = board.run(*argv, typed="")
    assert (code, out) == (1, "")
    assert "confirmation required; pass --yes" in err
    assert board.writes() == []

    assert board.run(*argv, "--yes", typed="") == (
        0, result + "\n", "--yes: skipping confirmation\n"
    )
    assert len(board.writes()) == 1


@each_action
def test_json_prints_the_answer_of_the_server(board, argv, question, result, write) -> None:
    code, out, _err = board.run(*argv, "--json", "--yes", typed="")
    task = next(t for t in board.tasks if t["ref"] == argv[1])
    expected = {
        "delete": {"deletedRef": argv[1]}, "execute": {"runId": "RUN1", "status": "queued"}
    }.get(argv[0], {"task": task})
    assert code == 0
    assert json.loads(out) == expected


@each_action
def test_a_status_that_does_not_permit_it_gives_the_sentence_of_the_server(
    board, argv, question, result, write
) -> None:
    detail = {"code": "action_conflict", "message": "Task cannot transition from executing"}
    get = board.api.handlers[_by_ref(argv[1])]
    if argv[0] == "delete":
        board.api.handlers[_by_ref(argv[1])] = lambda req: (
            (409, {"detail": detail}) if req["method"] == "DELETE" else get(req)
        )
    else:
        board.answer(argv[1], write[1], 409, {"detail": detail})
    code, out, err = board.run(*argv, "--yes", typed="")
    assert (code, out) == (1, "")
    assert err.splitlines()[-1] == "Task cannot transition from executing"


def test_owner_takes_only_coco_or_user(board) -> None:
    with pytest.raises(SystemExit) as stopped:
        board.run("owner", OPEN, "ada")
    assert stopped.value.code == Exit.USAGE
    assert board.writes() == []


# --- the actions that the web app does not offer -------------------------------------------


@pytest.mark.parametrize("sub", ["pause", "resume", "delete"])
def test_only_an_own_repeating_task_can_be_paused_resumed_or_deleted(board, sub) -> None:
    for ref, title in ((OPEN, "Call Ada"), (CRON, "Digest")):
        code, out, err = board.run(sub, ref)
        assert (code, out) == (1, "")
        assert err.startswith(f"you can {sub} only your own repeating tasks; '{title}' is not one")
        assert ("coco tasks decline" in err) == (sub == "delete" and ref == OPEN)
        assert "[y/N]" not in err
    assert board.writes() == []


def test_a_repeating_task_cannot_be_executed(board) -> None:
    code, out, err = board.run("execute", DAILY)
    assert (code, out) == (1, "")
    assert err == "'Daily review' is a repeating task: it runs on its schedule, not by `execute`\n"
    assert board.writes() == []


@pytest.mark.parametrize("sub,words", [("done", "mark done"), ("decline", "decline")])
def test_only_an_own_task_that_does_not_repeat_can_be_done_or_declined(board, sub, words) -> None:
    board.tasks[0]["supportsLifecycleActions"] = False  # isBareTodo of the web app
    for ref, title in ((DAILY, "Daily review"), (CRON, "Digest"), (OPEN, "Call Ada")):
        code, out, err = board.run(sub, ref)
        assert (code, out) == (1, "")
        assert err.startswith(f"you can {words} only your own tasks that do not repeat; '{title}' is not one")
        assert ("coco tasks pause" in err) == (ref == DAILY)
        assert "[y/N]" not in err
    assert board.writes() == []


@pytest.mark.parametrize(
    "sub,status,label",
    [
        ("done", "pending_decision", "Pending decision"), ("done", "in_progress", "In progress"),
        ("done", "failed", "Failed"), ("done", "cancelled", "Cancelled"),
        ("decline", "in_progress", "In progress"), ("decline", "failed", "Failed"),
        ("decline", "completed", "Completed"),
    ],
)
def test_a_status_that_the_server_refuses_is_refused_before_the_question(board, sub, status, label) -> None:
    board.tasks[0]["boardStatus"] = status
    code, out, err = board.run(sub, OPEN)
    assert (code, out) == (1, "")
    assert err == f"you cannot {sub.replace('done', 'mark done')} 'Call Ada': its status is {label}\n"
    assert board.writes() == []


@pytest.mark.parametrize("sub,status", [("decline", "pending_decision"), ("decline", "paused"), ("done", "paused")])
def test_a_status_that_the_server_permits_is_asked(board, sub, status) -> None:
    board.tasks[0]["boardStatus"] = status
    assert board.run(sub, OPEN)[0] == 0
    assert len(board.writes()) == 1


@pytest.mark.parametrize(
    "fields,reason",
    [
        ({"boardStatus": "paused"}, "is already paused. To start it again, use `coco tasks resume`"),
        ({"boardStatus": "paused", "scheduleState": "paused", "scheduleEnabled": False},
         "is already paused. To start it again, use `coco tasks resume`"),
        ({"boardStatus": "in_progress", "scheduleState": "running", "scheduleEnabled": True},
         "is not active now, so it cannot be paused"),
        ({"scheduleState": "scheduled", "scheduleEnabled": False}, "is not active now, so it cannot be paused"),
    ],
)
def test_only_an_active_schedule_can_be_paused(board, fields, reason) -> None:
    board.tasks[2].update(fields)
    assert board.run("pause", DAILY) == (1, "", f"the schedule of 'Daily review' {reason}\n")
    assert board.writes() == []


def test_an_active_schedule_is_paused(board) -> None:
    board.tasks[2].update({"scheduleState": "scheduled", "scheduleEnabled": True})
    assert board.run("pause", DAILY)[0] == 0
    assert len(board.writes()) == 1


# --- short ref -----------------------------------------------------------------------------


@each_action
def test_a_short_ref_finds_the_one_task(board, argv, question, result, write) -> None:
    sub, ref, *rest = argv
    for short in (ref[5:13], ref[:13]):
        assert board.run(sub, short, *rest) == (0, result + "\n", f"{question} [y/N] ")
    assert [path for _m, path, _b in board.writes()] == [_by_ref(ref, write[1])] * 2


def test_show_takes_a_short_ref(board) -> None:
    for ref in ("1a2b3", "1A2B3C4D", "todo:1a2b3", OPEN[5:], OPEN, OPEN.upper()):
        code, out, _err = board.run("show", ref)
        assert code == 0, ref
        assert f"ref: {OPEN}\n" in out, ref


@each_action
def test_several_matches_are_listed_and_nothing_changes(
    board, argv, question, result, write
) -> None:
    code, out, err = board.run(argv[0], "1a2b", *argv[2:])
    assert (code, out) == (1, "")
    assert err.splitlines() == [
        "2 tasks match '1a2b'; type more characters of the id:",
        f"{OPEN}\topen\tCall Ada", f"{TWIN}\topen\tCall Bob",
    ]
    assert board.writes() == []


@pytest.mark.parametrize(
    "ref,reason",
    [
        ("ffff", "no task matches 'ffff'; see `coco tasks list`"),
        ("cron:1a2b", "no task matches 'cron:1a2b'; see `coco tasks list`"),
        ("1a2", "'1a2' is too short; use at least 4 characters of the task id"),
        ("todo:", "'todo:' is too short; use at least 4 characters of the task id"),
    ],
)
def test_a_ref_without_a_match_gives_a_sentence(board, ref, reason) -> None:
    for sub in ("done", "show"):
        assert board.run(sub, ref) == (1, "", reason + "\n")
    assert board.writes() == []


def test_a_full_ref_that_does_not_exist_gives_the_sentence_of_the_server(board) -> None:
    ref = OPEN[:-1] + "9"
    board.answer(ref, "", 404, {"detail": {"code": "task_not_found", "message": "Task not found"}})
    assert board.run("done", ref) == (1, "", "Task not found\n")


def test_a_title_cannot_print_controls_or_tokens(board) -> None:
    for task in board.tasks[:2]:
        task["title"] = f"A\x1b[2J\nB {JWT[:12]}\x07{JWT[12:]}"
    for ref in (OPEN, "1a2b"):
        _code, out, err = board.run("done", ref)
        shown = out + err
        assert "\x1b" not in shown and "\x07" not in shown
        assert JWT not in shown and "A[2J B ***" in shown


def test_an_expired_login_at_the_lookup_says_so(board) -> None:
    board.api.handlers["/api/auth/cli/refresh"] = lambda _req: (401, {"detail": "invalid_grant"})
    code, out, err = board.run("done", "1a2b3")
    assert (code, out) == (2, "")
    assert "coco login" in err


# --- create --------------------------------------------------------------------------------


def _create(board, *flags: str, typed: str = "y\n"):
    board.api.handlers["/api/tasks"] = lambda _req: (200, {"task": {"ref": OPEN}})
    result = board.run("create", "Review", *flags, typed=typed)
    return result, [body for _method, _path, body in board.writes()]


def test_create_sends_impact_and_effort(board) -> None:
    (code, _out, err), bodies = _create(board, "--impact", "80", "--effort", "xl")
    assert code == 0
    assert bodies == [{"title": "Review", "impact": 80, "effort": "XL"}]
    assert err == "create task 'Review'? [y/N] "


@pytest.mark.parametrize(
    "flags,zone", [((), "UTC"), (("--timezone", "Europe/Berlin"), "Europe/Berlin")]
)
def test_create_repeat_says_the_time_zone_before_the_question(board, flags, zone) -> None:
    (code, _out, err), bodies = _create(board, "--repeat", "weekly on Tue at 14:30", *flags)
    assert code == 0
    assert bodies == [
        {"title": "Review", "schedule": {"recurrence": "weekly on Tue at 14:30"},
         "scheduleTimezone": zone}
    ]
    assert err.splitlines() == [
        (f"repeats: weekly on Tue at 14:30 (time zone: {zone}); "
         "estimated cost: one full agent turn each run"),
        "create task 'Review'? [y/N] ",
    ]


def test_create_repeat_says_the_time_zone_with_yes_too(board) -> None:
    (code, _out, err), _bodies = _create(board, "--repeat", "daily", "--yes", typed="")
    assert code == 0
    assert "(time zone: UTC)" in err.splitlines()[0]


def test_a_time_zone_without_repeat_is_a_usage_error(board, capsys) -> None:
    with pytest.raises(SystemExit) as stopped:
        _create(board, "--timezone", "Europe/Berlin")
    assert stopped.value.code == Exit.USAGE
    assert "--timezone needs --repeat" in capsys.readouterr().err
    assert board.writes() == []


def test_a_wrong_repeat_names_the_permitted_forms(board) -> None:
    detail = {"code": "invalid_schedule", "message": "Unsupported schedule: hourly"}
    board.api.handlers["/api/tasks"] = lambda _req: (422, {"detail": detail})
    code, out, err = board.run("create", "Review", "--repeat", "hourly", "--yes", typed="")
    assert (code, out) == (1, "")
    assert err.splitlines()[-2:] == [
        "Unsupported schedule: hourly",
        ("--repeat takes daily, weekdays, weekly on <day> or monthly on <1-31>, each with "
         "an optional `at HH:MM`"),
    ]

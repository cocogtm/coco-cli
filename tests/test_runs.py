"""COC-2382: what ran, in which state, and why it failed: `coco runs list`, `tasks show`, `tasks runs`."""

from __future__ import annotations

import io
import json
import sys
from urllib.parse import parse_qs, quote, urlsplit

import pytest

from coco.__main__ import main
from coco.creds import save

PLAY = "todo:1a2b3c4d-0000-4000-8000-000000000001"
DIGEST = "cron:9c9c9c9c-0000-4000-8000-000000000004"
R1 = "aaaa1111-0000-4000-8000-000000000011"
R2 = "aaaa2222-0000-4000-8000-000000000012"
R3 = "bbbb3333-0000-4000-8000-000000000013"
STRATEGY = f"strategy_run:{R3}"
JWT = "eyJhbGciOi.eyJzdWIiOi.c2lnbmF0dXJl"
OUTCOME = {"kind": "todo_execution", "result": "failed", "reason": "agent_error", "summary": "Gmail said no"}


def _at(clock: str) -> str:
    return f"2026-12-14T{clock}+00:00"


def _run(ident: str, status: str, start: str | None = "09:00:00", end: str | None = "09:02:05", **extra) -> dict:
    """A row of the task detail (RunResponse)."""
    return {
        "id": ident, "source": "todo", "taskRef": PLAY, "status": status, "live": False,
        "result": None, "error": None, "durationSeconds": None, "createdAt": _at("08:59:00"),
        "startedAt": start and _at(start), "finishedAt": end and _at(end), **extra,
    }


def _row(ident: str, kind: str, name: str, status: str, start: str | None, end: str | None, **extra) -> dict:
    """A row of the list of all runs (RunListItemResponse)."""
    return {
        "id": ident, "kind": kind, "taskRef": PLAY, "name": name, "status": status,
        "startedAt": start and _at(start), "finishedAt": end and _at(end),
        "result": None, "error": None, "nextRun": None, **extra,
    }


def _step(seq: int, kind: str, clock: str, payload: dict, tool: str | None = None, step: str | None = None) -> dict:
    return {
        "seq": seq, "eventType": kind, "stepId": step, "viaTool": tool, "payload": payload,
        "creditDelta": None, "ts": _at(clock),
    }


def _by_ref(ref: str, tail: str = "") -> str:
    return f"/api/tasks/by-ref/{quote(ref, safe='')}{tail}"


class _Hub:
    """The fake API with tasks and their runs; `run` gives (exit code, stdout, stderr)."""

    def __init__(self, api, capsys, monkeypatch) -> None:
        self.api, self.capsys, self.monkeypatch = api, capsys, monkeypatch
        self.all: list[dict] = []
        self.sleeps = 0
        tasks = [{"ref": ref, "title": "Send recap", "boardStatus": "open"} for ref in (PLAY, DIGEST, STRATEGY)]
        api.handlers["/api/tasks"] = lambda _req: (200, {"tasks": tasks})
        api.handlers["/api/tasks/runs"] = self._page

    def _page(self, req: dict):
        query = {k: v[0] for k, v in parse_qs(urlsplit(req["path"]).query).items()}
        rows = [r for r in self.all if query.get("kind") in (None, r["kind"])]
        start = int(query.get("offset", 0))
        return 200, {"runs": rows[start:start + int(query.get("limit", 50))]}

    def task(self, ref: str, runs: list[dict], **events: list[dict]) -> None:
        """`events`: R1=[...] gives the steps of one run."""
        detail = {"task": {"ref": ref, "title": "Send recap"}, "runs": runs, "events": [], "pendingApprovals": []}
        self.api.handlers[_by_ref(ref)] = lambda _req: (200, detail)
        for name, rows in events.items():
            path = _by_ref(ref, f"/runs/{globals()[name]}/events")
            self.api.handlers[path] = lambda _req, rows=rows: (200, {"events": rows})

    def between(self, *changes) -> None:
        """One change of the server for each wait of the command; a wait too many fails the test."""
        left = list(changes)

        def sleep(_seconds: float) -> None:
            self.sleeps += 1
            assert left, "the command still waits"
            left.pop(0)()

        self.monkeypatch.setattr("time.sleep", sleep)

    def run(self, *argv: str, terminal: bool = False):
        self.monkeypatch.setattr("sys.stdin", io.StringIO(""))
        self.monkeypatch.setattr(sys.stdout, "isatty", lambda: terminal, raising=False)
        try:
            code = main([*argv, "--app", self.api.url])
        except SystemExit as stop:
            code = stop.code
        shown = self.capsys.readouterr()
        return code, shown.out, shown.err

    def paths(self) -> list[str]:
        return [r["path"] for r in self.api.requests if not r["path"].startswith("/api/auth/")]


@pytest.fixture
def hub(fake_api, cfg_home, capsys, monkeypatch):
    save(fake_api.url, {"refreshToken": "coco_cli_RT"})
    yield _Hub(fake_api, capsys, monkeypatch)
    writes = [r for r in fake_api.requests if r["method"] != "GET" and not r["path"].startswith("/api/auth/")]
    assert writes == []  # each command of this file only reads


# --- coco runs list ------------------------------------------------------------------------


def test_the_list_says_what_ran_and_why_it_failed(hub) -> None:
    hub.all = [
        _row(R1, "cron", "Nightly sync", "ok", None, "10:00:00", taskRef=DIGEST, result='{"rows": 7}'),
        _row(R2, "play", "Send recap", "failed", "09:00:00", "09:02:05", result=json.dumps(OUTCOME)),
        _row(R3, "strategy", "Find\tleads", "stopped", "08:00:00", "08:00:12", taskRef=STRATEGY,
             error='{"code": "strategy_paused", "reason": "credits"}'),
        _row("R4", "play", "Call Ada", "running", "07:00:00", None),
    ]
    code, out, err = hub.run("runs", "list")
    assert (code, err) == (0, "")
    assert out.splitlines() == [
        (f"{R1}\tok\tcron\tNightly sync\tstarted: -\tfinished: 2026-12-14 10:00 UTC\tduration: -"
         f"\ttask: {DIGEST}"),
        (f"{R2}\tfailed\tplay\tSend recap\tstarted: 2026-12-14 09:00 UTC\tfinished: 2026-12-14 09:02 UTC"
         f"\tduration: 2m 5s\ttask: {PLAY}\terror: agent_error; Gmail said no"),
        (f"{R3}\tstopped\tstrategy\tFind leads\tstarted: 2026-12-14 08:00 UTC\tfinished: 2026-12-14 08:00 UTC"
         f"\tduration: 12s\ttask: {STRATEGY}\terror: strategy_paused; reason: credits"),
        (f"R4\trunning\tplay\tCall Ada\tstarted: 2026-12-14 07:00 UTC\tfinished: -\tduration: -"
         f"\ttask: {PLAY}"),
    ]


def test_a_reason_that_the_server_cut_is_still_shown(hub) -> None:
    whole = json.dumps({**OUTCOME, "summary": "Zürich said no. " + "x" * 400}, sort_keys=True)
    hub.all = [_row(R2, "play", "Send recap", "failed", "09:00:00", "09:02:05", result=whole[:299] + "…")]
    error = hub.run("runs", "list")[1].split("\terror: ")[1]
    assert error.startswith("agent_error; Zürich said no. xxx")
    assert error.endswith("x…\n")


def test_an_unknown_state_and_kind_are_shown_as_they_are(hub) -> None:
    hub.all = [_row(R1, "swarm", "New thing", "half_done", "09:00:00", "09:01:00")]
    assert hub.run("runs", "list")[1].startswith(f"{R1}\thalf_done\tswarm\tNew thing\t")


def test_the_list_says_when_there_are_more(hub) -> None:
    hub.all = [_row(f"R{n}", "play", "Play", "ok", "09:00:00", "09:01:00") for n in range(5)]
    code, out, err = hub.run("runs", "list", "--limit", "2", "--offset", "1")
    assert code == 0
    assert [line.split("\t")[0] for line in out.splitlines()] == ["R1", "R2"]
    assert err == "There are more runs; see them with --offset 3\n"
    assert json.loads(hub.run("runs", "list", "--limit", "2", "--json")[1])["nextOffset"] == 2
    # the last page is full, and nothing comes after it
    assert hub.run("runs", "list", "--limit", "2", "--offset", "3")[2] == ""
    assert json.loads(hub.run("runs", "list", "--limit", "5", "--json")[1])["nextOffset"] is None


def test_the_default_page_is_the_page_of_the_web_app(hub) -> None:
    hub.all = [_row(f"R{n}", "play", "Play", "ok", "09:00:00", "09:01:00") for n in range(51)]
    _code, out, err = hub.run("runs", "list")
    assert len(out.splitlines()) == 50
    assert "--offset 50" in err


def test_kind_is_a_filter_of_the_server(hub) -> None:
    hub.all = [_row(R1, "cron", "Sync", "ok", None, "10:00:00"), _row(R2, "play", "Recap", "ok", "09:00:00", None)]
    assert [x.split("\t")[0] for x in hub.run("runs", "list", "--kind", "Play")[1].splitlines()] == [R2]
    assert "kind=play" in hub.paths()[-1]
    wrong = {"detail": [{"loc": ["query", "kind"], "msg": "Input should be 'strategy', 'play' or 'cron'"}]}
    hub.api.handlers["/api/tasks/runs"] = lambda _req: (422, wrong)
    assert hub.run("runs", "list", "--kind", "x") == (1, "", "kind: must be strategy, play or cron\n")


def test_empty_lists_speak_only_on_a_terminal(hub) -> None:
    hub.task(PLAY, [])
    for argv, line in ((("runs", "list"), "no runs found\n"), (("tasks", "runs", PLAY), "no runs yet\n")):
        assert hub.run(*argv) == (0, "", "")
        assert hub.run(*argv, terminal=True) == (0, line, "")


# --- coco tasks show, coco tasks runs <ref> ------------------------------------------------


def _seven() -> list[dict]:
    """As the server sends them: first the runs of the to-do, then those of its schedule."""
    cron = [
        _run(f"cccc000{n}-0000-4000-8000-000000000000", "ok", None, None, source="cron",
             createdAt=_at(f"1{n}:00:00"), durationSeconds=61.4)
        for n in (3, 2, 1, 0)
    ]
    return [_run(R2, "failed", result=OUTCOME), _run(R1, "completed", "08:00:00", "08:01:00"),
            _run(R3, "queued", None, None, createdAt=_at("07:00:00")), *cron]


def test_show_prints_the_last_runs_with_state_time_and_error(hub) -> None:
    hub.task(PLAY, _seven())
    code, out, _err = hub.run("tasks", "show", PLAY)
    assert code == 0
    lines = out.splitlines()
    assert "runs: 7" in lines
    last = lines[lines.index("last runs:") + 1:]
    assert last == [
        *(f"cccc000{n}-0000-4000-8000-000000000000\tok\tcron\tstarted: -\tfinished: 2026-12-14 1{n}:00 UTC"
          "\tduration: 1m 1s" for n in (3, 2, 1, 0)),
        (f"{R2}\tfailed\tplay\tstarted: 2026-12-14 09:00 UTC\tfinished: 2026-12-14 09:02 UTC"
         "\tduration: 2m 5s\terror: agent_error; Gmail said no"),
        f"2 older runs; see all: coco tasks runs {PLAY}",
    ]


def test_show_without_runs_has_no_empty_heading(hub) -> None:
    hub.task(PLAY, [])
    assert "last runs" not in hub.run("tasks", "show", PLAY)[1]


def test_task_runs_lists_all_runs_newest_first(hub) -> None:
    hub.task(PLAY, _seven())
    for ref in (PLAY, "1a2b3", "1A2B3C4D"):
        code, out, err = hub.run("tasks", "runs", ref)
        assert (code, err) == (0, "")
        assert [line.split("\t")[0][:8] for line in out.splitlines()] == [
            "cccc0003", "cccc0002", "cccc0001", "cccc0000", "aaaa2222", "aaaa1111", "bbbb3333",
        ]
    assert out.splitlines()[-1] == (
        f"{R3}\tqueued\tplay\tcreated: 2026-12-14 07:00 UTC\tfinished: -\tduration: -"
    )
    shown = json.loads(hub.run("tasks", "runs", PLAY, "--json")[1])
    assert [run["id"] for run in shown["runs"]][4:] == [R2, R1, R3]
    assert shown["runs"][4]["result"]["summary"] == "Gmail said no"


# --- coco tasks runs <ref> <run> -----------------------------------------------------------

STEPS = [
    _step(1, "todo_run.tool", "09:00:10", {"args": {"q": "Ada"}, "result": {"rows": 3}}, tool="crm_search"),
    _step(2, "todo_run.tool", "09:01:00", {"args": {}, "result": {"error": "Gmail said no"}}, tool="send_email"),
    _step(3, "todo_run.write_deferred", "09:01:01", {"provider": "gmail", "why": "soft_denied"}, tool="send_email"),
    _step(4, "todo_run.failed", "09:02:05", OUTCOME),
]
STEP_LINES = [
    "1\tcrm_search\ttodo_run.tool\t2026-12-14 09:00 UTC\tresult: rows: 3",
    "2\tsend_email\ttodo_run.tool\t2026-12-14 09:01 UTC\terror: Gmail said no",
    ("3\tsend_email\ttodo_run.write_deferred\t2026-12-14 09:01 UTC"
     "\tresult: provider: gmail; why: soft_denied"),
    "4\tcoco\ttodo_run.failed\t2026-12-14 09:02 UTC\terror: agent_error; Gmail said no",
]


def test_a_run_prints_each_step_with_its_result_or_error(hub) -> None:
    hub.task(PLAY, _seven(), R2=STEPS)
    for run in (R2, "aaaa2", "AAAA2222"):
        code, out, err = hub.run("tasks", "runs", PLAY, run)
        assert (code, err) == (0, "")
        assert out.splitlines()[0].startswith(f"{R2}\tfailed\tplay\t")
        assert out.splitlines()[1:] == STEP_LINES
    shown = json.loads(hub.run("tasks", "runs", PLAY, R2, "--json")[1])
    assert shown["run"]["id"] == R2
    assert shown["events"][0]["payload"]["args"] == {"q": "Ada"}


def test_the_steps_of_a_strategy_run(hub) -> None:
    steps = [
        _step(1, "strategy_step.succeeded", "09:00:10", {"status": "succeeded", "inputs": {"a": 1},
              "outputs": {"leads": ["Ada", "Bob"]}}, tool="hubspot.search", step="find_leads"),
        _step(2, "strategy_step.staged", "09:01:00", {"status": "staged", "inputs": {}, "outputs": {},
              "error": {"code": "needs_review", "message": "No email"}}, step="write"),
        _step(3, "strategy_step.awaiting_approval", "09:01:00", {"status": "awaiting_approval"}, step="send"),
    ]
    hub.task(STRATEGY, [_run(R3, "awaiting_approval", end=None, source="strategy")], R3=steps)
    _code, out, _err = hub.run("tasks", "runs", STRATEGY, R3)
    assert out.splitlines()[0].split("\t")[1:3] == ["awaiting_approval", "strategy"]
    assert out.splitlines()[1:] == [
        ("1\tfind_leads\tstrategy_step.succeeded\t2026-12-14 09:00 UTC\ttool: hubspot.search"
         '\tresult: leads: ["Ada", "Bob"]'),
        "2\twrite\tstrategy_step.staged\t2026-12-14 09:01 UTC\terror: needs_review; message: No email",
        "3\tsend\tstrategy_step.awaiting_approval\t2026-12-14 09:01 UTC",
    ]


def test_a_scheduled_run_has_no_steps_and_is_not_asked_for_them(hub) -> None:
    run = {**_seven()[3], "result": {"reason": "Nothing new"}}
    hub.task(PLAY, [run])
    _code, out, _err = hub.run("tasks", "runs", PLAY, run["id"])
    assert out.splitlines()[1:] == ["No step detail for scheduled runs.", "result: Nothing new"]
    assert not [path for path in hub.paths() if path.endswith("/events")]


def test_a_run_without_steps_says_so(hub) -> None:
    hub.task(PLAY, [_run(R1, "queued", None, None)], R1=[])
    assert hub.run("tasks", "runs", PLAY, R1)[1].splitlines()[1:] == ["No steps recorded."]


def test_a_long_result_says_what_is_cut(hub) -> None:
    step = _step(1, "todo_run.tool", "09:00:10", {"result": "y" * 1000}, tool="crm_search")
    hub.task(PLAY, [_run(R1, "completed")], R1=[step])
    line = hub.run("tasks", "runs", PLAY, R1)[1].splitlines()[1]
    assert line.endswith("y" * 700 + " ... (cut here, hidden characters: 300; see all with --json)")
    assert "y" * 1000 in hub.run("tasks", "runs", PLAY, R1, "--json")[1]


def test_a_wrong_run_id_gives_a_sentence(hub) -> None:
    hub.task(PLAY, [_run(R1, "completed"), _run(R2, "failed", "08:00:00")])
    assert hub.run("tasks", "runs", PLAY, "ffff") == (1, "", "no run matches 'ffff'; see `coco runs list`\n")
    assert hub.run("tasks", "runs", PLAY, "aa")[2] == (
        "'aa' is too short; use at least 4 characters of the run id\n"
    )
    code, out, err = hub.run("tasks", "runs", PLAY, "aaaa")
    assert (code, out) == (1, "")
    assert err.splitlines() == [
        "2 runs match 'aaaa'; type more characters of the id:",
        f"{R1}\tcompleted\t2026-12-14 09:00 UTC", f"{R2}\tfailed\t2026-12-14 08:00 UTC",
    ]


# --- --follow ------------------------------------------------------------------------------


def test_follow_prints_each_new_step_once_until_the_end(hub) -> None:
    hub.task(PLAY, [_run(R2, "queued", None, None)], R2=[])
    hub.between(
        lambda: hub.task(PLAY, [_run(R2, "running", end=None)], R2=STEPS[:1]),
        lambda: hub.task(PLAY, [_run(R2, "running", end=None)], R2=STEPS[:3]),
        lambda: hub.task(PLAY, [_run(R2, "failed", result=OUTCOME)], R2=STEPS),
    )
    code, out, err = hub.run("tasks", "runs", PLAY, R2, "--follow")
    assert code == 0
    assert out.splitlines() == [
        *STEP_LINES, f"run {R2} ended: failed, duration: 2m 5s, error: agent_error; Gmail said no",
    ]
    assert err.splitlines() == [
        f"Waiting for the end of run {R2}. Ctrl-C stops only the wait, not the run.",
        "state: queued", "state: running", "state: failed",
    ]


def test_follow_prints_a_strategy_step_when_it_has_its_result(hub) -> None:
    """The server keeps one row for a step and changes its state: a running step has no result yet."""

    def step(seq: int, state: str, clock: str, **outputs) -> dict:
        payload = {"status": state, "inputs": {}, "outputs": outputs}
        return _step(seq, f"strategy_step.{state}", clock, payload, step="find")

    running = _run(R3, "running", end=None, source="strategy")
    hub.task(STRATEGY, [running], R3=[step(1, "running", "09:00:00"), step(2, "running", "09:00:00")])
    hub.between(  # two parallel steps with the same name; the second one is ready first
        lambda: hub.task(STRATEGY, [running], R3=[step(1, "running", "09:00:00"), step(2, "succeeded", "09:01:00", b=2)]),
        lambda: hub.task(STRATEGY, [running], R3=[step(1, "succeeded", "09:02:00", a=1), step(2, "succeeded", "09:01:00", b=2)]),
        lambda: hub.task(STRATEGY, [_run(R3, "stopped", source="strategy")], R3=[
            step(1, "succeeded", "09:02:00", a=1), step(2, "succeeded", "09:01:00", b=2),
            step(3, "awaiting_approval", "09:02:01"),
        ]),
    )
    lines = hub.run("tasks", "runs", STRATEGY, R3, "--follow")[1].splitlines()
    assert [line.split("\t")[-1] for line in lines[:2]] == ["result: b: 2", "result: a: 1"]
    assert "strategy_step.awaiting_approval" in lines[2]  # the end shows also what never got ready
    assert lines[3:] == [f"run {R3} ended: stopped, duration: 2m 5s"]


def test_follow_takes_the_newest_run_and_an_ended_run_does_not_wait(hub) -> None:
    hub.task(PLAY, [_run(R1, "completed", "08:00:00", "08:01:00"), _run(R2, "completed")], R2=STEPS[:1])
    hub.between()
    out = hub.run("tasks", "runs", PLAY, "--follow")[1]
    assert out.splitlines() == [STEP_LINES[0], f"run {R2} ended: completed, duration: 2m 5s"]
    hub.task(PLAY, [])
    assert hub.run("tasks", "runs", PLAY, "--follow") == (1, "", "this task has no run yet\n")


def test_a_run_that_waits_for_an_approval_has_not_ended(hub) -> None:
    """The server sets finishedAt on it all the same (todo_executor._finalize_run)."""
    hub.task(PLAY, [_run(R2, "awaiting_approval")], R2=[])
    hub.between(lambda: hub.task(PLAY, [_run(R2, "completed")], R2=[]))
    _code, out, err = hub.run("tasks", "runs", PLAY, R2, "--follow")
    assert "state: awaiting_approval (it waits for you: coco pending list)" in err.splitlines()
    assert out == f"run {R2} ended: completed, duration: 2m 5s\n"


def test_an_unknown_state_ends_the_wait_only_with_an_end_time(hub) -> None:
    hub.task(PLAY, [_run(R2, "half_done", end=None)], R2=[])
    hub.between(lambda: hub.task(PLAY, [_run(R2, "half_done")], R2=[]))
    assert hub.run("tasks", "runs", PLAY, R2, "--follow")[1] == f"run {R2} ended: half_done, duration: 2m 5s\n"
    assert hub.sleeps == 1


def test_ctrl_c_ends_only_the_wait(hub) -> None:
    def ctrl_c() -> None:
        raise KeyboardInterrupt

    hub.task(PLAY, [_run(R2, "running", end=None)], R2=STEPS[:1])
    hub.between(ctrl_c)
    code, out, err = hub.run("tasks", "runs", PLAY, R2, "--follow")
    assert (code, out) == (130, STEP_LINES[0] + "\n")
    assert err.splitlines()[-1] == (
        f"stopped waiting; the run goes on. See it again: coco tasks runs {PLAY} {R2} --follow"
    )


def test_a_short_network_problem_does_not_end_the_wait(hub) -> None:
    def broken() -> None:
        hub.api.handlers[_by_ref(PLAY)] = lambda _req: (503, {})

    hub.task(PLAY, [_run(R2, "running", end=None)], R2=STEPS[:1])
    hub.between(broken, lambda: None, lambda: hub.task(PLAY, [_run(R2, "completed")], R2=STEPS[:1]))
    code, out, err = hub.run("tasks", "runs", PLAY, R2, "--follow")
    assert code == 0
    assert out.splitlines() == [STEP_LINES[0], f"run {R2} ended: completed, duration: 2m 5s"]
    assert err.count("HTTP 503; trying again") == 1


def test_follow_gives_up_when_the_server_stays_away_or_the_task_is_gone(hub) -> None:
    def answer(status: int, body: dict):
        hub.api.handlers[_by_ref(PLAY)] = lambda _req: (status, body)

    hub.task(PLAY, [_run(R2, "running", end=None)], R2=[])
    hub.between(lambda: answer(503, {}), *[lambda: None] * 40)
    code, _out, err = hub.run("tasks", "runs", PLAY, R2, "--follow")
    assert (code, err.splitlines()[-1]) == (1, "HTTP 503")
    for status, body, line in (
        (404, {"detail": {"code": "task_not_found", "message": "Task not found"}}, "Task not found"),
        (200, {"task": {}, "runs": []}, "this run does not exist any more"),
    ):
        hub.task(PLAY, [_run(R2, "running", end=None)], R2=[])
        hub.between(lambda status=status, body=body: answer(status, body))
        code, _out, err = hub.run("tasks", "runs", PLAY, R2, "--follow")
        assert (code, err.splitlines()[-1]) == (1, line)


def test_follow_with_json_prints_one_answer_at_the_end(hub) -> None:
    hub.task(PLAY, [_run(R2, "running", end=None)], R2=STEPS[:1])
    hub.between(lambda: hub.task(PLAY, [_run(R2, "failed", result=OUTCOME)], R2=STEPS))
    _code, out, _err = hub.run("tasks", "runs", PLAY, R2, "--follow", "--json")
    shown = json.loads(out)
    assert (shown["run"]["status"], len(shown["events"])) == ("failed", 4)


# --- what may be printed -------------------------------------------------------------------


def test_no_token_and_no_control_character_is_printed(hub) -> None:
    bad = f"A\x1b[2J password=hunter2 {JWT} coco_cli_SECRET1"
    secret = {"api_key": "sk-123456", "note": bad, "code": "Auth-Code-77"}
    run = _run(R2, "failed", error=secret, result=secret)
    steps = [
        _step(1, "todo_run.tool", "09:00:10", {"args": secret, "result": secret}, tool=bad),
        _step(2, "strategy_step.failed", "09:00:10", {"error": secret, "outputs": secret}, step=bad),
        _step(3, "todo_run.failed", "09:00:10", {"summary": bad}),
    ]
    hub.task(PLAY, [run], R2=steps)
    hub.all = [
        _row(R2, "play", bad, "failed", None, None, error=json.dumps(secret)),
        _row(R1, "play", bad, "failed", None, None, result=json.dumps(secret)[:-9] + "…"),
    ]
    for argv in (
        ("runs", "list"), ("tasks", "show", PLAY), ("tasks", "runs", PLAY), ("tasks", "runs", PLAY, R2),
        ("tasks", "runs", PLAY, R2, "--follow"),
    ):
        for flags in ((), ("--json",)):
            if argv[:2] == ("tasks", "show") and flags:
                continue  # not changed by this ticket
            code, out, err = hub.run(*argv, *flags)
            assert code == 0, argv
            for word in ("\x1b", "hunter2", JWT, "SECRET1", "sk-123456", "Auth-Code-77"):
                assert word not in out + err, (argv, flags, word)


def test_json_keeps_the_code_that_says_why(hub) -> None:
    error = {"code": "insufficient_credits"}
    hub.task(PLAY, [_run(R2, "failed", error=error)], R2=[])
    hub.all = [_row(R2, "play", "Recap", "failed", None, None, error=json.dumps(error))]
    assert json.loads(hub.run("tasks", "runs", PLAY, R2, "--json")[1])["run"]["error"] == error
    listed = json.loads(hub.run("runs", "list", "--json")[1])["runs"][0]
    assert json.loads(listed["error"]) == error


@pytest.mark.parametrize("body", [{}, {"runs": None}, []])
def test_an_answer_without_runs_is_an_error_and_not_an_empty_list(hub, body) -> None:
    hub.api.handlers["/api/tasks/runs"] = hub.api.handlers[_by_ref(PLAY)] = lambda _req: (200, body)
    for argv in (("runs", "list"), ("tasks", "runs", PLAY)):
        assert hub.run(*argv) == (1, "", "invalid response\n")

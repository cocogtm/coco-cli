"""Write commands: confirmation, pause/resume/run, create/execute, delete."""

import json
from urllib.parse import quote

import pytest

from coco.__main__ import main
from coco.creds import save

REFRESH = "coco_cli_refreshsecret"
TODO = "todo:1a2b3c4d-0000-4000-8000-000000000001"
S1 = "1a2b3c4d-0000-4000-8000-0000000000aa"
STRATEGY = "/api/strategies/" + S1
TASK = "/api/tasks/by-ref/" + quote(TODO, safe="")
ACCESS = "jwt2"


def _sign_in(app: str) -> None:
    save(
        app,
        {
            "refreshToken": REFRESH,
            "loginId": "L1",
            "name": "ada",
            "createdAt": "2026-01-01T00:00:00Z",
        },
    )


def _strategy(status: str = "monitored", ident: str = S1):
    return lambda _req: (200, {"id": ident, "name": "Alpha", "status": status})


def _hits(fake_api, path: str) -> list[dict]:
    return [row for row in fake_api.requests if row["path"].split("?")[0] == path]


def _forbid_input(_prompt: str = "") -> str:
    raise AssertionError("input called")


def test_decline_sends_nothing_and_accept_posts_pause(
    fake_api, cfg_home, capsys, monkeypatch
) -> None:
    app = fake_api.url
    _sign_in(app)
    answers = iter(["n", "n", "n", "n", "y"])
    seen: list[str] = []

    def answer(prompt: str = "") -> str:
        return next(answers)

    monkeypatch.setattr("builtins.input", answer)
    fake_api.handlers[STRATEGY] = _strategy()
    fake_api.handlers[STRATEGY + "/pause"] = lambda _req: (200, {"ok": True})
    fake_api.handlers[TASK] = lambda _req: (200, {"task": {"ref": TODO, "title": "Ship"}})

    declined = [
        (["strategies", "pause", S1, "--app", app], STRATEGY + "/pause"),
        (["tasks", "create", "Title", "--app", app], "/api/tasks"),
        (["tasks", "execute", TODO, "--app", app], TASK + "/execute"),
        (["chats", "delete", "C1", "--app", app], "/api/conversations/C1"),
    ]
    for argv, path in declined:
        code = main(argv)
        captured = capsys.readouterr()
        assert code == 0
        assert "cancelled" in captured.err
        assert _hits(fake_api, path) == []
        seen.append(captured.err)

    for text, prompt in zip(
        seen,
        ["pause strategy 'Alpha'", "create task 'Title'", "execute task 'Ship'", "delete chat C1"],
    ):
        assert f"{prompt}? [y/N]" in text

    code = main(["strategies", "pause", S1, "--reason", "r", "--note", "n", "--app", app])
    captured = capsys.readouterr()
    hits = _hits(fake_api, STRATEGY + "/pause")

    assert code == 0
    assert len(hits) == 1
    assert hits[0]["method"] == "POST"
    assert hits[0]["body"] == {"reason": "r", "note": "n"}
    assert "paused" in captured.out
    assert "pause strategy 'Alpha'? [y/N]" in captured.err
    assert cfg_home.is_dir()


def test_yes_skips_prompt_for_run_execute_and_delete(
    fake_api, cfg_home, capsys, monkeypatch
) -> None:
    app = fake_api.url
    _sign_in(app)
    monkeypatch.setattr("builtins.input", _forbid_input)
    fake_api.handlers[STRATEGY] = _strategy()
    fake_api.handlers[STRATEGY + "/run-now"] = lambda _req: (200, {"ok": True})
    fake_api.handlers[TASK] = lambda _req: (200, {"task": {"ref": TODO, "title": "Ship"}})
    fake_api.handlers[TASK + "/execute"] = lambda _req: (
        200,
        {"runId": "RUN1", "status": "queued"},
    )
    fake_api.handlers["/api/conversations/C1"] = lambda _req: (200, {"deleted": True})

    run_code = main(["strategies", "run", S1, "--yes", "--app", app])
    run_out = capsys.readouterr()
    exec_code = main(["tasks", "execute", TODO, "--yes", "--app", app])
    exec_out = capsys.readouterr()
    del_code = main(["chats", "delete", "C1", "--yes", "--app", app])
    del_out = capsys.readouterr()

    run_hits = _hits(fake_api, STRATEGY + "/run-now")
    exec_hits = _hits(fake_api, TASK + "/execute")
    del_hits = _hits(fake_api, "/api/conversations/C1")

    assert run_code == 0
    assert len(run_hits) == 1
    assert run_hits[0]["method"] == "POST"
    assert run_hits[0]["path"] == STRATEGY + "/run-now"
    assert run_hits[0]["body"] == {}
    assert "--yes" in run_out.err

    assert exec_code == 0
    assert len(exec_hits) == 1
    assert exec_hits[0]["method"] == "POST"
    assert exec_hits[0]["path"] == TASK + "/execute"
    assert exec_hits[0]["body"] == {}
    assert "--yes" in exec_out.err

    assert del_code == 0
    assert len(del_hits) == 1
    assert del_hits[0]["method"] == "DELETE"
    assert del_hits[0]["path"] == "/api/conversations/C1"
    assert del_hits[0]["body"] is None
    assert "--yes" in del_out.err
    assert cfg_home.is_dir()


def test_create_yes_json_body_and_stderr_notice(
    fake_api, cfg_home, capsys, monkeypatch
) -> None:
    app = fake_api.url
    _sign_in(app)
    monkeypatch.setattr("builtins.input", _forbid_input)
    payload = {"task": {"ref": "T1", "title": "Ship"}}
    fake_api.handlers["/api/tasks"] = lambda _req: (200, payload)

    code = main(
        [
            "tasks",
            "create",
            "Ship",
            "--yes",
            "--description",
            "d",
            "--urgency",
            "high",
            "--json",
            "--app",
            app,
        ]
    )
    captured = capsys.readouterr()
    hits = _hits(fake_api, "/api/tasks")
    rendered = json.dumps(payload, sort_keys=True, indent=2)

    assert code == 0
    assert len(hits) == 1
    assert hits[0]["method"] == "POST"
    assert hits[0]["body"] == {"title": "Ship", "description": "d", "urgency": "high"}
    assert json.loads(captured.out) == payload
    assert captured.out == rendered + "\n"
    assert "--yes" not in captured.out
    assert "--yes: skipping confirmation" in captured.err
    assert cfg_home.is_dir()


def test_write_retries_once_after_401(fake_api, cfg_home, capsys, monkeypatch) -> None:
    app = fake_api.url
    _sign_in(app)
    monkeypatch.setattr("builtins.input", _forbid_input)
    statuses: list[int] = []

    def flaky(_req: dict) -> tuple[int, dict]:
        if not statuses:
            statuses.append(401)
            return 401, {"error": "expired"}
        statuses.append(200)
        return 200, {"ok": True}

    path = STRATEGY + "/pause"
    fake_api.handlers[STRATEGY] = _strategy()
    fake_api.handlers[path] = flaky
    code = main(["strategies", "pause", S1, "--yes", "--app", app])
    captured = capsys.readouterr()
    paths = [row["path"] for row in fake_api.requests]
    pause_at = [index for index, item in enumerate(paths) if item == path]
    refresh_at = [index for index, item in enumerate(paths) if item == "/api/auth/cli/refresh"]

    assert code == 0
    assert statuses == [401, 200]
    assert len(_hits(fake_api, path)) == 2
    assert refresh_at[0] < pause_at[0] < refresh_at[1] < pause_at[1]
    assert paths.count("/api/auth/cli/refresh") == 2
    assert "paused" in captured.out
    assert cfg_home.is_dir()


def test_conflict_and_forbidden_exit_1(fake_api, cfg_home, capsys, monkeypatch) -> None:
    app = fake_api.url
    _sign_in(app)
    monkeypatch.setattr("builtins.input", _forbid_input)
    path = TASK + "/execute"
    fake_api.handlers[TASK] = lambda _req: (200, {"task": {"ref": TODO, "title": "Ship"}})
    fake_api.handlers[path] = lambda _req: (
        409,
        {"detail": {"code": "task_not_enqueuable", "message": "Task is not runnable"}},
    )

    conflict = main(["tasks", "execute", TODO, "--yes", "--app", app])
    conflict_out = capsys.readouterr()

    fake_api.handlers[path] = lambda _req: (
        403,
        {"detail": {"code": "entitlement_denied", "message": "Plan limit reached"}},
    )
    forbidden = main(["tasks", "execute", TODO, "--yes", "--app", app])
    forbidden_out = capsys.readouterr()

    assert conflict == 1
    assert "Task is not runnable" in conflict_out.err
    assert forbidden == 1
    assert forbidden != 2
    assert "Plan limit reached" in forbidden_out.err
    assert cfg_home.is_dir()


def test_eof_requires_yes_and_sends_nothing(
    fake_api, cfg_home, capsys, monkeypatch
) -> None:
    app = fake_api.url
    _sign_in(app)

    def boom(_prompt: str = "") -> str:
        raise EOFError

    monkeypatch.setattr("builtins.input", boom)
    code = main(["chats", "delete", "C1", "--app", app])
    captured = capsys.readouterr()

    assert code == 1
    assert "confirmation required" in captured.err
    assert _hits(fake_api, "/api/conversations/C1") == []
    assert cfg_home.is_dir()


def test_resume_encodes_id_and_posts_note(fake_api, cfg_home, capsys, monkeypatch) -> None:
    app = fake_api.url
    _sign_in(app)

    def answer(prompt: str = "") -> str:
        return "Yes"

    monkeypatch.setattr("builtins.input", answer)
    ident = "a/b" + "0" * 29  # as long as a full id
    encoded = quote(ident, safe="")
    path = f"/api/strategies/{encoded}/resume"
    fake_api.handlers[path] = lambda _req: (200, {})
    fake_api.handlers[f"/api/strategies/{encoded}"] = _strategy("paused", ident)

    code = main(["strategies", "resume", ident, "--note", "back", "--app", app])
    captured = capsys.readouterr()
    hits = _hits(fake_api, path)

    assert encoded.startswith("a%2Fb0")
    assert code == 0
    assert len(hits) == 1
    assert hits[0]["method"] == "POST"
    assert hits[0]["body"] == {"note": "back"}
    assert "resume strategy 'Alpha'? [y/N]" in captured.err
    assert "resumed" in captured.out
    assert REFRESH not in captured.out
    assert ACCESS not in captured.out
    assert cfg_home.is_dir()


def _delete_chat(fake_api, capsys, monkeypatch, chat_id: str) -> str:
    """The question of `coco chats delete`, answered with no."""
    _sign_in(fake_api.url)
    monkeypatch.setattr("builtins.input", lambda _prompt="": "n")
    assert main(["chats", "delete", chat_id, "--app", fake_api.url]) == 0
    assert _hits(fake_api, f"/api/conversations/{chat_id}") == []
    return capsys.readouterr().err


def test_delete_chat_asks_with_the_title(fake_api, cfg_home, capsys, monkeypatch) -> None:
    rows = [{"session_id": f"C{n}", "preview": f"Chat {n}"} for n in range(201)]
    rows[0]["preview"] = "Call\x1b[2J\nAda coco_cli_secret"

    def page(req: dict) -> tuple[int, dict]:
        query = dict(part.split("=") for part in req["path"].split("?")[1].split("&"))
        start = int(query.get("offset", 0))
        return 200, {"conversations": rows[start : start + int(query["limit"])]}

    fake_api.handlers["/api/conversations"] = page
    ask = lambda chat_id: _delete_chat(fake_api, capsys, monkeypatch, chat_id)
    assert ask("C7").startswith("delete chat 'Chat 7' (C7)? [y/N] ")
    assert ask("C200").startswith("delete chat 'Chat 200' (C200)? [y/N] ")  # not on the first page
    assert ask("C999").startswith("delete chat C999? [y/N] ")
    shown = ask("C0")
    assert "Ada" in shown and "\x1b" not in shown and "coco_cli_secret" not in shown


def test_delete_chat_without_a_list_asks_with_the_id(fake_api, cfg_home, capsys, monkeypatch) -> None:
    fake_api.handlers["/api/conversations"] = lambda _req: (502, {"detail": "Failed to load conversations"})
    assert _delete_chat(fake_api, capsys, monkeypatch, "C1").startswith("delete chat C1? [y/N] ")


@pytest.mark.parametrize("argv", [["--yes", "C1"], ["C1", "--yes"]])
def test_yes_deletes_a_chat_without_a_question_also_on_a_terminal(
    fake_api, cfg_home, capsys, monkeypatch, argv
) -> None:
    """COC-2436: the other write commands still ask on a terminal (test_strategy_cmds.py)."""
    _sign_in(fake_api.url)
    monkeypatch.setattr("coco.resources._interactive", lambda: True)
    monkeypatch.setattr("builtins.input", _forbid_input)
    fake_api.handlers["/api/conversations/C1"] = lambda _req: (200, {"deleted": True})
    assert main(["chats", "delete", *argv, "--app", fake_api.url]) == 0
    shown = capsys.readouterr()
    assert shown.out == "deleted chat C1\n"
    assert "[y/N]" not in shown.err
    assert [r["method"] for r in _hits(fake_api, "/api/conversations/C1")] == ["DELETE"]


def test_a_chat_delete_without_yes_still_asks_on_a_terminal(fake_api, cfg_home, capsys, monkeypatch) -> None:
    _sign_in(fake_api.url)
    monkeypatch.setattr("coco.resources._interactive", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _prompt="": "n")
    assert main(["chats", "delete", "C1", "--app", fake_api.url]) == 0
    assert "[y/N]" in capsys.readouterr().err
    assert _hits(fake_api, "/api/conversations/C1") == []

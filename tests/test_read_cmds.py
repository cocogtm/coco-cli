"""Read commands: strategies, tasks, chats."""

import json
from urllib.parse import parse_qs, quote, urlsplit

from coco.__main__ import main
from coco.creds import save

REFRESH = "coco_cli_refreshsecret"
ACCESS = "jwt2.payload.sig"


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


def _auth(row: dict) -> str:
    headers = {key.lower(): value for key, value in row["headers"].items()}
    return headers.get("authorization", "")


def _hits(fake_api, path: str) -> list[dict]:
    return [row for row in fake_api.requests if row["path"].split("?")[0] == path]


def test_strategies_list_bare_json_and_query(fake_api, cfg_home, capsys) -> None:
    app = fake_api.url
    _sign_in(app)
    payload = [{"status": "active", "id": "s1", "name": "Alpha"}]
    fake_api.handlers["/api/strategies"] = lambda _req: (200, payload)

    code = main(
        [
            "strategies",
            "list",
            "--json",
            "--status",
            "active",
            "--include-archived",
            "--app",
            app,
        ]
    )
    captured = capsys.readouterr()
    rendered = json.dumps(payload, sort_keys=True, indent=2)

    assert code == 0
    assert json.loads(captured.out) == payload
    assert captured.out == rendered + "\n"
    assert json.dumps(json.loads(captured.out), sort_keys=True, indent=2) == rendered
    hits = _hits(fake_api, "/api/strategies")
    assert len(hits) == 1
    assert hits[0]["method"] == "GET"
    assert _auth(hits[0]) == f"Bearer {ACCESS}"
    query = parse_qs(urlsplit(hits[0]["path"]).query)
    assert query["status"] == ["active"]
    assert query["include_archived"] == ["true"]
    assert cfg_home.is_dir()


def test_tasks_list_repeats_params_and_prints_one_line_each(fake_api, cfg_home, capsys) -> None:
    app = fake_api.url
    _sign_in(app)
    tasks = [
        {"ref": "T1", "boardStatus": "todo", "urgency": "high", "title": "One"},
        {"ref": "T2", "boardStatus": "done", "title": "Two"},
    ]
    fake_api.handlers["/api/tasks"] = lambda _req: (200, {"tasks": tasks})

    code = main(
        [
            "tasks",
            "list",
            "--board-status",
            "todo",
            "--board-status",
            "done",
            "--source",
            "a",
            "--source",
            "b",
            "--app",
            app,
        ]
    )
    captured = capsys.readouterr()
    hits = _hits(fake_api, "/api/tasks")
    query = parse_qs(urlsplit(hits[-1]["path"]).query)

    assert code == 0
    assert query["boardStatus"] == ["todo", "done"]
    assert query["source"] == ["a", "b"]
    assert captured.out.splitlines() == ["T1\ttodo\thigh\tOne", "T2\tdone\t-\tTwo"]
    assert cfg_home.is_dir()


def test_strategies_show_encodes_id_and_keeps_404_detail(fake_api, cfg_home, capsys) -> None:
    app = fake_api.url
    _sign_in(app)
    ident = "a/b?x"
    encoded = quote(ident, safe="")
    bodies = [
        (404, {"detail": "not_found"}),
        (404, {"detail": {"code": "x", "message": "Strategy not found"}}),
    ]

    def handler(_req: dict) -> tuple[int, dict]:
        return bodies.pop(0)

    fake_api.handlers[f"/api/strategies/{encoded}"] = handler

    first = main(["strategies", "show", ident, "--app", app])
    first_out = capsys.readouterr()
    second = main(["strategies", "show", ident, "--app", app])
    second_out = capsys.readouterr()
    paths = [row["path"] for row in _hits(fake_api, f"/api/strategies/{encoded}")]

    assert encoded == "a%2Fb%3Fx"
    assert paths == [f"/api/strategies/{encoded}", f"/api/strategies/{encoded}"]
    assert first == 1
    assert first_out.out == ""
    assert "not_found" in first_out.err
    assert second == 1
    assert second_out.out == ""
    assert "Strategy not found" in second_out.err
    assert cfg_home.is_dir()


def test_read_retries_once_after_401(fake_api, cfg_home, capsys) -> None:
    app = fake_api.url
    _sign_in(app)
    calls = {"n": 0}

    def flaky(_req: dict) -> tuple[int, list | dict]:
        calls["n"] += 1
        if calls["n"] == 1:
            return 401, {"error": "expired"}
        return 200, [{"id": "s1", "status": "active", "name": "Alpha"}]

    fake_api.handlers["/api/strategies"] = flaky
    code = main(["strategies", "list", "--app", app])
    captured = capsys.readouterr()
    refreshes = [row for row in fake_api.requests if row["path"] == "/api/auth/cli/refresh"]

    assert code == 0
    assert calls["n"] == 2
    assert len(refreshes) == 2
    assert len(_hits(fake_api, "/api/strategies")) == 2
    assert "s1" in captured.out
    assert cfg_home.is_dir()


def test_chats_and_task_show_omit_tokens(fake_api, cfg_home, capsys) -> None:
    app = fake_api.url
    _sign_in(app)
    preview = "p" * 70
    chats = {
        "conversations": [
            {
                "session_id": "sess-1",
                "last_updated": "2026-01-02T00:00:00Z",
                "message_count": 3,
                "preview": preview,
            }
        ]
    }
    messages = {
        "messages": [
            {"role": "user", "content": "hello"},
            {"role": "assistant", "content": {"parts": ["x"]}},
        ]
    }
    task = {
        "task": {"title": "Ship", "ref": "T9", "boardStatus": "todo", "meta": {"a": 1}},
        "runs": [{"id": "r"}],
        "events": [],
        "pendingApprovals": [{}, {}],
    }
    fake_api.handlers["/api/conversations"] = lambda _req: (200, chats)
    fake_api.handlers["/api/sessions/sess-1/messages"] = lambda _req: (200, messages)
    fake_api.handlers["/api/tasks/by-ref/T9"] = lambda _req: (200, task)

    list_code = main(["chats", "list", "--limit", "2", "--offset", "0", "--app", app])
    list_out = capsys.readouterr()
    show_code = main(["chats", "show", "sess-1", "--app", app])
    show_out = capsys.readouterr()
    task_code = main(["tasks", "show", "T9", "--app", app])
    task_out = capsys.readouterr()

    chat_hits = _hits(fake_api, "/api/conversations")
    assert list_code == 0
    assert parse_qs(urlsplit(chat_hits[-1]["path"]).query) == {"limit": ["2"], "offset": ["0"]}
    assert list_out.out.splitlines() == [
        "sess-1\t2026-01-02T00:00:00Z\t3\t" + preview[:60]
    ]
    assert show_code == 0
    assert show_out.out == 'user: hello\nassistant: {"parts":["x"]}\n'
    assert task_code == 0
    assert task_out.out == (
        "boardStatus: todo\nref: T9\ntitle: Ship\nruns: 1\nevents: 0\npendingApprovals: 2\n"
    )
    streamed = list_out.out + show_out.out + task_out.out
    assert REFRESH not in streamed
    assert ACCESS not in streamed
    assert cfg_home.is_dir()


def test_invalid_grant_deletes_login_and_exits_auth(fake_api, cfg_home, capsys) -> None:
    from coco.creds import load

    app = fake_api.url
    _sign_in(app)
    fake_api.handlers["/api/auth/cli/refresh"] = lambda _req: (401, {"detail": "invalid_grant"})
    code = main(["strategies", "list", "--app", app])
    captured = capsys.readouterr()

    assert code == 2
    assert "coco login" in captured.err
    assert load(app) is None
    assert REFRESH not in captured.out + captured.err


def test_invalid_grant_survives_unwritable_creds_store(fake_api, cfg_home, capsys, monkeypatch) -> None:
    app = fake_api.url
    _sign_in(app)
    fake_api.handlers["/api/auth/cli/refresh"] = lambda _req: (401, {"detail": "invalid_grant"})

    def boom(*_a, **_k):
        raise OSError("read-only store")

    monkeypatch.setattr("coco.creds.delete", boom)
    code = main(["strategies", "list", "--app", app])
    assert code == 2
    assert "coco login" in capsys.readouterr().err


def test_empty_lists_say_so_in_plain_mode_and_stay_empty_in_json(fake_api, cfg_home, capsys) -> None:
    app = fake_api.url
    _sign_in(app)
    fake_api.handlers["/api/strategies"] = lambda _req: (200, [])
    assert main(["strategies", "list", "--app", app]) == 0
    assert capsys.readouterr().out == "No strategies.\n"
    assert main(["strategies", "list", "--json", "--app", app]) == 0
    assert json.loads(capsys.readouterr().out) == []


def test_empty_tasks_and_chats_say_so_in_plain_mode_and_stay_empty_in_json(fake_api, cfg_home, capsys) -> None:
    app = fake_api.url
    _sign_in(app)
    fake_api.handlers["/api/tasks"] = lambda _req: (200, {"tasks": []})
    fake_api.handlers["/api/conversations"] = lambda _req: (200, {"conversations": []})
    for cmd, text in (("tasks", "No tasks.\n"), ("chats", "No chats.\n")):
        assert main([cmd, "list", "--app", app]) == 0
        assert capsys.readouterr().out == text
        assert main([cmd, "list", "--json", "--app", app]) == 0
        assert json.loads(capsys.readouterr().out) in ([], {"tasks": []}, {"conversations": []})

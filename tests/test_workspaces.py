"""COC-2384: list and switch the workspace; the choice stays after a token refresh and a restart.

The fake server has the rules of routes/workspaces.py, routes/context.py and routes/cli_auth.py: each refresh gives
the workspace of the login, and a switch needs an active membership.
"""

from __future__ import annotations

import base64
import json
import time
from types import SimpleNamespace

import pytest
from test_attach import _count_uploads as count_uploads
from test_pty import one_origin  # noqa: F401 - a fixture

from coco import aiaccounts, integrations, runs
from coco.__main__ import main
from coco.authapi import AccessToken, ApiError, ApiTimeout, WorkspaceLost
from coco.config import Exit
from coco.creds import load, save
from coco.repl import Repl

REFRESH, SWITCH, LIST = "/api/auth/cli/refresh", "/api/context/switch", "/api/workspaces"


def _token(org: str, tenant: str) -> str:
    claims = {"sub": "u-1", "org_id": org, "tenant_id": tenant, "sid": "L1"}
    return "h." + base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=") + ".s"


def _row(ident: str, name: str, org: str, tenant: str, personal: bool = False, role: str = "tenant_member") -> dict:
    return {
        "workspace_id": ident, "workspace_name": name, "org_id": org, "tenant_id": tenant, "org_name": f"{name} Org",
        "tenant_name": name, "org_role": "org_member", "tenant_role": role, "is_personal": personal,
    }


HOME = _row("11111111-0000-4000-8000-000000000001", "Ada", "o-1", "t-1", personal=True, role="tenant_admin")
TEAM = _row("22222222-0000-4000-8000-000000000002", "GTM Team", "o-2", "t-2")
CHOICE = {"orgId": "o-2", "tenantId": "t-2", "name": "GTM Team"}


class _Server:
    def __init__(self, api, url, capsys) -> None:
        self.api, self.url, self.capsys = api, url, capsys
        self.rows = [HOME, TEAM]
        self.refused: tuple[int, dict] | None = None  # the answer to a switch
        self.used: list[tuple[str, str]] = []  # (tenant of the token, title) of each created task
        api.handlers[REFRESH] = lambda _req: (200, {"token": _token("o-1", "t-1"), "expiresIn": 900})
        api.handlers[LIST] = lambda _req: (200, {"workspaces": self.rows, "capabilities": []})
        api.handlers[SWITCH] = self._switch
        api.handlers["/api/settings/u-1"] = lambda _req: (200, {"autonomyMode": "ask", "email": "a@example.com"})
        api.handlers["/api/tasks"] = self._create

    def _switch(self, req: dict) -> tuple[int, dict]:
        if self.refused is not None:
            return self.refused
        place = (req["body"]["orgId"], req["body"]["tenantId"])
        if place not in [(r["org_id"], r["tenant_id"]) for r in self.rows]:
            return 403, {"detail": "No active tenant principal"}
        return 200, {"token": _token(*place), "expires_in": 850, "principal": {}}

    def _create(self, req: dict) -> tuple[int, dict]:
        self.used.append((self.tenant(req), req["body"]["title"]))
        return 200, {"task": {"ref": "todo:1"}}

    @staticmethod
    def tenant(req: dict) -> str:
        part = req["headers"]["Authorization"].split(".")[1]
        return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))["tenant_id"]

    def choose(self) -> None:
        save(self.url, {"refreshToken": "coco_cli_RT", "loginId": "L1", "workspace": CHOICE})

    def chosen(self) -> dict | None:
        return load(self.url).get("workspace")

    def run(self, *argv: str) -> tuple[int, str, str]:
        code = main([*argv, "--app", self.url])
        shown = self.capsys.readouterr()
        return code, shown.out, shown.err

    def paths(self) -> list[str]:
        return [r["path"] for r in self.api.requests]


@pytest.fixture
def server(fake_api, cfg_home, capsys, monkeypatch):
    monkeypatch.setattr("sys.stdin.isatty", lambda: False, raising=False)
    save(fake_api.url, {"refreshToken": "coco_cli_RT", "loginId": "L1"})
    return _Server(fake_api, fake_api.url, capsys)


# --- list and switch -----------------------------------------------------------------------


def _active(out: str) -> list[str]:
    return [line.split("\t")[2] for line in out.splitlines() if line.startswith("*\t")]


def test_list_marks_the_login_workspace_first(server) -> None:
    code, out, err = server.run("workspace", "list")
    assert (code, err) == (Exit.OK, "")
    assert [line.split("\t") for line in out.splitlines()] == [
        ["*", HOME["workspace_id"], "Ada", "personal", "admin"],
        [" ", TEAM["workspace_id"], "GTM Team", "GTM Team Org", "member"],
    ]


@pytest.mark.parametrize("name", ["GTM Team", "gtm  team", TEAM["workspace_id"], "2222"])
def test_switch_changes_the_active_workspace_and_keeps_the_login(server, name) -> None:
    code, out, _err = server.run("workspace", "switch", name)
    assert code == Exit.OK and "workspace: GTM Team" in out
    assert load(server.url) == {"refreshToken": "coco_cli_RT", "loginId": "L1", "workspace": CHOICE}
    assert _active(server.run("workspace", "list")[1]) == ["GTM Team"]


def test_a_switch_back_to_the_login_workspace_stores_no_choice(server) -> None:
    server.choose()
    code, out, _err = server.run("workspace", "switch", "ada")
    assert code == Exit.OK and "workspace: Ada" in out
    assert server.chosen() is None
    assert _active(server.run("workspace", "list")[1]) == ["Ada"]


def test_json(server) -> None:
    code, out, _err = server.run("workspace", "switch", "GTM Team", "--json")
    team = {
        "id": TEAM["workspace_id"], "name": "GTM Team", "organization": "GTM Team Org", "personal": False,
        "role": "member", "active": True,
    }
    assert code == Exit.OK and json.loads(out) == {"workspace": team}
    shown = json.loads(server.run("workspace", "list", "--json")[1])["workspaces"]
    assert [row["active"] for row in shown] == [False, True] and shown[1] == team


def test_an_unknown_name_and_a_name_of_two_workspaces_change_nothing(server) -> None:
    code, _out, err = server.run("workspace", "switch", "nope")
    assert code == Exit.BACKEND and "no workspace is named 'nope'" in err
    server.rows = [HOME, TEAM, _row("33333333-0000-4000-8000-000000000003", "gtm team", "o-3", "t-3")]
    code, _out, err = server.run("workspace", "switch", "GTM Team")
    assert code == Exit.BACKEND and TEAM["workspace_id"] in err and "33333333-" in err
    assert server.chosen() is None and SWITCH not in server.paths()


@pytest.mark.parametrize("answer", [(403, {"detail": "No active tenant principal"}), (500, {})])
def test_a_switch_that_the_server_refuses_is_not_stored(server, answer) -> None:
    server.refused = answer
    code, out, _err = server.run("workspace", "switch", "GTM Team")
    assert (code, out) == (Exit.BACKEND, "") and server.chosen() is None


def test_a_token_for_another_workspace_is_not_used(server) -> None:
    server.refused = (200, {"token": _token("o-1", "t-1"), "expires_in": 900})
    code, _out, err = server.run("workspace", "switch", "GTM Team")
    assert code == Exit.BACKEND and "another workspace" in err and server.chosen() is None


# --- the choice in later commands, and after a refresh -------------------------------------


def test_the_next_command_works_in_the_chosen_workspace(server) -> None:
    server.choose()
    assert server.run("tasks", "create", "Call Ada", "--yes")[0] == Exit.OK
    assert server.used == [("t-2", "Call Ada")]


def test_the_choice_stays_after_each_refresh(server) -> None:
    now = [0.0]
    access = AccessToken(server.url, "coco_cli_RT", clock=lambda: now[0], workspace=CHOICE)
    assert access.get() == _token("o-2", "t-2")
    now[0] = 849.0  # the switched token ends at 850, so it is refreshed before that
    assert access.get() == _token("o-2", "t-2")
    access.invalidate()
    assert access.get() == _token("o-2", "t-2")
    assert server.paths() == [REFRESH, SWITCH] * 3


def test_a_401_in_the_middle_of_a_command_switches_again(server) -> None:
    server.choose()
    answers = [(401, {"detail": "expired"})]
    server.api.handlers["/api/tasks"] = lambda req: answers.pop() if answers else server._create(req)
    assert server.run("tasks", "create", "Call Ada", "--yes")[0] == Exit.OK
    assert server.used == [("t-2", "Call Ada")]


@pytest.mark.parametrize("answer", [(500, {"detail": "Principal resolution failed"}), (502, {}), (429, {})])
def test_a_passing_failure_never_falls_back_to_the_login_workspace(server, answer) -> None:
    server.choose()
    server.refused = answer
    code, out, _err = server.run("tasks", "create", "Call Ada", "--yes")
    assert (code, out) == (Exit.BACKEND, "")
    assert server.used == [] and server.chosen() == CHOICE


def test_a_403_for_a_workspace_that_is_still_listed_keeps_the_choice(server) -> None:
    server.choose()
    server.refused = (403, {"detail": "User account is paused"})
    code, _out, err = server.run("tasks", "create", "Call Ada", "--yes")
    assert code == Exit.BACKEND and "could not open the workspace 'GTM Team': User account is paused" in err
    assert server.used == [] and server.chosen() == CHOICE


def test_the_refresh_and_the_switch_share_one_time_limit(server, monkeypatch) -> None:
    limits: list[float] = []

    def post(url, *_args, timeout=10, **_kwargs):
        limits.append(timeout)
        if url.endswith(SWITCH):
            raise ApiTimeout("request timed out")
        return {"token": _token("o-1", "t-1"), "expiresIn": 900}

    monkeypatch.setattr("coco.authapi._post_json", post)
    with pytest.raises(ApiTimeout):
        AccessToken(server.url, "coco_cli_RT", workspace=CHOICE).get(timeout=2)
    assert limits[0] == 2 and 0 < limits[1] <= 2


def test_a_choice_that_is_not_readable_is_an_error(server) -> None:
    save(server.url, {"refreshToken": "coco_cli_RT", "workspace": {"orgId": "o-2"}})
    code, _out, err = server.run("tasks", "create", "Call Ada", "--yes")
    assert code == Exit.CONFIG and "coco login" in err and server.used == []


# --- access lost ---------------------------------------------------------------------------

_LOST = "You have no access to the workspace 'GTM Team' any more. The CLI now uses your login workspace: 'Ada'."


def test_lost_access_stops_the_command_and_goes_back_to_the_login_workspace(server) -> None:
    server.choose()
    server.rows = [HOME]
    code, _out, err = server.run("tasks", "create", "Call Ada", "--yes")
    assert code == Exit.BACKEND and _LOST in err and "not sent" in err
    assert server.used == [] and server.chosen() is None  # a task for the team never goes to another workspace
    code, _out, err = server.run("tasks", "create", "Call Ada", "--yes")
    assert (code, _LOST in err) == (Exit.OK, False)
    assert server.used == [("t-1", "Call Ada")]


def test_a_loss_that_the_title_lookup_finds_stops_the_delete(server) -> None:
    server.api.handlers["/api/conversations"] = lambda _req: (200, {"conversations": []})
    server.api.handlers["/api/conversations/c-1"] = lambda _req: (200, {"success": True})
    server.choose()
    server.rows = [HOME]
    code, _out, err = server.run("chats", "delete", "c-1", "--yes")
    assert code == Exit.BACKEND and err.count(_LOST) == 1 and "not sent" in err
    assert not [r for r in server.api.requests if r["method"] == "DELETE"]


def test_after_a_loss_each_request_is_refused(server) -> None:
    server.choose()
    server.rows = [HOME]
    access = AccessToken(server.url, "coco_cli_RT", workspace=CHOICE)
    for _ in range(2):  # a caller that goes on after the error does not reach the login workspace
        with pytest.raises(WorkspaceLost):
            access.request("GET", "/api/tasks")
    access.login_is_fine = True
    assert server.tenant({"headers": {"Authorization": "Bearer " + access.get()}}) == "t-1"
    assert "/api/tasks" not in server.paths()


@pytest.mark.parametrize("wait", [
    lambda access: integrations._wait(access, SimpleNamespace(name="x", title="X"), at_once=True),
    lambda access: aiaccounts._wait(access, "/api/x", "nonce", 0),
    lambda access: runs._follow(access, "todo:1", "r-1", False),
])
def test_a_loss_ends_a_wait_at_once(server, wait) -> None:
    server.choose()
    server.rows = [HOME]
    with pytest.raises(WorkspaceLost):
        wait(AccessToken(server.url, "coco_cli_RT", workspace=CHOICE))
    assert server.paths().count(REFRESH) == 1


@pytest.mark.parametrize("argv", [("workspace", "list"), ("whoami",)])
def test_list_and_whoami_say_it_and_show_the_login_workspace(server, argv) -> None:
    server.choose()
    server.rows = [HOME]
    code, out, err = server.run(*argv)
    assert code == Exit.OK and err.count(_LOST) == 1 and server.chosen() is None
    assert "Ada" in out and "GTM Team" not in out


def test_a_newer_choice_of_another_terminal_is_kept(server) -> None:
    server.choose()
    old = {"orgId": "o-9", "tenantId": "t-9", "name": "Old"}
    with pytest.raises(WorkspaceLost):
        AccessToken(server.url, "coco_cli_RT", workspace=old).get()
    assert server.chosen() == CHOICE


def test_a_failed_list_does_not_count_as_lost(server) -> None:
    server.choose()
    server.rows = [HOME]
    server.api.handlers[LIST] = lambda _req: (500, {})
    with pytest.raises(ApiError):
        AccessToken(server.url, "coco_cli_RT", workspace=CHOICE).get()
    assert server.chosen() == CHOICE


# --- whoami and the chat -------------------------------------------------------------------


def test_whoami_shows_the_workspace(server) -> None:
    assert "workspace: Ada\n" in server.run("whoami")[1]
    server.choose()
    assert "workspace: GTM Team\n" in server.run("whoami")[1]
    assert json.loads(server.run("whoami", "--json")[1])["workspace"] == "GTM Team"
    server.api.handlers[LIST] = lambda _req: (500, {})
    assert "workspace: GTM Team\n" in server.run("whoami")[1]  # the stored name


@pytest.fixture
def chat(server, fake_ws, one_origin):  # noqa: F811
    server.url = one_origin
    save(one_origin, {"refreshToken": "coco_cli_RT", "loginId": "L1"})

    def run(*lines: str) -> tuple[int, str, str]:
        typed = iter([*lines, "/quit"])
        code = Repl(one_origin, read_line=lambda _prompt: next(typed), interactive=True).run()
        shown = server.capsys.readouterr()
        return code, shown.out, shown.err

    return run


def _tenants(fake_ws) -> list[str]:
    return [_Server.tenant({"headers": {"Authorization": "Bearer " + c["token"]}}) for c in fake_ws.conns]


def test_the_chat_starts_in_the_chosen_workspace_and_names_it(server, chat, fake_ws) -> None:
    code, out, _err = chat()
    assert code == Exit.OK and out.splitlines()[0].startswith("workspace: Ada | mode: ask")
    server.choose()
    code, out, _err = chat("hello")
    assert code == Exit.OK and out.splitlines()[0].startswith("workspace: GTM Team | mode: ask")
    assert _tenants(fake_ws) == ["t-1", "t-2"]


def test_the_chat_says_that_the_access_is_lost(server, chat, fake_ws) -> None:
    server.choose()
    server.rows = [HOME]
    code, out, err = chat("hello")
    assert code == Exit.OK and err.count(_LOST) == 1
    assert "workspace: Ada | " in out
    assert _tenants(fake_ws) == ["t-1"] and server.chosen() is None


def test_a_message_for_a_lost_workspace_is_not_sent_elsewhere(server, chat, fake_ws) -> None:
    server.choose()

    def lines():
        yield "one"
        server.rows = [HOME]
        fake_ws.close_all(4401, "Token expired")
        yield "two"

    typed = lines()
    code = Repl(server.url, read_line=lambda _p: next(typed, "/quit"), interactive=True).run()
    err = server.capsys.readouterr().err
    sent = [
        (tenant, f["message"])
        for tenant, c in zip(_tenants(fake_ws), fake_ws.conns, strict=True)
        for f in c["frames"] if f["type"] == "chat"
    ]
    assert code == Exit.BACKEND  # the chat is in the lost workspace, so the session ends
    assert err.count(_LOST) == 1 and "not sent" in err and "coco login" not in err
    assert sent == [("t-2", "one")]


@pytest.mark.parametrize("after", ["two", "/attach"])
def test_a_loss_that_a_command_finds_ends_the_chat(server, chat, fake_ws, tmp_path, after) -> None:
    server.choose()
    (tmp_path / "leads.csv").write_text("a,b\n1,2\n")
    repl = None

    def lines():
        yield "one"
        server.rows = [HOME]
        repl.access.invalidate()  # as after 15 minutes: the next request refreshes and switches
        yield "/credits"
        yield after if after == "two" else f"/attach {tmp_path / 'leads.csv'}"

    typed = lines()
    repl = Repl(server.url, read_line=lambda _p: next(typed, "/quit"), interactive=True)
    code = repl.run()
    err = server.capsys.readouterr().err
    assert code == Exit.BACKEND and err.count(_LOST) == 1 and "Start `coco` again" in err
    assert [f["message"] for f in _chats(fake_ws)] == ["one"]
    assert not [p for p in server.paths() if p.startswith("/api/files")]


def test_a_loss_that_the_check_of_an_earlier_upload_finds_stops_the_next_upload(
    server, chat, fake_ws, tmp_path
) -> None:
    server.choose()
    count_uploads(server.api)
    path = tmp_path / "leads.csv"
    path.write_text("a,b\n1,2\n")
    repl = None

    def lines():
        yield f"/attach {path}"
        yield "one"
        server.rows = [HOME]
        repl.access.invalidate()
        yield f"/attach {path}"

    typed = lines()
    repl = Repl(server.url, read_line=lambda _p: next(typed, "/quit"), interactive=True)
    assert repl.run() == Exit.BACKEND
    err = server.capsys.readouterr().err
    assert err.count(_LOST) == 1 and "cannot attach" in err
    assert [f["attachments"][0]["fileId"] for f in _chats(fake_ws)] == ["F1"]
    uploads = [r for r in server.api.requests if r["path"] == "/api/files/uploads"]
    assert [server.tenant(r) for r in uploads] == ["t-2"]


def test_a_loss_found_while_the_user_types_keeps_the_line_here(server, chat, fake_ws) -> None:
    server.choose()

    def typed(_prompt: str) -> str:
        server.rows = [HOME]
        repl.access.invalidate()
        with pytest.raises(WorkspaceLost):  # a lookup in the background
            repl.access.get()
        return "for the team"

    repl = Repl(server.url, read_line=typed, interactive=True)
    assert repl.run() == Exit.BACKEND
    assert "No message was sent" in server.capsys.readouterr().err and _chats(fake_ws) == []


@pytest.fixture
def lost(server, fake_ws, one_origin):  # noqa: F811
    server.url = one_origin
    server.choose()
    server.rows = [HOME]
    return server


def _chats(fake_ws) -> list[dict]:
    return [f for c in fake_ws.conns for f in c["frames"] if f["type"] == "chat"]


@pytest.mark.parametrize("slow_start", [False, True])
@pytest.mark.parametrize("extra", [(), ("--mode", "safe"), ("--attach",)])
def test_coco_ask_does_not_send_its_message_elsewhere(lost, fake_ws, tmp_path, monkeypatch, extra, slow_start) -> None:
    if extra == ("--attach",):
        (tmp_path / "leads.csv").write_text("a,b\n1,2\n")
        extra = ("--attach", str(tmp_path / "leads.csv"))
    if slow_start:  # the start gives up before the switch; the loss is found later
        monkeypatch.setattr("coco.repl._STARTUP_BUDGET", 0.0)
    code, out, err = lost.run("ask", "Mail the team", *extra)
    assert (code, out) == (Exit.BACKEND, "")
    assert err.count(_LOST) == 1 and ("No message was sent" in err or "This request was not sent" in err)
    assert _chats(fake_ws) == []
    assert not [p for p in lost.paths() if p.startswith("/api/files")]


def test_piped_lines_are_not_sent_elsewhere(lost, fake_ws) -> None:
    typed = iter(["one", "two"])
    code = Repl(lost.url, read_line=lambda _prompt: next(typed, "/quit"), interactive=False).run()
    err = lost.capsys.readouterr().err
    assert code == Exit.BACKEND and err.count(_LOST) == 1 and "No message was sent" in err
    assert _chats(fake_ws) == []


def test_a_slow_list_does_not_hold_the_prompt(server, chat) -> None:
    def slow(_req: dict) -> tuple[int, dict]:
        time.sleep(2)
        return 200, {"workspaces": server.rows}

    server.api.handlers[LIST] = slow
    began = time.monotonic()
    code, out, _err = chat()
    assert code == Exit.OK and out.splitlines()[0].startswith("mode: ask")
    assert time.monotonic() - began < 2

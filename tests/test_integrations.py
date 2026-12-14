"""COC-2358: list, connect and disconnect the tools of Coco, with the rules and words of the web app."""

from __future__ import annotations

import io
import json
import os
import re
import signal
from pathlib import Path

import pytest
from test_mode import backend, chat  # noqa: F401 - fixtures

from coco.__main__ import main
from coco.config import Exit
from coco.creds import save

USER = "/api/integrations/mcp/user"
SECRET = "pat-na1-5ecret-value"
COCO_SIDE = "Problem on Coco's side. We are on it."
EXPIRED = "Sign-in expired. Reconnect."


def _row(name: str, title: str, **extra) -> dict:
    """A tool that nobody connected, as UserMCPStatusItem of the backend."""
    return {
        "mcpId": f"{name}-id", "name": name, "displayName": title, "status": "disconnected",
        "transportAvailable": True, "requiredEnvVars": ["X_KEY"], "billingModels": ["byok"],
        "activeMode": None, "metered": False, "availabilityStatus": "available",
        "configId": None, "ownerScope": None, "authMode": "api_key", "reauthorizationRequired": False,
        "health": "not_connected", "healthReason": None, "lastSuccessAt": None, **extra,
    }


def _on(name: str, title: str, reason: str | None = None, **extra) -> dict:
    """A connected tool; with a reason it needs attention."""
    health = {"health": "needs_attention", "healthReason": reason} if reason else {"health": "working"}
    return _row(name, title, **{
        "status": "connected", "configId": f"{name}-cfg", "ownerScope": "user", "activeMode": "byok",
        **health, **extra,
    })


def _expired(name: str, title: str, **extra) -> dict:
    return _row(name, title, **{
        "configId": f"{name}-own", "ownerScope": "user", "authMode": "oauth",
        "reauthorizationRequired": True, "health": "needs_attention",
        "healthReason": "reauthorization_required", **extra,
    })


class _Keyboard(io.StringIO):
    def isatty(self) -> bool:
        return True


class _Tools:
    """The fake API with a list of tools; `later` replaces the list, one step for each look."""

    def __init__(self, api, capsys, monkeypatch) -> None:
        self.api, self.capsys, self.monkeypatch = api, capsys, monkeypatch
        self.connected: list[dict] = []
        self.available: list[dict] = []
        self.later: list = []
        self.opened: list[str] = []
        self.looks = 0
        api.handlers[USER] = self.look
        monkeypatch.setattr("coco.openpage.open_page.__defaults__", (self.opened.append,))

    def look(self, _req: dict):
        self.looks += 1
        if self.looks > 1 and self.later:
            step = self.later.pop(0)
            if callable(step):
                return step()
            self.connected, self.available = step
        return 200, {"connected": self.connected, "available": self.available}

    def run(self, *argv: str, typed: str = "y\n", terminal: bool = True):
        self.monkeypatch.setattr("sys.stdin", (_Keyboard if terminal else io.StringIO)(typed))
        code = main(["integrations", *argv, "--app", self.api.url])
        shown = self.capsys.readouterr()
        assert SECRET not in shown.out + shown.err
        return code, shown.out, shown.err

    def connect(self, name: str, *, limit: float = 5, **how):
        self.monkeypatch.setattr("coco.integrations._EVERY", 0.01)
        self.monkeypatch.setattr("coco.integrations._WAIT", limit)
        return self.run("connect", name, **how)

    def writes(self) -> list[tuple[str, str]]:
        return [
            (r["method"], r["path"]) for r in self.api.requests
            if r["method"] != "GET" and not r["path"].startswith("/api/auth/")
        ]

    def link(self, name: str) -> str:
        return f"{self.api.url}/integrations?connect={name}"


@pytest.fixture
def tools(fake_api, cfg_home, capsys, monkeypatch):
    save(fake_api.url, {"refreshToken": "coco_cli_RT"})
    return _Tools(fake_api, capsys, monkeypatch)


# --- list ----------------------------------------------------------------------------------


def test_list_shows_each_tool_with_its_state_and_reason(tools) -> None:
    tools.connected = [
        _on("attio", "Attio"),
        _on("apollo", "Apollo", "auth_refused", ownerScope="tenant"),
        _on("coco_crm", "CRM / Database"),
    ]
    tools.available = [
        _row("notion", "Notion", transportAvailable=False, availabilityStatus="coming_soon"),
        _row("hubspot", "HubSpot"),
        _expired("gmail", "Gmail"),
    ]
    code, out, _err = tools.run("list")
    assert code == 0
    assert [line.split("\t") for line in out.splitlines()] == [
        ["apollo", "Needs attention", "Apollo", "Workspace can use", "Key refused. Reconnect to fix."],
        ["attio", "Working", "Attio", "Only you can use", "-"],
        ["coco_crm", "Working", "CRM / Database", "Your own login", "-"],
        ["hubspot", "Not connected", "HubSpot", "-", "-"],
        ["gmail", "Needs attention", "Gmail", "-", EXPIRED],
        ["notion", "Coming soon", "Notion", "-", "-"],
    ]


@pytest.mark.parametrize(
    "row,state,reason",
    [
        (_on("x", "X", "access_refused"), "Needs attention", "Access refused. Reconnect to fix."),
        (_on("x", "X", "no_tools"), "Needs attention", "No tools available. Reconnect to fix."),
        (_on("x", "X", "error"), "Needs attention", "Connection error. Reconnect."),
        (_on("x", "X", "new_code"), "Needs attention", "Connection error. Reconnect."),
        (_on("x", "X", ["odd"]), "Needs attention", "Connection error. Reconnect."),
        # a status error outranks a working health
        (_on("x", "X", status="error"), "Needs attention", "Connection error. Reconnect."),
        # an older backend sends no health
        (_on("x", "X", health=None), "Working", ""),
        (_on("x", "X", health=None, status="error"), "Needs attention", "Connection error. Reconnect."),
        (_on("x", "X", health=None, reauthorizationRequired=True), "Needs attention", EXPIRED),
        # the key of Coco, not of the user
        (_on("x", "X", "auth_refused", activeMode="coco_metered"), "Needs attention", COCO_SIDE),
        (_on("x", "X", "no_tools", metered=True), "Needs attention", COCO_SIDE),
        (_on("x", "X", "error", metered=True), "Needs attention", "Connection error. Reconnect."),
        (
            _on("hubspot", "HubSpot", status="error"), "Needs attention",
            ("HubSpot is connected but incomplete. HubSpot token access with CRM read permissions is "
             "required to continue. Disconnect and reconnect to approve it."),
        ),
    ],
)
def test_the_state_of_a_connected_tool(tools, row, state, reason) -> None:
    tools.connected = [row]
    code, out, _err = tools.run("list", "--json")
    assert code == 0
    (shown,) = json.loads(out)["integrations"]
    assert (shown["state"], shown["reason"]) == (state, reason or None)


@pytest.mark.parametrize(
    "row,state",
    [
        (_row("x", "X"), "Not connected"),
        (_row("x", "X", transportAvailable=False), "Coming soon"),
        (_row("hubspot", "X", availabilityStatus="coming_soon"), "Coming soon"),
        (_row("hubspot", "X", availabilityStatus=None), "Coming soon"),
        (_expired("gmail", "X"), "Needs attention"),
        (_expired("gmail", "X", availabilityStatus="coming_soon"), "Coming soon"),
    ],
)
def test_a_tool_that_is_not_offered_is_coming_soon(tools, row, state) -> None:
    tools.available = [row]
    _code, out, _err = tools.run("list")
    assert out.split("\t")[1] == state


@pytest.mark.parametrize("name,title", [("google_drive", "Google Drive"), ("claap", "Claap")])
def test_the_server_decides_if_a_tool_can_be_connected(tools, name, title) -> None:
    """_require_mcp_available in routes/mcp.py: graduated, or an entitlement of this user."""
    tools.available = [_row(name, title, authMode="oauth", availabilityStatus="coming_soon")]
    assert tools.run("list")[1].split("\t")[1] == "Coming soon"
    code, _out, err = tools.connect(name)
    assert code == Exit.BACKEND and f"{title} is coming soon" in err
    assert tools.opened == []
    tools.looks = 0
    tools.available = [_row(name, title, authMode="oauth", entitled=True)]
    tools.later = [([_on(name, title)], [])]
    assert tools.connect(name)[0] == 0
    assert tools.opened == [tools.link(name)]


def test_no_secret_is_printed(tools) -> None:
    """The server never sends one of these; the CLI must not depend on that."""
    leak = {
        "apiKeys": {"HUBSPOT_ACCESS_TOKEN": SECRET}, "api_keys": SECRET, "accessToken": SECRET,
        "credentials": [SECRET], "connectUrl": f"https://x.example/?code={SECRET}", "note": SECRET,
        "cocoCrmIdentity": {"pat": SECRET},
    }
    tools.connected = [_on("hubspot", "HubSpot", "auth_refused", **leak)]
    tools.available = [_row("attio", "Attio", **leak)]
    tools.api.handlers["/api/integrations/mcp/configs/hubspot-cfg"] = lambda _req: (
        200, {"status": "disabled", "configId": "hubspot-cfg", **leak}
    )
    for argv in (["list"], ["list", "--json"], ["disconnect", "hubspot"], ["disconnect", "hubspot", "--json"]):
        code, out, _err = tools.run(*argv)  # `run` looks for the secret
        assert code == 0 and out
    _code, out, _err = tools.run("list", "--json")
    assert json.loads(out)["integrations"][0] == {
        "name": "hubspot", "displayName": "HubSpot", "state": "Needs attention",
        "reason": "Key refused. Reconnect to fix.", "ownerScope": "user",
    }


def test_names_are_cleaned(tools) -> None:
    tools.connected = [_on("x\x1b[31m", "Evil\x1b]0;t\x07\n\tTool coco_cli_abc")]
    code, out, _err = tools.run("list")
    assert code == 0
    assert "\x1b" not in out and "\x07" not in out and "coco_cli_abc" not in out
    assert len(out.splitlines()) == 1 and len(out.split("\t")) == 5


@pytest.mark.parametrize("payload", [{}, {"connected": None, "available": [None, 7, {}, {"name": 3}]}])
def test_an_odd_answer_is_an_empty_list(tools, payload) -> None:
    tools.api.handlers[USER] = lambda _req: (200, payload)
    assert tools.run("list")[:2] == (0, "")


# --- names ---------------------------------------------------------------------------------


@pytest.mark.parametrize("typed", ["google_drive", "GOOGLE_Drive", "Google Drive", " google  drive "])
def test_a_tool_is_found_by_both_names_in_any_case(tools, typed) -> None:
    tools.available = [_row("gmail", "Gmail"), _row("google_drive", "Google Drive")]
    code, out, _err = tools.connect(typed, terminal=False)
    assert code == 0
    assert out == tools.link("google_drive") + "\n"


@pytest.mark.parametrize("command", ["connect", "disconnect"])
def test_an_unknown_name_lists_the_near_ones(tools, command) -> None:
    tools.connected = [_on("hubspot", "HubSpot"), _on("gmail", "Gmail")]
    tools.available = [_row("comms_content", "Content Studio")]
    code, out, err = tools.run(command, "hubspt")
    assert code == Exit.BACKEND and out == ""
    assert "no integration matches 'hubspt'" in err
    assert "hubspot\tHubSpot" in err and "gmail" not in err
    assert "comms_content\tContent Studio" in tools.run(command, "studio")[2]
    assert "`coco integrations list`" in tools.run(command, "zzz")[2]
    assert tools.opened == [] and tools.writes() == []


def test_a_display_name_of_two_tools_is_not_guessed(tools) -> None:
    tools.connected = [_on("hubspot_mcp", "HubSpot Beta"), _on("hubspot_two", "HubSpot Beta")]
    code, _out, err = tools.run("disconnect", "hubspot beta")
    assert code == Exit.BACKEND
    assert "hubspot_mcp" in err and "hubspot_two" in err
    assert tools.writes() == []


# --- connect -------------------------------------------------------------------------------


def test_connect_opens_the_page_and_waits_until_the_tool_works(tools) -> None:
    off = [_row("hubspot", "HubSpot")]
    tools.available = off
    tools.later = [([], off), ([], off), ([_on("hubspot", "HubSpot")], [])]
    code, out, err = tools.connect("HubSpot")
    assert code == 0
    assert tools.opened == [tools.link("hubspot")]
    assert out.splitlines() == [tools.link("hubspot"), "HubSpot is connected."]
    assert "Ctrl-C" in err
    assert tools.looks == 4
    assert tools.writes() == []
    assert not [r for r in tools.api.requests if "oauth/start" in r["path"]]


@pytest.mark.parametrize(
    "before",
    [
        ([], [_expired("gmail", "Gmail")]),
        # the own sign-in expired beside a healthy connection of the workspace
        ([_on("gmail", "Gmail", ownerScope="tenant", configId="shared")], [_expired("gmail", "Gmail")]),
        ([_on("gmail", "Gmail", "auth_refused")], []),
        ([_on("gmail", "Gmail", "auth_refused"), _on("gmail", "Gmail", ownerScope="tenant")], []),
    ],
    ids=["expired", "expired beside a shared one", "refused", "refused beside a shared one"],
)
def test_connect_waits_until_a_broken_tool_is_healthy(tools, before) -> None:
    tools.connected, tools.available = before
    refused = ([_on("gmail", "Gmail", "access_refused")], [])
    tools.later = [before, refused, ([_on("gmail", "Gmail"), *before[0][1:]], [])]
    code, out, err = tools.connect("gmail")
    assert code == 0
    assert tools.looks == 4
    assert out.splitlines()[-1] == "Gmail is connected."
    assert "Gmail: Needs attention. Access refused. Reconnect to fix." in err


def test_the_wait_has_an_end(tools) -> None:
    tools.available = [_expired("gmail", "Gmail")]
    code, out, err = tools.connect("gmail", limit=0.1)
    assert code == Exit.TIMEOUT
    assert out == tools.link("gmail") + "\n"
    assert "stopped waiting" in err and "Needs attention" in err
    assert "can still finish" in err and "`coco integrations list`" in err


def test_a_failed_look_does_not_end_the_wait(tools) -> None:
    tools.available = [_row("attio", "Attio")]
    tools.later = [lambda: (502, {}), ([], []), ([_on("attio", "Attio")], [])]
    assert tools.connect("attio")[0] == 0


def test_the_end_of_the_wait_names_a_failed_look(tools) -> None:
    tools.available = [_row("attio", "Attio")]
    tools.later = [lambda: (502, {})] * 1000
    code, _out, err = tools.connect("attio", limit=0.1)
    assert code == Exit.TIMEOUT and "Last error: HTTP 502." in err


def test_ctrl_c_ends_the_wait(tools) -> None:
    tools.available = [_row("attio", "Attio")]

    def press():
        os.kill(os.getpid(), signal.SIGINT)
        return 200, {"connected": [], "available": tools.available}

    tools.later = [press]
    code, _out, err = tools.connect("attio")
    assert code == 130
    assert "can still finish" in err
    assert "Traceback" not in err


def test_a_dead_login_ends_the_wait(tools) -> None:
    tools.available = [_row("attio", "Attio")]

    def revoke():
        tools.api.handlers["/api/auth/cli/refresh"] = lambda _req: (401, {"error": "invalid_grant"})
        return 401, {}

    tools.later = [revoke]
    code, _out, err = tools.connect("attio")
    assert code == Exit.AUTH
    assert "`coco login`" in err


def test_connect_without_a_terminal_prints_the_link_and_ends(tools) -> None:
    tools.available = [_row("attio", "Attio")]
    code, out, _err = tools.connect("attio", terminal=False)
    assert code == 0
    assert out == tools.link("attio") + "\n"
    assert tools.looks == 1 and tools.opened == []


def test_connect_without_a_browser_still_prints_the_link(tools, monkeypatch) -> None:
    def no_browser(_url: str):
        raise OSError

    monkeypatch.setattr("coco.openpage.open_page.__defaults__", (no_browser,))
    tools.available = [_row("attio", "Attio")]
    tools.later = [([_on("attio", "Attio")], [])]
    code, out, err = tools.connect("attio")
    assert code == 0
    assert out.splitlines()[0] == tools.link("attio")
    assert "open the link" in err


@pytest.mark.parametrize(
    "connected,available,code,text",
    [
        ([_on("attio", "Attio")], [], 0, "Attio is connected and works"),
        ([], [_row("attio", "Attio", transportAvailable=False)], 1, "Attio is coming soon"),
        # the server refuses a reconnect too
        ([], [_expired("attio", "Attio", availabilityStatus="coming_soon")], 1, "Attio is coming soon"),
        ([_on("attio", "Attio", "auth_refused", availabilityStatus="coming_soon")], [], 1, "Attio is coming soon"),
        ([_on("attio", "Attio", "auth_refused", metered=True)], [], 1, COCO_SIDE),
    ],
)
def test_connect_opens_no_page_that_cannot_help(tools, connected, available, code, text) -> None:
    tools.connected, tools.available = connected, available
    got, out, err = tools.connect("attio")
    assert got == code
    assert text in out + err
    assert tools.opened == [] and tools.looks == 1


# --- disconnect ----------------------------------------------------------------------------


def _disable(tools, path: str, answer=(200, {"status": "disabled"})) -> None:
    tools.api.handlers[path] = lambda _req: answer


def test_disconnect_asks_with_the_words_of_the_web_app(tools) -> None:
    tools.connected = [_on("hubspot", "HubSpot")]
    path = "/api/integrations/mcp/configs/hubspot-cfg"
    _disable(tools, path)
    question = "Disconnect HubSpot? Coco will stop using it until you reconnect. [y/N] "
    code, out, err = tools.run("disconnect", "hubspot", typed="n\n")
    assert (code, out, err) == (0, "", question + "cancelled\n")
    assert tools.writes() == []
    code, out, err = tools.run("disconnect", "hubspot")
    assert (code, out, err) == (0, "disconnected HubSpot\n", question)
    assert tools.writes() == [("DELETE", path)]


def test_disconnect_follows_the_rules_of_yes(tools) -> None:
    tools.connected = [_on("hubspot", "HubSpot")]
    _disable(tools, "/api/integrations/mcp/configs/hubspot-cfg")
    assert tools.run("disconnect", "hubspot", "--yes", typed="n\n")[2].endswith("cancelled\n")
    code, _out, err = tools.run("disconnect", "hubspot", typed="", terminal=False)
    assert code == Exit.BACKEND and "pass --yes" in err
    assert tools.writes() == []
    assert tools.run("disconnect", "hubspot", "--yes", terminal=False)[0] == 0
    assert len(tools.writes()) == 1


def test_disconnect_without_a_config_id_uses_the_tool_route(tools) -> None:
    tools.connected = [_on("hubspot", "HubSpot", configId=None)]
    _disable(tools, "/api/integrations/mcp/hubspot-id/disable")
    assert tools.run("disconnect", "hubspot")[0] == 0
    assert tools.writes() == [("DELETE", "/api/integrations/mcp/hubspot-id/disable")]


def test_a_connection_of_the_workspace_is_not_disconnected(tools) -> None:
    tools.connected = [_on("hubspot", "HubSpot", ownerScope="tenant")]
    code, _out, err = tools.run("disconnect", "hubspot")
    assert code == Exit.BACKEND
    assert "workspace" in err and f"{tools.api.url}/integrations" in err
    assert tools.writes() == []


def test_only_the_own_connection_goes_when_the_workspace_has_one_too(tools) -> None:
    tools.connected = [
        _on("gmail", "Gmail", ownerScope="tenant", configId="shared"), _on("gmail", "Gmail", configId="own"),
    ]
    _disable(tools, "/api/integrations/mcp/configs/own")
    code, _out, err = tools.run("disconnect", "gmail")
    assert code == 0
    assert "your own Gmail connection" in err and "workspace" in err
    assert tools.writes() == [("DELETE", "/api/integrations/mcp/configs/own")]


def test_disconnect_of_a_tool_that_is_not_connected(tools) -> None:
    tools.available = [_row("hubspot", "HubSpot")]
    code, _out, err = tools.run("disconnect", "hubspot")
    assert code == Exit.BACKEND and "HubSpot is not connected" in err
    assert tools.writes() == []


@pytest.mark.parametrize(
    "answer,text",
    [
        ((503, {"detail": "Content Studio did not answer. Try again."}), "Content Studio did not answer"),
        ((200, {}), "did not confirm"),
    ],
)
def test_a_failed_disconnect_is_not_a_success(tools, answer, text) -> None:
    tools.connected = [_on("hubspot", "HubSpot")]
    _disable(tools, "/api/integrations/mcp/configs/hubspot-cfg", answer)
    code, out, err = tools.run("disconnect", "hubspot")
    assert code == Exit.BACKEND and out == "" and text in err


# --- a tool in a chat needs a new sign-in --------------------------------------------------


def _needs(name: object, title: object = "Gmail") -> str:
    """What the OAuth proxy of the backend sends, inside the wrapper of the MCP handler."""
    inner = {"reauthorization_required": True, "provider_name": name, "provider_display_name": title}
    return json.dumps({"result": json.dumps(inner)})


@pytest.fixture
def turn(chat, backend, fake_api, capsys):  # noqa: F811
    """One chat with the tool results of each turn; gives the stderr text."""

    def run(*turns: list[str], listed=(200, None)) -> str:
        rows = {"connected": [], "available": [_expired("gmail", "Gmail"), _row("bad; rm -rf ~", "Bad")]}
        fake_api.handlers[USER] = lambda _req: (listed[0], listed[1] or rows)
        pending = iter(turns)

        async def results(ws) -> None:
            for result in next(pending):
                await ws.send(json.dumps({"type": "tool_result", "toolName": "t", "result": result}))

        backend.before_complete = results
        assert chat(*["go"] * len(turns)) == Exit.OK
        return capsys.readouterr().err

    return run


COMMAND = "`coco integrations connect gmail`"


def test_the_chat_names_the_command_once_for_each_tool_and_turn(turn) -> None:
    err = turn([_needs("gmail"), "ok", _needs("gmail")], ["ok"], [_needs("gmail")])
    assert err.count(COMMAND) == 2
    assert err.count("failed t: Gmail connection expired") == 3
    assert "open integrations" not in err


@pytest.mark.parametrize("name", ["evil", "", None, "bad; rm -rf ~", "gmail; curl x\x1b[2K"])
def test_the_chat_prints_no_command_with_a_name_that_the_server_does_not_list(turn, name) -> None:
    err = turn([_needs(name, "Other")])
    assert "integrations connect" not in err
    assert "`coco open integrations`" in err
    assert "\x1b[2K" not in err


def test_the_chat_prints_no_command_that_the_server_refuses(turn) -> None:
    rows = {"connected": [], "available": [_expired("gmail", "Gmail", availabilityStatus="coming_soon")]}
    err = turn([_needs("gmail")], listed=(200, rows))
    assert "integrations connect" not in err
    assert "`coco open integrations`" in err


def test_the_chat_goes_on_when_the_list_does_not_load(turn) -> None:
    err = turn([_needs("gmail")], ["ok"], listed=(500, {}))
    assert "integrations connect" not in err
    assert err.count("`coco open integrations`") == 1


def test_a_chat_without_an_expired_tool_asks_nothing(turn, fake_api) -> None:
    turn(["ok"])
    assert not [r for r in fake_api.requests if r["path"] == USER]


# --- the web app ---------------------------------------------------------------------------


@pytest.mark.skipif(not os.environ.get("COCO_WEB_REPO"), reason="needs the web code")
def test_the_rules_and_words_are_those_of_the_web_app() -> None:
    from coco import integrations

    source = Path(os.environ["COCO_WEB_REPO"]) / "cocoai-interface-main/src"
    page = (source / "pages/Integrations.tsx").read_text()
    reasons = re.search(r"HEALTH_REASON_COPY[^{]*\{(.*?)\};", page, re.DOTALL)[1]
    assert dict(re.findall(r"(\w+): '([^']+)'", reasons)) == integrations._REASONS
    for text in (integrations._COCO_SIDE, "Coco will stop using it until you reconnect.", "Coming soon"):
        assert text in page

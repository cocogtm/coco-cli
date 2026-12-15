"""COC-2427: connect CRM / Database without the browser, and open the CRM with its sign-in link."""

from __future__ import annotations

import pytest
from test_integrations import _on, _row, _Tools

from coco.__main__ import main
from coco.config import Exit
from coco.creds import save

CRM = "CRM / Database"
PROVISION = "/api/integrations/mcp/coco_crm-id/provision"
OPEN = "/api/integrations/mcp/coco_crm-id/open-crm"
TOKEN = "crm-web-5ign-in-t0ken"
LINK = f"https://crm.example/login#token={TOKEN}"
IDENTITY = {"tenantId": "crm-tenant-7", "userId": "crm-user-42", "role": "member", "scopes": ["crm:read"]}


def _offer(**extra) -> dict:
    """CRM / Database that nobody connected; the server provisions it (selfServe)."""
    return _row("coco_crm", CRM, **{"requiredEnvVars": ["COCO_CRM_PAT"], "selfServe": True, **extra})


def _working(**extra) -> dict:
    return _on("coco_crm", CRM, **{"selfServe": True, "cocoCrmIdentity": IDENTITY, **extra})


@pytest.fixture
def tools(fake_api, cfg_home, capsys, monkeypatch):
    save(fake_api.url, {"refreshToken": "coco_cli_RT"})
    return _Tools(fake_api, capsys, monkeypatch)


def _created(_req: dict):
    """MCPConfigResponse; the CLI must not print the secret even when the server sends one."""
    return 200, {"id": "cfg-1", "mcpId": "coco_crm-id", "enabled": True, "createdAt": "", "token": TOKEN}


# --- connect -------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["crm", "CRM", "coco_crm", "CRM / Database"])
@pytest.mark.parametrize("terminal", [True, False], ids=["terminal", "pipe"])
def test_connect_crm_provisions_and_names_the_account(tools, name, terminal) -> None:
    tools.available = [_offer()]
    tools.api.handlers[PROVISION] = _created
    tools.later = [([_working()], [])]
    code, out, err = tools.connect(name, terminal=terminal)
    assert code == 0, err
    assert tools.writes() == [("POST", PROVISION)]
    assert tools.opened == []
    lines = out.splitlines()
    assert lines[0] == f"{CRM} is connected."
    assert "crm-user-42" in lines[1] and "crm-tenant-7" in lines[1]
    assert TOKEN not in out + err and "/integrations?connect" not in out + err


def test_connect_crm_waits_until_it_works(tools) -> None:
    tools.available = [_offer()]
    tools.api.handlers[PROVISION] = _created
    tools.later = [([], [_offer()]), ([_on("coco_crm", CRM, status="error")], []), ([_working()], [])]
    code, out, err = tools.connect("crm")
    assert code == 0
    assert tools.looks == 4
    assert out.splitlines()[0] == f"{CRM} is connected."
    assert f"{CRM}: Needs attention" in err


def test_connect_crm_has_an_end(tools, monkeypatch) -> None:
    monkeypatch.setattr("coco.integrations._READY", 0.1)
    tools.available = [_offer()]
    tools.api.handlers[PROVISION] = _created
    code, _out, err = tools.connect("crm", limit=0.1)
    assert code == Exit.TIMEOUT
    assert "stopped waiting" in err and "`coco integrations list`" in err
    assert "browser" not in err


def test_a_working_crm_names_the_account_and_sends_nothing(tools) -> None:
    tools.connected = [_working()]
    code, out, _err = tools.connect("crm")
    assert code == 0
    assert out.startswith(f"{CRM} is connected and works.")
    assert "crm-user-42" in out
    assert tools.writes() == []


def test_the_account_is_cleaned(tools) -> None:
    evil = {"tenantId": "t\x1b[2J", "userId": "u\x07 coco_cli_abc", "role": "admin\nx", "scopes": []}
    tools.connected = [_on("coco_crm", CRM, cocoCrmIdentity=evil)]
    code, out, _err = tools.connect("crm")
    assert code == 0
    assert "\x1b" not in out and "\x07" not in out and "coco_cli_abc" not in out
    assert len(out.splitlines()) == 2


@pytest.mark.parametrize(
    "row",
    [
        _offer(transportAvailable=False, availabilityStatus="coming_soon", selfServe=False),
        _offer(availabilityStatus="coming_soon"),
    ],
    ids=["coming soon", "self-serve but not available"],
)
def test_crm_that_is_not_offered_is_not_provisioned(tools, row) -> None:
    tools.available = [row]
    code, out, err = tools.connect("crm")
    assert code == Exit.BACKEND and out == ""
    assert f"{CRM} is coming soon" in err
    assert tools.writes() == [] and tools.opened == []


def test_crm_without_self_serve_keeps_the_browser(tools) -> None:
    """An entitled user pastes a personal token, and only the web app takes it."""
    tools.available = [_offer(selfServe=False, entitled=True)]
    tools.later = [([_working()], [])]
    code, out, _err = tools.connect("crm")
    assert code == 0
    assert tools.opened == [tools.link("coco_crm")]
    assert tools.writes() == []
    assert "crm-user-42" in out


@pytest.mark.parametrize(
    "answer,text",
    [
        ((503, {"detail": "CRM / Database is unavailable. Try again."}), "CRM / Database is unavailable. Try again."),
        (
            (502, {"detail": {
                "code": "mcp_reload_failed", "mcpName": "coco_crm",
                "message": "CRM / Database was set up but the agent couldn't connect to it. Try again later.",
            }}),
            "CRM / Database was set up but the agent couldn't connect to it. Try again later.",
        ),
        (
            (409, {"detail": {"code": "mcp_not_available", "message": "CRM / Database is Coming Soon for this account."}}),
            "CRM / Database is Coming Soon for this account.",
        ),
        ((404, {"detail": "MCP integration not found"}), "MCP integration not found"),
        ((429, {"detail": {"code": "invalid_credentials", "message": "Wait and retry.", "stateClass": "deny_rate_limited"}}),
         "Wait and retry."),
    ],
    ids=["503", "502 reload failed", "409 not available", "404", "429"],
)
def test_a_refused_provision_prints_the_reason_of_the_server(tools, answer, text) -> None:
    tools.available = [_offer()]
    tools.api.handlers[PROVISION] = lambda _req: answer
    tools.later = [([_working()], [])]
    code, out, err = tools.connect("crm")
    assert code == Exit.BACKEND
    assert out == "" and text in err
    assert tools.looks == 1 and tools.opened == []


# --- coco open crm -------------------------------------------------------------------------


class _Browser:
    def __init__(self, opens: bool | Exception) -> None:
        self.opens, self.urls = opens, []

    def __call__(self, url: str) -> bool:
        self.urls.append(url)
        if isinstance(self.opens, Exception):
            raise self.opens
        return self.opens


def _open(tools, monkeypatch, browser: _Browser, *, answer=(200, {"url": LINK})):
    monkeypatch.setattr("coco.openpage.open_page.__defaults__", (browser,))
    tools.api.handlers[OPEN] = lambda _req: answer
    code = main(["open", "crm", "--app", tools.api.url])
    shown = tools.capsys.readouterr()
    return code, shown.out, shown.err


def test_open_crm_opens_the_sign_in_link_and_prints_no_token(tools, monkeypatch) -> None:
    tools.connected = [_working()]
    browser = _Browser(True)
    code, out, err = _open(tools, monkeypatch, browser)
    assert code == 0, err
    assert browser.urls == [LINK]
    assert TOKEN not in out + err
    assert tools.writes() == [("POST", OPEN)]


@pytest.mark.parametrize("opens", [False, OSError("no display")], ids=["no browser", "browser error"])
def test_open_crm_without_a_browser_prints_the_link_with_one_warning(tools, monkeypatch, opens) -> None:
    tools.connected = [_working()]
    code, out, err = _open(tools, monkeypatch, _Browser(opens))
    assert code == 0
    assert out == LINK + "\n"
    assert len(err.splitlines()) == 1 and "8 hours" in err
    assert TOKEN not in err


@pytest.mark.parametrize(
    "connected,available",
    [([], [_offer()]), ([], [])],
    ids=["not connected", "not listed"],
)
def test_open_crm_needs_a_connected_crm(tools, monkeypatch, connected, available) -> None:
    tools.connected, tools.available = connected, available
    browser = _Browser(True)
    code, out, err = _open(tools, monkeypatch, browser)
    assert code == Exit.BACKEND and out == ""
    assert "coco integrations connect crm" in err
    assert browser.urls == [] and tools.writes() == []


@pytest.mark.parametrize(
    "answer,text",
    [
        ((503, {"detail": "CRM / Database is unavailable. Try again."}), "CRM / Database is unavailable. Try again."),
        ((200, {"url": f"javascript:alert(1)//#token={TOKEN}"}), "no usable"),
        ((200, {"url": f"https://crm.example/login\n#token={TOKEN}"}), "no usable"),
        ((200, {"url": None}), "no usable"),
        ((200, {}), "no usable"),
    ],
    ids=["503", "javascript", "newline", "null", "empty"],
)
def test_open_crm_opens_nothing_that_is_wrong(tools, monkeypatch, answer, text) -> None:
    tools.connected = [_working()]
    browser = _Browser(True)
    code, out, err = _open(tools, monkeypatch, browser, answer=answer)
    assert code == Exit.BACKEND and out == ""
    assert text in err and TOKEN not in err
    assert browser.urls == []


def test_open_crm_is_in_the_help() -> None:
    from coco import openpage

    assert "crm" in openpage.PAGES.split(", ")

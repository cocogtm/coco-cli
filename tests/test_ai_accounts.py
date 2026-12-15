"""COC-2421: your own AI accounts (ChatGPT, OpenAI and Anthropic keys) from the CLI.

The routes are those of the web page Account > AI accounts (PersonalAiAccounts.tsx and CodexDeviceCodeModal.tsx):
/api/tenants/{tenant}/llm/me... The server sends only codes; the CLI shows the words of the web page.
"""

from __future__ import annotations

import base64
import getpass
import io
import json
import warnings
from datetime import datetime

import pytest

from coco import models
from coco.__main__ import main
from coco.config import Exit
from coco.creds import save

TENANT = "t-1"
ME = f"/api/tenants/{TENANT}/llm/me"
START = f"{ME}/codex/device-start"
POLL = f"{ME}/codex/device-poll"
KEY = "sk-proj-THE-SECRET-KEY-1234wxyz"
NONCE = "nonce-SECRET-abc"
LINK = "https://auth.openai.com/codex/device"
ALL = ["openai-codex", "openai", "anthropic"]


def _token(**claims) -> str:
    payload = base64.urlsafe_b64encode(json.dumps({"sub": "u-1", **claims}).encode()).decode().rstrip("=")
    return f"h.{payload}.s"


def _status(personal: dict | None = None, allowed=ALL, members: bool = True) -> dict:
    return {"allowedProviders": list(allowed), "allowMemberCredentials": members, "personal": personal or {}}


def _conn(label: str, last4: str | None = None, marker: dict | None = None, account: str | None = None) -> dict:
    return {
        "label": label, "connectedAt": "2026-12-01T10:00:00Z", "keyLast4": last4,
        "accountLabel": account, "marker": marker,
    }


class _Keyboard(io.StringIO):
    def isatty(self) -> bool:
        return True


class _Accounts:
    """The fake API with the status of /me; each test sets the answers of the routes."""

    def __init__(self, api, capsys, monkeypatch) -> None:
        self.api, self.capsys, self.monkeypatch = api, capsys, monkeypatch
        self.status = _status()
        self.opened: list[str] = []
        self.typed_keys: list[str] = []
        self.slept: list[float] = []
        self.now = [0.0]
        api.handlers[ME] = lambda _req: (200, self.status)
        monkeypatch.setattr("coco.aiaccounts._open", lambda url: self.opened.append(url) or True)
        monkeypatch.setattr("coco.aiaccounts._clock", lambda: self.now[0])
        monkeypatch.setattr("coco.aiaccounts._pause", self._sleep)

    def _sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now[0] += seconds

    def run(self, *argv: str, typed: str = "y\n", terminal: bool = True, key=KEY):
        self.monkeypatch.setattr("sys.stdin", (_Keyboard if terminal else io.StringIO)(typed))

        def getpass(prompt: str = "", stream=None) -> str:
            self.typed_keys.append(prompt)
            if isinstance(key, BaseException):
                raise key
            return key() if callable(key) else key

        self.monkeypatch.setattr("coco.aiaccounts.getpass.getpass", getpass)
        try:
            code = main(["ai-accounts", *argv, "--app", self.api.url])
        except SystemExit as done:  # argparse
            code = done.code
        shown = self.capsys.readouterr()
        for secret in (KEY, NONCE):
            assert secret not in shown.out + shown.err
        return code, shown.out, shown.err

    def writes(self) -> list[tuple[str, str]]:
        return [
            (r["method"], r["path"]) for r in self.api.requests
            if r["method"] != "GET" and not r["path"].startswith("/api/auth/")
        ]

    def bodies(self, path: str) -> list:
        return [r["raw"] for r in self.api.requests if r["path"] == path]


@pytest.fixture
def accounts(fake_api, cfg_home, capsys, monkeypatch):
    token = _token(tenant_id=TENANT)
    fake_api.handlers["/api/auth/cli/refresh"] = lambda _req: (200, {"token": token, "expiresIn": 900})
    save(fake_api.url, {"refreshToken": "coco_cli_RT"})
    return _Accounts(fake_api, capsys, monkeypatch)


# --- list ----------------------------------------------------------------------------------


def test_list_shows_each_account_with_the_words_of_the_web_page(accounts) -> None:
    accounts.status = _status({
        "openai-codex": _conn("Codex", account="ada@example.com"),
        "anthropic": _conn("Anthropic", "wxyz", {"kind": "auth_failed"}),
    })
    code, out, err = accounts.run("list")
    assert code == Exit.OK, err
    assert [line.split("\t") for line in out.splitlines()] == [
        ["chatgpt", "ChatGPT (Codex)", "Connected · Codex", "-"],
        ["openai", "OpenAI API key", "Not connected", "-"],
        ["anthropic", "Anthropic API key", "Needs reconnect", "•••• wxyz"],
    ]
    assert accounts.writes() == []


def test_list_shows_until_when_an_account_is_rate_limited(accounts) -> None:
    until = "2026-12-15T14:05:00+00:00"
    accounts.status = _status({"openai": _conn("OpenAI", "abcd", {"kind": "rate_limited", "until": until})})
    code, out, _err = accounts.run("list")
    hm = datetime.fromisoformat(until).astimezone().strftime("%H:%M")
    assert code == Exit.OK
    assert out.splitlines()[1].split("\t") == [
        "openai", "OpenAI API key", f"Rate limited · until {hm}", "•••• abcd",
    ]


def test_list_says_when_the_admin_does_not_allow_personal_accounts(accounts) -> None:
    accounts.status = _status({"openai": _conn("OpenAI", "abcd")}, allowed=["openai-codex"], members=False)
    code, out, err = accounts.run("list")
    assert code == Exit.OK
    assert [line.split("\t")[:3] for line in out.splitlines()] == [
        ["chatgpt", "ChatGPT (Codex)", "Disabled by your admin"],
        ["openai", "OpenAI API key", "Not allowed for your workspace"],
    ]
    assert "Ask your admin to allow personal accounts." in err


def test_list_json(accounts) -> None:
    accounts.status = _status({"anthropic": _conn("Anthropic", "wxyz")}, allowed=["anthropic"])
    code, out, _err = accounts.run("list", "--json")
    assert code == Exit.OK
    assert json.loads(out) == {
        "allowMemberCredentials": True,
        "accounts": [{
            "name": "anthropic", "provider": "anthropic", "label": "Anthropic API key",
            "state": "Connected · Anthropic", "connected": True, "keyLast4": "wxyz",
        }],
    }


def test_the_text_of_the_server_is_cleaned(accounts) -> None:
    accounts.status = _status({"openai": _conn("Open\x1b[31mAI\ncoco_cli_SECRET", "ab\x07cd")})
    code, out, _err = accounts.run("list")
    assert code == Exit.OK
    assert "\x1b" not in out and "\x07" not in out and "coco_cli_SECRET" not in out
    assert len(out.splitlines()) == 3


@pytest.mark.parametrize(
    "status,payload,text",
    [
        (403, {"detail": {"code": "byok_role_not_allowed", "error": "byok_role_not_allowed"}}, "your role"),
        (403, {"detail": {"code": "tenant_access_denied"}}, "coco login"),
        (500, {}, "HTTP 500"),
    ],
)
def test_list_errors_print_the_reason(accounts, status, payload, text) -> None:
    accounts.api.handlers[ME] = lambda _req: (status, payload)
    code, out, err = accounts.run("list")
    assert code == Exit.BACKEND
    assert out == ""
    assert text in err


def test_a_login_without_a_workspace_is_refused_before_a_request(accounts) -> None:
    token = _token()
    accounts.api.handlers["/api/auth/cli/refresh"] = lambda _req: (200, {"token": token, "expiresIn": 900})
    code, _out, err = accounts.run("list")
    assert code == Exit.BACKEND
    assert "coco login" in err
    assert [r["path"] for r in accounts.api.requests] == ["/api/auth/cli/refresh"]


def test_not_signed_in(fake_api, cfg_home, capsys) -> None:
    assert main(["ai-accounts", "list", "--app", fake_api.url]) == Exit.AUTH
    assert "not signed in" in capsys.readouterr().err


# --- connect chatgpt -----------------------------------------------------------------------


def _flow(accounts, *polls, start=None) -> None:
    """The device start, then one answer for each poll; the last one repeats."""
    answers = list(polls)
    accounts.api.handlers[START] = lambda _req: start or (
        200, {"nonce": NONCE, "userCode": "ABCD-1234", "verificationUrl": LINK, "interval": 5},
    )

    def poll(_req):
        return answers.pop(0) if len(answers) > 1 else answers[0]

    accounts.api.handlers[POLL] = poll


PENDING = (200, {"status": "pending"})
CONNECTED = (200, {"status": "connected", "label": "Codex"})


def test_connect_prints_the_code_opens_the_link_and_waits(accounts) -> None:
    _flow(accounts, PENDING, PENDING, CONNECTED)
    code, out, err = accounts.run("connect", "chatgpt")
    assert code == Exit.OK, err
    assert "ABCD-1234" in out and LINK in out
    assert accounts.opened == [LINK]
    assert "Open ChatGPT, sign in, and enter this code" in err
    assert "Ctrl-C" in err
    assert "ChatGPT (Codex) is connected." in out
    assert "/model" in out
    assert accounts.writes() == [("POST", START), *[("POST", POLL)] * 3]
    assert accounts.bodies(START) == [b""]  # the server refuses a start with a body
    assert [json.loads(raw) for raw in accounts.bodies(POLL)] == [{"nonce": NONCE}] * 3
    assert accounts.slept == [5, 5, 5]  # the interval of the server, as the web app


@pytest.mark.parametrize(
    "url",
    [
        "http://auth.openai.com/codex/device", "https://evil.example/codex/device",
        "https://user:pw@auth.openai.com/codex/device", "https://auth.openai.com:8443/codex/device",
        "https://auth.openai.com.evil.example/", "javascript:alert(1)", "",
    ],
)
def test_an_unsafe_link_is_neither_opened_nor_printed(accounts, url) -> None:
    start = (200, {"nonce": NONCE, "userCode": "ABCD-1234", "verificationUrl": url, "interval": 1})
    _flow(accounts, CONNECTED, start=start)
    code, out, err = accounts.run("connect", "chatgpt")
    assert code == Exit.OK
    assert accounts.opened == []
    if url:
        assert url not in out + err
    assert "ABCD-1234" in out
    assert "no safe link" in err


def test_without_a_terminal_the_browser_does_not_open_but_the_wait_goes_on(accounts) -> None:
    _flow(accounts, PENDING, CONNECTED)
    code, out, _err = accounts.run("connect", "chatgpt", terminal=False)
    assert code == Exit.OK
    assert accounts.opened == []
    assert LINK in out and "ChatGPT (Codex) is connected." in out


def test_an_expired_code_prints_the_reason_and_fails(accounts) -> None:
    _flow(accounts, PENDING, (409, {"detail": {"code": "device_flow_unavailable"}}))
    code, out, err = accounts.run("connect", "chatgpt")
    assert code == Exit.BACKEND
    assert "This code expired." in err
    assert "is connected" not in out
    assert len(accounts.bodies(POLL)) == 2


@pytest.mark.parametrize(
    "where,payload,text",
    [
        ("start", {"detail": {"code": "byok_provider_not_allowed"}}, "not enabled for your workspace"),
        ("start", {"detail": {"code": "byok_member_credentials_disabled"}}, "Ask your admin"),
        ("poll", {"detail": {"code": "byok_provider_not_allowed"}}, "not enabled for your workspace"),
    ],
)
def test_a_refusal_prints_the_reason_and_fails(accounts, where, payload, text) -> None:
    if where == "start":
        _flow(accounts, CONNECTED, start=(403, payload))
    else:
        _flow(accounts, (403, payload))
    code, out, err = accounts.run("connect", "chatgpt")
    assert code == Exit.BACKEND
    assert text in err
    assert "is connected" not in out


def test_a_start_that_fails_on_the_server_says_so(accounts) -> None:
    _flow(accounts, CONNECTED, start=(503, {"detail": {"code": "tenant_llm_lifecycle_unavailable"}}))
    code, _out, err = accounts.run("connect", "chatgpt")
    assert code == Exit.BACKEND
    assert "couldn’t reach ChatGPT sign-in" in err
    assert accounts.bodies(POLL) == []


def test_a_server_error_while_waiting_waits_longer_and_goes_on(accounts) -> None:
    down = (503, {"detail": {"code": "tenant_llm_lifecycle_unavailable"}})
    _flow(accounts, down, down, PENDING, CONNECTED)
    code, out, _err = accounts.run("connect", "chatgpt")
    assert code == Exit.OK
    assert "ChatGPT (Codex) is connected." in out
    assert accounts.slept == [5, 10, 20, 5]  # as the web app: double after an error, the interval after an answer


def test_the_wait_ends_after_15_minutes(accounts) -> None:
    _flow(accounts, PENDING)
    code, out, err = accounts.run("connect", "chatgpt")
    assert code == Exit.TIMEOUT
    assert sum(accounts.slept) <= 15 * 60
    assert "stopped waiting" in err and "is connected" not in out


def test_ctrl_c_stops_only_the_wait(accounts) -> None:
    _flow(accounts, PENDING, CONNECTED)
    accounts.monkeypatch.setattr(
        "coco.aiaccounts._pause",
        lambda s: (_ for _ in ()).throw(KeyboardInterrupt) if accounts.bodies(POLL) else None,
    )
    code, out, err = accounts.run("connect", "chatgpt")
    assert code == 130
    assert "stopped waiting" in err
    assert "is connected" not in out
    assert len(accounts.bodies(POLL)) == 1


@pytest.mark.parametrize(
    "status,text",
    [
        (_status(members=False), "Ask your admin to allow personal accounts."),
        (_status(allowed=["openai"]), "not enabled for your workspace"),
    ],
)
def test_connect_is_refused_before_a_start_when_the_policy_says_no(accounts, status, text) -> None:
    accounts.status = status
    _flow(accounts, CONNECTED)
    code, _out, err = accounts.run("connect", "chatgpt")
    assert code == Exit.BACKEND
    assert text in err
    assert accounts.writes() == []


def test_a_bad_code_from_the_server_is_not_printed(accounts) -> None:
    start = (200, {"nonce": NONCE, "userCode": "AB\x1b[2J\ncode", "verificationUrl": LINK, "interval": 1})
    _flow(accounts, CONNECTED, start=start)
    code, out, err = accounts.run("connect", "chatgpt")
    assert code == Exit.PROTOCOL
    assert "\x1b" not in out + err
    assert accounts.bodies(POLL) == []


# --- set-key -------------------------------------------------------------------------------


def _put(accounts, provider: str, answer) -> None:
    accounts.api.handlers[f"{ME}/{provider}/key"] = lambda _req: answer


def test_set_key_reads_the_key_hidden_and_sends_it_once(accounts) -> None:
    _put(accounts, "openai", (200, {"label": "OpenAI"}))
    code, out, err = accounts.run("set-key", "openai")
    assert code == Exit.OK, err
    assert len(accounts.typed_keys) == 1  # getpass: no echo
    assert accounts.writes() == [("PUT", f"{ME}/openai/key")]
    assert [json.loads(raw) for raw in accounts.bodies(f"{ME}/openai/key")] == [{"key": KEY}]
    assert "OpenAI API key is connected." in out


def test_set_key_says_which_key_it_replaces(accounts) -> None:
    accounts.status = _status({"anthropic": _conn("Anthropic", "wxyz")})
    _put(accounts, "anthropic", (200, {"label": "Anthropic"}))
    code, _out, err = accounts.run("set-key", "anthropic")
    assert code == Exit.OK
    assert "•••• wxyz" in err


@pytest.mark.parametrize(
    "status,payload,text",
    [
        (422, {"detail": {"code": "byok_key_invalid"}}, "That key was rejected by OpenAI."),
        (403, {"detail": {"code": "byok_provider_not_allowed"}}, "not enabled for your workspace"),
        (403, {"detail": {"code": "byok_member_credentials_disabled"}}, "Ask your admin"),
        (429, {"detail": {"code": "byok_auth_rate_limited"}}, "Too many tries"),
        (503, {"detail": {"code": "tenant_llm_lifecycle_unavailable"}}, "Something went wrong"),
    ],
)
def test_a_refused_key_prints_the_reason(accounts, status, payload, text) -> None:
    _put(accounts, "openai", (status, payload))
    code, out, err = accounts.run("set-key", "openai")
    assert code == Exit.BACKEND
    assert text in err
    assert "is connected" not in out
    assert len(accounts.bodies(f"{ME}/openai/key")) == 1


def test_an_expired_login_does_not_send_the_key_again(accounts) -> None:
    _put(accounts, "openai", (401, {"detail": "unauthorized"}))
    code, _out, _err = accounts.run("set-key", "openai")
    assert code == Exit.AUTH
    assert len(accounts.bodies(f"{ME}/openai/key")) == 1


def test_without_a_terminal_the_key_is_not_read(accounts) -> None:
    _put(accounts, "openai", (200, {"label": "OpenAI"}))
    code, _out, err = accounts.run("set-key", "openai", typed=KEY + "\n", terminal=False)
    assert code == Exit.USAGE
    assert "--stdin" in err
    assert accounts.writes() == []


def test_with_stdin_a_script_pipes_the_key(accounts) -> None:
    _put(accounts, "anthropic", (200, {"label": "Anthropic"}))
    code, out, _err = accounts.run("set-key", "anthropic", "--stdin", typed=f"  {KEY}  \n", terminal=False)
    assert code == Exit.OK
    assert accounts.typed_keys == []
    assert [json.loads(raw) for raw in accounts.bodies(f"{ME}/anthropic/key")] == [{"key": KEY}]
    assert "Anthropic API key is connected." in out


@pytest.mark.parametrize(
    "argv",
    [
        ["set-key", "openai", KEY], ["set-key", KEY], ["set-key", "openai", f"--key={KEY}"],
        ["set-key", "openai", "--key", KEY], ["set-key", "openai", f"--stdin={KEY}"], ["set-key", f"-{KEY}"],
        ["set-key", "chatgpt"], ["set-key", "openai-codex"],
    ],
)
def test_a_key_is_never_an_argument_and_never_echoed(accounts, argv) -> None:
    code, _out, err = accounts.run(*argv)  # run() checks that the key is not shown
    assert code == Exit.USAGE
    assert "set-key" in err
    assert accounts.api.requests == []


def test_other_commands_still_name_a_wrong_argument(capsys) -> None:
    with pytest.raises(SystemExit) as done:
        main(["ai-accounts", "list", "--wrong"])
    assert done.value.code == Exit.USAGE
    assert "--wrong" in capsys.readouterr().err


@pytest.mark.parametrize("typed", ["", "   ", "x" * 4097])
def test_an_empty_or_too_long_key_is_not_sent(accounts, typed) -> None:
    code, _out, err = accounts.run("set-key", "openai", key=typed)
    assert code == Exit.BACKEND
    assert "nothing was sent" in err
    assert accounts.writes() == []


def test_a_terminal_without_hidden_input_sends_nothing(accounts) -> None:
    def echoed() -> str:  # getpass warns, then reads the key with echo
        warnings.warn("Can not control echo on the terminal.", getpass.GetPassWarning, stacklevel=1)
        return KEY

    code, _out, err = accounts.run("set-key", "openai", key=echoed)
    assert code == Exit.CONFIG
    assert "without echo" in err
    assert accounts.writes() == []


def test_ctrl_c_at_the_key_sends_nothing(accounts) -> None:
    code, _out, _err = accounts.run("set-key", "openai", key=KeyboardInterrupt())
    assert code == 130
    assert accounts.writes() == []


def test_set_key_is_refused_before_the_question_when_the_policy_says_no(accounts) -> None:
    accounts.status = _status(members=False)
    code, _out, err = accounts.run("set-key", "openai")
    assert code == Exit.BACKEND
    assert "Ask your admin to allow personal accounts." in err
    assert accounts.typed_keys == [] and accounts.writes() == []


# --- remove --------------------------------------------------------------------------------


def _delete(accounts, provider: str, answer=(204, {})) -> None:
    def gone(_req):
        accounts.status = _status()
        return answer

    accounts.api.handlers[f"{ME}/{provider}"] = gone


@pytest.mark.parametrize("name,provider,label", [
    ("chatgpt", "openai-codex", "ChatGPT (Codex)"), ("openai", "openai", "OpenAI API key"),
    ("anthropic", "anthropic", "Anthropic API key"),
])
def test_remove_asks_first(accounts, name, provider, label) -> None:
    accounts.status = _status({provider: _conn("X", "abcd")})
    _delete(accounts, provider)
    code, out, err = accounts.run("remove", name)
    assert code == Exit.OK, err
    assert f"Disconnect your personal {label}? Coco will stop using this account. [y/N]" in err
    assert accounts.writes() == [("DELETE", f"{ME}/{provider}")]
    assert f"disconnected {label}" in out


def test_remove_no_changes_nothing(accounts) -> None:
    accounts.status = _status({"openai": _conn("OpenAI", "abcd")})
    _delete(accounts, "openai")
    code, _out, err = accounts.run("remove", "openai", typed="n\n")
    assert code == Exit.OK
    assert "cancelled" in err
    assert accounts.writes() == []


def test_remove_yes_in_a_script(accounts) -> None:
    accounts.status = _status({"openai": _conn("OpenAI", "abcd")})
    _delete(accounts, "openai")
    code, out, _err = accounts.run("remove", "openai", "--yes", "--json", terminal=False)
    assert code == Exit.OK
    assert json.loads(out) == {"name": "openai", "provider": "openai", "status": "disconnected"}
    assert accounts.writes() == [("DELETE", f"{ME}/openai")]


def test_remove_in_a_script_without_yes_sends_nothing(accounts) -> None:
    accounts.status = _status({"openai": _conn("OpenAI", "abcd")})
    _delete(accounts, "openai")
    code, _out, err = accounts.run("remove", "openai", typed="", terminal=False)
    assert code == Exit.BACKEND
    assert "--yes" in err
    assert accounts.writes() == []


def test_remove_of_an_account_that_is_not_connected(accounts) -> None:
    _delete(accounts, "anthropic")
    code, _out, err = accounts.run("remove", "anthropic")
    assert code == Exit.BACKEND
    assert "Anthropic API key is not connected" in err
    assert accounts.writes() == []


def test_remove_that_fails_after_the_delete_says_both(accounts) -> None:
    accounts.status = _status({"openai": _conn("OpenAI", "abcd")})
    _delete(accounts, "openai", (503, {"detail": {"code": "member_container_stop_unavailable"}}))
    code, out, err = accounts.run("remove", "openai")
    assert code == Exit.OK
    assert "disconnected OpenAI API key" in out
    assert "warning" in err


def test_remove_that_fails_says_why(accounts) -> None:
    accounts.status = _status({"openai": _conn("OpenAI", "abcd")})
    accounts.api.handlers[f"{ME}/openai"] = lambda _req: (503, {"detail": {"code": "tenant_llm_lifecycle_unavailable"}})
    code, out, err = accounts.run("remove", "openai")
    assert code == Exit.BACKEND
    assert "Something went wrong" in err
    assert "disconnected" not in out


# --- help and /model -----------------------------------------------------------------------


def test_help_says_that_workspace_accounts_stay_in_the_browser(capsys) -> None:
    with pytest.raises(SystemExit) as done:
        main(["ai-accounts", "--help"])
    assert done.value.code == 0
    text = " ".join(capsys.readouterr().out.split())
    for word in ("list", "connect", "set-key", "remove"):
        assert word in text
    assert "Workspace" in text and "web app" in text
    with pytest.raises(SystemExit):
        main(["--help"])
    assert "ai-accounts" in capsys.readouterr().out


def test_model_lists_the_models_of_each_own_account() -> None:
    rows = [
        {"id": "anthropic:claude-x", "label": "Claude X", "badges": ["your account"]},
        {"id": "codex:gpt-x", "label": "GPT X", "badges": ["your account"]},
        {"id": "coco-default", "label": "Coco", "estTurnsRemaining": 10},
    ]
    shown = models.lines([models._model(row) for row in rows], None)
    assert shown[0] == "Your accounts"
    assert [line.split(" (")[0].strip() for line in shown[1:3]] == ["Claude X", "GPT X"]
    assert shown[3] == "Coco models"

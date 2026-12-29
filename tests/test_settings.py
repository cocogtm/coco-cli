"""COC-2390: the default mode, the default model and the notification settings of the account.

The routes are those of the web page Account: /api/settings/{user} and /api/notification-prefs.
"""

from __future__ import annotations

import base64
import io
import json

import pytest
from test_model_strategy import _LOCK, DEEP, MINE, OPUS, _model

from coco.__main__ import main
from coco.config import Exit
from coco.creds import save

USER = "/api/settings/u-1"
PREFS = "/api/notification-prefs"


class _Keyboard(io.StringIO):
    def isatty(self) -> bool:
        return True


class _Account:
    """The fake server. It applies a partial change as the backend does: an absent field stays."""

    def __init__(self, api, capsys, monkeypatch) -> None:
        self.api, self.capsys, self.monkeypatch = api, capsys, monkeypatch
        self.settings = {"name": "Ada", "email": "a@example.com", "preferredModel": None, "autonomyMode": "ask"}
        self.prefs = {
            "emailEnabled": True, "dmEnabled": False, "digestCadence": "daily",
            "quietHoursStart": None, "quietHoursEnd": None, "timezone": "UTC", "emailOnFile": True,
        }
        self.models = [
            _model(OPUS, "Claude Opus 4.8", 9, reason=_LOCK),
            _model(DEEP, "DeepSeek V4 Pro", 120, "default"),
            _model(MINE, "Twin", None, "your account"),
            _model("codex:gpt-5.5", "Twin", None, "company account"),
        ]
        self.keeps = True  # False: the server answers 200 and saves nothing
        api.handlers[USER] = lambda req: self._apply(req, self.settings)
        api.handlers[PREFS] = lambda req: self._apply(req, self.prefs)
        api.handlers["/api/models"] = lambda _req: (200, {"models": self.models})

    def _apply(self, req: dict, stored: dict) -> tuple[int, dict]:
        if req["method"] == "PUT" and self.keeps:
            stored.update(req["body"])
        return 200, stored

    def run(self, *argv: str, typed: str = "", terminal: bool = True):
        self.monkeypatch.setattr("sys.stdin", (_Keyboard if terminal else io.StringIO)(typed))
        try:
            code = main(["settings", *argv, "--app", self.api.url])
        except SystemExit as done:  # argparse
            code = done.code
        shown = self.capsys.readouterr()
        return code, shown.out, shown.err

    def writes(self) -> list[tuple[str, dict]]:
        return [(r["path"], r["body"]) for r in self.api.requests if r["method"] == "PUT"]


@pytest.fixture
def account(fake_api, cfg_home, capsys, monkeypatch):
    payload = base64.urlsafe_b64encode(b'{"sub": "u-1"}').decode().rstrip("=")
    token = f"h.{payload}.s"
    fake_api.handlers["/api/auth/cli/refresh"] = lambda _req: (200, {"token": token, "expiresIn": 900})
    save(fake_api.url, {"refreshToken": "coco_cli_RT"})
    return _Account(fake_api, capsys, monkeypatch)


# --- show ----------------------------------------------------------------------------------


def test_show_prints_mode_model_and_notifications(account) -> None:
    account.settings["preferredModel"] = DEEP
    account.prefs |= {"quietHoursStart": 22, "quietHoursEnd": 7, "timezone": "Europe/Berlin"}
    code, out, err = account.run("show")
    assert (code, err) == (Exit.OK, "")
    assert out.splitlines() == [
        "default mode: ask",
        f"default model: DeepSeek V4 Pro ({DEEP})",
        "email notifications: on",
        "digest: daily",
        "direct messages: off",
        "quiet hours: 22:00 to 07:00",
        "timezone: Europe/Berlin",
    ]
    assert account.writes() == []


def test_show_without_a_model_an_email_or_quiet_hours(account) -> None:
    account.prefs["emailOnFile"] = False
    code, out, err = account.run("show")
    assert code == Exit.OK
    assert "default model: system default" in out and "quiet hours: off" in out
    assert "no email address" in err


@pytest.mark.parametrize(
    ("hours", "text"), [((22, None), "22:00 to not set (no effect)"), ((8, 8), "08:00 to 08:00 (no effect)")]
)
def test_show_says_when_the_quiet_hours_do_nothing(account, hours, text) -> None:
    account.prefs |= {"quietHoursStart": hours[0], "quietHoursEnd": hours[1]}
    assert f"quiet hours: {text}" in account.run("show")[1]


@pytest.mark.parametrize("models", [(200, {"models": []}), (500, {})])
def test_show_names_a_model_by_its_id_when_the_list_does_not_help(account, models) -> None:
    account.settings["preferredModel"] = "old/gone"
    account.api.handlers["/api/models"] = lambda _req: models
    code, out, _err = account.run("show")
    assert code == Exit.OK and "default model: old/gone\n" in out


def test_show_json(account) -> None:
    account.settings["preferredModel"] = DEEP
    code, out, _err = account.run("show", "--json")
    assert code == Exit.OK
    assert json.loads(out) == {
        "mode": "ask", "model": {"id": DEEP, "label": "DeepSeek V4 Pro"}, "notifications": account.prefs,
    }


def test_show_does_not_invent_a_mode(account) -> None:
    account.settings["autonomyMode"] = "turbo"
    code, out, err = account.run("show")
    assert (code, out) == (Exit.BACKEND, "") and "invalid response" in err


# --- set mode ------------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["safe", "ask", "SAFE"])
def test_a_stricter_mode_is_saved_without_a_question(account, mode) -> None:
    code, out, _err = account.run("set", "mode", mode)
    assert code == Exit.OK and f"default mode: {mode.lower()}" in out
    assert account.writes() == [(USER, {"autonomyMode": mode.lower()})]


def test_autonomous_asks_first(account) -> None:
    code, out, err = account.run("set", "mode", "autonomous", typed="y\n")
    assert code == Exit.OK and "default mode: autonomous" in out
    assert "without asking" in err and "set the default mode to autonomous? [y/N]" in err
    assert account.writes() == [(USER, {"autonomyMode": "autonomous"})]


@pytest.mark.parametrize(
    ("argv", "typed", "terminal", "code"),
    [
        ((), "n\n", True, Exit.OK), ((), "\n", True, Exit.OK), (("--yes",), "\n", True, Exit.OK),
        ((), "", False, Exit.BACKEND),
    ],
)
def test_autonomous_without_a_yes_saves_nothing(account, argv, typed, terminal, code) -> None:
    assert account.run("set", "mode", "autonomous", *argv, typed=typed, terminal=terminal)[0] == code
    assert account.writes() == []


def test_a_script_can_say_yes(account) -> None:
    code, out, _err = account.run("set", "mode", "autonomous", "--yes", "--json", terminal=False)
    assert code == Exit.OK and json.loads(out) == {"mode": "autonomous"}


def test_a_mode_that_the_server_did_not_save_is_an_error(account) -> None:
    account.keeps = False
    code, out, err = account.run("set", "mode", "safe")
    assert (code, out) == (Exit.BACKEND, "") and "did not save this: the default mode is ask" in err


# --- set model -----------------------------------------------------------------------------


@pytest.mark.parametrize("name", [DEEP, "deepseek v4 pro"])
def test_set_model_by_id_or_name(account, name) -> None:
    code, out, _err = account.run("set", "model", name)
    assert (code, out) == (Exit.OK, f"default model: DeepSeek V4 Pro ({DEEP})\n")
    assert account.writes() == [(USER, {"preferredModel": DEEP})]


def test_set_model_default_goes_back_to_the_system_default(account) -> None:
    account.settings["preferredModel"] = DEEP
    code, out, _err = account.run("set", "model", "default", "--json")
    assert code == Exit.OK and json.loads(out) == {"model": None}
    assert account.writes() == [(USER, {"preferredModel": None})]


@pytest.mark.parametrize(
    ("name", "text"),
    [("nope", "no model is named 'nope'"), (OPUS, _LOCK), ("twin", f"use an id: {MINE}, codex:gpt-5.5")],
)
def test_a_model_that_cannot_be_used_changes_nothing(account, name, text) -> None:
    code, out, err = account.run("set", "model", name)
    assert (code, out) == (Exit.BACKEND, "") and text in err
    assert account.writes() == []


def test_the_reason_of_the_server_for_a_model_is_shown(account) -> None:
    account.api.handlers[USER] = lambda _req: (422, {"detail": "preferredModel is not in the model catalog"})
    code, _out, err = account.run("set", "model", DEEP)
    assert code == Exit.BACKEND and "not in the model catalog" in err


# --- set notifications ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("argv", "body"),
    [
        (("--email", "off"), {"emailEnabled": False}),
        (("--digest", "weekly", "--dm", "on"), {"digestCadence": "weekly", "dmEnabled": True}),
        (("--quiet-hours", "22-7"), {"quietHoursStart": 22, "quietHoursEnd": 7}),
        (("--quiet-hours", "22:00 - 07:00"), {"quietHoursStart": 22, "quietHoursEnd": 7}),
        (("--quiet-hours", "off"), {"quietHoursStart": None, "quietHoursEnd": None}),
        (("--quiet-hours", "0-6"), {"quietHoursStart": 0, "quietHoursEnd": 6}),
        (("--timezone", "Europe/Berlin"), {"timezone": "Europe/Berlin"}),
    ],
)
def test_only_the_named_notification_settings_are_sent(account, argv, body) -> None:
    code, _out, _err = account.run("set", "notifications", *argv)
    assert code == Exit.OK
    assert account.writes() == [(PREFS, body)]


def test_direct_messages_name_what_they_need(account) -> None:
    code, out, err = account.run("set", "notifications", "--dm", "on")
    assert code == Exit.OK and "direct messages: on" in out and "Slack or Telegram" in err


def test_notifications_json(account) -> None:
    code, out, _err = account.run("set", "notifications", "--digest", "off", "--json")
    assert code == Exit.OK
    assert json.loads(out)["notifications"]["digestCadence"] == "off"


@pytest.mark.parametrize(
    "argv",
    [
        ("set", "notifications"), ("set", "notifications", "--quiet-hours", "22"), ("set", "mode", "turbo"),
        ("set", "notifications", "--quiet-hours", "22-24"), ("set", "notifications", "--quiet-hours", "8-8"),
        ("set", "notifications", "--quiet-hours", "22:30-7"), ("set",),
    ],
)
def test_wrong_arguments_send_nothing(account, argv) -> None:
    code, out, err = account.run(*argv)
    assert (code, out) == (Exit.USAGE, "") and "error:" in err
    assert account.api.requests == []


def test_a_wrong_time_zone_shows_the_reason_of_the_server(account) -> None:
    account.api.handlers[PREFS] = lambda _req: (422, {"detail": "timezone must be a valid IANA timezone"})
    code, _out, err = account.run("set", "notifications", "--timezone", "Mars/Base")
    assert code == Exit.BACKEND and "valid IANA timezone" in err


def test_a_notification_change_that_was_not_saved_is_an_error(account) -> None:
    account.keeps = False
    code, out, err = account.run("set", "notifications", "--email", "off")
    assert (code, out) == (Exit.BACKEND, "") and "did not save this: emailEnabled" in err

"""The defaults of the account: mode, model and notifications, as on the Account page of the web app.

The routes are /api/settings/{user} and /api/notification-prefs. Both writes are partial: only what the
user names is sent, so a change made in the web app at the same time stays.
"""

from __future__ import annotations

import argparse
import re

from coco import autonomy, models, resources
from coco.authapi import AccessToken, ApiError
from coco.config import Exit
from coco.output import _safe, err, out

_PREFS = "/api/notification-prefs"
_SYSTEM = "system default"  # the empty choice of the web page
_HOURS = re.compile(r"(\d{1,2})(?::00)?\s*-\s*(\d{1,2})(?::00)?")
_FLAGS = {"on": True, "off": False}
_NO_MAIL = "Your account has no email address, so no email can arrive."
_DM = "Direct messages arrive only after you connect Slack or Telegram."
_ASK = (
    "autonomous: Coco runs CRM and record updates, lists, notes and drafts without asking. "
    "Sending, launching or resuming outreach, deletes and paid lookups still ask."
)


def quiet_hours(text: str) -> tuple[int, int] | None:
    """The value of --quiet-hours: whole hours, as the server keeps them; None is off."""
    if text.strip().casefold() == "off":
        return None
    found = _HOURS.fullmatch(text.strip())
    start, end = (int(part) for part in found.groups()) if found else (24, 24)
    if start > 23 or end > 23:
        raise argparse.ArgumentTypeError("type whole hours, for example 22-7, or off")
    if start == end:  # is_within_quiet_hours: such a window is empty
        raise argparse.ArgumentTypeError("the start and the end are the same hour; use off for no quiet hours")
    return start, end


def add_parser(parent, group, read_parser, write_parser) -> None:
    read_parser(parent, "show", "Show the default mode, the default model and the notification settings.")
    setting = group(parent, "set", "Change one default of your account.", dest="what")
    mode = write_parser(
        setting, "mode",
        "Set the default mode. Chats with their own mode keep it. The CLI asks before autonomous.",
    )
    mode.add_argument("value", type=str.lower, choices=autonomy.MODES, help="safe, ask or autonomous")
    model = read_parser(setting, "model", "Set the default model.")
    model.add_argument(
        "value", help="name or id of the model, from /model in a chat; `default` is the system default"
    )
    notes = read_parser(setting, "notifications", "Change how Coco reaches you. Name at least one option.")
    notes.set_defaults(fail=notes.error)
    notes.add_argument("--email", choices=tuple(_FLAGS), help="email notifications")
    notes.add_argument("--digest", choices=("off", "daily", "weekly"), help="the summary by email")
    notes.add_argument("--dm", choices=tuple(_FLAGS), help="direct messages in Slack or Telegram")
    notes.add_argument(
        "--quiet-hours", type=quiet_hours, default=False, metavar="HOURS",
        help="no notifications between two whole hours, for example 22-7; or off",
    )
    notes.add_argument("--timezone", metavar="ZONE", help="of the digest and the quiet hours, for example Europe/Berlin")


def changes(args) -> dict:
    """The body of a notification change: only the options that the user gave."""
    body: dict = {}
    if args.email is not None:
        body["emailEnabled"] = _FLAGS[args.email]
    if args.digest is not None:
        body["digestCadence"] = args.digest
    if args.dm is not None:
        body["dmEnabled"] = _FLAGS[args.dm]
    if args.quiet_hours is not False:
        body["quietHoursStart"], body["quietHoursEnd"] = args.quiet_hours or (None, None)
    if args.timezone is not None:
        body["timezone"] = args.timezone.strip()
    return body


def run(app: str, args) -> int:
    if args.sub == "show":
        return resources.guarded(app, lambda access: _show(access, args))
    if args.what == "notifications" and not changes(args):
        args.fail("name at least one of --email, --digest, --dm, --quiet-hours, --timezone")
    return resources.guarded(app, lambda access: _SET[args.what](access, args))


def _object(data) -> dict:
    if not isinstance(data, dict):
        raise ApiError("invalid response")
    return data


def _account(access: AccessToken, body: dict | None = None) -> dict:
    path = "/api/settings/" + autonomy.user_path(access)
    data = _object(access.request("GET" if body is None else "PUT", path, body))
    autonomy._mode(data)  # an unknown mode is never shown as a known one
    return data


def _model_id(account: dict) -> str | None:
    value = account.get("preferredModel")
    return value if isinstance(value, str) and value else None


def _show(access: AccessToken, args) -> int:
    account = _account(access)
    prefs = _object(access.request("GET", _PREFS))
    ident = _model_id(account)
    label = None
    if ident is not None:
        try:
            label = next((m.label for m in models.lookup(access, 10) if m.id == ident), None)
        except ApiError:
            pass  # the id alone names the model
    if args.json:
        model = None if ident is None else {"id": ident, "label": label}
        resources.print_json({"mode": account["autonomyMode"], "model": model, "notifications": prefs})
        return Exit.OK
    out(f"default mode: {account['autonomyMode']}")
    out(f"default model: {_model_text(ident, label)}")
    _print_prefs(prefs)
    return Exit.OK


def _model_text(ident: str | None, label: str | None) -> str:
    if ident is None:
        return _SYSTEM
    return f"{label} ({_safe(ident)})" if label else _safe(ident)


def _print_prefs(prefs: dict) -> None:
    out(f"email notifications: {_on(prefs.get('emailEnabled'))}")
    out(f"digest: {_safe(prefs.get('digestCadence')) or 'unknown'}")
    out(f"direct messages: {_on(prefs.get('dmEnabled'))}")
    out(f"quiet hours: {_window(prefs.get('quietHoursStart'), prefs.get('quietHoursEnd'))}")
    out(f"timezone: {_safe(prefs.get('timezone')) or 'unknown'}")
    if prefs.get("emailOnFile") is False:
        err(_NO_MAIL)


def _on(value: object) -> str:
    return ("on" if value else "off") if isinstance(value, bool) else "unknown"


def _window(start: object, end: object) -> str:
    """The server keeps quiet only when both hours are set and differ."""
    hours = [f"{h:02d}:00" if isinstance(h, int) and not isinstance(h, bool) else "not set" for h in (start, end)]
    text = f"{hours[0]} to {hours[1]}"
    return "off" if start is None and end is None else text + (
        " (no effect)" if "not set" in hours or start == end else ""
    )


def _set_mode(access: AccessToken, args) -> int:
    if args.value == "autonomous":
        err(_ASK)
        stopped = resources.confirm("set the default mode to autonomous? [y/N] ", args.yes)
        if stopped is not None:
            return stopped
    data = _account(access, {"autonomyMode": args.value})
    if data["autonomyMode"] != args.value:
        raise ApiError(f"the server did not save this: the default mode is {data['autonomyMode']}")
    if args.json:
        resources.print_json({"mode": args.value})
    else:
        out(f"default mode: {args.value}. A chat with its own mode keeps it.")
    return Exit.OK


def _set_model(access: AccessToken, args) -> int:
    model = None
    if args.value.strip().casefold() != models.DEFAULT:
        model = _pick(models.lookup(access, 10), args.value)
    ident = model.id if model else None
    data = _account(access, {"preferredModel": ident})
    if _model_id(data) != ident:
        raise ApiError(f"the server did not save this: the default model is {_model_text(_model_id(data), None)}")
    if args.json:
        resources.print_json({"model": {"id": model.id, "label": model.label} if model else None})
    else:
        out(f"default model: {_model_text(ident, model.label if model else None)}")
    return Exit.OK


def _pick(found: list[models.Model], name: str) -> models.Model:
    matches = models.named(found, name)
    if len(matches) > 1:
        ids = ", ".join(_safe(m.id) for m in matches)
        raise ApiError(f"'{_safe(name)}' is the name of more than one model; use an id: {ids}")
    if not matches:
        raise ApiError(f"no model is named '{_safe(name)}'; nothing was changed. /model in a chat lists them")
    if matches[0].locked:
        raise ApiError(f"{matches[0].label} is locked: {matches[0].reason} Nothing was changed.")
    return matches[0]


def _set_notifications(access: AccessToken, args) -> int:
    body = changes(args)
    prefs = _object(access.request("PUT", _PREFS, body))
    wrong = [key for key, value in body.items() if key not in prefs or prefs[key] != value]
    if wrong:
        raise ApiError("the server did not save this: " + ", ".join(wrong))
    if args.json:
        resources.print_json({"notifications": prefs})
        return Exit.OK
    _print_prefs(prefs)
    if body.get("dmEnabled"):
        err(_DM)
    return Exit.OK


_SET = {"mode": _set_mode, "model": _set_model, "notifications": _set_notifications}

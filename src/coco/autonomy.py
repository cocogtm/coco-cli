"""Read and save the mode (Safe / Ask / Autonomous) that the server uses for a chat."""

from __future__ import annotations

import urllib.parse

from coco.authapi import AccessToken, ApiError
from coco.commands import _jwt_payload
from coco.output import clean, redact_text

MODES = ("safe", "ask", "autonomous")
STRICT = ("safe", "ask")
# the meaning of the web text (AutonomyPicker.tsx)
AUTONOMOUS = (
    "autonomous: CRM updates, lists, notes and drafts run without asking; "
    "sending or launching outreach still asks."
)
SAVED = "saved for this chat"
_DEFAULT = "account default"
_MAX_COMPANY = 60


def lookup(access: AccessToken, chat_id: str | None, timeout: float) -> tuple[str, str, str]:
    """(mode, where it comes from, company) of a chat, or of a new chat when there is no id yet.

    Only the account settings have the company name; for a chat with an id it is empty.
    """
    if chat_id:
        data = access.request("GET", _path(chat_id), timeout=timeout)
        mode = _mode(data)
        return mode, SAVED if data.get("overrideMode") else _DEFAULT, ""
    data = access.request("GET", "/api/settings/" + user_path(access), timeout=timeout)
    mode, company = _mode(data), data.get("companyName")
    company = " ".join(redact_text(clean(company)).split()) if isinstance(company, str) else ""
    return mode, _DEFAULT, company[:_MAX_COMPANY]


def user_path(access: AccessToken) -> str:
    """The user id of the login, as a part of a path."""
    user = (_jwt_payload(access.get()) or {}).get("sub")
    if not isinstance(user, str) or user == "":
        raise ApiError("no user id in the login")
    return urllib.parse.quote(user, safe="")


def store(access: AccessToken, chat_id: str, mode: str, timeout: float) -> None:
    data = access.request("PUT", _path(chat_id), {"autonomyMode": mode}, timeout=timeout)
    if _mode(data) != mode:
        raise ApiError("invalid response")


def _path(chat_id: str) -> str:
    return "/api/conversations/" + urllib.parse.quote(chat_id, safe="") + "/autonomy"


def _mode(data) -> str:
    mode = data.get("autonomyMode") if isinstance(data, dict) else None
    if mode not in MODES:
        raise ApiError("invalid response")
    return mode

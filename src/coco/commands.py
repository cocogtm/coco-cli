"""Logout and whoami. Refresh tokens stay on disk; access tokens do not."""

from __future__ import annotations

import base64
import json

from coco import authapi, creds
from coco.config import Exit
from coco.output import err, out, redact_obj

_EXPIRED = "Your CLI login expired or was revoked. Run `coco login`."
_CLAIMS = ("email", "sub", "workspace", "workspaceId", "org_id")


def _access_token(app: str, entry: dict) -> str:
    refresh_token = entry.get("refreshToken")
    if not isinstance(refresh_token, str) or refresh_token == "":
        raise authapi.AuthError()
    issued = authapi.refresh(app, refresh_token)
    token = issued.get("token")
    if not isinstance(token, str) or token == "":
        raise authapi.ApiError("invalid response")
    return token


def _fail(exc: Exception) -> int:
    if isinstance(exc, authapi.InvalidGrant):
        err(_EXPIRED)
        return Exit.AUTH
    if isinstance(exc, authapi.ApiTimeout):
        err(str(exc))
        return Exit.TIMEOUT
    err(str(exc))
    if isinstance(exc, authapi.AuthError):
        return Exit.AUTH
    return Exit.BACKEND


def logout(app: str) -> int:
    entry = creds.load(app)
    if entry is None:
        out("not signed in")
        return Exit.OK
    login_id = entry.get("loginId")
    if login_id is not None and login_id != "":
        try:
            token = _access_token(app, entry)
            authapi.revoke(app, str(login_id), token)
        except (authapi.AuthError, authapi.ApiError) as exc:
            if getattr(exc, "code", None) != "not_found":  # 404 not_found: already gone
                err("server-side revoke failed: " + str(exc))
    creds.delete(app)
    out("signed out")
    return Exit.OK


def _jwt_payload(token: str) -> dict | None:
    parts = token.split(".")
    if len(parts) != 3 or parts[1] == "":
        return None
    padded = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        raw = base64.urlsafe_b64decode(padded)
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, json.JSONDecodeError, UnicodeError):
        return None
    if not isinstance(data, dict):
        return None
    return data


_PROFILE = (("name", "name"), ("email", "email"), ("companyName", "company"))


def _profile(app: str, sub: object, token: str) -> list[tuple[str, str]]:
    """Name, email and company from the web app; empty when the lookup fails."""
    if not isinstance(sub, str) or sub == "":
        return []
    try:
        data = authapi.settings(app, sub, token)
    except (authapi.AuthError, authapi.ApiError):
        return []
    rows = []
    for key, label in _PROFILE:
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            rows.append((label, " ".join(value.split())))
    return rows


def _workspace_token(app: str, entry: dict) -> tuple[str, dict | None]:
    """(token, the workspace that the user chose) of the active workspace."""
    refresh_token = entry.get("refreshToken")
    if not isinstance(refresh_token, str) or refresh_token == "":
        raise authapi.AuthError()
    access = authapi.AccessToken(app, refresh_token, workspace=creds.workspace(entry))
    try:
        return access.get(), access.workspace
    except authapi.WorkspaceLost:  # said already; the login workspace is the answer now
        access.login_is_fine = True
        return access.get(), None


def _workspace_name(app: str, token: str) -> str:
    try:
        row = authapi.in_workspace(authapi.workspaces(app, token), authapi._place(token))
    except (authapi.AuthError, authapi.ApiError):
        return ""
    return " ".join(row["workspace_name"].split()) if row else ""


def whoami(app: str, *, as_json: bool = False) -> int:
    entry = creds.load(app)
    if entry is None:
        err("not signed in")
        return Exit.AUTH
    try:
        token, chosen = _workspace_token(app, entry)
    except (authapi.AuthError, authapi.ApiError) as exc:
        code = _fail(exc)
        if isinstance(exc, authapi.InvalidGrant):
            try:
                creds.delete(app, only_if_refresh=entry.get("refreshToken"))
            except Exception:  # noqa: BLE001, S110 - best effort: the hint was already printed
                pass
        return code
    payload = _jwt_payload(token)
    if payload is None:
        err("malformed token")
        return Exit.PROTOCOL
    shown = dict(_profile(app, payload.get("sub"), token))
    name = _workspace_name(app, token) or (chosen or {}).get("name")
    if name:
        shown["workspace"] = name
    for key in _CLAIMS:
        value = payload.get(key)
        if key in shown or value is None or isinstance(value, (dict, list)):
            continue
        shown[key] = value
    if as_json:
        data = redact_obj({"app": app, **shown})
        out(json.dumps(data, sort_keys=True, indent=2), redacted=True)
    else:
        out("\n".join([app, *(f"{key}: {value}" for key, value in shown.items())]))
    return Exit.OK

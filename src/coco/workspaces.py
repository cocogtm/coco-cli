"""List and switch the workspace, as the workspace menu of the web app (WorkspaceProvider.tsx).

The choice is stored with the login (creds.py). The server gives the login workspace on each token refresh, so
AccessToken switches again after it. A chat that is open keeps the workspace that it started in.
"""

from __future__ import annotations

import threading
from collections.abc import Callable

from coco import authapi, creds, resources
from coco.authapi import AccessToken, ApiError, AuthError
from coco.config import Exit
from coco.output import _safe, out

_MIN_ID = 4


def add_parser(parent, read_parser) -> None:
    read_parser(parent, "list", "List your workspaces; * marks the active one.")
    read_parser(
        parent, "switch",
        "Use another workspace for the next commands and chats. A chat that is open keeps its workspace.",
    ).add_argument(
        "name", help="name of the workspace from `coco workspace list`, in any letter case, or its id"
    )


def run(app: str, args) -> int:
    return resources.guarded(app, lambda access: _run(access, args))


def _run(access: AccessToken, args) -> int:
    chosen, access.workspace = access.workspace, None  # the login token lists all of them
    token = access.get()
    rows = authapi.workspaces(access.app, token)
    home = authapi._place(token)
    if chosen is not None and authapi.in_workspace(rows, (chosen["orgId"], chosen["tenantId"])) is None:
        access.workspace = chosen
        access.leave(rows, token)
        chosen = None
    active = (chosen["orgId"], chosen["tenantId"]) if chosen else home
    if args.sub == "switch":
        row = _pick(rows, args.name)
        active = (row["org_id"], row["tenant_id"])
        _switch(access, row, token, home)
        rows = [row]
    if args.json:
        shown = [_json(row, active) for row in rows]
        resources.print_json({"workspace": shown[0]} if args.sub == "switch" else {"workspaces": shown})
    elif args.sub == "switch":
        out(f"workspace: {_safe(rows[0]['workspace_name'])}. The next commands and chats use it.")
    else:
        if not rows:
            resources._say_empty("no workspaces found")
        for row in rows:
            out("\t".join(("*" if _json(row, active)["active"] else " ", *_cells(row))))
    return Exit.OK


def _switch(access: AccessToken, row: dict, token: str, home: tuple) -> None:
    """The server must accept the workspace before the choice is stored."""
    chosen = {"orgId": row["org_id"], "tenantId": row["tenant_id"], "name": row["workspace_name"]}
    if home == (row["org_id"], row["tenant_id"]):
        chosen = None  # the login workspace needs no choice
    else:
        try:
            authapi.switch(access.app, chosen, token)
        except (ApiError, AuthError) as exc:
            if exc.status != 403:
                raise
            raise ApiError(f"the server refused the workspace '{_safe(row['workspace_name'])}': {exc}") from None
    if not creds.choose_workspace(access.app, access.refresh_token, chosen):
        raise ApiError("another login was stored in the meantime; the workspace was not changed")


def _pick(rows: list[dict], name: str) -> dict:
    """By name, else by id or its first characters."""
    wanted = " ".join(name.split()).casefold()
    found = [r for r in rows if " ".join(r["workspace_name"].split()).casefold() == wanted]
    if not found and len(wanted) >= _MIN_ID:
        found = [r for r in rows if r["workspace_id"].casefold().startswith(wanted)]
    if len(found) == 1:
        return found[0]
    if found:
        head = f"{len(found)} workspaces match '{_safe(name)}'; use the id of one:"
        raise ApiError("\n".join([head, *("\t".join(_cells(r)) for r in found)]))
    raise ApiError(f"no workspace is named '{_safe(name)}'; see `coco workspace list`")


def _cells(row: dict) -> tuple[str, ...]:
    kind = "personal" if row.get("is_personal") is True else _safe(row.get("org_name")) or "-"
    return _safe(row["workspace_id"]), _safe(row["workspace_name"]), kind, _role(row)


def _role(row: dict) -> str:
    return "admin" if "admin" in str(row.get("org_role")) + str(row.get("tenant_role")) else "member"


def _json(row: dict, active: tuple) -> dict:
    return {
        "id": row["workspace_id"], "name": row["workspace_name"], "organization": row.get("org_name"),
        "personal": row.get("is_personal") is True, "role": _role(row),
        "active": (row["org_id"], row["tenant_id"]) == active,
    }


def active_name(access: AccessToken, timeout: float) -> str:
    """The name of the active workspace; the stored name, or empty, when the server does not say it."""
    try:
        token = access.get(timeout)
        row = authapi.in_workspace(authapi.workspaces(access.app, token, timeout), authapi._place(token))
    except (ApiError, AuthError):
        row = None
    if row is not None:
        return _safe(row["workspace_name"])
    return _safe(access.workspace["name"]) if access.workspace else ""


def name_beside(access: AccessToken, timeout: float) -> Callable[[float], str]:
    """Look the name up while another request runs; the result waits at most the given seconds for it."""
    found = [_safe(access.workspace["name"]) if access.workspace else ""]
    thread = threading.Thread(target=lambda: found.append(active_name(access, timeout)), daemon=True)
    thread.start()

    def result(wait: float) -> str:
        thread.join(wait)
        return found[-1]

    return result

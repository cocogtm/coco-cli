"""The tools that Coco can use: their state, the connect page and the disconnect.

The states and the words are those of the web app: pages/Integrations.tsx. What can be connected is the
decision of the server: _require_mcp_available in routes/mcp.py refuses each other tool.
A connection is made only in the browser: the OAuth callback needs a cookie that the CLI does not have.
The one exception is a self-serve CRM / Database: the server creates the account (POST .../provision, the
"Use CRM / Database" button), and no secret comes from the user.
"""

from __future__ import annotations

import difflib
import re
import time
import urllib.parse
import webbrowser
from dataclasses import dataclass

from coco import cards, openpage, resources, strategies
from coco.authapi import AccessToken, ApiError, WorkspaceLost
from coco.config import Exit
from coco.output import err, out

WORKING, ATTENTION, OFF, SOON = "Working", "Needs attention", "Not connected", "Coming soon"
REPAIR = "A tool needs a new sign-in: `coco open integrations`"
_PATH = "/api/integrations/mcp"
_WAIT = 600.0  # seconds; the sign-in link of the server lives as long
_EVERY = 3.0  # seconds between two looks
_SIGINT = 130
_LATER = "You can still finish in the browser; `coco integrations list` shows the state."
_REASONS = {  # HEALTH_REASON_COPY
    "auth_refused": "Key refused. Reconnect to fix.",
    "access_refused": "Access refused. Reconnect to fix.",
    "no_tools": "No tools available. Reconnect to fix.",
    "reauthorization_required": "Sign-in expired. Reconnect.",
    "error": "Connection error. Reconnect.",
}
_COCO_SIDE = "Problem on Coco's side. We are on it."
_HUBSPOT = (
    "HubSpot is connected but incomplete. HubSpot token access with CRM read permissions is required to "
    "continue. Disconnect and reconnect to approve it."
)
_COMMAND_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")  # safe to copy into a shell
CRM = "coco_crm"
_ALIASES = {"crm": CRM}
_SETUP = 60.0  # seconds for the server to create the CRM account
_READY = 60.0  # seconds, after that, until the tool works
_LIST = "`coco integrations list` shows the state."
_CONNECT_CRM = "`coco integrations connect crm`"
_LINK_HOURS = 8  # the CRM sign-in link of the server lives as long


@dataclass(frozen=True)
class Tool:
    """One row of the server. It has only the fields that may be printed, and the ids for a request."""

    name: str
    title: str
    state: str
    reason: str
    shared: bool  # a connection of the workspace
    connected: bool  # on the Connected tab of the web app
    offered: bool  # the server accepts a connect, and also a reconnect
    config_id: str
    mcp_id: str
    self_serve: bool = False  # the server creates the account: no key, no browser
    account: str = ""  # the CRM account of a connected CRM / Database, cleaned


def _key(name: str) -> str:
    return " ".join(name.split()).casefold()


def _health(row: dict, key: str) -> tuple[str, str]:
    """(state, reason), as connectionHealth and the card of the web app."""
    status, health, why = row.get("status"), row.get("health"), row.get("healthReason")
    expired = row.get("reauthorizationRequired") is True
    if health is None:  # an older backend
        broken = expired or status == "error"
        health = "needs_attention" if broken else "working" if status == "connected" else ""
    if health == "working" and status != "error":
        return WORKING, ""
    if health not in ("working", "needs_attention"):
        return OFF, ""
    metered = row.get("activeMode") == "coco_metered" or row.get("metered") is True
    if metered and why in ("auth_refused", "access_refused", "no_tools"):
        return ATTENTION, _COCO_SIDE
    if key == "hubspot" and status == "error":
        return ATTENTION, _HUBSPOT
    why = why or ("reauthorization_required" if expired else "error")
    return ATTENTION, _REASONS.get(str(why), _REASONS["error"])


def _tool(row: object, connected: bool) -> Tool | None:
    name = strategies._text(row.get("name")) if isinstance(row, dict) else ""
    if not name:
        return None
    offered = row.get("transportAvailable") is True and row.get("availabilityStatus") == "available"
    state, reason = _health(row, _key(name)) if connected or offered else (SOON, "")
    ids = [value if isinstance(value, str) else "" for value in (row.get("configId"), row.get("mcpId"))]
    title = strategies._text(row.get("displayName")) or name
    account = _account(row.get("cocoCrmIdentity")) if connected else ""
    return Tool(
        name, title, state, reason, row.get("ownerScope") == "tenant", connected, offered, *ids,
        self_serve=row.get("selfServe") is True, account=account,
    )


def _account(identity: object) -> str:
    """The CRM account, as CocoCrmIdentitySummary of the web app. These are ids, not secrets."""
    if not isinstance(identity, dict):
        return ""
    user, tenant, role = (strategies._text(identity.get(key)) for key in ("userId", "tenantId", "role"))
    if not user:
        return ""
    more = ", ".join(part for part in (f"CRM tenant {tenant}" if tenant else "", f"role {role}" if role else "") if part)
    return f"CRM account: {user}" + (f" ({more})" if more else "")


def load(access: AccessToken, timeout: float = 10) -> list[Tool]:
    """The tools in the order of the web page: connected (broken ones first), available, coming soon."""
    payload = access.request("GET", f"{_PATH}/user", timeout=timeout)
    found = [
        tool
        for tab in ("connected", "available")
        for row in resources._rows(payload, tab)
        if (tool := _tool(row, tab == "connected")) is not None
    ]
    return sorted(found, key=lambda t: t.state != ATTENTION if t.connected else 2 + (t.state == SOON))


def _matches(tools: list[Tool], ref: str) -> list[Tool]:
    """The rows with this name, else with this display name; they can be more than one tool."""
    key = _key(ref)
    found = [t for t in tools if _key(t.name) == key] or [t for t in tools if _key(t.title) == key]
    alias = _ALIASES.get(key)
    return found or ([t for t in tools if _key(t.name) == alias] if alias else [])


def _find(tools: list[Tool], ref: str) -> list[Tool]:
    """The rows of the one tool that the user means, else ApiError with the names to choose from."""
    found = _matches(tools, ref)
    if len({t.name for t in found}) == 1:
        return found
    head = f"several integrations are called '{cards._clip(ref, 40)}'; use the name in front:"
    if not found:
        key = _key(ref)
        words = {word for t in tools for word in (_key(t.name), _key(t.title))}
        near = set(difflib.get_close_matches(key, words, 5)) | {w for w in words if key and key in w}
        found = [t for t in tools if near & {_key(t.name), _key(t.title)}]
        head = f"no integration matches '{cards._clip(ref, 40)}'"
        head += "; did you mean:" if found else "; see `coco integrations list`"
    raise ApiError("\n".join([head, *dict.fromkeys(f"{t.name}\t{t.title}" for t in found)]))


def _current(rows: list[Tool]) -> Tool:
    """The row that counts when a tool has an own and a shared one: the server uses the own one first.

    An expired sign-in is not on the Connected tab, and the connect page repairs it before all others.
    """
    return min(rows, key=lambda t: (t.connected or t.state != ATTENTION, not t.connected, t.shared))


# --- the commands --------------------------------------------------------------------------


def run(app: str, args) -> int:
    return resources.guarded(app, lambda access: _COMMANDS[args.sub](access, args))


def _who(tool: Tool) -> str:
    if not tool.connected:
        return "-"
    if _key(tool.name) == "coco_crm":
        return "Your own login"
    return "Workspace can use" if tool.shared else "Only you can use"


def _list(access: AccessToken, args) -> int:
    tools = load(access)
    if args.json:
        rows = [
            {
                "name": t.name, "displayName": t.title, "state": t.state, "reason": t.reason or None,
                "ownerScope": ("tenant" if t.shared else "user") if t.connected else None,
            }
            for t in tools
        ]
        resources.print_json({"integrations": rows})
        return Exit.OK
    if not tools:
        resources._say_empty("no integrations found")
    for t in tools:
        out("\t".join((t.name, t.state, t.title, _who(t), t.reason or "-")))
    return Exit.OK


def _connect(access: AccessToken, args) -> int:
    tool = _current(_find(load(access), args.name))
    if tool.state == WORKING:
        again = " To sign in again, disconnect it first." if tool.offered and not tool.shared else ""
        out(f"{tool.title} is connected and works.{again}")
        if tool.account:
            out(tool.account)
        return Exit.OK
    if not tool.offered:
        raise ApiError(f"{tool.title} is coming soon for your account; you cannot connect it now")
    if tool.reason == _COCO_SIDE:
        raise ApiError(f"{tool.title}: {_COCO_SIDE}")
    if _key(tool.name) == CRM and tool.self_serve:
        return _provision(access, tool)
    page = f"/integrations?connect={resources._quote(tool.name)}"
    if not resources._interactive():
        out(access.app + page)
        err(f"Open the link in a browser to connect {tool.title}. `coco integrations list` shows the state.")
        return Exit.OK
    try:
        openpage.open_page(access.app, page)
        err(f"Connect {tool.title} in the browser. If no browser opened, open the link above.")
        err(f"Waiting, at most {_WAIT / 60:.0f} minutes. Ctrl-C stops the wait.")
        return _wait(access, tool)
    except KeyboardInterrupt:
        err(f"stopped waiting. {_LATER}")
        return _SIGINT


def _provision(access: AccessToken, tool: Tool) -> int:
    """The "Use CRM / Database" button of the web app: the server creates the CRM account and connects it."""
    if not tool.mcp_id:
        raise ApiError(f"the server did not send the id of {tool.title}; {_LIST}")
    err(f"Setting up {tool.title}: Coco creates your CRM account. No token is needed.")
    try:
        access.request("POST", f"{_PATH}/{resources._quote(tool.mcp_id)}/provision", timeout=_SETUP)
        return _wait(access, tool, _READY, at_once=True, later=_LIST)
    except KeyboardInterrupt:
        err(f"stopped waiting. {_LIST}")
        return _SIGINT


def _wait(
    access: AccessToken, tool: Tool, limit: float = 0, *, at_once: bool = False, later: str = _LATER,
    stop=lambda: False,
) -> int:
    """Look until the tool works: a connection that is present but broken is not the end.

    `stop()` true ends the wait without a word: its caller has gone (Ctrl-C in the chat).
    """
    deadline, trouble = time.monotonic() + (limit or _WAIT), ""
    while (left := deadline - time.monotonic()) > 0:
        if not at_once:
            time.sleep(min(_EVERY, left))
        at_once = False
        if stop():
            return _SIGINT
        try:
            rows = [t for t in load(access) if t.name == tool.name]
        except WorkspaceLost:
            raise
        except ApiError as exc:  # the network can come back before the limit
            trouble = f" Last error: {exc}."
            continue
        trouble = ""
        if not rows:
            continue
        now = _current(rows)
        if now.state == WORKING:
            out(f"{tool.title} is connected.")
            if now.account:
                out(now.account)
            return Exit.OK
        if (now.state, now.reason) != (tool.state, tool.reason):
            err(f"{tool.title}: {now.state}. {now.reason}".rstrip())
        tool = now
    err(f"stopped waiting: {tool.title} is not ready ({tool.state}).{trouble} {later}")
    return Exit.TIMEOUT


def _disconnect(access: AccessToken, args) -> int:
    found = _find(load(access), args.name)
    title, rows = found[0].title, [t for t in found if t.connected]
    if not rows:
        raise ApiError(f"{title} is not connected")
    tool = next((t for t in rows if not t.shared), None)
    if tool is None:  # the server would do it for each member, and it does not say whose connection it is
        raise ApiError(
            f"{title} is a connection of your workspace. The CLI disconnects only your own connections. "
            f"See it in the web app: {access.app}/integrations"
        )
    text = f"Disconnect {title}? Coco will stop using it until you reconnect."
    if len(rows) > 1:
        text = f"Disconnect your own {title} connection? Coco can still use the one of your workspace."
    stopped = resources.confirm(f"{text} [y/N] ", args.yes)
    if stopped is not None:
        return stopped
    quoted = resources._quote(tool.config_id or tool.mcp_id)
    path = f"configs/{quoted}" if tool.config_id else f"{quoted}/disable"
    answer = access.request("DELETE", f"{_PATH}/{path}")
    if not isinstance(answer, dict) or answer.get("status") != "disabled":
        raise ApiError("the server did not confirm the disconnect; look at `coco integrations list`")
    if args.json:
        resources.print_json({"name": tool.name, "status": "disabled"})
    else:
        out(f"disconnected {title}")
    return Exit.OK


_COMMANDS = {"list": _list, "connect": _connect, "disconnect": _disconnect}


# --- coco open crm -------------------------------------------------------------------------


def open_crm(app: str, opener) -> int:
    """The "Open CRM" button of the web app. The link has a sign-in token in its fragment: it is a secret."""
    return resources.guarded(app, lambda access: _open_crm(access, opener))


def _open_crm(access: AccessToken, opener) -> int:
    rows = [t for t in load(access) if _key(t.name) == CRM]
    tool = _current(rows) if rows else None
    if tool is None or not tool.connected:
        title = tool.title if tool else "CRM / Database"
        raise ApiError(f"{title} is not connected. Connect it first: {_CONNECT_CRM}")
    if not tool.mcp_id:
        raise ApiError(f"the server did not send the id of {tool.title}; {_LIST}")
    answer = access.request("POST", f"{_PATH}/{resources._quote(tool.mcp_id)}/open-crm", timeout=30)
    link = answer.get("url") if isinstance(answer, dict) else None
    if not _usable(link):
        raise ApiError(f"the server sent no usable sign-in link for {tool.title}")
    try:
        opened = bool(opener(link))
    except (webbrowser.Error, OSError):  # then the user opens the link
        opened = False
    if opened:
        err(f"Opened {tool.title} in the browser. You are signed in for {_LINK_HOURS} hours.")
        return Exit.OK
    out(link, redacted=True)  # it passed _usable: no control character; a mask would break the link
    err(f"warning: this link signs you in to your CRM for {_LINK_HOURS} hours; do not share it or log it.")
    return Exit.OK


def _usable(link: object) -> bool:
    """An http(s) link without spaces or control characters; else nothing is opened or printed."""
    if not isinstance(link, str) or not 0 < len(link) <= 8192 or any(ch.isspace() or not ch.isprintable() for ch in link):
        return False
    try:
        parts = urllib.parse.urlsplit(link)
    except ValueError:
        return False
    return parts.scheme in ("https", "http") and bool(parts.hostname)


# --- a tool in a chat needs a new sign-in --------------------------------------------------


def repair_lines(access: AccessToken, expired: list[tuple[str, str]], timeout: float) -> list[str]:
    """One line for each tool of (name, display name). A command has only a name that the server accepts."""
    tools = load(access, timeout)
    lines = []
    for name, title in expired:
        found = _matches(tools, name) or _matches(tools, title)
        names = {t.name for t in found}
        if len(names) == 1 and found[0].offered and _COMMAND_NAME.fullmatch(found[0].name):
            lines.append(f"{found[0].title} needs a new sign-in: `coco integrations connect {found[0].name}`")
        else:
            lines.append(REPAIR)
    return list(dict.fromkeys(lines))

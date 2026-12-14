"""The tools that Coco can use: their state, the connect page and the disconnect.

The rules and the words are those of the web app: pages/Integrations.tsx and lib/mcpCatalog.ts.
A connection is made only in the browser: the OAuth callback needs a cookie that the CLI does not have.
"""

from __future__ import annotations

import difflib
import re
import time
from dataclasses import dataclass

from coco import cards, openpage, resources, strategies
from coco.authapi import AccessToken, ApiError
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
_OFFERED = frozenset(  # DEMO_AVAILABLE
    {"apollo", "attio", "hubspot", "checkpoint_hubspot", "heyreach", "apify", "cargo", "lemlist",
     "salesforge", "smartlead", "glyphic", "moltsets"}
)
_WAITS_FOR_LAUNCH = frozenset({"google_calendar"})  # OAUTH_WAITS_FOR_LAUNCH
_COMMAND_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")  # safe to copy into a shell


@dataclass(frozen=True)
class Tool:
    """One row of the server. It has only the fields that may be printed, and the ids for a request."""

    name: str
    title: str
    state: str
    reason: str
    shared: bool  # a connection of the workspace
    connected: bool  # on the Connected tab of the web app
    config_id: str
    mcp_id: str


def _key(name: str) -> str:
    return " ".join(name.split()).casefold()


def _is_offered(row: dict, key: str) -> bool:
    """isDemoAvailable: the other tools are on the Coming Soon tab."""
    usable = row.get("transportAvailable") is True
    if row.get("availabilityStatus") == "available":
        return usable
    oauth = row.get("authMode") == "oauth" or key == "gmail"
    return usable and key not in _WAITS_FOR_LAUNCH and (key in _OFFERED or oauth)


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
    key = _key(name)
    state, reason = _health(row, key) if connected or _is_offered(row, key) else (SOON, "")
    ids = [value if isinstance(value, str) else "" for value in (row.get("configId"), row.get("mcpId"))]
    title = strategies._text(row.get("displayName")) or name
    return Tool(name, title, state, reason, row.get("ownerScope") == "tenant", connected, *ids)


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
    return [t for t in tools if _key(t.name) == key] or [t for t in tools if _key(t.title) == key]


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
        out(f"{tool.title} is connected and works." + ("" if tool.shared else " To sign in again, disconnect it first."))
        return Exit.OK
    if tool.state == SOON:
        raise ApiError(f"{tool.title} is coming soon; you cannot connect it yet")
    if tool.reason == _COCO_SIDE:
        raise ApiError(f"{tool.title}: {_COCO_SIDE}")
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


def _wait(access: AccessToken, tool: Tool) -> int:
    """Look until the tool works: a connection that is present but broken is not the end."""
    deadline, trouble = time.monotonic() + _WAIT, ""
    while (left := deadline - time.monotonic()) > 0:
        time.sleep(min(_EVERY, left))
        try:
            rows = [t for t in load(access) if t.name == tool.name]
        except ApiError as exc:  # the network can come back before the limit
            trouble = f" Last error: {exc}."
            continue
        trouble = ""
        if not rows:
            continue
        now = _current(rows)
        if now.state == WORKING:
            out(f"{tool.title} is connected.")
            return Exit.OK
        if (now.state, now.reason) != (tool.state, tool.reason):
            err(f"{tool.title}: {now.state}. {now.reason}".rstrip())
        tool = now
    err(f"stopped waiting: {tool.title} is not ready ({tool.state}).{trouble} {_LATER}")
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


# --- a tool in a chat needs a new sign-in --------------------------------------------------


def repair_lines(access: AccessToken, expired: list[tuple[str, str]], timeout: float) -> list[str]:
    """One line for each tool of (name, display name). A command has only a name that the server lists."""
    tools = load(access, timeout)
    lines = []
    for name, title in expired:
        found = _matches(tools, name) or _matches(tools, title)
        names = {t.name for t in found}
        if len(names) == 1 and _COMMAND_NAME.fullmatch(found[0].name):
            lines.append(f"{found[0].title} needs a new sign-in: `coco integrations connect {found[0].name}`")
        else:
            lines.append(REPAIR)
    return list(dict.fromkeys(lines))

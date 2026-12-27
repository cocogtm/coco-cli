"""The notifications of the web app (components/Inbox.tsx): finished work, alerts, signals and approvals."""

from __future__ import annotations

import argparse

from coco import resources
from coco.authapi import AccessToken, ApiError
from coco.config import Exit
from coco.output import _safe, err, out

_PATH = "/api/notifications"
_KINDS = ("approval", "completion", "signal", "alert", "system")
_MAX = 100  # the most that the server lists; it has no pages
_DEFAULT = 50
_NOUNS = ("notification", "inbox", "notifications")
_ID = "id of the notification from `coco inbox`, or its first characters (at least 4)"
_DECIDE = "To decide what waits for you: coco pending list"


def _limit(text: str) -> int:
    if not text.isdecimal() or not 1 <= int(text) <= _MAX:
        raise argparse.ArgumentTypeError(f"type a number from 1 to {_MAX}")
    return int(text)


def _filters(parser: argparse.ArgumentParser, kinds: str = "kind", **default) -> None:
    parser.add_argument(
        "--archived", action="store_true", help="the archived notifications in place of the others", **default
    )
    parser.add_argument(
        "--kind", action="append", dest=kinds, choices=_KINDS, help="only this kind; can be repeated", **default
    )
    parser.add_argument("--limit", type=_limit, help=f"how many, at most {_MAX} (default {_DEFAULT})", **default)


def add_parser(command, sub) -> None:
    """`command` makes a parser with --app. Without a second word, `coco inbox` lists."""
    parser = command(sub, "inbox", "List your notifications, newest first; mark them read or archive them.")
    parser.set_defaults(fail=parser.error)
    parser.add_argument("--json", action="store_true", help="print the full answer as JSON")
    _filters(parser)
    parts = parser.add_subparsers(dest="sub", title="commands", metavar="<command>")
    keep = {"default": argparse.SUPPRESS}  # an option before the second word stays
    for name, text in (
        ("list", "List your notifications, newest first. The same as `coco inbox`."),
        ("read", "Show one notification and mark it read."),
        ("archive", "Archive a notification. It is then also read; the server has no way back."),
        ("read-all", "Mark all notifications read, except the archived ones."),
    ):
        part = command(parts, name, text)
        part.add_argument("--json", action="store_true", help="print the full answer as JSON", **keep)
        if name == "list":
            _filters(part, kinds="more_kinds", **keep)  # its own list: argparse would drop the first one
        elif name != "read-all":
            part.add_argument("id", help=_ID)


def run(app: str, args) -> int:
    sub = args.sub or "list"
    args.kind = (args.kind or []) + getattr(args, "more_kinds", [])
    if sub != "list" and (args.archived or args.kind or args.limit is not None):
        args.fail(f"--archived, --kind and --limit are only for the list, not for `{sub}`")
    return resources.guarded(app, lambda access: _COMMANDS[sub](access, args))


def _rows(access: AccessToken, *, archived: bool, kinds: list[str] | None = None, limit: int = _MAX) -> tuple[dict, list]:
    query = {"kind": kinds, "archived": "true" if archived else None, "limit": limit}
    data = access.request("GET", _PATH, query=query)
    if not isinstance(data, dict) or not isinstance(data.get("notifications"), list):
        raise ApiError("invalid response")
    return data, [r for r in data["notifications"] if isinstance(r, dict) and isinstance(r.get("id"), str)]


def _list(access: AccessToken, args) -> int:
    limit = args.limit or _DEFAULT
    data, rows = _rows(access, archived=args.archived, kinds=args.kind, limit=limit)
    if args.json:
        resources.print_json(data)
        return Exit.OK
    if not rows:
        resources._say_empty("no archived notifications" if args.archived else "no notifications")
    for row in rows:
        out("\t".join((
            _safe(row["id"]), _safe(row.get("kind")) or "-", resources._age(row.get("createdAt")),
            "read" if row.get("read") is True else "unread", _text(row),
        )))
    if len(rows) >= limit:
        more = f"; see more with --limit (at most {_MAX})" if limit < _MAX else ", the most that the server gives"
        err(f"Only the newest {limit} are shown{more}.")
    return Exit.OK


def _text(row: dict) -> str:
    title, context = _safe(row.get("title")) or "(no title)", _safe(row.get("ctx"))
    return f"{title} - {context}" if context else title


def _ident(access: AccessToken, ref: str, archived: bool) -> str:
    """The full id. A short one is looked up in what the server lists."""
    ref = ref.strip().lower()
    if len(resources._ref_parts(ref)[1]) == resources._UUID_DIGITS:
        return ref
    resources._long_enough(ref, _NOUNS[0])
    rows = _rows(access, archived=False)[1]
    if archived:
        rows += _rows(access, archived=True)[1]
    return resources._one_match(ref, rows, _NOUNS, ("id", "kind"))["id"]


def _change(access: AccessToken, args, action: str) -> dict:
    ident = _ident(access, args.id, archived=action == "read")
    row = access.request("POST", f"{_PATH}/{resources._quote(ident)}/{action}")
    if not isinstance(row, dict) or row.get("read" if action == "read" else "archived") is not True:
        raise ApiError("invalid response")
    return row


def _read(access: AccessToken, args) -> int:
    row = _change(access, args, "read")
    if args.json:
        resources.print_json(row)
        return Exit.OK
    out(_safe(row.get("title")) or "(no title)")
    if _safe(row.get("ctx")):
        out(_safe(row["ctx"]))
    out(f"{_safe(row.get('kind')) or 'unknown kind'}, {resources._age(row.get('createdAt'))}, marked read")
    href = row.get("href")
    if isinstance(href, str) and href.startswith("/") and not href.startswith("//"):  # canNavigate in Inbox.tsx
        out(f"open in web: {access.app}{_safe(href)}")
    if row.get("kind") == "approval":
        err(_DECIDE)
    return Exit.OK


def _archive(access: AccessToken, args) -> int:
    row = _change(access, args, "archive")
    if args.json:
        resources.print_json(row)
    else:
        out(f"archived '{_safe(row.get('title')) or '(no title)'}'")
    return Exit.OK


def _read_all(access: AccessToken, args) -> int:
    data = access.request("POST", f"{_PATH}/read-all")
    count = data.get("updated") if isinstance(data, dict) else None
    if isinstance(count, bool) or not isinstance(count, int):
        raise ApiError("invalid response")
    if args.json:
        resources.print_json(data)
    else:
        out(f"marked {count} {'notification' if count == 1 else 'notifications'} read")
    return Exit.OK


_COMMANDS = {"list": _list, "read": _read, "archive": _archive, "read-all": _read_all}

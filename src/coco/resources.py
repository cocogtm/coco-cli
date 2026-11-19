"""Read commands for strategies, tasks and chats."""

from __future__ import annotations

import json
import urllib.parse

from coco import creds
from coco.authapi import AccessToken, ApiError, AuthError
from coco.config import Exit
from coco.output import err, out

_EXPIRED = "Your CLI login expired or was revoked. Run `coco login`."
_COUNTS = ("runs", "events", "pendingApprovals")


def run(app: str, args, *, access=None) -> int:
    if access is None:
        entry = creds.load(app)
        refresh = None if not isinstance(entry, dict) else entry.get("refreshToken")
        if not isinstance(refresh, str) or refresh.strip() == "":
            err("not signed in")
            return Exit.AUTH
        access = AccessToken(app, refresh)
    try:
        payload = _get(access, args)
    except AuthError:
        err(_EXPIRED)
        return Exit.AUTH
    except ApiError as exc:
        err(str(exc))
        return Exit.BACKEND
    if getattr(args, "json", False):
        out(json.dumps(payload, sort_keys=True, indent=2))
    else:
        _human(args, payload)
    return Exit.OK


def _get(access: AccessToken, args):
    cmd = args.cmd
    sub = args.sub
    if cmd == "strategies" and sub == "list":
        return access.request("GET", "/api/strategies", query=_strategies_query(args))
    if cmd == "strategies" and sub == "show":
        return access.request("GET", "/api/strategies/" + _quote(args.id))
    if cmd == "tasks" and sub == "list":
        return access.request("GET", "/api/tasks", query=_tasks_query(args))
    if cmd == "tasks" and sub == "show":
        return access.request("GET", "/api/tasks/by-ref/" + _quote(args.ref))
    if cmd == "chats" and sub == "list":
        return access.request("GET", "/api/conversations", query=_chats_query(args))
    if cmd == "chats" and sub == "show":
        return access.request(
            "GET", "/api/sessions/" + _quote(args.id) + "/messages", timeout=60
        )
    raise ApiError("unknown command")


def _quote(value: str) -> str:
    return urllib.parse.quote(value, safe="")


def _pairs(items: list[tuple[str, object]]) -> dict | None:
    query: dict = {}
    for key, value in items:
        if value is None:
            continue
        if isinstance(value, list) and not value:
            continue
        query[key] = value
    return query or None


def _strategies_query(args) -> dict | None:
    archived = "true" if getattr(args, "include_archived", False) else None
    return _pairs([("status", getattr(args, "status", None)), ("include_archived", archived)])


def _tasks_query(args) -> dict | None:
    scheduled = "true" if getattr(args, "scheduled", False) else None
    return _pairs(
        [
            ("boardStatus", getattr(args, "board_status", None)),
            ("source", getattr(args, "source", None)),
            ("owner", getattr(args, "owner", None)),
            ("urgency", getattr(args, "urgency", None)),
            ("q", getattr(args, "q", None)),
            ("isScheduled", scheduled),
        ]
    )


def _chats_query(args) -> dict | None:
    return _pairs(
        [("limit", getattr(args, "limit", None)), ("offset", getattr(args, "offset", None))]
    )


def _human(args, payload) -> None:
    cmd = args.cmd
    sub = args.sub
    if cmd == "strategies" and sub == "list":
        rows = payload if isinstance(payload, list) else []
        _table(rows, ("id", "status", "name"))
        return
    if cmd == "tasks" and sub == "list":
        _table(_rows(payload, "tasks"), ("ref", "boardStatus", "urgency", "title"))
        return
    if cmd == "chats" and sub == "list":
        _table(
            _rows(payload, "conversations"),
            ("session_id", "last_updated", "message_count", "preview"),
        )
        return
    if cmd == "strategies" and sub == "show":
        _scalars(payload)
        return
    if cmd == "tasks" and sub == "show":
        task = payload.get("task") if isinstance(payload, dict) else None
        _scalars(task if isinstance(task, dict) else {}, nested=False)
        _counts(payload)
        return
    if cmd == "chats" and sub == "show":
        _messages(payload)


def _rows(payload, key: str) -> list:
    if not isinstance(payload, dict):
        return []
    rows = payload.get(key)
    return rows if isinstance(rows, list) else []


def _table(rows: list, fields: tuple[str, ...]) -> None:
    for item in rows:
        out("\t".join(_cell(item, field) for field in fields))


def _cell(item, field: str) -> str:
    value = item.get(field) if isinstance(item, dict) else None
    if field == "name" and value is None and isinstance(item, dict):
        value = item.get("title")
    if field == "preview" and isinstance(value, str):
        value = value[:60]
    if value is None:
        return "-"
    if isinstance(value, str):
        return _one_line(value)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return _one_line(_compact(value))


def _scalars(obj, *, nested: bool = True) -> None:
    if not isinstance(obj, dict):
        return
    for key in sorted(obj):
        value = obj[key]
        if isinstance(value, (dict, list)):
            if nested:
                out(f"{key}: {_compact(value)}")
            continue
        out(f"{key}: {_plain(value)}")


def _counts(payload) -> None:
    data = payload if isinstance(payload, dict) else {}
    for name in _COUNTS:
        value = data.get(name)
        count = len(value) if isinstance(value, list) else 0
        out(f"{name}: {count}")


def _messages(payload) -> None:
    messages = payload.get("messages") if isinstance(payload, dict) else None
    if not isinstance(messages, list):
        return
    for item in messages:
        if not isinstance(item, dict):
            out("-: -")
            continue
        role = item.get("role")
        content = item.get("content")
        role_text = role if isinstance(role, str) else "-"
        body = content if isinstance(content, str) else _compact(content)
        out(f"{role_text}: {body}")


def _plain(value) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return value
    return str(value)


def _compact(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _one_line(text: str) -> str:
    return text.replace("\t", " ").replace("\r", " ").replace("\n", " ")

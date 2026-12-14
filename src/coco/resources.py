"""Read and write commands for strategies, tasks and chats."""

from __future__ import annotations

import json
import sys
import unicodedata
import urllib.parse
from datetime import UTC, datetime

from coco import creds
from coco.authapi import AccessToken, ApiError, ApiTimeout, AuthError, InvalidGrant
from coco.config import Exit
from coco.output import err, out, redact_obj, redact_text

_EXPIRED = "Your CLI login expired or was revoked. Run `coco login`."
_COUNTS = ("runs", "events", "pendingApprovals")
_YES = "--yes: skipping confirmation"
_WRITES = {
    ("strategies", "pause"),
    ("strategies", "resume"),
    ("strategies", "run"),
    ("tasks", "create"),
    ("tasks", "execute"),
    ("chats", "delete"),
}


def run(app: str, args, *, access=None) -> int:
    if access is None:
        entry = creds.load(app)
        refresh = None if not isinstance(entry, dict) else entry.get("refreshToken")
        if not isinstance(refresh, str) or refresh.strip() == "":
            err("not signed in")
            return Exit.AUTH
        access = AccessToken(app, refresh)
    writing = (args.cmd, args.sub) in _WRITES
    if writing:
        stopped = _confirm(args)
        if stopped is not None:
            return stopped
    try:
        payload = _mutate(access, args) if writing else _get(access, args)
    except AuthError as exc:
        err(_EXPIRED)  # first: a store that cannot be rewritten must not hide the way out
        if isinstance(exc, InvalidGrant):  # refresh token dead: drop it, never a newer login
            try:
                creds.delete(app, only_if_refresh=access.refresh_token)
            except Exception:  # noqa: BLE001, S110 - best effort: the way out was already printed
                pass
        return Exit.AUTH
    except ApiTimeout as exc:
        err(str(exc))
        return Exit.TIMEOUT
    except ApiError as exc:
        err(str(exc))
        return Exit.BACKEND
    payload = redact_obj(payload)
    if getattr(args, "json", False):
        out(json.dumps(payload, sort_keys=True, indent=2), redacted=True)
    elif writing:
        _wrote(args, payload)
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
        return history(access, args.id)
    raise ApiError("unknown command")


def history(access: AccessToken, chat_id: str, timeout: float = 60):
    return access.request("GET", "/api/sessions/" + _quote(chat_id) + "/messages", timeout=timeout)


def show_recent(chat_id: str, payload, limit: int) -> None:
    """The end of a chat, printed by the `coco chats show` code without tool and empty rows."""
    rows = [
        row
        for row in _rows(redact_obj(payload), "messages")
        if isinstance(row, dict) and row.get("role") in ("user", "assistant") and _filled(row)
    ]
    older = len(rows) - limit
    if not rows:
        out("no messages in this chat yet")
    if older > 0:
        noun = "message" if older == 1 else "messages"
        out(f"({older} older {noun} not shown; see all: coco chats show {chat_id})")
    _messages({"messages": rows[-limit:]})


def _filled(row: dict) -> bool:
    content = row.get("content")
    return bool(content.strip() if isinstance(content, str) else content)


def recent_chats(access: AccessToken, limit: int, timeout: float) -> list[tuple[str, str]]:
    """(id, "title  (age)") of the chats used last, newest first."""
    payload = access.request(
        "GET", "/api/conversations", query={"limit": limit}, timeout=timeout
    )
    chats = []
    for row in _rows(payload, "conversations")[:limit]:
        chat_id = row.get("session_id") if isinstance(row, dict) else None
        if isinstance(chat_id, str) and chat_id:
            title = _cell(redact_obj(row), "preview").strip()
            title = "(no title)" if title in ("", "-") else title
            chats.append((chat_id, f"{title}  ({_age(row.get('last_updated'))})"))
    return chats


def _age(value) -> str:
    try:
        then = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return "age unknown"
    if then.tzinfo is None:
        then = then.replace(tzinfo=UTC)
    minutes = int((datetime.now(UTC) - then).total_seconds() // 60)
    if minutes < 1:
        return "just now"
    if minutes < 60:
        return f"{minutes} min ago"
    if minutes < 24 * 60:
        return f"{minutes // 60} h ago"
    return f"{minutes // (24 * 60)} d ago"


def _interactive() -> bool:
    try:
        return bool(sys.stdin.isatty())
    except (AttributeError, ValueError):
        return False


def _confirm(args) -> int | None:
    if getattr(args, "yes", False) and not _interactive():
        err(_YES)
        return None
    sys.stderr.write(redact_text(_prompt(args)))
    sys.stderr.flush()
    try:
        answer = input()
    except EOFError:
        err("confirmation required; pass --yes")
        return Exit.BACKEND
    if answer.strip().casefold() in {"y", "yes"}:
        return None
    err("cancelled")
    return Exit.OK


def _prompt(args) -> str:
    cmd = args.cmd
    sub = args.sub
    if cmd == "strategies" and sub == "pause":
        action, target = "pause strategy", args.id
    elif cmd == "strategies" and sub == "resume":
        action, target = "resume strategy", args.id
    elif cmd == "strategies" and sub == "run":
        action, target = "run strategy", args.id
    elif cmd == "tasks" and sub == "create":
        action, target = "create task", f"'{args.title}'"
    elif cmd == "tasks" and sub == "execute":
        action, target = "run task", args.ref
    else:
        action, target = "delete chat", args.id
    text = f"{action} {target}? [y/N] "
    return "".join(" " if unicodedata.category(ch) == "Cc" else ch for ch in text)


def _mutate(access: AccessToken, args):
    cmd = args.cmd
    sub = args.sub
    if cmd == "strategies" and sub == "pause":
        return access.request(
            "POST", "/api/strategies/" + _quote(args.id) + "/pause", _given(args)
        )
    if cmd == "strategies" and sub == "resume":
        return access.request(
            "POST", "/api/strategies/" + _quote(args.id) + "/resume", _note(args)
        )
    if cmd == "strategies" and sub == "run":
        return access.request("POST", "/api/strategies/" + _quote(args.id) + "/run-now", {})
    if cmd == "tasks" and sub == "create":
        return access.request("POST", "/api/tasks", _task_body(args))
    if cmd == "tasks" and sub == "execute":
        return access.request("POST", "/api/tasks/by-ref/" + _quote(args.ref) + "/execute", {})
    if cmd == "chats" and sub == "delete":
        return access.request("DELETE", "/api/conversations/" + _quote(args.id))
    raise ApiError("unknown command")


def _given(args) -> dict:
    body: dict = {}
    reason = getattr(args, "reason", None)
    note = getattr(args, "note", None)
    if reason is not None:
        body["reason"] = reason
    if note is not None:
        body["note"] = note
    return body


def _note(args) -> dict:
    note = getattr(args, "note", None)
    if note is None:
        return {}
    return {"note": note}


def _task_body(args) -> dict:
    body: dict = {"title": args.title}
    description = getattr(args, "description", None)
    urgency = getattr(args, "urgency", None)
    due = getattr(args, "due", None)
    if description is not None:
        body["description"] = description
    if urgency is not None:
        body["urgency"] = urgency
    if due is not None:
        body["dueDate"] = due
    return body


def _wrote(args, payload) -> None:
    cmd = args.cmd
    sub = args.sub
    if cmd == "strategies" and sub == "pause":
        out(f"paused strategy {args.id}")
        return
    if cmd == "strategies" and sub == "resume":
        out(f"resumed strategy {args.id}")
        return
    if cmd == "strategies" and sub == "run":
        out(f"ran strategy {args.id}")
        return
    if cmd == "tasks" and sub == "create":
        ref = _created_ref(payload)
        out(f"created task {ref if ref is not None else args.title}")
        return
    if cmd == "tasks" and sub == "execute":
        run_id = payload.get("runId") if isinstance(payload, dict) else None
        label = run_id if isinstance(run_id, str) and run_id != "" else "-"
        out(f"queued run {label}")
        return
    out(f"deleted chat {args.id}")


def _created_ref(payload) -> str | None:
    if not isinstance(payload, dict):
        return None
    task = payload.get("task")
    if not isinstance(task, dict):
        return None
    ref = task.get("ref")
    if isinstance(ref, str) and ref != "":
        return ref
    return None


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
                out(f"{key}: {_compact(value)}", redacted=True)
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

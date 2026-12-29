"""Read and write commands for strategies, tasks and chats."""

from __future__ import annotations

import json
import sys
import unicodedata
import urllib.parse
from datetime import UTC, datetime

from coco import cards, creds, strategies
from coco.authapi import AccessToken, ApiError, ApiTimeout, AuthError, InvalidGrant
from coco.config import Exit
from coco.output import clean, err, out, redact_obj, redact_text

_EXPIRED = "Your CLI login expired or was revoked. Run `coco login`."
_COUNTS = ("runs", "events", "pendingApprovals")
_YES = "--yes: skipping confirmation"
_WRITES = {
    ("tasks", "create"),
    ("chats", "delete"),
}
_CLOSE = {  # words of the web app, the board statuses that the server refuses
    "done": ("mark done", ("pending_decision", "in_progress", "failed", "cancelled")),
    "decline": ("decline", ("in_progress", "failed", "completed")),
}
_MAX_CHATS = 200  # the most that the server lists at once
_MIN_REF = 4
_UUID_DIGITS = 32
_REPEAT = (
    "--repeat takes daily, weekdays, weekly on <day> or monthly on <1-31>, each with "
    "an optional `at HH:MM`"
)
_TASK_ACTIONS = {  # question, result, (method, path after the ref, body)
    "done": ("mark task {} done", "marked task {} done",
             ("POST", "/transition", {"toStatus": "completed"})),
    "decline": ("decline task {}", "declined task {}",
                ("POST", "/transition", {"toStatus": "cancelled"})),
    "owner": ("change the owner of task {} to {}", "changed the owner of task {} to {}",
              ("POST", "/owner", None)),
    "pause": ("pause the schedule of task {}", "paused the schedule of task {}",
              ("POST", "/pause-schedule", {})),
    "resume": ("resume the schedule of task {}", "resumed the schedule of task {}",
               ("POST", "/resume-schedule", {})),
    "delete": ("This cannot be undone: delete task {}, its schedule and its run history",
               "deleted task {}", ("DELETE", "", None)),
    "execute": ("execute task {}", "", ("POST", "/execute", {})),
}


def guarded(app: str, work, *, access=None) -> int:
    """Run `work(access)` with the stored login; a failed request gives a sentence and an exit code."""
    if access is None:
        entry = creds.load(app)
        refresh = None if not isinstance(entry, dict) else entry.get("refreshToken")
        if not isinstance(refresh, str) or refresh.strip() == "":
            err("not signed in")
            return Exit.AUTH
        access = AccessToken(app, refresh, workspace=creds.workspace(entry))
    try:
        return work(access)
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
        if exc.code == "invalid_schedule":
            err(_REPEAT)
        return Exit.BACKEND


def run(app: str, args, *, access=None) -> int:
    return guarded(app, lambda access: _run(access, args), access=access)


def _run(access: AccessToken, args) -> int:
    if args.cmd == "pending":
        from coco import pending  # it uses this module

        return pending.run(access, args)
    acting = args.cmd == "tasks" and args.sub in _TASK_ACTIONS
    strategy = args.cmd == "strategies" and hasattr(args, "id")
    changing = strategy and strategies.writes(args)
    writing = acting or changing or (args.cmd, args.sub) in _WRITES
    if args.cmd == "tasks" and hasattr(args, "ref"):
        args.ref = args.ref.strip().lower()
    if acting:
        args.task = _find_task(access, args.ref)
    if strategy:
        args.strategy = _find_strategy(access, args.id.strip())
    refusal = _not_offered(args) if acting else None
    if changing:
        refusal = strategies.refusal(args, _named(args.strategy), _interactive())
    if refusal is not None:
        err(refusal)
        return Exit.BACKEND
    if changing and strategies.unchanged(args):
        err("The schedule is already like this; nothing was changed.")
        writing = False
    if args.cmd == "chats" and args.sub == "delete":
        args.title = _chat_title(access, args.id)
    if writing:
        stopped = _confirm(args)
        if stopped is not None:
            return stopped
    if changing and args.sub == "run" and strategies.draft(args.strategy):
        _check_draft(access, args.strategy)
    payload = redact_obj(_mutate(access, args) if writing else _get(access, args))
    if getattr(args, "json", False):
        print_json(payload)
    elif writing:
        _wrote(args, payload)
    else:
        _human(args, payload)
    return Exit.OK


def print_json(payload) -> None:
    out(json.dumps(redact_obj(payload), sort_keys=True, indent=2), redacted=True)


def _get(access: AccessToken, args):
    cmd = args.cmd
    sub = args.sub
    if cmd == "strategies" and sub == "list":
        return access.request("GET", "/api/strategies", query=_strategies_query(args))
    if cmd == "strategies" and sub in ("show", "schedule"):
        return args.strategy
    if cmd == "strategies":
        path = f"/api/strategies/{_quote(args.strategy['id'])}/{sub}"
        return access.request("GET", path, query=_page_query(args))
    if cmd == "tasks" and sub == "list":
        return access.request("GET", "/api/tasks", query=_tasks_query(args))
    if cmd == "tasks" and sub == "show":
        ref = args.ref if _is_full(args.ref) else _find_task(access, args.ref)["ref"]
        return access.request("GET", "/api/tasks/by-ref/" + _quote(ref))
    if cmd == "chats" and sub == "list":
        return access.request("GET", "/api/conversations", query=_page_query(args))
    if cmd == "chats" and sub == "show":
        return history(access, args.id)
    raise ApiError("unknown command")


def _ref_parts(ref: str) -> tuple[str, str]:
    """(source, hex digits of the id); the source is empty when the user typed only the id."""
    source, _, ident = ref.lower().rpartition(":")
    return source, ident.replace("-", "")


def _is_full(ref: str) -> bool:
    source, digits = _ref_parts(ref)
    return source != "" and len(digits) == _UUID_DIGITS


def _find_task(access: AccessToken, ref: str) -> dict:
    """The one task that a full or short ref means, else ApiError with a sentence."""
    if _is_full(ref):
        payload = access.request("GET", "/api/tasks/by-ref/" + _quote(ref))
        task = payload.get("task") if isinstance(payload, dict) else None
        if not isinstance(task, dict) or not isinstance(task.get("ref"), str):
            raise ApiError("invalid response")
        return task
    _long_enough(ref, "task")
    rows = _rows(access.request("GET", "/api/tasks"), "tasks")
    return _one_match(ref, rows, ("task", "tasks"), ("ref", "boardStatus"))


def _find_strategy(access: AccessToken, ref: str) -> dict:
    """The strategy as the server has it now; the list only turns a short id into a full one."""
    if len(_ref_parts(ref)[1]) != _UUID_DIGITS:
        _long_enough(ref, "strategy")
        rows = access.request("GET", "/api/strategies", query={"include_archived": "true"})
        rows = rows if isinstance(rows, list) else []
        ref = _one_match(ref, rows, ("strategy", "strategies"), ("id", "status"))["id"]
    found = access.request("GET", "/api/strategies/" + _quote(ref))
    if not isinstance(found, dict) or not isinstance(found.get("id"), str):
        raise ApiError("invalid response")
    return found


def _check_draft(access: AccessToken, asked: dict) -> None:
    """The user said yes to one draft: the server must still have that draft."""
    now = _find_strategy(access, asked["id"])
    if any(now.get(key) != asked.get(key) for key in ("status", "config", "archived_at")):
        raise ApiError(f"{_named(asked)} changed while the question was open. Nothing was started. "
                       "Look at it with `coco strategies show`, then try again.")


def _long_enough(ref: str, noun: str) -> None:
    if len(_ref_parts(ref)[1]) < _MIN_REF:
        raise ApiError(f"'{ref}' is too short; use at least {_MIN_REF} characters of the {noun} id")


def _one_match(ref: str, rows: list, nouns: tuple[str, ...], fields: tuple[str, str]) -> dict:
    """The one row whose id starts with `ref`, else ApiError with a sentence; fields: id, status.

    nouns: one row, the command, and the rows when that is another word than the command.
    """
    source, digits = _ref_parts(ref)
    key, status = fields
    found = []
    for row in rows:
        if isinstance(row, dict) and isinstance(row.get(key), str):
            row_source, row_digits = _ref_parts(row[key])
            if row_digits.startswith(digits) and source in ("", row_source):
                found.append(row)
    if not found:
        raise ApiError(f"no {nouns[0]} matches '{ref}'; see `coco {nouns[1]} list`")
    if len(found) > 1:
        shown = ["\t".join((r[key], _cell(r, status), _title(r))) for r in found]
        head = f"{len(found)} {nouns[-1]} match '{ref}'; type more characters of the id:"
        raise ApiError("\n".join([head, *shown]))
    return found[0]


def _title(row: dict) -> str:
    """The title of a task, or the name of a strategy."""
    return _one_line(clean(redact_text(_cell(row, "title" if "title" in row else "name"))))


def _named(row: dict) -> str:
    return f"'{_title(row)}'"


def _not_offered(args) -> str | None:
    """Why the web app does not offer this action for the task; the API alone would permit some."""
    sub, task = args.sub, args.task
    own = task.get("source") == "todo"
    repeating = own and task.get("isScheduled") is True
    if sub == "execute" and repeating:
        return f"'{_title(task)}' is a repeating task: it runs on its schedule, not by `execute`"
    if sub in _CLOSE:
        words, refused = _CLOSE[sub]
        if not own or repeating or task.get("supportsLifecycleActions") is False:
            text = f"you can {words} only your own tasks that do not repeat; '{_title(task)}' is not one"
            stop = ". To stop it, use `coco tasks pause` or `coco tasks delete`"
            return text + stop if repeating else text
        status = task.get("boardStatus")
        if status in refused:
            return f"you cannot {words} '{_title(task)}': its status is {status.replace('_', ' ').capitalize()}"
    if sub == "pause" and repeating:
        state = task.get("scheduleState")
        if "paused" in (state, task.get("boardStatus")):
            return (f"the schedule of '{_title(task)}' is already paused. "
                    "To start it again, use `coco tasks resume`")
        if state not in (None, "scheduled") or task.get("scheduleEnabled") is False:
            return f"the schedule of '{_title(task)}' is not active now, so it cannot be paused"
    if sub not in ("pause", "resume", "delete") or repeating:
        return None
    text = f"you can {sub} only your own repeating tasks; '{_title(task)}' is not one"
    return text + ". To close it, use `coco tasks decline`" if sub == "delete" and own else text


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


def _chat_title(access: AccessToken, chat_id: str) -> str:
    """The title of one chat as in `coco chats list`; empty when the server does not list it."""
    offset = 0
    while True:
        query = {"limit": _MAX_CHATS, "offset": offset}
        try:
            rows = _rows(access.request("GET", "/api/conversations", query=query), "conversations")
        except ApiError:  # the id alone is enough to ask
            return ""
        for row in rows:
            if isinstance(row, dict) and row.get("session_id") == chat_id:
                title = _one_line(clean(redact_text(_cell(row, "preview"))))
                return "" if title == "-" else title
        if len(rows) < _MAX_CHATS:
            return ""
        offset += _MAX_CHATS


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
    if getattr(args, "repeat", None) is not None:
        cost = "estimated cost: one full agent turn each run"
        err(f"repeats: {args.repeat} (time zone: {args.timezone}); {cost}")
    yes = getattr(args, "yes", False)
    if yes and args.cmd == "chats":  # the one command that --yes also answers on a terminal (COC-2436)
        err(_YES)
        return None
    return confirm(_prompt(args), yes)


def confirm(prompt: str, yes: bool) -> int | None:
    """Ask before a write. None: go on; else the exit code."""
    if yes and not _interactive():
        err(_YES)
        return None
    prompt = "".join(" " if unicodedata.category(ch) == "Cc" else ch for ch in prompt)
    sys.stderr.write(redact_text(prompt))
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
    if cmd == "tasks" and sub in _TASK_ACTIONS:
        action, target = _task_text(args, 0).split(" ", 1)
    elif cmd == "strategies":
        action, target = strategies.question(args, _named(args.strategy)).split(" ", 1)
    elif cmd == "tasks" and sub == "create":
        action, target = "create task", f"'{args.title}'"
    else:
        action, target = "delete chat", f"'{args.title}' ({args.id})" if args.title else args.id
    return f"{action} {target}? [y/N] "


def _task_text(args, index: int) -> str:
    owner = getattr(args, "owner", "").capitalize()
    return _TASK_ACTIONS[args.sub][index].format(f"'{_title(args.task)}'", owner)


def _mutate(access: AccessToken, args):
    cmd = args.cmd
    sub = args.sub
    if cmd == "strategies":
        method, action, body = strategies.request(args)
        path = "/api/strategies/" + _quote(args.strategy["id"]) + action
        try:
            return access.request(method, path, body)
        except ApiError as exc:
            if sub == "schedule" and exc.status == 409 and "version mismatch" in str(exc):
                raise ApiError(strategies.CONFLICT) from None
            raise
    if cmd == "tasks" and sub == "create":
        return access.request("POST", "/api/tasks", _task_body(args))
    if cmd == "tasks":
        method, action, body = _TASK_ACTIONS[sub][2]
        body = {"owner": args.owner} if sub == "owner" else body
        return access.request(
            method, "/api/tasks/by-ref/" + _quote(args.task["ref"]) + action, body
        )
    if cmd == "chats" and sub == "delete":
        return access.request("DELETE", "/api/conversations/" + _quote(args.id))
    raise ApiError("unknown command")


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
    if args.impact is not None:
        body["impact"] = args.impact
    if args.effort is not None:
        body["effort"] = args.effort
    if args.repeat is not None:
        body["schedule"] = {"recurrence": args.repeat}
        body["scheduleTimezone"] = args.timezone
    return body


def _wrote(args, payload) -> None:
    cmd = args.cmd
    sub = args.sub
    if cmd == "strategies":
        out(strategies.result(args, _named(args.strategy), payload))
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
    if cmd == "tasks":
        out(_task_text(args, 1))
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


def _page_query(args) -> dict | None:
    return _pairs(
        [("limit", getattr(args, "limit", None)), ("offset", getattr(args, "offset", None))]
    )


def _human(args, payload) -> None:
    cmd = args.cmd
    sub = args.sub
    if cmd == "strategies" and sub == "list":
        rows = [row for row in payload if isinstance(row, dict)] if isinstance(payload, list) else []
        if not rows:
            _say_empty("no strategies found")
        for row in rows:
            status, *rest = strategies.list_cells(row)
            out("\t".join((_cell(row, "id"), status, _title(row), *rest)))
        return
    if cmd == "tasks" and sub == "list":
        fields = ("ref", "boardStatus", "urgency", "title")
        _table(_rows(payload, "tasks"), fields, "no tasks found")
        return
    if cmd == "chats" and sub == "list":
        _table(
            _rows(payload, "conversations"),
            ("session_id", "last_updated", "message_count", "preview"),
            "no chats found",
        )
        return
    if cmd == "strategies" and sub == "show":
        cards._print(strategies.show_lines(payload, _title(payload), args.full))
        return
    if cmd == "strategies" and sub == "schedule":
        for line in strategies.schedule_lines(payload, _title(payload)):
            out(line)
        return
    if cmd == "strategies":
        rows = [row for row in _rows(payload, sub) if isinstance(row, dict)]
        if not rows:
            _say_empty("no runs yet" if sub == "runs" else "no saved versions yet")
        for row in rows:
            out(strategies.run_line(row) if sub == "runs" else strategies.version_line(row))
        if isinstance(payload, dict) and isinstance(payload.get("nextOffset"), int):
            err(f"There are more runs; see them with --offset {payload['nextOffset']}")
        return
    if cmd == "tasks" and sub == "show":
        task = payload.get("task") if isinstance(payload, dict) else None
        _scalars(task if isinstance(task, dict) else {})
        _counts(payload)
        from coco import runs  # it uses this module

        runs.show_last(payload, args.ref)
        return
    if cmd == "chats" and sub == "show":
        if not _rows(payload, "messages"):
            _say_empty("no messages in this chat yet")
        _messages(payload)


def _rows(payload, key: str) -> list:
    if not isinstance(payload, dict):
        return []
    rows = payload.get(key)
    return rows if isinstance(rows, list) else []


def _say_empty(line: str) -> None:
    """Only for a person: a script that counts lines must still see none."""
    if sys.stdout.isatty():
        out(line)


def _table(rows: list, fields: tuple[str, ...], empty: str) -> None:
    if not rows:
        _say_empty(empty)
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


def _scalars(obj: dict) -> None:
    for key in sorted(obj):
        if not isinstance(obj[key], (dict, list)):
            out(f"{key}: {_plain(obj[key])}")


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

"""What a strategy command may do and what it prints. The rules and the words are those of the web app.

Web: components/strategyActions.ts, StrategyLifecycleControls.tsx and pages/StrategyDetail.tsx.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime

from coco import cards

_STATUSES = {  # ACTIONS_BY_STATUS; the other actions do not depend on the status
    "run": ("pending_approval", "monitored"),
    "pause": ("monitored",),
    "resume": ("paused",),
    "stop": ("monitored", "paused"),
    "schedule": ("monitored",),
    "restore": ("pending_approval",),
}
_VERBS = {"schedule": "change the schedule of", "restore": "restore a version of"}
_TEXTS = {  # question, result
    "run": ("run strategy {name} now", "queued a run of strategy {name}"),
    "approve": ("This approves the draft and starts it. Run strategy {name} now",
                "approved the draft and queued a run of strategy {name}"),
    "pause": ("pause strategy {name}", "paused strategy {name}"),
    "resume": ("resume strategy {name}", "resumed strategy {name}"),
    "stop": ("This cannot be undone: stop strategy {name}", "stopped strategy {name}"),
    "rename": ("rename strategy {name} to '{new}'", "renamed strategy {name} to '{new}'"),
    "duplicate": ("duplicate strategy {name} as a draft",
                  "duplicated strategy {name} as a draft: {copy}"),
    "archive": ("archive strategy {name} (scheduled runs stop until you unarchive it)",
                "archived strategy {name}"),
    "unarchive": ("unarchive strategy {name}", "unarchived strategy {name}"),
    "schedule": ("change the schedule of strategy {name}: {change}",
                 "changed the schedule of strategy {name}"),
    "restore": ("restore version {version} of strategy {name}",
                "restored version {version} of strategy {name}"),
}
_PRESETS = {
    "0 9 * * 1-5": "Weekdays at 09:00", "0 9 * * *": "Every day at 09:00",
    "0 9 * * 1": "Mondays at 09:00",
}
_MAX_NAME = 200
_SLUG = re.compile(r"[a-z]+(?:_[a-z]+)*")  # a code of the server, never a credential
CONFLICT = (
    "The strategy changed in the meantime, so the schedule was not changed. "
    "Look at it with `coco strategies schedule`, then try again."
)


def _text(value: object) -> str:
    """One line of server text, cleaned and redacted as on the cards."""
    return " ".join(cards._r(value).split())


def _config(row: dict) -> dict:
    config = row.get("config")
    return config if isinstance(config, dict) else {}


def _trigger(row: dict) -> dict:
    triggers = _config(row).get("triggers")
    rows = triggers if isinstance(triggers, list) else []
    return next((t for t in rows if isinstance(t, dict) and t.get("type") == "scheduled"), {})


def _cron(row: dict) -> str:
    places = (row, _config(row), _trigger(row))
    return next((found for place in places if (found := _text(place.get("schedule_expr")))), "")


def _cadence(row: dict) -> str:
    return _cron(row) or _text(_config(row).get("monitoring_cadence"))


def _zone(row: dict) -> str:
    return _text(_trigger(row).get("timezone")) or "UTC"


def _version(row: dict) -> int:
    version = _config(row).get("_version")
    return version if type(version) is int and version >= 1 else 1


def _status(row: dict) -> str:
    return _text(row.get("status")).replace("_", " ") or "unknown"


def _archived(row: dict) -> bool:
    return bool(row.get("archived_at"))


def draft(row: dict) -> bool:
    return row.get("status") == "pending_approval"


# --- writes --------------------------------------------------------------------------------


def writes(args) -> bool:
    changes = args.sub != "schedule" or args.cron is not None or args.actions is not None
    return args.sub in _TEXTS and changes


def refusal(args, name: str, terminal: bool) -> str | None:
    """Why the web app does not offer this action for this strategy, or None."""
    sub, row = args.sub, args.strategy
    if _archived(row) and sub not in ("unarchive", "duplicate"):
        return f"{name} is archived; you can only unarchive or duplicate it"
    if sub == "unarchive" and not _archived(row):
        return f"{name} is not archived"
    allowed = _STATUSES.get(sub)
    if allowed is not None and row.get("status") not in allowed:
        states = " or ".join(state.replace("_", " ") for state in allowed)
        return f"{name} is {_status(row)}; you can {_VERBS.get(sub, sub)} only a strategy that is {states}"
    if sub == "run" and draft(row) and not terminal:
        return (f"{name} is a draft that waits for approval, and a run approves it. The CLI does this "
                "only after a question in a terminal, also with --yes. Nothing was started.")
    if sub == "rename" and not args.name.strip():
        return "Name is required"
    if sub == "rename" and len(args.name.strip()) > _MAX_NAME:
        return f"Name must be {_MAX_NAME} characters or fewer"
    if sub == "schedule" and not _cadence(row):
        return f"{name} is not scheduled, so there is no schedule to change"
    if sub == "schedule" and args.cron is not None and not args.cron.strip():
        return "--cron needs a cron expression, for example '0 9 * * 1-5'"
    return None


def _changes(args) -> dict:
    """The fields of the schedule that differ from the strategy, as the web app sends them."""
    fields: dict = {}
    if args.cron is not None and args.cron.strip() != _cron(args.strategy):
        fields["scheduleExpr"] = args.cron.strip()
    if args.actions is not None and (args.actions == "on") != _acts(args.strategy):
        fields["actOnSchedule"] = args.actions == "on"
    return fields


def unchanged(args) -> bool:
    return args.sub == "schedule" and not _changes(args)


def _acts(row: dict) -> bool:
    return row.get("act_on_schedule") is True


def request(args) -> tuple[str, str, dict]:
    """(method, path after the id, body) of a write."""
    sub = args.sub
    if sub == "schedule":
        return "PATCH", "/schedule", {"expectedVersion": _version(args.strategy), **_changes(args)}
    if sub == "restore":
        return "POST", f"/versions/{args.version}/restore", {}
    body = {"name": args.name.strip()} if sub == "rename" else {}
    for key in ("reason", "note"):
        if getattr(args, key, None) is not None:
            body[key] = getattr(args, key)
    return "POST", "/run-now" if sub == "run" else f"/{sub}", body


def _sentence(args, name: str, index: int, copy: str = "") -> str:
    key = "approve" if args.sub == "run" and draft(args.strategy) else args.sub
    change = ""
    if key == "schedule":
        fields, row = _changes(args), args.strategy
        parts = []
        if "scheduleExpr" in fields:
            parts.append(f"from {_cadence(row)} to {fields['scheduleExpr']} (time zone: {_zone(row)})")
        if "actOnSchedule" in fields:
            parts.append(f"scheduled actions {args.actions}")
        change = ", ".join(parts)
    return _TEXTS[key][index].format(
        name=name, change=change, copy=copy, version=getattr(args, "version", ""),
        new=getattr(args, "name", "").strip(),
    )


def question(args, name: str) -> str:
    return _sentence(args, name, 0)


def result(args, name: str, payload) -> str:
    copy = payload.get("strategyId") if isinstance(payload, dict) else None
    return _sentence(args, name, 1, _text(copy) or "see `coco strategies list`")


# --- reads ---------------------------------------------------------------------------------


def _when(value: object, empty: str = "-") -> str:
    text = _text(value)
    try:
        then = datetime.fromisoformat(text)
    except ValueError:
        return text or empty
    then = then if then.tzinfo else then.replace(tzinfo=UTC)
    return f"{then.astimezone(UTC):%Y-%m-%d %H:%M} UTC"


def _next_run(row: dict) -> str:
    """The server keeps the old date when a strategy is paused, stopped or archived: no run starts then."""
    off = _archived(row) or row.get("status") in ("paused", "stopped")
    return "-" if off else _when(row.get("next_run_at"))


def list_cells(row: dict) -> tuple[str, ...]:
    """What `list` adds to the status and to the end of a row."""
    return (
        _text(row.get("status")) + (", archived" if _archived(row) else ""),
        _cadence(row) or "Not scheduled",
        f"last run: {_when(row.get('last_run_at'), 'never')}",
        f"next run: {_next_run(row)}",
    )


def _schedule(row: dict) -> list[str]:
    cadence = _cadence(row)
    label = f" ({_PRESETS[cadence]})" if cadence in _PRESETS else ""
    text = f"{cadence}{label}, time zone: {_zone(row)}" if cadence else "Not scheduled"
    return [f"schedule: {text}", f"next run: {_next_run(row)}"]


def schedule_lines(row: dict, title: str) -> list[str]:
    status = _status(row) + (", archived" if _archived(row) else "")
    actions = "on" if _acts(row) else "off (monitoring only)"
    return [f"strategy: {title} ({status})", *_schedule(row), f"scheduled actions: {actions}"]


def show_lines(row: dict, title: str, full: bool) -> list[str]:
    """The draft card of the chat, with the present name, the id, the status and the schedule."""
    plan = {k: v for k, v in _config(row).items() if k not in ("_version", "strategy_id")}
    plan |= {"title": title, "type": row.get("type") or plan.get("type")}
    frame = {"draft": plan, "version": _version(row)}
    lines = cards._draft_lines(frame, full=full)
    cut = lines != cards._draft_lines(frame, full=True)  # the rule of the card for `v`
    status = _status(row) + (", archived" if _archived(row) else "")
    lines[1:1] = [f"id: {_text(row.get('id'))}", f"status: {status}", *_schedule(row)]
    if not plan.get("execution_steps"):
        lines.append("No plan steps yet.")
    if cut:
        lines.append(f"see all: coco strategies show {_text(row.get('id'))} --full")
    return lines


def _error(error: object) -> str:
    """`code; reason: ...`: the card rules hide a key `code`, but here its slug is the reason."""
    code = error.get("code") if isinstance(error, dict) else None
    if isinstance(code, str) and _SLUG.fullmatch(code):
        error = {**{k: v for k, v in error.items() if k != "code"}, "name": code}
    fields = cards._item(cards.redact_approval(error), "\n").split("\n")
    return "; ".join(_text(field) for field in fields)  # one by one: a redaction hides no other field


def run_line(run: dict) -> str:
    cells = [_text(run.get(key)) or "-" for key in ("id", "status", "triggerSource")]
    begin = "started" if run.get("startedAt") else "created"
    cells += [f"{begin}: {_when(run.get(begin + 'At'))}", f"finished: {_when(run.get('finishedAt'))}"]
    if run.get("error"):
        cells.append(f"error: {_error(run['error'])}")
    return "\t".join(cells)


def version_line(version: dict) -> str:
    cells = [_text(version.get(key)) or "-" for key in ("change_type", "author")]
    when = _when(version.get("captured_at") or version.get("created_at"))
    return "\t".join((f"v{version.get('version')}", *cells, when))

"""What Coco did on its own, with undo, and what it believes: the Insights page of the web app.

Actions: AutonomousActionFeed in pages/Account.tsx. A belief that waits is the same item as in `coco pending`,
so its question, its request and its result are those of pending.py.
"""

from __future__ import annotations

import argparse
import sys

from coco import cards, pending, resources, reviews
from coco.authapi import AccessToken, ApiError
from coco.config import Exit
from coco.output import _num, _safe, err, out

_ACTIONS = "/api/autonomous-actions"
_MAX = 100  # the most that the server lists; both lists have no pages
_UNDO_WAIT = 60  # seconds: the server calls the connected tool, for example Gmail
_ACTION = ("action", "actions", "actions")
_BELIEF = ("belief that waits", "beliefs", "beliefs")


def _limit(text: str) -> int:
    if not text.isdecimal() or not 1 <= int(text) <= _MAX:
        raise argparse.ArgumentTypeError(f"type a number from 1 to {_MAX}")
    return int(text)


def add_parsers(sub, group, command, read_parser, write_parser) -> None:
    actions = group(sub, "actions", "List what Coco did without a question, and undo it.")
    listed = read_parser(actions, "list", "List what Coco did on its own, newest first.")
    listed.add_argument("--limit", type=_limit, default=50, help=f"how many, at most {_MAX} (default 50)")
    write_parser(actions, "undo", "Undo one action, after a question.").add_argument(
        "id", help="id of the action from `coco actions list`, or its first characters (at least 4)"
    )
    beliefs = group(sub, "beliefs", "List what Coco believes, and answer the beliefs that wait for you.")
    listed = read_parser(beliefs, "list", "List the active beliefs, or with --pending those that wait for your answer.")
    listed.add_argument("--pending", action="store_true", help="the beliefs that wait for your answer")
    for name, text in (
        ("confirm", "Show a belief that waits, and confirm it after a question. Only in a terminal."),
        ("reject", "Show a belief that waits, and reject it after a question. Only in a terminal."),
    ):
        command(beliefs, name, text).add_argument(
            "id", help="id from `coco beliefs list --pending`, or its first characters (at least 4)"
        )


def run(app: str, args) -> int:
    work = {"list": _list, "undo": _undo} if args.cmd == "actions" else _BELIEFS
    return resources.guarded(app, lambda access: work[args.sub](access, args))


# --- actions -------------------------------------------------------------------------------


def _actions(access: AccessToken, limit: int) -> list[dict]:
    data = access.request("GET", _ACTIONS, query={"limit": limit})
    rows = data.get("actions") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise ApiError("invalid response")
    return [r for r in rows if isinstance(r, dict) and isinstance(r.get("id"), str)]


def _no_undo(row: dict) -> str:
    """Why the web app shows no Undo for this action; empty when it shows it."""
    if row.get("undoneAt"):
        return "it is undone already"
    if row.get("suppressed") is True:
        return "Coco decided not to do it, so nothing happened"
    if row.get("outcome") == "error":
        return "it failed"
    if row.get("reversible") is not True or not row.get("undoRef"):
        return "it cannot be undone"
    return ""


def _state(row: dict) -> str:
    if row.get("undoneAt"):
        return "undone"
    if row.get("suppressed") is True:
        return "not done"
    if row.get("outcome") == "error":
        return "failed"
    return "no undo" if _no_undo(row) else "can undo"


def _summary(row: dict) -> str:
    tool = _safe(row.get("toolName"))
    if row.get("suppressed") is True:
        return f"Coco considered {tool or 'the tool'} and decided not to send"
    return _safe(row.get("summary")) or tool or _safe(row.get("assumption")) or "Autonomous action"


def _action_json(row: dict) -> dict:
    """Without `undoRef`: the signed reverse request is only for the server."""
    return {**{k: v for k, v in row.items() if k != "undoRef"}, "canUndo": not _no_undo(row)}


def _list(access: AccessToken, args) -> int:
    rows = _actions(access, args.limit)
    if args.json:
        pending._json({"actions": [_action_json(row) for row in rows]})
        return Exit.OK
    if not rows:
        resources._say_empty("no autonomous actions yet")
    for row in rows:
        kind = _safe(row.get("toolName")) or _safe(row.get("actionClass")) or "-"
        out("\t".join((_safe(row["id"]), _state(row), resources._age(row.get("createdAt")), kind, _summary(row))))
    if len(rows) >= args.limit:
        more = f"; see more with --limit (at most {_MAX})" if args.limit < _MAX else ", the most that the server gives"
        err(f"Only the newest {args.limit} are shown{more}.")
    return Exit.OK


def _undo(access: AccessToken, args) -> int:
    ref = args.id.strip()
    resources._long_enough(ref, _ACTION[0])
    row = resources._one_match(ref, _actions(access, _MAX), _ACTION, ("id", "toolName"))
    name = f"'{_summary(row)}'"
    refusal = _no_undo(row)
    if refusal:
        raise ApiError(f"nothing was changed for {name}: {refusal}")
    tool = _safe(row.get("toolName")) or "unknown tool"
    err(f"{tool}, {resources._age(row.get('createdAt'))}" + _check(row))
    stopped = resources.confirm(f"undo {name}? [y/N] ", args.yes)
    if stopped is not None:
        return stopped
    try:
        data = access.request("POST", f"{_ACTIONS}/{resources._quote(row['id'])}/undo", timeout=_UNDO_WAIT)
        action = data.get("action") if isinstance(data, dict) else None
        if not isinstance(action, dict) or not action.get("undoneAt"):
            raise ApiError("invalid response")
    except ApiError as exc:
        if exc.status is not None and exc.status < 500:
            raise
        raise type(exc)(f"{exc}. The action may be undone all the same; `coco actions list` shows its state.") from None
    if args.json:
        pending._json({"action": _action_json(action)})
    else:
        out(f"undone: {name}")
    return Exit.OK


def _check(row: dict) -> str:
    return f". Coco's check: {_safe(row['reflection'])}" if _safe(row.get("reflection")) else ""


# --- beliefs -------------------------------------------------------------------------------


def _belief_list(access: AccessToken, args) -> int:
    if args.pending:
        return _waiting_list(access, args)
    data = access.request("GET", "/api/beliefs/active", query={"limit": _MAX})
    rows = data.get("beliefs") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise ApiError("invalid response")
    if args.json:
        pending._json(data)
        return Exit.OK
    if not rows:
        resources._say_empty("no active beliefs yet")
    for row in (r for r in rows if isinstance(r, dict)):
        score = row.get("confidence")
        out("\t".join((
            _safe(row.get("id")) or "-", f"{score * 100:.0f}%" if _num(score) else "-",
            f"{_count(row, 'supportCount')} support, {_count(row, 'contradictionCount')} contradiction",
            _safe(row.get("statement")) or "Untitled belief",
        )))
    if len(rows) >= _MAX:
        err(f"Only {_MAX} beliefs are shown, the most that the server gives.")
    return Exit.OK


def _count(row: dict, key: str) -> str:
    return str(row[key]) if _num(row.get(key)) else "-"


def _waiting(access: AccessToken) -> tuple[dict, list[dict]]:
    data = access.request("GET", "/api/beliefs/pending", query={"limit": reviews._LIMIT})
    rows = data.get("proposals") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise ApiError("invalid response")
    return data, [r for r in rows if reviews.read("belief_review", r) is not None]


def _waiting_list(access: AccessToken, args) -> int:
    data, rows = _waiting(access)
    if args.json:
        pending._json(data)
        return Exit.OK
    if not rows:
        resources._say_empty("no belief waits for you")
    for row in rows:
        out("\t".join((_safe(row["id"]), resources._age(row.get("createdAt")), _safe(row["statement"]))))
    if len(rows) >= reviews._LIMIT:
        err(f"Only {reviews._LIMIT} are shown, the most that the server gives. Answer them to see the others.")
    return Exit.OK


def _answer(access: AccessToken, args) -> int:
    if not (resources._interactive() and sys.stdout.isatty()):  # as `coco pending approve`
        err("The CLI answers a belief only after it showed it and asked you in a terminal. Nothing was sent.")
        return Exit.BACKEND
    ref = args.id.strip()
    resources._long_enough(ref, _BELIEF[0])
    rows = [{**r, "title": r["statement"]} for r in _waiting(access)[1]]
    try:
        row = resources._one_match(ref, rows, _BELIEF, ("id", "proposalType"))
    except ApiError as exc:
        raise ApiError(str(exc).replace("`coco beliefs list`", "`coco beliefs list --pending`")) from None
    item = {"sourceKind": "D", "itemId": row["id"], "title": row["statement"], "createdAt": row.get("createdAt")}
    content = pending._content(access, item)
    if content is None:
        raise ApiError("This belief no longer waits for an answer. Nothing was sent.")
    cards._print(pending._lines(access, item, content))
    return pending._decide(access, item, content, args.sub == "confirm")


_BELIEFS = {"list": _belief_list, "confirm": _answer, "reject": _answer}

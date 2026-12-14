"""What waits on the user outside a chat: list it, show it, decide it.

The kinds, the requests and the words are those of pages/Tasks.tsx (pendingSourceLabel, actionTargetForTask,
resolvePendingAction) and TodoOutcomePanel.tsx. The server lists the captured writes only with their task.
"""

from __future__ import annotations

import json
import sys

from coco import cards, resources, reviews, strategies
from coco.authapi import AccessToken, ApiError, AuthError
from coco.config import Exit
from coco.output import err, out, redact_obj

_WRITE = "todo_write"  # a kind of the CLI; the other kinds are the `sourceKind` of the server
_LABELS = {
    "A": "strategy draft", "B": "action approval", "D": "belief proposal", "F": "meta proposal",
    "H": "paused strategy", _WRITE: "captured write",
}
_REVIEWS = {"D": "belief_review", "F": "meta_review"}
_SAME = ("name", "status", "config", "archived_at")  # a draft: its other fields change without the user
_NO_PRICE = "the server gives no price for this action"
# strategy_executor.py: an approved gate ends with `external_dispatch_disabled`, before the tool is called
_NOT_DONE = "At present the server does not do the action after an approval: the run then ends as failed."
_QUESTIONS = {  # (kind, approve)
    ("A", True): strategies._TEXTS["approve"][0] + "?",
    ("A", False): "This cannot be undone: reject the draft {name}?",
    ("B", True): f"Approve the action {{name}}? {_NOT_DONE}",
    ("B", False): "Reject the action {name}? The run then ends as failed.",
    ("D", True): "Confirm the belief {name}?",
    ("D", False): "Reject the belief {name}? Nothing changes then.",
    ("F", True): "Approve the change of {name}?",
    ("F", False): "Reject the change of {name}? Nothing changes then.",
    (_WRITE, True): "Approve this write? Coco then executes it.",
    (_WRITE, False): "Decline this write? Coco then does not make this change.",
}
_DONE = {  # (kind, approve): the status that means yes, the words of the web app; the reviews have their own
    ("A", True): ("running", "Strategy approved. It starts now."),
    ("A", False): ("rejected", "Strategy rejected"),
    ("B", True): ("approved", f"Approval recorded. {_NOT_DONE}"),
    ("B", False): ("denied", "Action rejected"),
    (_WRITE, True): ("approved", "Write approved"),
    (_WRITE, False): ("rejected", "Write declined"),
}


# --- what waits ----------------------------------------------------------------------------


def waiting(access: AccessToken, timeout: float = 10) -> list[dict]:
    """Each open item in the shape of /api/tasks/pending, newest first; then the captured writes."""
    data = access.request("GET", "/api/tasks/pending", timeout=timeout)
    if not isinstance(data, dict) or not isinstance(data.get("pending"), list):
        raise ApiError("invalid response")
    rows = data["pending"]
    items = [r for r in rows if isinstance(r, dict) and cards._ids(r.get("itemId"), r.get("sourceKind"))]
    query = {"boardStatus": "pending_decision", "source": "todo"}
    for task in resources._rows(access.request("GET", "/api/tasks", query=query, timeout=timeout), "tasks"):
        if isinstance(task, dict) and cards._ids(task.get("ref")):
            items += _writes(access, task, timeout)
    return items


def _writes(access: AccessToken, task: dict, timeout: float) -> list[dict]:
    detail = access.request("GET", _task_path(task["ref"]), timeout=timeout)
    run = next(iter(resources._rows(detail, "runs")), None)  # the latest: its writes are the ones listed
    return [
        {
            "sourceKind": _WRITE, "sourceTable": "todo_write_approvals", "itemId": write["id"],
            "taskRef": task["ref"], "title": f"{_action(write)} to {_target(write)} (task: {task.get('title')})",
            "status": "pending", "createdAt": run.get("createdAt") if isinstance(run, dict) else None,
            "expiresAt": write.get("expiresAt"), "resolveKind": "inline",
        }
        for write in resources._rows(detail, "pendingApprovals")
        if isinstance(write, dict) and cards._ids(write.get("id")) and write.get("status") == "pending"
    ]


def others(access: AccessToken, timeout: float, found: list[reviews.Review]) -> int:
    """How many items wait that are not in `found`: a belief or a meta proposal is in both lists."""
    try:
        items = waiting(access, timeout)
    except (ApiError, AuthError):
        return 0  # the line at the start is silent about a failure
    ids = {r.id for r in found}
    full = {kind for kind, name in _REVIEWS.items() if sum(r.kind == name for r in found) >= reviews._LIMIT}
    return sum(i["itemId"] not in ids and i["sourceKind"] not in full for i in items)


def start_line(found: list[reviews.Review], more: int) -> str:
    """One line for the start of a chat; empty when nothing waits."""
    line = reviews.count_line(found)
    if not more:
        return line
    noun, verb = ("item", "waits") if more == 1 else ("items", "wait")
    if line:
        return f"{line}, {more} other {noun} {verb} (coco pending list)"
    return f"{more} {noun} {verb} for you (coco pending list)"


# --- one item ------------------------------------------------------------------------------


def _task_path(ref: str) -> str:
    return "/api/tasks/by-ref/" + resources._quote(ref)


def _content(access: AccessToken, item: dict):
    """The full content as the server has it now; None when the item no longer waits."""
    kind, ident = item["sourceKind"], item["itemId"]
    try:
        if kind == "A":
            row = resources._find_strategy(access, ident)
            return row if strategies.draft(row) and not strategies._archived(row) else None
        if kind == "B":
            path = f"/api/strategies/{resources._quote(str(item.get('strategyId')))}/decisions"
            rows = resources._rows(access.request("GET", path), "decisions")
        elif kind == _WRITE:
            rows = resources._rows(access.request("GET", _task_path(item["taskRef"])), "pendingApprovals")
        elif kind in _REVIEWS:
            return _review(access, _REVIEWS[kind], ident)
        else:
            return item  # nothing more to load
    except ApiError as exc:
        if exc.status == 404:
            return None
        raise
    found = (r for r in rows if isinstance(r, dict) and r.get("id") == ident and r.get("status") == "pending")
    return next(found, None)


def _review(access: AccessToken, kind: str, ident: str) -> reviews.Review | None:
    data = access.request("GET", reviews._PATHS[kind] + "/pending", query={"limit": reviews._LIMIT})
    rows = resources._rows(data, "proposals")
    for row in rows:
        review = reviews.read(kind, row)
        if review is not None and review.id == ident:
            return review
    if len(rows) >= reviews._LIMIT:
        raise ApiError(f"the server gives the content of only {len(rows)} {reviews._NAMES[kind]}, and this one "
                       "is not among them. Answer others first with /review in a chat")
    return None


def _same(kind: str, asked, now) -> bool:
    return all(asked.get(k) == now.get(k) for k in _SAME) if kind == "A" else asked == now


def _link(access: AccessToken, item: dict) -> str:
    return f"{access.app}/tasks" + (f"#{item['taskRef']}" if item.get("taskRef") else "")


def _elsewhere(access: AccessToken, item: dict) -> str | None:
    """Where the user can answer an item that has no approve and no reject here; None for the others."""
    if item["sourceKind"] == "H":
        reason = cards._s(item.get("pauseReason")).lower()
        if "credit" in reason and "exhaust" in reason:  # isCreditExhaustionPause
            return f"Out of credits. See the billing options: {access.app}/account?tab=billing#billing-options"
        return f"To resume this strategy: coco strategies resume {strategies._text(item['itemId'])}"
    if item["sourceKind"] in _LABELS and item.get("resolveKind") == "inline":
        return None
    return f"You can answer this item only in the web app: {_link(access, item)}"


# --- the text ------------------------------------------------------------------------------


def _label(item: dict) -> str:
    return _LABELS.get(item["sourceKind"], "pending decision")


def _line(item: dict) -> str:
    cells = (item["itemId"], _label(item), resources._age(item.get("createdAt")))
    ends = f"ends: {strategies._when(item.get('expiresAt'), 'no end time')}"
    return "\t".join((*map(strategies._text, cells), ends, strategies._text(item.get("title"))))


def _target(write: dict) -> str:
    """approvalDestination in TodoOutcomePanel.tsx."""
    shown = _display(write)
    return cards._s(shown.get("connector_name")) or cards._s(shown.get("host")) or cards._s(write.get("toolName"))


def _action(write: dict) -> str:
    """approvalAction in TodoOutcomePanel.tsx."""
    shown = _display(write)
    method, path, name = (cards._s(shown.get(k)).strip() for k in ("method", "path", "operation_name"))
    return " ".join(x for x in (method.upper(), path, name) if x) or "write"


def _display(write: dict) -> dict:
    return write["display"] if isinstance(write.get("display"), dict) else {}


def _shortened(value: object) -> bool:
    """The marks of _bounded_display_preview in todo_write_gate.py."""
    if isinstance(value, dict):
        return "_preview_truncated" in value or any(map(_shortened, value.values()))
    if isinstance(value, list):
        return any(map(_shortened, value))
    return isinstance(value, str) and (value.endswith("…") or value == "<truncated>")


def _lines(access: AccessToken, item: dict, content) -> list[str]:
    """The whole item. Nothing is cut here, so that nothing is hidden before an answer."""
    kind = item["sourceKind"]
    lines = [f"{_label(item).upper()}  {strategies._text(item.get('title'))}"]
    lines += cards._field("id", item["itemId"], True)
    lines += cards._field("waits since", resources._age(item.get("createdAt")), True)
    lines += cards._field("ends", strategies._when(item.get("expiresAt"), "no end time"), True)
    if content is item:
        for key in ("preview", "pauseReason", "status", "sourceTable", "strategyId", "runId"):
            if item.get(key):
                lines += cards._field(key, item[key], True)
    elif kind == "A":
        lines += strategies.show_lines(content, resources._title(content), True)
    elif kind in _REVIEWS:
        lines += reviews._lines(content, None, full=True)
    elif kind == "B":
        payload = content["payload"] if isinstance(content.get("payload"), dict) else {}
        credits = payload.get("estimated_credits")
        price = f"{credits} credits (estimate)" if cards._finite(credits) else _NO_PRICE
        fields = {"price": price, **{k: v for k, v in payload.items() if k != "summary"}}
        fields |= {k: content[k] for k in ("riskClass", "envelope") if content.get(k)}
        lines += cards._approval_lines(
            {"toolName": payload.get("tool_name"), "description": payload.get("summary"), "payload": fields}, True
        )
    else:
        fields = {"target": _target(content), "action": _action(content), "price": _NO_PRICE}
        fields |= {k: content.get(k) for k in ("provider", "actionType", "reversibility")} | _display(content)
        lines += cards._approval_lines({"toolName": content.get("toolName"), "payload": fields}, True)
        if _shortened(_display(content)):
            lines.append("A value with … or <truncated> at its end was cut by the server. The web app shows the same "
                         f"cut text; to see all, ask Coco in the chat of the task: {_link(access, item)}")
    return lines


# --- the commands --------------------------------------------------------------------------


def run(access: AccessToken, args) -> int:
    """`coco pending ...`; resources.run turns an AuthError or an ApiError into its text and exit code."""
    deciding = args.sub in ("approve", "reject")
    if deciding and not (resources._interactive() and sys.stdout.isatty()):
        err("The CLI approves or rejects an item only after it showed the item and asked you in a terminal, "
            "also with --yes. Nothing was sent.")
        return Exit.BACKEND
    items = waiting(access)
    if args.sub == "list":
        if args.json:
            _json({"pending": items})
        elif not items:
            resources._say_empty("nothing waits for you")
        else:
            for item in items:
                out(_line(item))
        return Exit.OK
    ref, nouns = args.id.strip(), ("pending item", "pending", "pending items")
    resources._long_enough(ref, nouns[0])
    item = resources._one_match(ref, items, nouns, ("itemId", "status"))
    elsewhere = _elsewhere(access, item)
    if deciding and elsewhere:
        err(f"{elsewhere}\nNothing was sent.")
        return Exit.BACKEND
    content = item if elsewhere else _content(access, item)
    if content is None:
        raise ApiError("This item no longer waits for an answer. Nothing was sent.")
    if not deciding and args.json:
        shown = content.proposal if isinstance(content, reviews.Review) else content
        _json({"item": item, "content": None if elsewhere else shown})
        return Exit.OK
    cards._print(_lines(access, item, content))
    if deciding:
        return _decide(access, item, content, args.sub == "approve")
    cards.out(elsewhere or f"To answer: coco pending approve|reject {strategies._text(item['itemId'])}")
    return Exit.OK


def _json(payload: dict) -> None:
    payload = redact_obj(cards.redact_approval(payload))  # as strict as the text: it is the same content
    out(json.dumps(payload, sort_keys=True, indent=2), redacted=True)


def _ask(prompt: str) -> str:
    sys.stderr.write(prompt)
    sys.stderr.flush()
    line = input()
    return "" if line.lstrip().startswith("/") else line  # no chat commands here


def _decide(access: AccessToken, item: dict, asked, approve: bool) -> int:
    kind = item["sourceKind"]
    name = resources._title(asked) if kind == "A" else strategies._text(item.get("title"))
    cards.out(_QUESTIONS[kind, approve].format(name=f"'{name}'"))
    if kind == "A" and approve and cards._recurring(strategies._config(asked)):
        cards.out("This draft repeats. Approve starts one run now; to choose Monitor, open "
                  f"{access.app}/strategies/{strategies._text(asked['id'])}")
    try:
        while True:
            choice, rest = cards._decide(_ask, f"{'approve' if approve else 'reject'}? [y]es / [n]o: ", cards._YN)
            if not rest:  # "y but later" is not a plain yes
                break
            err("answer with one word")
    except cards.Abort:
        choice = "n"
    if choice == "n":
        err("cancelled. Nothing was sent.")
        return Exit.OK
    try:
        now = _content(access, item)
    except ApiError as exc:
        raise type(exc)(f"{exc}. Nothing was sent.") from None
    if now is None:
        raise ApiError("This item no longer waits for an answer. Nothing was sent.")
    if not _same(kind, asked, now):
        raise ApiError("This item changed while the question was open. Nothing was sent. "
                       "Look at it with `coco pending show`, then try again.")
    path, body = _request(item, approve)
    try:
        data = access.request("POST", path, body)
        if not isinstance(data, dict) or not cards._ids(data.get("status")):
            raise ApiError("invalid response")
    except ApiError as exc:
        if exc.status is not None and exc.status < 500:
            raise
        raise type(exc)(f"{exc}. The server may have saved your answer all the same; "
                        "`coco pending list` shows if the item still waits.") from None
    done, line = _result(kind, asked, approve, data)
    cards.out(line) if done else err(line)
    return Exit.OK if done else Exit.BACKEND


def _request(item: dict, approve: bool) -> tuple[str, dict]:
    kind, ident = item["sourceKind"], resources._quote(item["itemId"])
    if kind == "A":
        path = f"/api/strategies/{ident}/"
        return (path + "approve", {"activationMode": "run_now"}) if approve else (path + "reject", {})
    if kind == _WRITE:
        path = f"{_task_path(item['taskRef'])}/write-approvals/{ident}/decide"
        return path, {"decision": "approve" if approve else "deny"}
    group = {"B": "gate-decisions", "D": "proposals/belief", "F": "proposals/meta"}[kind]
    yes = "confirm" if kind == "D" else "approve"
    return f"/api/tasks/{group}/{ident}/resolve", {"resolution": yes if approve else "reject"}


def _result(kind: str, asked, approve: bool, data: dict) -> tuple[bool, str]:
    """(the server did what the user said, the line for it). HTTP 200 alone does not mean yes."""
    if kind in _REVIEWS:
        line = reviews._result(asked, "a" if approve else "r", data)
        return not line.startswith("Already"), line
    status = strategies._status(data)
    wanted, line = _DONE[kind, approve]
    if data["status"] != wanted:
        return False, f"The server did not do this: the item is now {status}."
    if data.get("idempotent") is True:
        return False, f"Already answered: {status}. Your answer changed nothing."
    if kind == _WRITE and approve and data.get("executable") is not True:
        line += ", but the server does not execute it now"
    return True, line

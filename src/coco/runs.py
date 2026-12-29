"""What ran, in which state, and why it failed: `coco runs list`, `coco tasks runs` and the end of `coco tasks show`.

These commands only read. The words are those of pages/Runs.tsx and pages/Tasks.tsx, and the form of a line is
that of `coco strategies runs`.
"""

from __future__ import annotations

import json
import re
import time
from collections import Counter
from datetime import UTC, datetime

from coco import cards, resources, strategies, toolresult
from coco.authapi import AccessToken, ApiError, WorkspaceLost
from coco.config import Exit
from coco.output import err, out

_PAGE = 50  # PAGE_SIZE in Runs.tsx
_MAX_OFFSET = 10000  # the server refuses more
_LAST = 5  # runs at the end of `coco tasks show`
_EVERY = 3.0  # seconds between two looks
_TRIES = 20  # failed looks in a row before --follow gives up
_SIGINT = 130
_KINDS = {"todo": "play"}  # the task detail says todo where the list of all runs says play
_FAILED = frozenset({"failed", "error", "timeout"})
_ENDED = _FAILED | {  # isTerminalRunStatus in Tasks.tsx, and the end states of a strategy run
    "completed", "complete", "ok", "success", "succeeded", "skipped", "cancelled", "canceled", "stopped",
}
_ACTIVE = frozenset({  # of a run or a step; a run that waits for an approval can have a finishedAt
    "pending", "queued", "approved", "running", "dispatching", "sleeping", "retry_scheduled",
    "awaiting_approval", "awaiting_connection",
})
_WAITS = {
    "awaiting_approval": " (it waits for you: coco pending list)",
    "awaiting_connection": " (a tool needs a connection: coco integrations list)",
}
_LABELS = {"ok": "result", "failed": "error"}  # the other labels of toolresult stay
_REASON = re.compile(r'"(code|message|reason|summary)": "((?:[^"\\]|\\.)*)')


# --- server text ---------------------------------------------------------------------------


def _parsed(value: object) -> object:
    """The object in a JSON text; each other value as it is."""
    if isinstance(value, str) and value.lstrip()[:1] in ("{", "["):
        try:
            return json.loads(value)
        except (ValueError, RecursionError):
            pass
    return value


def _is_reason(key: object, value: object) -> bool:
    """The slug in a key `code` is a reason and no credential, as in strategies._error."""
    return key == "code" and isinstance(value, str) and strategies._SLUG.fullmatch(value) is not None


def _of_cut_json(text: str) -> list[str]:
    """The reasons in a JSON text that the server cut: the list of all runs has at most 300 characters of it."""
    found = []
    for key, part in _REASON.findall(text):
        if key == "code" and not _is_reason(key, part):
            continue
        try:
            part = json.loads(f'"{part}"')
        except ValueError:
            pass  # cut in the middle of an escape
        found.append(strategies._text(part))
    return found


def _said(value: object) -> str:
    """One line of a result or an error, redacted field by field."""
    value = _parsed(value)
    if not isinstance(value, str):
        return strategies._error(value)
    parts = _of_cut_json(value) if value.lstrip().startswith("{") else []
    return "; ".join(parts) or strategies._text(value)


def _reason(value: object) -> str:
    """The reason and the summary of an outcome (todo_executor.py), else all of it."""
    value = _parsed(value)
    found = [value.get(key) for key in ("reason", "summary")] if isinstance(value, dict) else []
    return "; ".join(text for part in found if (text := strategies._text(part))) or _said(value)


def _clip(text: str) -> str:
    hidden = len(text) - cards._MAX_VALUE
    if hidden <= 0:
        return text
    return f"{text[:cards._MAX_VALUE]} ... (cut here, hidden characters: {hidden}; see all with --json)"


def _masked(value: object) -> object:
    """For --json: as strict as the text, see cards.redact_approval."""
    parsed = _parsed(value)
    if isinstance(parsed, list):
        safe: object = [_masked(item) for item in parsed]
    elif isinstance(parsed, dict):
        hidden = cards.redact_approval(parsed)
        safe = {
            key: item if _is_reason(key, item) or hidden[key] == item
            else hidden[key] if hidden[key] == "[redacted]" else _masked(item)
            for key, item in parsed.items()
        }
    else:
        return cards.redact_approval(value)
    return json.dumps(safe) if isinstance(value, str) else safe


# --- one run -------------------------------------------------------------------------------


def _rows(payload: object, key: str) -> list[dict]:
    """The rows of an answer. An answer without the list is an error: it does not mean that nothing ran."""
    rows = payload.get(key) if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise ApiError("invalid response")
    return [row for row in rows if isinstance(row, dict)]


def _instant(value: object) -> datetime | None:
    try:
        then = datetime.fromisoformat(value if isinstance(value, str) else "")
    except ValueError:
        return None
    return then if then.tzinfo else then.replace(tzinfo=UTC)


def _state(run: dict) -> str:
    return strategies._text(run.get("status")) or "-"


def _kind(run: dict) -> str:
    kind = strategies._text(run.get("kind") or run.get("source"))
    return _KINDS.get(kind, kind) or "-"


def _finish(run: dict) -> object:
    """A scheduled run has only the time of its result."""
    return run.get("finishedAt") or (run.get("createdAt") if run.get("source") == "cron" else None)


def _duration(run: dict) -> str:
    """formatDuration in RunDetail.tsx; "-" while the run goes on."""
    seconds = run.get("durationSeconds")
    if not cards._finite(seconds):
        start, end = _instant(run.get("startedAt") or run.get("createdAt")), _instant(_finish(run))
        if start is None or end is None or run.get("source") == "cron":
            return "-"
        seconds = (end - start).total_seconds()
    if seconds < 0:
        return "-"
    minutes, rest = divmod(int(seconds + 0.5), 60)
    return " ".join(part for part in (f"{minutes}m" if minutes else "", f"{rest}s" if rest or not minutes else "") if part)


def _why(run: dict) -> str:
    """The error of a run. A failed play can have none: then its result has the reason."""
    if run.get("error"):
        return _clip(_said(run["error"]))
    failed = _state(run).lower() in _FAILED
    return _clip(_reason(run["result"])) if failed and run.get("result") else ""


def _line(run: dict) -> str:
    begin = "started" if run.get("startedAt") or _finish(run) or not run.get("createdAt") else "created"
    cells = [strategies._text(run.get("id")) or "-", _state(run), _kind(run)]
    if "name" in run:  # only in the list of all runs
        cells.append(strategies._text(run["name"]) or "-")
    cells += [
        f"{begin}: {strategies._when(run.get(begin + 'At'))}", f"finished: {strategies._when(_finish(run))}",
        f"duration: {_duration(run)}",
    ]
    if "name" in run and run.get("taskRef"):
        cells.append(f"task: {strategies._text(run['taskRef'])}")
    why = _why(run)
    return "\t".join([*cells, f"error: {why}"] if why else cells)


def _newest_first(runs: list[dict]) -> list[dict]:
    """The order of the list of all runs; the server puts the runs of a schedule after the others."""
    never = datetime.min.replace(tzinfo=UTC)
    return sorted(runs, key=lambda r: _instant(r.get("startedAt") or r.get("createdAt")) or never, reverse=True)


def show_last(payload: object, ref: str) -> None:
    """The end of `coco tasks show`."""
    runs = _newest_first([row for row in resources._rows(payload, "runs") if isinstance(row, dict)])
    if runs:
        out("last runs:")
    for run in runs[:_LAST]:
        out(_line(run))
    if len(runs) > _LAST:
        older = len(runs) - _LAST
        out(f"{older} older {'run' if older == 1 else 'runs'}; see all: coco tasks runs {ref}")


# --- the steps of a run --------------------------------------------------------------------


def _outcome(event: dict) -> list[tuple[str, str]]:
    """(label, text) of what a step gave."""
    kind, payload = str(event.get("eventType")), event.get("payload")
    payload = payload if isinstance(payload, dict) else {}
    if kind.startswith("strategy_step."):
        return [(label, _said(payload[key])) for label, key in (("result", "outputs"), ("error", "error"))
                if payload.get(key)]
    if kind == "todo_run.tool":
        result = payload.get("result")
        label, text = toolresult.read(result if isinstance(result, (str, dict)) else json.dumps(result))
        return [(_LABELS.get(label, label), _said(text))]
    return [("error" if kind.endswith("failed") else "result", _reason(payload))] if payload else []


def _step_line(event: dict) -> str:
    """The name is that of eventToolName in Tasks.tsx; a strategy step has its own name, as in Runs.tsx."""
    step, tool = strategies._text(event.get("stepId")), strategies._text(event.get("viaTool"))
    cells = [str(event.get("seq")), step or tool or "coco", strategies._text(event.get("eventType")) or "-",
             strategies._when(event.get("ts"))]
    if step and tool:
        cells.append(f"tool: {tool}")
    return "\t".join(cells + [f"{label}: {_clip(text)}" for label, text in _outcome(event)])


def _events(access: AccessToken, ref: str, run: dict) -> list[dict] | None:
    """The steps in their order; None for a scheduled run: it has none, and the server answers 404."""
    if run.get("source") == "cron":
        return None
    path = f"{_task_path(ref)}/runs/{resources._quote(run['id'])}/events"
    return _rows(access.request("GET", path), "events")


def _no_steps(run: dict, events: list[dict] | None) -> None:
    """What to say when there is no step; the words of Runs.tsx."""
    if events:
        return
    out("No step detail for scheduled runs." if events is None else "No steps recorded.")
    if run.get("result") and not _why(run):
        out(f"result: {_clip(_reason(run['result']))}")


# --- the commands --------------------------------------------------------------------------


def run(app: str, args) -> int:
    return resources.guarded(app, lambda access: (_list if args.cmd == "runs" else _task_runs)(access, args))


def _list(access: AccessToken, args) -> int:
    limit, offset = _PAGE if args.limit is None else args.limit, args.offset or 0

    def page(size: int, start: int) -> list[dict]:
        query = {"limit": size, "offset": start, "kind": args.kind}
        return _rows(access.request("GET", "/api/tasks/runs", query=query), "runs")

    rows, after = page(limit, offset), offset + limit
    # the server does not say if there are more: look at the next one
    more = len(rows) >= limit and after <= _MAX_OFFSET and bool(page(1, after))
    if args.json:
        resources.print_json({"runs": _masked(rows), "nextOffset": after if more else None})
        return Exit.OK
    if not rows:
        resources._say_empty("no runs found")
    for row in rows:
        out(_line(row))
    if more:
        err(f"There are more runs; see them with --offset {after}")
    return Exit.OK


def _task_path(ref: str) -> str:
    return "/api/tasks/by-ref/" + resources._quote(ref)


def _of_task(access: AccessToken, ref: str) -> list[dict]:
    runs = _rows(access.request("GET", _task_path(ref)), "runs")
    return _newest_first([run for run in runs if cards._ids(run.get("id"))])


def _task_runs(access: AccessToken, args) -> int:
    ref = args.ref.strip().lower()
    ref = ref if resources._is_full(ref) else resources._find_task(access, ref)["ref"]
    runs = _of_task(access, ref)
    if args.run is None and not args.follow:
        if args.json:
            resources.print_json({"runs": _masked(runs)})
            return Exit.OK
        if not runs:
            resources._say_empty("no runs yet")
        for row in runs:
            out(_line(row))
        return Exit.OK
    if args.run is not None:
        chosen = args.run.strip()
        resources._long_enough(chosen, "run")
        # the time is the title of a run when several match
        named = [{**r, "title": strategies._when(r.get("startedAt") or r.get("createdAt"))} for r in runs]
        ident = resources._one_match(chosen, named, ("run", "runs"), ("id", "status"))["id"]
    elif runs:
        ident = runs[0]["id"]
    else:
        raise ApiError("this task has no run yet")
    if args.follow:
        try:
            return _follow(access, ref, ident, args.json)
        except KeyboardInterrupt:
            err(f"stopped waiting; the run goes on. See it again: coco tasks runs {ref} {ident} --follow")
            return _SIGINT
    found = next(r for r in runs if r["id"] == ident)
    events = _events(access, ref, found)
    if args.json:
        _print_json(found, events)
        return Exit.OK
    out(_line(found))
    for event in events or []:
        out(_step_line(event))
    _no_steps(found, events)
    return Exit.OK


def _print_json(found: dict, events: list[dict] | None) -> None:
    resources.print_json({"run": _masked(found), "events": _masked(events or [])})


def _ended(run: dict) -> bool:
    """An unknown state is the end only when the server gives an end time."""
    state = _state(run).lower()
    return state in _ENDED or (state not in _ACTIVE and bool(_finish(run)))


def _unfinished(event: dict) -> bool:
    """A strategy step keeps its row and changes its state, so its result comes later."""
    group, _, state = str(event.get("eventType")).partition(".")
    return group == "strategy_step" and state in _ACTIVE


def _look(access: AccessToken, ref: str, ident: str) -> tuple[dict, list[dict] | None]:
    """The run, then its steps: in this order no step is missing when the run has ended."""
    found = next((r for r in _of_task(access, ref) if r["id"] == ident), None)
    if found is None:
        gone = ApiError("this run does not exist any more")
        gone.status = 404
        raise gone
    return found, _events(access, ref, found)


def _follow(access: AccessToken, ref: str, ident: str, as_json: bool) -> int:
    seen: Counter = Counter()
    state, failures = "", 0
    while True:
        try:
            found, events = _look(access, ref, ident)
        except WorkspaceLost:
            raise
        except ApiError as exc:  # the network can come back
            failures += 1
            refused = exc.status is not None and exc.status < 500 and exc.status not in (408, 429)
            if refused or failures >= _TRIES:
                raise
            if failures == 1:
                err(f"{exc}; trying again")
            time.sleep(_EVERY)
            continue
        failures = 0
        ended = _ended(found)
        if not state and not ended:
            err(f"Waiting for the end of run {ident}. Ctrl-C stops only the wait, not the run.")
        if _state(found) != state and (state or not ended):
            err(f"state: {_state(found)}{_WAITS.get(_state(found), '')}")
        state = _state(found)
        if not as_json:
            _print_new(events or [], seen, ended)
        if ended:
            break
        time.sleep(_EVERY)
    if as_json:
        _print_json(found, events)
        return Exit.OK
    if events is None:
        _no_steps(found, events)
    why = _why(found)
    out(f"run {ident} ended: {state}, duration: {_duration(found)}" + (f", error: {why}" if why else ""))
    return Exit.OK


def _print_new(events: list[dict], seen: Counter, ended: bool) -> None:
    """Each step once. The server numbers the steps again for each answer, so the number is not the key."""
    now: Counter = Counter()
    for event in events:
        if _unfinished(event) and not ended:
            continue
        key = tuple(str(event.get(part)) for part in ("stepId", "eventType", "viaTool", "ts"))
        now[key] += 1
        if now[key] > seen[key]:
            seen[key] += 1
            out(_step_line(event))

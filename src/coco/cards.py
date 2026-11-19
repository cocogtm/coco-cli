"""In-terminal answers for interactive server cards.

One dispatch table (HANDLERS). Each handler prints the card, reads explicit line answers through
`ask`, and returns the reply frames (None: cannot be answered here, print a web link instead).
Nothing here answers for the user: no default, no approve-all, no mode-dependent shortcut.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from coco.output import out, redact_approval
from coco.ws_client import approval_response_frame

LINK_FIRST = frozenset(
    {"belief_review", "meta_review", "multi_select_card", "composite_card", "scrape_confirm"}
)
DISPLAY = frozenset(
    {
        "container_session",
        "token",
        "tool_start",
        "tool_progress",
        "tool_result",
        "complete",
        "error",
        "cancelled",
        "assistant_status",
        "approval_expired",
        "credit_estimate",
        "balance_update",
        "budget_warning",
        "autonomous_action",
        "artifact_ready",
        "strategy_saved",
        "entitlement_denied",
        "onboarding_progress",
        "onboarding_complete",
    }
)

KNOWN_TYPES = frozenset(
    {
        "api_call",
        "hubspot_write",
        "mcp_write",
        "strategy_run",
        "strategy_step",
        "paid_tool",
        "browser_session",
        "egress_url",
    }
)
_FULL_PREVIEW = (
    "full_arguments_preview",
    "fullArgumentsPreview",
    "full_argument_preview",
    "fullArgumentPreview",
)
_MAX_VALUE = 700


class Abort(Exception):
    """EOF or Ctrl-C at a card prompt: the caller cancels the turn."""


@dataclass
class Turn:
    pending: dict[str, dict] = field(default_factory=dict)
    expired: dict[str, str] = field(default_factory=dict)
    answered: set[str] = field(default_factory=set)
    versions: dict[str, int] = field(default_factory=dict)
    linked: set[str] = field(default_factory=set)


def _s(value: object) -> str:
    return value if isinstance(value, str) else ""


def _read(ask, prompt: str) -> str:
    try:
        line = ask(prompt)
    except (EOFError, KeyboardInterrupt):
        raise Abort from None
    return line.strip() if isinstance(line, str) else ""


def _clip(text: str, limit: int = _MAX_VALUE) -> str:
    return text if len(text) <= limit else text[:limit] + "..."


def _verb(line: str) -> tuple[str, str]:
    head, _, rest = line.partition(" ")
    return head.lower(), rest.strip()


def _classify(frame: dict) -> str:
    payload = frame.get("payload")
    if isinstance(payload, dict) and payload.get("type") in KNOWN_TYPES:
        return "known"
    if frame.get("toolName") == "clarify" and payload is None:
        return "clarify"
    return "unknown"


def _approval_lines(frame: dict) -> list[str]:
    lines = [f"APPROVAL  {_s(frame.get('toolName'))}"]
    if _s(frame.get("description")):
        lines.append(_s(frame["description"]))
    payload = frame.get("payload")
    if isinstance(payload, dict):
        safe = redact_approval(payload)
        if _s(safe.get("type")):
            lines.append(f"type: {safe['type']}")
        keys = [k for k in _FULL_PREVIEW if k in safe]
        keys += [k for k in safe if k not in keys and k != "type"]
        for key in keys:
            value = safe[key]
            text = value if isinstance(value, str) else json.dumps(value, indent=2, default=str)
            lines.append(f"  {key}: " + _clip(text).replace("\n", "\n    "))
    credits = frame.get("estimatedCredits")
    if isinstance(credits, (int, float)) and not isinstance(credits, bool):
        lines.append(f"credits: {credits}")
    if _s(frame.get("reflection")):
        lines.append(f"reflection: {frame['reflection']}")
    if frame.get("repeat") == "after_failure":
        lines.append("note: same call failed earlier")
    return lines


def _print(lines: list[str]) -> None:
    for line in lines:
        out(line)


def _decide(ask, prompt: str, allowed: dict[str, str]) -> tuple[str, str]:
    """Re-prompt until the first word is an allowed key; no default exists."""
    while True:
        head, note = _verb(_read(ask, prompt))
        if head in allowed:
            return allowed[head], note


_YN = {"y": "y", "yes": "y", "n": "n", "no": "n"}
_NO = {"n": "n", "no": "n", "r": "n"}


def _clarify(frame: dict, ask) -> dict:
    tid = frame["taskId"]
    choices = frame.get("toolArgs", {}).get("choices") if isinstance(frame.get("toolArgs"), dict) else None
    options = [c for c in choices if isinstance(c, str)] if isinstance(choices, list) else []
    for number, choice in enumerate(options, 1):
        out(f"  {number}) {choice}")
    while True:
        answer = _read(ask, "answer (/skip to decline): ")
        if answer == "/skip":
            return approval_response_frame(tid, False)
        if answer.isdigit() and 1 <= int(answer) <= len(options):
            answer = options[int(answer) - 1]
        if answer:
            return approval_response_frame(tid, True, answer)


def approval_needed(frame: dict, ask, st: Turn) -> list[dict] | None:
    tid = frame.get("taskId")
    if not isinstance(tid, str) or tid == "":
        return None
    if tid in st.answered or tid in st.expired:
        return []
    if isinstance(frame.get("batchId"), str) and frame["batchId"]:
        st.pending[tid] = frame  # prompted once, at approval_batch_ready
        return []
    st.pending.pop(tid, None)
    _print(_approval_lines(frame))
    kind = _classify(frame)
    if kind == "clarify":
        reply = _clarify(frame, ask)
    elif kind == "known":
        choice, note = _decide(ask, "approve? [y]es / [n]o (+note): ", _YN)
        reply = approval_response_frame(tid, choice == "y", note or None, choice == "n")
    else:
        out("unrecognised action; can only reject")
        _, note = _decide(ask, "reject? [n]o: ", _NO)
        reply = approval_response_frame(tid, False, note or None, True)
    st.answered.add(tid)
    return [reply]


def approval_batch_ready(frame: dict, ask, st: Turn) -> list[dict] | None:
    ids = frame.get("taskIds")
    if not isinstance(ids, list) or not ids or not all(isinstance(i, str) for i in ids):
        return None
    live: list[dict] = []
    reject_only = False
    for number, tid in enumerate(ids, 1):
        head = f"[{number}/{len(ids)}]"
        member = st.pending.get(tid)
        if tid in st.answered:
            out(f"{head} {tid} (already answered)")
        elif tid in st.expired:
            out(f"{head} {tid} (expired, skipped)")
        elif member is None:
            out(f"{head} {tid} (not received)")
            reject_only = True
        else:
            out(head)
            _print(_approval_lines(member))
            if _classify(member) == "unknown":
                out("unrecognised action")
                reject_only = True
            live.append(member)
    if not live:
        return []
    if reject_only:
        out("batch has an unrecognised or missing action; can only reject")
        _, note = _decide(ask, "reject this batch? [n]o: ", _NO)
        approve = False
    else:
        choice, note = _decide(
            ask, f"approve all {len(live)} listed actions in this batch? [y]es / [n]o: ", _YN
        )
        approve = choice == "y"
    cancel = not approve and not any(_classify(m) == "clarify" for m in live)
    replies = []
    for index, member in enumerate(live):
        last = index == len(live) - 1
        replies.append(
            approval_response_frame(
                member["taskId"],
                approve,
                note if last and not approve and note else None,
                cancel and last,
            )
        )
        st.answered.add(member["taskId"])
        st.pending.pop(member["taskId"], None)
    return replies


def display(kind: str, frame: dict, st: Turn) -> bool:
    """Compact lines for frames the user should see; False means the caller decides."""
    if kind == "approval_expired":
        tid = _s(frame.get("taskId"))
        st.expired[tid] = _s(frame.get("reason"))
        st.pending.pop(tid, None)
        out(f"approval {tid} expired: {_s(frame.get('reason'))}")
    elif kind == "autonomous_action":
        out("auto: " + _s(frame.get("content")))
    elif kind == "strategy_saved":
        out(f"saved strategy: {_s(frame.get('strategyTitle'))}")
    elif kind == "entitlement_denied":
        out(
            f"not available on your plan: {_s(frame.get('feature'))} "
            f"(needs {_s(frame.get('requiredTier'))})"
        )
    elif kind == "budget_warning":
        out("budget: " + _s(frame.get("message")))
    else:
        return False
    return True


HANDLERS = {
    "approval_needed": approval_needed,
    "approval_batch_ready": approval_batch_ready,
}

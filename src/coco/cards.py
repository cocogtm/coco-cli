"""In-terminal answers for interactive server cards.

One dispatch table (HANDLERS). Each handler prints the card, reads explicit line answers through
`ask`, and returns the reply frames (None: cannot be answered here, print a web link instead).
Nothing here answers for the user: no default, no approve-all, no mode-dependent shortcut.
"""

from __future__ import annotations

import json
import math
import urllib.parse
from dataclasses import dataclass, field

from coco.authapi import ApiError, AuthError
from coco.output import clean, err, redact_approval
from coco.output import out as _out
from coco.ws_client import (
    approval_response_frame,
    choice_response_frame,
    scrape_review_frame,
    strategy_pick_frame,
    text_response_frame,
)

LINK_FIRST = frozenset({"multi_select_card", "composite_card"})  # the reviews: see reviews.py
INFO = frozenset({"crm_write_decision", "activity_event"})  # info only: nothing to answer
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
WRITE_CARDS = frozenset(
    {"approval_needed", "approval_batch_ready", "strategy_draft", "save_strategy"}
)
_FULL_PREVIEW = ("full_arguments_preview", "fullArgumentsPreview")
_MAX_VALUE = 700
_INTERNAL = frozenset({"type", "conversationId", "tenantId"})  # type has its own line
_BROWSER_CREDITS = 25  # the web default: browserSessionCostCredits in approvalPreflight.ts
_PROVIDER = ("provider_display_name", "providerDisplayName", "display_name", "displayName",
             "provider_name", "providerName", "provider")
_ARGUMENTS = ("arguments_preview", "argumentsPreview", "arguments", "args")
INTERACTIVE_ONLY = frozenset({"scrape_confirm", "run_approval_needed"})  # no TTY: link, no answer
_REPL_COMMANDS = frozenset({"/help", "/new", "/open", "/mode", "/attach", "/stop-run", "/review"})
_PROFILE_TEXT = ("company", "oneLiner", "stage", "hq", "size", "icpGuess")


def out(text: str, end: str = "\n") -> None:
    """Every card field comes from the server: redact like the web approval card."""
    _out(redact_approval(text), end)


class _Plain(str):
    """A finished `name: number` line: the text rules would hide `inputTokens: 5`."""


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


def _r(value: object) -> str:
    """Redact a server field on its own, before any display prefix hides a JSON start; drop control chars."""
    return clean(_s(redact_approval(_s(value))))


def _index(answer: str, low: int, high: int) -> int | None:
    """A menu number, or None; the length cap keeps int() clear of the digit-limit ValueError."""
    if answer.isdecimal() and len(answer) <= 9 and low <= int(answer) <= high:
        return int(answer)
    return None


def _read(ask, prompt: str) -> str:
    try:
        line = ask(prompt)
    except (EOFError, KeyboardInterrupt):
        raise Abort from None
    text = line.strip() if isinstance(line, str) else ""
    if text == "/quit":  # never an answer: cancel the turn, exit from the > prompt
        err("(turn cancelled; type /quit at the > prompt to exit)")
        raise Abort
    if text.split(" ", 1)[0] in _REPL_COMMANDS:  # a REPL command is never an answer either
        err(f"(turn cancelled; type {_clip(text, 40)} at the > prompt)")
        raise Abort
    return text


def reject_all(prompt: str) -> str:
    """Stand-in reader when stdin cannot be trusted: every write approval is declined."""
    if prompt.startswith("answer ("):
        return "/skip"
    return "o" if prompt.startswith("[s]ave") else "n"  # save_strategy: run once, never schedule


def reply_id(reply: dict) -> str:
    return _s(reply.get("taskId")) or _s(reply.get("cardId"))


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


def _finite(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return isinstance(value, int) or math.isfinite(value)


def _estimate(credits: float) -> str:
    return f"~{math.ceil(credits)} credits (final may vary)"


def _first(payload: dict, keys: tuple[str, ...]) -> object:
    return next((payload[k] for k in keys if payload.get(k)), None)


def _paid_lookup(payload: dict) -> str:
    """Like the web card: what a paid lookup uses. There is no verified price to show."""
    text = f"uses {_s(_first(payload, _PROVIDER)) or 'provider'} credits"
    count = payload.get("itemCount")
    if _finite(count) and count > 0:
        text += f", records: {count}"
    arguments = _first(payload, _ARGUMENTS)
    points = arguments.get("dataPoints") if isinstance(arguments, dict) else None
    names = []
    for point in points if isinstance(points, list) else []:
        parts = [point] if isinstance(point, str) else []
        if isinstance(point, dict):
            parts = [_s(point.get("type")), _s(point.get("dataPointName"))]
        names.append(" ".join(p for p in parts if p) or "unnamed")
    return f"{text}, data points: {', '.join(names)}" if names else text


def _price(payload: dict) -> tuple[list[tuple[str, object]], dict]:
    """(price fields in plain words, the other fields): every cost the web card shows, first on the card."""
    kind, rest = payload.get("type"), dict(payload)
    if kind == "browser_session":
        cost = rest.pop("sessionCostCredits", None)
        cost = cost if _finite(cost) else _BROWSER_CREDITS
        cost = int(cost) if cost == int(cost) else cost
        site = _s(rest.pop("host", None)).strip() or "this site"
        return [("site", site), ("price", f"{cost} credits, charged once per site in this chat")], rest
    if kind == "paid_tool":
        fields: list[tuple[str, object]] = [("estimated cost", "Cost depends on the configured provider.")]
        if _s(payload.get("estimated_cost")).strip():
            fields = [("estimated cost", rest.pop("estimated_cost").strip())]
        if _s(payload.get("cost_note")).strip():
            fields.append(("cost note", rest.pop("cost_note").strip()))
        return fields, rest
    if kind == "mcp_write" and payload.get("spendsCredits") is True:
        return [("price", _paid_lookup(payload))], rest
    envelope = payload.get("envelope")
    if kind == "strategy_step" and isinstance(envelope, dict) and envelope.get("budget"):
        rest["envelope"] = {k: v for k, v in envelope.items() if k != "budget"}
        return [("budget", envelope["budget"])], rest
    return [], rest


def _field(name: object, value: object, full: bool) -> list[str]:
    """One redacted payload field. Redact first, then cut; a cut is always announced on its own line."""
    name = " ".join(_r(str(name)).split())
    if isinstance(value, (bool, int, float)):
        return [_Plain(f"  {name}: {json.dumps(value)}")]
    text = value if isinstance(value, str) else json.dumps(value, indent=2, default=str)
    head = f"  {name}: "
    line = clean(redact_approval(clean(head + text)))
    limit = len(line) if full else len(head) + _MAX_VALUE
    lines = [line[:limit].replace("\n", "\n    ")]
    if len(line) > limit:
        lines.append(f"    ... cut here, hidden characters: {len(line) - limit}")
    return lines


def _approval_lines(frame: dict, full: bool = False) -> list[str]:
    lines = [f"APPROVAL  {redact_approval(_s(frame.get('toolName')))}"]
    if _s(frame.get("description")):
        lines.append(redact_approval(_s(frame["description"])))
    payload = frame.get("payload")
    if isinstance(payload, dict):
        safe = redact_approval(payload)
        if _s(safe.get("type")):
            lines.append(f"type: {safe['type']}")
        fields, rest = _price(safe)
        if rest.get("kind") == rest.get("type"):
            rest.pop("kind", None)  # the type again
        keys = [k for k in _FULL_PREVIEW if k in rest]
        keys += [k for k in rest if k not in keys and k not in _INTERNAL]
        for name, value in fields + [(k, rest[k]) for k in keys]:
            lines += _field(name, value, full)
    credits = frame.get("estimatedCredits")
    if _finite(credits):
        lines.append(f"estimate: {_estimate(credits)}" if credits > 0 else f"credits: {credits}")
    if _s(frame.get("reflection")):
        lines.append(f"reflection: {redact_approval(frame['reflection'])}")
    if frame.get("repeat") == "after_failure":
        lines.append("note: same call failed earlier")
    return lines


def _print(lines: list[str]) -> None:
    for line in lines:
        _out(line) if isinstance(line, _Plain) else out(line)


def _uncut(members: list[tuple[str, dict]]) -> list[str]:
    """The (heading, frame) cards that were cut, whole; empty when nothing was cut."""
    lines: list[str] = []
    for head, frame in members:
        whole = _approval_lines(frame, full=True)
        if whole != _approval_lines(frame):
            lines += [head, *whole] if head else whole
    return lines


def _decide(ask, prompt: str, allowed: dict[str, str], uncut: list[str] | None = None) -> tuple[str, str]:
    """Re-prompt until the first word is an allowed key; no default exists. v prints `uncut`, never answers."""
    if uncut:
        prompt = prompt.removesuffix(": ") + " / [v]iew full text: "
    while True:
        head, note = _verb(_read(ask, prompt))
        if uncut and head in ("v", "view"):
            _print(uncut)
            continue
        if head in allowed:
            return allowed[head], note


_YN = {"y": "y", "yes": "y", "n": "n", "no": "n"}
_NO = {"n": "n", "no": "n", "r": "n"}


def _clarify(frame: dict, ask) -> dict:
    tid = frame["taskId"]
    choices = frame.get("toolArgs", {}).get("choices") if isinstance(frame.get("toolArgs"), dict) else None
    options = [c for c in choices if isinstance(c, str)] if isinstance(choices, list) else []
    for number, choice in enumerate(options, 1):
        out(f"  {number}) {_r(choice)}")
    while True:
        answer = _read(ask, "answer (/skip to decline): ")
        if answer == "/skip":
            return approval_response_frame(tid, False)
        if (picked := _index(answer, 1, len(options))) is not None:
            answer = options[picked - 1]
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
        choice, note = _decide(ask, "approve? [y]es / [n]o (+note): ", _YN, _uncut([("", frame)]))
        reply = approval_response_frame(tid, choice == "y", note or None, choice == "n")
    else:
        out("unrecognised action; can only reject")
        _, note = _decide(ask, "reject? [n]o: ", _NO, _uncut([("", frame)]))
        reply = approval_response_frame(tid, False, note or None, True)
    return [reply]


def approval_batch_ready(frame: dict, ask, st: Turn) -> list[dict] | None:
    ids = frame.get("taskIds")
    if not isinstance(ids, list) or not ids or not all(isinstance(i, str) for i in ids):
        return None
    live: list[dict] = []
    heads: dict[str, str] = {}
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
            heads[tid] = head
            if _classify(member) != "clarify":  # a question is shown right before its own answer
                out(head)
                _print(_approval_lines(member))
            if _classify(member) == "unknown":
                out("unrecognised action")
                reject_only = True
            live.append(member)
    if not live:
        return []
    if reject_only:  # clarifications are rejected unasked: show them now
        for m in live:
            if _classify(m) == "clarify":
                out(heads[m["taskId"]])
                _print(_approval_lines(m))
    clarify = [m for m in live if _classify(m) == "clarify"]
    plain = [m for m in live if m not in clarify]
    note = ""
    approve = False
    uncut = _uncut([(heads[m["taskId"]], m) for m in live])
    estimates = [m["estimatedCredits"] for m in live if _finite(m.get("estimatedCredits"))]
    if _finite(total := sum(estimates)) and total > 0:
        out(f"estimates together: {_estimate(total)}")
    if reject_only:
        out("batch has an unrecognised or missing action; can only reject")
        _, note = _decide(ask, "reject this batch? [n]o: ", _NO, uncut)
    elif plain:
        suffix = " (clarify questions are asked separately)" if clarify else ""
        choice, note = _decide(
            ask,
            f"approve all {len(plain)} listed actions in this batch? [y]es / [n]o{suffix}: ",
            _YN,
            uncut,
        )
        approve = choice == "y"
    cancel = not approve and not clarify
    replies = []
    last_plain = max((i for i, m in enumerate(live) if m not in clarify or reject_only), default=-1)
    for index, member in enumerate(live):
        last = index == len(live) - 1
        if member in clarify and not reject_only:
            out(heads[member["taskId"]])
            _print(_approval_lines(member))
            replies.append(_clarify(member, ask))  # an answer must come from the user
            continue
        replies.append(
            approval_response_frame(
                member["taskId"],
                approve,
                note if index == last_plain and not approve and note else None,
                cancel and last,
            )
        )
    return replies  # repl drops each member from pending once its reply is sent


def display(kind: str, frame: dict, st: Turn) -> bool:
    """Compact lines for frames the user should see; False means the caller decides."""
    if kind == "approval_expired":
        tid = _s(frame.get("taskId"))
        st.expired[tid] = _s(frame.get("reason"))
        st.pending.pop(tid, None)
        out(f"approval {tid} expired: {_r(frame.get('reason'))}")
    elif kind == "autonomous_action":
        out("auto: " + _r(frame.get("content")))
    elif kind == "strategy_saved":
        out(f"saved strategy: {_r(frame.get('strategyTitle'))}")
    elif kind == "entitlement_denied":
        out(
            f"not available on your plan: {_r(frame.get('feature'))} "
            f"(needs {_r(frame.get('requiredTier'))})"
        )
    elif kind == "budget_warning":
        out("budget: " + _r(frame.get("message")))
    else:
        return False
    return True


CUSTOM = "__custom__"


def _nonempty(ask, prompt: str) -> str:
    while True:
        answer = _read(ask, prompt)
        if answer:
            return answer


def _number(ask, prompt: str, low: int, high: int) -> int:
    while True:
        answer = _read(ask, prompt)
        if (picked := _index(answer, low, high)) is not None:
            return picked


def _ids(*values: object) -> bool:
    return all(isinstance(v, str) and v for v in values)


def choice_card(frame: dict, ask, st: Turn) -> list[dict] | None:
    card, question = frame.get("cardId"), frame.get("question")
    if not isinstance(question, dict) or not _ids(card, question.get("id")):
        return None
    if card in st.answered:
        return []
    meta = (question.get("responseShape") or {}).get("metadata") or {}
    visible = meta.get("visibleChoiceIds")  # absent: all choices; a list (even empty): only those
    shown = visible if isinstance(visible, list) else None if visible is None else []
    choices = [
        c
        for c in question.get("choices") or []
        if isinstance(c, dict) and _ids(c.get("id")) and (shown is None or c["id"] in shown)
    ]
    custom = bool(meta.get("allowCustomAnswer"))
    if not choices and not custom:
        return None
    out(_r(question.get("ask")))
    for number, choice in enumerate(choices, 1):
        sub = f" - {_r(choice['sub'])}" if _s(choice.get("sub")) else ""
        out(f"  {number}) {_r(choice.get('label'))}{sub}")
    if custom:
        out("  0) other (type your answer)")
    pick = _number(ask, "choice: ", 0 if custom else 1, len(choices))
    if pick == 0:
        text = _nonempty(ask, "your answer: ")
        return [choice_response_frame(card, question["id"], CUSTOM, custom=text)]
    chosen = choices[pick - 1]["id"]
    label = _s(meta.get("detailPrompt"))
    detail = None
    required = chosen in (meta.get("detail_required_for") or [])
    if required or chosen in (meta.get("optional_detail_for") or []) or meta.get("allowDetailText"):
        if label:
            out(label)  # server text is printed (cleaned, redacted), never passed to input()
        if required:
            detail = _nonempty(ask, "details (required): ")
        else:
            detail = _read(ask, "details (optional): ")
    return [choice_response_frame(card, question["id"], chosen, detail=detail)]


def text_question(frame: dict, ask, st: Turn) -> list[dict] | None:
    card, question = frame.get("cardId"), frame.get("question")
    if not isinstance(question, dict) or not _ids(card, question.get("id")):
        return None
    if card in st.answered:
        return []
    out(_r(question.get("ask")))
    if _s(question.get("placeholder")):
        out(f"({_r(question['placeholder'])})")
    while True:
        if question.get("multiline"):
            rows: list[str] = []
            while (row := _read(ask, "... (a lone . ends): ")) != ".":
                rows.append(row)
            answer = "\n".join(rows).strip()
        else:
            answer = _read(ask, "answer: ")
        if answer:
            break
    return [text_response_frame(card, question["id"], answer)]


def strategy_options(frame: dict, ask, st: Turn) -> list[dict] | None:
    card = frame.get("cardId")
    options = [o for o in frame.get("options") or [] if isinstance(o, dict) and _ids(o.get("id"))]
    if not _ids(card) or not options:
        return None
    if card in st.answered:
        return []
    out(_r(frame.get("prompt")))
    for number, option in enumerate(options, 1):
        out(f"  {number}) {_r(option.get('name'))} - {_r(option.get('tagline'))}")
        if _s(option.get("description")):
            out(f"     {_r(option['description'])}")
        for row in option.get("shape") or []:
            if isinstance(row, dict):
                out(f"     {_r(row.get('label'))}: {_r(row.get('value'))}")
        if _s(option.get("tradeoff")):
            out(f"     tradeoff: {_r(option['tradeoff'])}")
        if option.get("recommended"):
            out(f"     (recommended: {_r(option.get('whyRecommended'))})")
    out("  0) something else   (Enter skips this card)")
    while True:
        answer = _read(ask, "pick: ")
        if not answer:  # optional card: skip it so the answer behind it shows
            st.answered.add(card)
            return []
        if (pick := _index(answer, 0, len(options))) is not None:
            break
    if pick == 0:
        return [strategy_pick_frame(card, CUSTOM, save=False, custom=_nonempty(ask, "your answer: "))]
    return [strategy_pick_frame(card, options[pick - 1]["id"], save=False)]


def save_strategy(frame: dict, ask, st: Turn) -> list[dict] | None:
    card = frame.get("cardId")
    if not _ids(card):
        return None
    if card in st.answered:
        return []
    out(f'Save "{_r(frame.get("strategyTitle"))}" as a strategy and run it on your schedule?')
    choice, _ = _decide(ask, "[s]ave / [o]nce: ", {"s": "s", "save": "s", "o": "o", "once": "o"})
    if choice == "s":
        return [strategy_pick_frame(card, "save", save=True)]
    return [strategy_pick_frame(card, "skip", save=False)]


def _item(value: object) -> str:
    if isinstance(value, dict):
        for key in ("name", "title", "label", "description", "id"):
            if _s(value.get(key)):
                return redact_approval(value[key])
    if isinstance(value, str):
        return redact_approval(value)
    return _clip(json.dumps(redact_approval(value), default=str), 200)


def strategy_draft(frame: dict, ask, st: Turn) -> list[dict] | None:
    tid, sid, draft = frame.get("taskId"), frame.get("strategyId"), frame.get("draft")
    version = frame.get("version")
    if not _ids(tid, sid) or not isinstance(draft, dict) or type(version) is not int:
        return None
    if tid in st.answered or version < st.versions.get(sid, version):
        return []
    st.versions[sid] = version
    out(f"STRATEGY  {_r(draft.get('title'))}  ({_r(draft.get('type'))}, v{version})")
    for key in ("objective", "target_segment", "monitoring_cadence"):
        if draft.get(key):
            out(f"{key}: {_item(draft[key])}")
    if draft.get("estimated_cost"):
        out(f"estimated_cost: {_item(draft['estimated_cost'])}")
    for key in ("execution_steps", "approval_gates", "risks", "required_integrations"):
        items = draft.get(key)
        if isinstance(items, list) and items:
            out(f"{key}:")
            for item in items:
                out(f"  - {_clip(_item(item), 200)}")
    modes = {"r": "run_now", "m": "monitor", "l": "not_now", "n": "n"}
    while True:
        choice, note = _decide(ask, "[r]un now / [m]onitor / [l]ater / [n]o (+reason for n): ", modes)
        if choice == "n" or not note:
            break
        out("a note is only sent with n; answer again")
    if choice == "n":
        return [approval_response_frame(tid, False, note or None, True)]
    return [approval_response_frame(tid, True, activation_mode=choice)]


def scrape_confirm(frame: dict, ask, st: Turn) -> list[dict] | None:
    card, profile = frame.get("cardId"), frame.get("profile")
    if not _ids(card) or not isinstance(profile, dict):
        return None
    if card in st.answered:
        return []
    values = {k: _s(profile.get(k)) for k in _PROFILE_TEXT}
    raw = profile.get("signals")
    signals = [x for x in raw if isinstance(x, str)] if isinstance(raw, list) else []
    out("COMPANY PROFILE")
    for key, value in values.items():
        out(f"  {key}: {_r(value)}")
    out(f"  signals: {_r(', '.join(signals))}")
    choice, _ = _decide(ask, "[y] accept as is / [e]dit: ", {"y": "y", "yes": "y", "e": "e", "edit": "e"})
    if choice == "e":
        out("Enter keeps the value; signals are comma-separated.")
        for key, value in values.items():
            values[key] = _read(ask, f"{key} [{_clip(_r(value), 80)}]: ") or value
        typed = _read(ask, f"signals [{_clip(_r(', '.join(signals)), 80)}]: ")
        if typed:
            signals = [x.strip() for x in typed.split(",") if x.strip()]
    return [scrape_review_frame(card, {**values, "signals": signals})]


def _grant_call(api, method: str, path: str, body: dict | None = None, query: dict | None = None):
    """One run-grants REST call; a failure prints one line and returns None, never raises."""
    try:
        return api(method, "/api/run-grants" + path, body, query=query)
    except AuthError:
        err("run grant: sign-in expired or revoked; run `coco login`")
    except ApiError as exc:
        err(f"run grant: {_clip(clean(str(exc)), 200)}")
    return None


def _grants(api, conversation_id: str) -> dict | None:
    got = _grant_call(api, "GET", "", query={"conversationId": conversation_id})
    return got if isinstance(got, dict) else None


def run_approval_needed(frame: dict, ask, st: Turn, api=None, conversation_id=None) -> list[dict] | None:
    """Answered over REST: the frame never blocks the turn, so this sends no WebSocket frame."""
    grant = frame.get("grant") if isinstance(frame.get("grant"), dict) else {}
    gid = frame.get("grantId") if _ids(frame.get("grantId")) else grant.get("id")
    if api is None:
        return None
    if _ids(gid) and gid in st.answered:
        return []
    digest = grant.get("planDigest")
    if not _ids(gid) or not isinstance(digest, str) or not digest:
        conv = frame.get("conversationId") if _ids(frame.get("conversationId")) else conversation_id
        listed = _grants(api, conv) if _ids(conv) else None
        proposed = [g for g in (listed or {}).get("proposed") or [] if isinstance(g, dict) and _ids(g.get("id"))]
        found = [g for g in proposed if g["id"] == gid] if _ids(gid) else proposed
        if len(found) != 1 or not isinstance(found[0].get("planDigest"), str) or not found[0]["planDigest"]:
            return None
        grant = found[0]
        gid, digest = grant["id"], grant["planDigest"]
        if gid in st.answered:
            return []
    out(f"RUN APPROVAL  {_r(grant.get('summary'))}")
    for action in grant.get("actions") or []:
        if isinstance(action, dict):
            out(f"  action: {_r(action.get('provider'))}.{_r(action.get('tool'))}")
    for key in ("maxCalls", "maxItems", "maxCredits", "expiresAt"):
        if grant.get(key) is not None:
            out(f"  {key}: {_r(str(grant[key]))}")
    choice, _ = _decide(ask, "[a]pprove / [d]eny: ", {"a": "a", "approve": "a", "d": "d", "deny": "d"})
    if choice == "a":
        done = _grant_call(api, "POST", f"/{urllib.parse.quote(gid, safe='')}/approve", {"planDigest": digest})
    else:
        done = _grant_call(api, "POST", f"/{urllib.parse.quote(gid, safe='')}/deny")
    if done is not None:
        st.answered.add(gid)
        out("run approved" if choice == "a" else "run denied")
    return []


def stop_run(api, conversation_id: str | None) -> None:
    """`/stop-run`: stop the conversation's active run grant, if any."""
    if not _ids(conversation_id):
        err("no conversation yet")
        return
    listed = _grants(api, conversation_id)
    if listed is None:
        return
    active = listed.get("active")
    if not isinstance(active, dict) or not _ids(active.get("id")):
        out("No active run.")
        return
    if _grant_call(api, "POST", f"/{urllib.parse.quote(active['id'], safe='')}/stop") is not None:
        out(f"run stopped: {_r(active.get('summary'))}")


HANDLERS = {
    "approval_needed": approval_needed,
    "approval_batch_ready": approval_batch_ready,
    "choice_card": choice_card,
    "text_question": text_question,
    "strategy_options": strategy_options,
    "save_strategy": save_strategy,
    "strategy_draft": strategy_draft,
    "scrape_confirm": scrape_confirm,
    "run_approval_needed": run_approval_needed,
}

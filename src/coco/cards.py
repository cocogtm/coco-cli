"""In-terminal answers for interactive server cards.

One dispatch table (HANDLERS). Each handler prints the card, reads explicit line answers through
`ask`, and returns the reply frames (None: cannot be answered here, print a web link instead).
Nothing here answers for the user: no default, no approve-all, no mode-dependent shortcut.
"""

from __future__ import annotations

import json
import math
import re
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal

from coco import crmcard
from coco.authapi import ApiError, AuthError
from coco.output import clean, err, redact_approval
from coco.output import out as _out
from coco.ws_client import (
    approval_response_frame,
    choice_response_frame,
    composite_response_frame,
    multi_select_response_frame,
    scrape_review_frame,
    strategy_pick_frame,
    text_response_frame,
)

LINK_FIRST: frozenset[str] = frozenset()  # cards with a web link only; the reviews: see reviews.py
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
# mcp_approval_broker.py: DEFAULT_APPROVAL_TIMEOUT_SECONDS and MCP_APPROVAL_TASK_ID_PREFIX. The frame has no
# expiry. A card of a batch has more time, but only until the batch is complete.
_LIMIT = 45
_LIMITED = "coco-mcp-write-"
_FULL_PREVIEW = ("full_arguments_preview", "fullArgumentsPreview")
_MAX_VALUE = 700
_INTERNAL = frozenset({"type", "conversationId", "tenantId"})  # type has its own line
_BROWSER_CREDITS = 25  # the web default: browserSessionCostCredits in approvalPreflight.ts
_PROVIDER = ("provider_display_name", "providerDisplayName", "display_name", "displayName",
             "provider_name", "providerName", "provider")
_ARGUMENTS = ("arguments_preview", "argumentsPreview", "arguments", "args")
INTERACTIVE_ONLY = frozenset({"scrape_confirm", "run_approval_needed"})  # no TTY: link, no answer
_REPL_COMMANDS = frozenset({"/help", "/new", "/chats", "/open", "/mode", "/model", "/attach", "/download",
                            "/review", "/credits", "/retry", "/stop-run", "/strategies", "/quit"})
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
    approved_run: tuple[str, str] | None = None  # (grant id, its chat): the REPL starts it after the turn
    after: Callable[[Callable[[], bool]], None] | None = None  # runs after the reply is sent; gets "stop?"
    setup: set[str] = field(default_factory=set)  # onboarding questions answered in this session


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


def _cut(head: str, text: str, limit: int | None) -> list[str]:
    """One value after `head`. Redact first, then cut; a cut is always announced on its own line."""
    line = clean(redact_approval(clean(head + text)))
    limit = len(line) if limit is None else len(head) + limit
    lines = [line[:limit].replace("\n", "\n    ")]
    if len(line) > limit:
        lines.append(f"    ... cut here, hidden characters: {len(line) - limit}")
    return lines


def _field(name: object, value: object, full: bool) -> list[str]:
    """One redacted payload field."""
    name = " ".join(_r(str(name)).split())
    if isinstance(value, (bool, int, float)):
        return [_Plain(f"  {name}: {json.dumps(value)}")]
    text = value if isinstance(value, str) else json.dumps(value, indent=2, default=str)
    return _cut(f"  {name}: ", text, None if full else _MAX_VALUE)


def _crm_lines(safe: dict, full: bool) -> list[str]:
    """A Coco CRM write in the words of the web card; the exact request only on [v]iew or when unclear."""
    crm = safe["cocoCrmWrite"]
    view = crmcard.describe(crm)
    limit = None if full else _MAX_VALUE
    lines = _cut("", view.title, limit)
    for name, value in _price(safe)[0]:
        lines += _field(name, value, full)
    for label, value in view.rows:
        lines += _cut(f"  {label}: ", value, limit)
    if view.notes:
        lines += _cut("", " ".join(view.notes), limit)
    for text in view.replacement:
        lines += _cut("warning: ", text, None)
    if full or not view.readable:
        lines.append("Technical details:")
        lines += _cut("  ", f"{_s(crm.get('operation'))} · {_s(crm.get('environment'))}", limit)
        lines += _cut("  ", f"{_s(crm.get('method'))} {_s(crm.get('path'))}", limit)
        if view.replacement:
            omitted = crm.get("omittedFields")
            names = ", ".join(map(str, omitted)) if isinstance(omitted, list) else "unknown"
            lines += _cut("  Fields not sent: ", names, limit)
        sent = json.dumps(crm.get("fields"), indent=2, ensure_ascii=False, default=str)
        lines += _cut("  Exact fields sent: ", sent, limit)
        lines.append("  Your approval is only for these fields and this record.")
    return lines


def _approval_lines(frame: dict, full: bool = False) -> list[str]:
    question = _classify(frame) == "clarify"
    lines = ["QUESTION" if question else f"APPROVAL  {redact_approval(_s(frame.get('toolName')))}"]
    payload = frame.get("payload")
    safe = redact_approval(payload) if isinstance(payload, dict) else None
    if safe is not None and not question and isinstance(safe.get("cocoCrmWrite"), dict):
        lines += _crm_lines(safe, full)  # its title takes the place of the description, as on the web
        safe = None
    elif _s(frame.get("description")):
        lines.append(redact_approval(_s(frame["description"])))
    if safe is not None:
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


def _say_limit(frames: list[dict], ask) -> None:
    """Once, at the question, for the writes that the server drops after a time (all Coco CRM writes)."""
    if ask is not reject_all and any(_s(frame.get("taskId")).startswith(_LIMITED) for frame in frames):
        out(f"Answer within {_LIMIT} seconds. After that the request expires and does not run.")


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
    options = [c.strip() for c in choices if _s(c).strip()] if isinstance(choices, list) else []
    for number, choice in enumerate(options, 1):
        out(f"  {number}) {_r(choice)}")
    while True:
        answer = _read(ask, "answer (/skip to decline): ")
        if answer == "/skip":
            return approval_response_frame(tid, False)
        if (picked := _index(answer, 1, len(options))) is not None:
            answer = options[picked - 1]
        elif options and answer.isdigit() and answer not in options:
            out(f"This number is not in the list. Type a number from 1 to {len(options)}, or your answer in words.")
            continue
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
    _say_limit([frame], ask)
    kind = _classify(frame)
    if kind == "clarify":
        reply = _clarify(frame, ask)
    elif kind == "known":
        choice, note = _decide(ask, "approve? [y]es / [n]o (+note): ", _YN, _uncut([("", frame)]))
        reply = approval_response_frame(tid, choice == "y", note or None)
    else:
        out("unrecognised action; can only reject")
        _, note = _decide(ask, "reject? [n]o: ", _NO, _uncut([("", frame)]))
        reply = approval_response_frame(tid, False, note or None)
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
    _say_limit(live, ask)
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
    replies = []
    last_plain = max((i for i, m in enumerate(live) if m not in clarify or reject_only), default=-1)
    for index, member in enumerate(live):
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
SKIP = "__skip__"  # SKIP_STRATEGY_OPTION_ID in messages.ts: the server keeps it and answers nothing
FIRST_STRATEGY = "onboarding:first_strategy_options"
# The web app offers only the listed choices for these: CrmStepCard, and the ids in ChoiceCard.tsx.
_OPTION_ONLY = frozenset(
    {
        "q_crm_setup", "q_company_context_confirm", "q_onboarding_depth", "q_role_scope",
        "q_company_stage", "q_operating_maturity", "q_metric_clarity", "q_primary_constraint",
        "q_customer_traction", "q_team_gtm_setup", "q_process_maturity", "q_channel_health",
        "q_conversion_bottleneck", "q_data_quality", "q_integration_access", "q_execution_capacity",
        "q_reporting_cadence", "q_playbook_status",
    }
)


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


def choice_card(frame: dict, ask, st: Turn, access=None) -> list[dict] | None:
    card, question = frame.get("cardId"), frame.get("question")
    if not isinstance(question, dict) or not _ids(card, question.get("id")):
        return None
    if card in st.answered:
        return []
    if access is not None and card == "onboarding:q_crm_setup" and question["id"] == "q_crm_setup":
        from coco import onboarding  # here: onboarding imports this module

        return onboarding.crm_step(frame, ask, st, access)
    meta = (question.get("responseShape") or {}).get("metadata") or {}
    visible = meta.get("visibleChoiceIds")  # absent or empty: all choices
    shown = visible if isinstance(visible, list) and visible else None
    choices = [
        c
        for c in question.get("choices") or []
        if isinstance(c, dict) and _ids(c.get("id")) and (shown is None or c["id"] in shown)
    ]
    fixed = (
        meta.get("optionOnly") is True or meta.get("activeTaxonomy") is True or question["id"] in _OPTION_ONLY
    )
    custom = meta.get("allowCustomAnswer") is not False and not fixed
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
    details = meta.get("allowDetailText") is not False and not fixed
    if details and (required or chosen in (meta.get("optional_detail_for") or [])):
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
    first = card == FIRST_STRATEGY
    out("  0) something else   (Enter skips this card)")
    while True:
        answer = _read(ask, "pick: ")
        if not answer and first:
            return [strategy_pick_frame(card, SKIP)]
        if not answer:  # skip it so the answer behind it shows
            st.answered.add(card)
            return []
        if (pick := _index(answer, 0, len(options))) is not None:
            break
    if pick == 0:
        return [strategy_pick_frame(card, CUSTOM, save=False, custom=_nonempty(ask, "your answer: "))]
    # StrategyOptionsCard.tsx sends no `save` with a pick; the CLI sends it for the other cards (not changed here)
    return [strategy_pick_frame(card, options[pick - 1]["id"], save=None if first else False)]


def _choices(items: object) -> list[dict]:
    return [c for c in items if isinstance(c, dict) and _ids(c.get("id"))] if isinstance(items, list) else []


def _menu(choices: list[dict]) -> None:
    for number, choice in enumerate(choices, 1):
        sub = f" - {_r(choice['sub'])}" if _s(choice.get("sub")) else ""
        out(f"  {number}) {_r(choice.get('label'))}{sub}")


def _whole(value: object) -> int | None:
    """A count from the server, rounded up as the web card counts (a length against it); None: not set."""
    return math.ceil(value) if _finite(value) else None


def multi_select_card(frame: dict, ask, st: Turn) -> list[dict] | None:
    """MultiSelectCard.tsx: at least minSelections, at most maxSelections, and the primary among them."""
    card, question = frame.get("cardId"), frame.get("question")
    if not isinstance(question, dict) or not _ids(card, question.get("id")):
        return None
    if card in st.answered:
        return []
    choices = _choices(question.get("choices"))
    low = max(1, _whole(question.get("minSelections")) or 1)
    high = _whole(question.get("maxSelections"))
    high = high if high is not None and high > 0 else None
    if not choices or low > min(len(choices), high or len(choices)):
        return None  # nothing can be sent: the web link
    out(_r(question.get("ask")))
    many = len(choices) > 1 and (high is None or high > 1)
    if many:
        out("Select all that apply" if high is None else f"Select up to {high}")
    _menu(choices)
    while True:
        words = [w for w in re.split(r"[\s,]+", _read(ask, "numbers, comma-separated: " if many else "number: ")) if w]
        picks = [_index(word, 1, len(choices)) for word in words]
        if not words or None in picks:
            out(f"Type numbers from 1 to {len(choices)}.")
            continue
        selected = list(dict.fromkeys(choices[p - 1]["id"] for p in picks))
        if len(selected) < low:
            out(f"Pick at least {low}.")
        elif high is not None and len(selected) > high:
            out(f"Pick at most {high}.")
        else:
            break
    primary = selected[0] if len(selected) == 1 else None
    if question.get("primaryRequired") is not False and len(selected) > 1:
        out(_r(question.get("primaryPrompt")) or "Which one is your dominant motion?")
        among = [c for c in choices if c["id"] in selected]
        _menu(among)
        primary = among[_number(ask, "primary: ", 1, len(among)) - 1]["id"]
    return [multi_select_response_frame(card, question["id"], selected, primary)]


# Number() of JavaScript, less its blank and Infinity: those are not a value on the web card either
_JS_NUMBER = re.compile(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?|0[xX][0-9a-fA-F]+|0[oO][0-7]+|0[bB][01]+")


def _js_number(text: str) -> int | float | None:
    if not _JS_NUMBER.fullmatch(text):
        return None
    value = int(text, 0) if text[:2].lower() in ("0x", "0o", "0b") else float(text)
    if not math.isfinite(value):
        return None
    if isinstance(value, float) and value.is_integer() and abs(value) < 2**53:
        return int(value)  # JSON.stringify(12) is 12, not 12.0
    return value


def _shown(value: float) -> str:
    return json.dumps(int(value) if float(value).is_integer() else value)


def _field_value(field: dict, ask) -> str | int | float | None:
    """One field of a form card; None leaves it out, as an empty optional field on the web card."""
    required = field.get("required") is True
    out(_r(field.get("label")) + ("" if required else " (optional)"))
    for key, head in (("helpText", ""), ("placeholder", "for example: ")):
        if _s(field.get(key)):
            out(f"  ({head}{_r(field[key])})")
    skip = "" if required else " (Enter skips)"
    if field.get("type") == "binary":
        options = _choices(field.get("options"))
        _menu(options)
        while True:
            answer = _read(ask, f"choice{skip}: ")
            if not answer and not required:
                return None
            if (pick := _index(answer, 1, len(options))) is not None:
                return options[pick - 1]["id"]
    if field.get("type") == "number":
        low = field["min"] if _finite(field.get("min")) else None
        high = field["max"] if _finite(field.get("max")) else None
        while True:
            answer = _read(ask, f"number{skip}: ")
            if not answer:
                if not required:
                    return None
                continue
            value = _js_number(answer)
            if value is not None and (low is None or value >= low) and (high is None or value <= high):
                return value
            if low is not None and high is not None:
                out(f"Type a number from {_shown(low)} to {_shown(high)}.")
            elif low is not None or high is not None:
                out(f"Type a number, {_shown(low)} or more." if low is not None else
                    f"Type a number, {_shown(high)} or less.")
            else:
                out("Type a number.")
    while True:  # text, and each other type, as the text input of the web card
        if field.get("multiline") is True:
            rows: list[str] = []
            while (row := _read(ask, "... (a lone . ends): ")) != ".":
                rows.append(row)
            answer = "\n".join(rows).strip()
        else:
            answer = _read(ask, f"answer{skip}: ")
        if answer or not required:
            return answer or None


def composite_card(frame: dict, ask, st: Turn) -> list[dict] | None:
    """CompositeCard.tsx: each field in turn, with the checks of the web form before the one send."""
    card, question = frame.get("cardId"), frame.get("question")
    if not isinstance(question, dict) or not _ids(card, question.get("id")):
        return None
    if card in st.answered:
        return []
    fields = [f for f in question.get("fields") or [] if isinstance(f, dict) and _ids(f.get("id"))]
    if not fields or any(f.get("type") == "binary" and len(_choices(f.get("options"))) < 2 for f in fields):
        return None  # isValidCompositeCard in messages.ts: the web app does not show it either
    out(_r(question.get("ask")))
    while True:
        values = {f["id"]: value for f in fields if (value := _field_value(f, ask)) is not None}
        if values:  # the web app sends no empty form
            return [composite_response_frame(card, question["id"], values)]
        out("Fill in at least one field.")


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


_DRAFT_TEXT = ("objective", "target_segment", "monitoring_cadence", "estimated_cost")
_DRAFT_LISTS = ("execution_steps", "approval_gates", "risks", "required_integrations", "triggers")


def _item(value: object, between: str = "; ") -> str:
    """One redacted draft value: its name first, then each other field, so that nothing is left out silently."""
    if isinstance(value, str):
        return value
    if not isinstance(value, dict):
        return json.dumps(value, default=str)
    name = next((k for k in ("name", "title", "label", "description", "id") if _s(value.get(k))), None)
    parts = [value[name]] if name else []
    for key, item in value.items():
        if key != name and item not in (None, "", [], {}):
            parts.append(f"{key}: {item if isinstance(item, str) else json.dumps(item, default=str)}")
    return between.join(parts)


def _draft_lines(frame: dict, full: bool = False) -> list[str]:
    draft = redact_approval(frame["draft"])
    lines = [f"STRATEGY  {_r(draft.get('title'))}  ({_r(draft.get('type'))}, v{frame['version']})"]
    rest = {k: v for k, v in draft.items() if v and k not in ("title", "type")}
    for key in _DRAFT_TEXT:
        if key in rest:
            lines += _cut(f"{key}: ", _item(rest.pop(key)), None)
    for key in _DRAFT_LISTS:
        if isinstance(rest.get(key), list):
            lines.append(f"{key}:")
            for item in rest.pop(key):
                # in the full text each field has its own line: a redaction hides no other field
                lines += _cut("  - ", _item(item, "\n"), None) if full else _cut("  - ", _item(item), 200)
    if full:
        for key, value in rest.items():
            lines += _field(key, value, True)
    elif rest:
        lines.append(f"not shown: {', '.join(_r(str(key)) for key in rest)}")
    return lines


def _recurring(draft: dict) -> bool:
    """hasRecurringActivation in StrategyDraftCard.tsx: a cadence, or a trigger that is not manual."""
    triggers = draft.get("triggers")
    return bool(_s(draft.get("monitoring_cadence")).strip()) or any(
        isinstance(t, dict) and t.get("type") != "manual"
        for t in (triggers if isinstance(triggers, list) else [])
    )


def strategy_draft(frame: dict, ask, st: Turn) -> list[dict] | None:
    tid, sid, draft = frame.get("taskId"), frame.get("strategyId"), frame.get("draft")
    version = frame.get("version")
    if not _ids(tid, sid) or not isinstance(draft, dict) or type(version) is not int:
        return None
    if tid in st.answered or version < st.versions.get(sid, version):
        return []
    st.versions[sid] = version
    lines, whole = _draft_lines(frame), _draft_lines(frame, full=True)
    _print(lines)
    uncut = whole if whole != lines else None
    if _recurring(draft):
        later = dict.fromkeys(("l", "later", "n", "no"), "not_now")
        prompt, allowed = "[r]un now / [m]onitor / [l]ater (+note): ", {"r": "run_now", "m": "monitor", **later}
        mode, note = _decide(ask, prompt, allowed, uncut)
        approved = mode != "not_now"
    else:
        allowed = {**_YN, "l": "n", "later": "n"}
        choice, note = _decide(ask, "approve? [y]es / [n]o (+note): ", allowed, uncut)
        approved, mode = choice == "y", None
    # only here: the server ends the turn after it has closed the refused draft, as for the web app
    return [approval_response_frame(tid, approved, note or None, not approved, mode)]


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


def _grant_call(
    api, method: str, path: str, body: dict | None = None, query: dict | None = None, lost: list | None = None
):
    """One run-grants REST call; a failure prints one line and returns None, never raises.

    `lost` gets an entry when the server may have done the call all the same: no answer, or a 5xx.
    """
    try:
        return api(method, "/api/run-grants" + path, body, query=query)
    except AuthError:
        err("run grant: sign-in expired or revoked; run `coco login`")
    except ApiError as exc:
        err(f"run grant: {_clip(clean(str(exc)), 200)}")
        if lost is not None and (exc.status is None or exc.status >= 500):
            lost.append(exc)
    return None


def grants(api, conversation_id: str) -> dict | None:
    got = _grant_call(api, "GET", "", query={"conversationId": conversation_id})
    return got if isinstance(got, dict) else None


START_RUN = "Run approved. Start the run."  # RUN_APPROVED_TURN in useRunGrant.ts
_LIMITS = (("maxItems", "max items"), ("maxCalls", "max calls"), ("maxCredits", "max credits"))
_NUMBER = re.compile(r"[0-9]{1,9}(\.[0-9]{1,4})?")  # the server counts credits with 4 decimals


def run_active(listed: dict | None, gid: str) -> bool:
    active = (listed or {}).get("active")
    return isinstance(active, dict) and active.get("id") == gid and active.get("status") == "active"


def _decimal(value: object) -> Decimal | None:
    text = str(value)
    return Decimal(text) if not isinstance(value, bool) and _NUMBER.fullmatch(text) else None


def _plain(value: Decimal) -> str:
    """`1000000` or `1.6666`, never `1E+6`; rounded down, so that it is never above the limit."""
    return f"{value.quantize(Decimal('0.0001'), ROUND_DOWN).normalize():f}"


def _duration(seconds: int) -> str:
    """Exact, as on the web card: `1 h 30 min`."""
    parts = ((seconds // 3600, "h"), (seconds % 3600 // 60, "min"), (seconds % 60, "s"))
    return " ".join(f"{number} {unit}" for number, unit in parts if number)


def _limit_lines(grant: dict, caps: dict) -> list[str]:
    lines = []
    for key, label in _LIMITS:
        if grant.get(key) is not None:
            lines.append(f"  {label}: {_r(str(caps.get(key, grant[key])))}")
    seconds = _decimal(caps.get("expiresInSeconds", grant.get("durationSeconds")))
    if seconds:
        lines.append(f"  valid for: {_duration(int(seconds))} after you approve")
    return lines


def _lower_limits(grant: dict, ask, caps: dict) -> dict:
    """`lowered` in RunApprovalCard.tsx: only a changed value is sent, and none above the server's value."""
    out("Type a lower value, or press Enter to keep the value. You can only lower these limits.")
    caps = dict(caps)
    for key, label in (*_LIMITS, ("durationSeconds", "valid for, in minutes")):
        top = _decimal(grant.get(key))
        if not top:
            continue
        minutes, credits = key == "durationSeconds", key == "maxCredits"
        name, scale = ("expiresInSeconds", 60) if minutes else (key, 1)
        while typed := _read(ask, f"{label} [{_plain(Decimal(caps.get(name, top)) / scale)}]: "):
            value = _decimal(typed) or Decimal(0)
            if minutes:
                value = (value * 60).to_integral_value(ROUND_HALF_UP)
            valid = value > 0 if credits else value >= scale and value == value.to_integral_value()
            if valid and value <= top:
                caps.pop(name, None)
                if value != top:
                    caps[name] = typed if credits else int(value)
                break
            low = "more than 0 and at most" if credits else "from 1 to"
            out(f"Type a number {low} {_plain(top / scale)}.")
    return caps


def run_approval_needed(frame: dict, ask, st: Turn, api=None, conversation_id=None) -> list[dict] | None:
    """Answered over REST: the frame never blocks the turn, so this sends no WebSocket frame.

    As in the web app, the frame is only a signal: the card shows what the server itself returns.
    """
    gid = frame.get("grantId")
    if api is None:
        return None
    if _ids(gid) and gid in st.answered:
        return []
    chat = frame.get("conversationId") if _ids(frame.get("conversationId")) else conversation_id
    listed = grants(api, chat) if _ids(chat) else None
    if _ids(gid) and run_active(listed, gid):
        return []  # a card that came again: this run is approved
    proposed = [g for g in (listed or {}).get("proposed") or [] if isinstance(g, dict) and _ids(g.get("id"))]
    found = [g for g in proposed if g["id"] == gid] if _ids(gid) else proposed
    if len(found) != 1 or not _ids(found[0].get("planDigest")):
        return None
    grant = found[0]
    gid = grant["id"]
    if gid in st.answered:
        return []
    out(f"RUN APPROVAL  {_r(grant.get('summary'))}")
    for action in grant.get("actions") or []:
        if isinstance(action, dict):
            out(f"  action: {_r(action.get('provider'))}.{_r(action.get('tool'))}")
    _print(_limit_lines(grant, {}))
    caps: dict = {}
    keys = {"a": "a", "approve": "a", "e": "e", "edit": "e", "d": "d", "deny": "d"}
    while True:
        choice, extra = _decide(ask, "[a]pprove / [e]dit limits / [d]eny: ", keys)
        if extra:
            out("This card sends no note. Type only the letter.")
        elif choice == "e":
            caps = _lower_limits(grant, ask, caps)
            _print(_limit_lines(grant, caps))
        else:
            break
    path = f"/{urllib.parse.quote(gid, safe='')}"
    if choice == "d":
        if _grant_call(api, "POST", path + "/deny") is not None:
            st.answered.add(gid)
            out("run denied")
        return []
    lost: list = []
    done = _grant_call(api, "POST", path + "/approve", {"planDigest": grant["planDigest"], **caps}, lost=lost)
    if done is None and not lost:
        return []  # refused: the reason is on the screen
    listed = grants(api, chat)  # as the web app: the state comes from a new read, else from the answer
    if listed is None and isinstance(done, dict):
        listed = {"active": done.get("grant")}
    if run_active(listed, gid):
        st.answered.add(gid)
        st.approved_run = (gid, chat)
        out("run approved")
    else:
        err("The run does not start: the server did not confirm the approval. /stop-run stops an active run.")
    return []


def stop_run(api, conversation_id: str | None) -> None:
    """`/stop-run`: stop the conversation's active run grant, if any."""
    if not _ids(conversation_id):
        err("no conversation yet")
        return
    listed = grants(api, conversation_id)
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
    "multi_select_card": multi_select_card,
    "composite_card": composite_card,
    "save_strategy": save_strategy,
    "strategy_draft": strategy_draft,
    "scrape_confirm": scrape_confirm,
    "run_approval_needed": run_approval_needed,
}

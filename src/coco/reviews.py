"""Answer belief and meta reviews in the terminal, over the REST routes of the web cards.

The answers and the words are those of BeliefReviewCard.tsx and MetaReviewCard.tsx. Only the owner of a
review can see or answer it; the server keeps the first answer and reports it to everyone who comes later.
"""

from __future__ import annotations

import json
import math
import urllib.parse
from dataclasses import dataclass

from coco import cards
from coco.authapi import AccessToken, ApiError, AuthError, InvalidGrant
from coco.output import err, redact_text

_LIMIT = 50  # the most that the server lists for one type
_EVIDENCE = 3  # evidence entries on the card, as in the web app; `v` shows all
_PATHS = {"belief_review": "/api/beliefs", "meta_review": "/api/meta"}
_NAMES = {"belief_review": "beliefs", "meta_review": "meta proposals"}
_COMMANDS = cards._REPL_COMMANDS | {"/quit", "/chats"}
_NO = {"r": "r", "reject": "r", "n": "r", "no": "r"}
_MORE = {"e": "e", "edit": "e", "s": "s", "skip": "s", "q": "q", "quit": "q"}
_YES = {
    "belief_review": {"c": "c", "confirm": "c", "y": "c", "yes": "c"},
    "meta_review": {"a": "a", "approve": "a", "y": "a", "yes": "a"},
}


@dataclass(frozen=True)
class Review:
    kind: str  # the type of the frame that carries it: belief_review or meta_review
    id: str
    proposal: dict

    @property
    def belief(self) -> bool:
        return self.kind == "belief_review"


def read(kind: str, proposal: object, review_id: object = None) -> Review | None:
    """A review that can be shown, by the rule of the web app; else None."""
    if not isinstance(proposal, dict):
        return None
    found = review_id or proposal.get("id")
    needed = ("statement", "beliefKey") if kind == "belief_review" else ("knobKey",)
    if not cards._ids(found, *(proposal.get(key) for key in needed)):
        return None
    return Review(kind, found, proposal)


def from_frame(frame: dict) -> Review | None:
    return read(frame["type"], frame.get("proposal"), frame.get("proposalId") or frame.get("cardId"))


def waiting(access: AccessToken, timeout: float) -> tuple[list[Review], list[str]]:
    """(the open reviews of this user, what could not be loaded)."""
    found: list[Review] = []
    failed: list[str] = []
    for kind, path in _PATHS.items():
        try:
            data = access.request("GET", path + "/pending", query={"limit": _LIMIT}, timeout=timeout)
            rows = data.get("proposals") if isinstance(data, dict) else None
            if not isinstance(rows, list):
                raise ApiError("invalid response")
        except InvalidGrant:
            raise
        except (ApiError, AuthError) as exc:
            failed.append(f"could not load the {_NAMES[kind]}: {exc}")
            continue
        found += [review for row in rows if (review := read(kind, row)) is not None]
    return found, failed


def count_line(found: list[Review]) -> str:
    """One line for the start of a chat; empty when no review waits."""
    if not found:
        return ""
    full = any(sum(r.kind == kind for r in found) >= _LIMIT for kind in _PATHS)
    many = "1 review waits" if len(found) == 1 else f"{len(found)}{'+' if full else ''} reviews wait"
    return f"{many} for your answer (/review)"


def answer_all(found: list[Review], ask, api, closed: set[str], gone: list) -> None:
    """Show one review after the other. `closed` gets the ids that need no answer any more.

    Runs on the prompt thread. `gone` is set when the user left with Ctrl-C: nothing is printed then.
    """
    for number, review in enumerate(found, 1):
        _answer(review, f"{number} of {len(found)}", _reader(ask), api, closed, gone)


def _reader(ask):
    """A command is never an answer, and never the new text of a belief."""

    def read_answer(prompt: str) -> str:
        line = ask(prompt)
        text = line.strip()
        if text.split(" ", 1)[0] in _COMMANDS:
            err(f"(reviews stopped; type {cards._clip(text, 40)} at the > prompt)")
            raise cards.Abort
        return line

    return read_answer


def _answer(review: Review, place: str, ask, api, closed: set[str], gone: list) -> None:
    edited: dict | None = None
    cards.out(f"{'BELIEF' if review.belief else 'META'} REVIEW  {place}")
    cards._print(_lines(review, edited))
    yes = "[c]onfirm" if review.belief else "[a]pprove"
    can_edit = review.belief or _scalar(review.proposal.get("proposedValue"))
    prompt = f"{yes} / [r]eject / {'[e]dit / ' if can_edit else ''}[s]kip / [q]uit reviews: "
    allowed = {**_YES[review.kind], **_NO, **_MORE}
    if not can_edit:
        allowed = {word: key for word, key in allowed.items() if key != "e"}
    while True:
        whole = _lines(review, edited, full=True)
        uncut = whole if whole != _lines(review, edited) else None
        choice, rest = cards._decide(ask, prompt, allowed, uncut)
        if rest:  # "c but only in May" is not a plain yes
            cards.out("answer with one word" + ("; use e to change the value" if can_edit else ""))
        elif choice == "q":
            raise cards.Abort
        elif choice == "s":
            cards.out("Skipped. It stays open.")
            return
        elif choice == "e":
            edited = _edit(review, edited, ask)
            cards._print(_proposed(review, edited, full=False))
        elif _save(review, choice, edited, api, closed, gone):
            return


def _save(review: Review, choice: str, edited: dict | None, api, closed: set[str], gone: list) -> bool:
    """Send one answer, once. False: the server refused this value, so the question comes again."""
    body: dict = {"resolution": "reject"}
    if choice != "r":
        body = {"resolution": "confirm" if review.belief else "approve"}
        if edited is not None:
            body["editedValue"] = edited
    path = f"{_PATHS[review.kind]}/{urllib.parse.quote(review.id, safe='')}/resolve"
    line, problem, again = "", "", False
    try:
        line = _result(review, choice, api("POST", path, body))
        closed.add(review.id)
    except InvalidGrant:
        raise
    except AuthError as exc:
        if exc.status != 403:
            if not gone:
                err("not saved: sign-in expired or revoked; run `coco login`")
            raise cards.Abort from None
        problem = "not saved: you may not answer this review"
    except ApiError as exc:
        if exc.status == 404:  # also what the server says about a review of another user
            closed.add(review.id)
            line = "No longer open: it was removed, or it is not yours."
        elif exc.status == 403:
            problem = f"not saved: you may not answer this review ({exc})"
        else:
            problem, again = f"not saved: {exc}", exc.status == 422
            if not again:  # after a timeout only the server knows if the answer arrived
                problem += "; if it is still open, /review shows it again"
    if gone:
        raise cards.Abort
    if problem:
        err(problem)
    else:
        cards.out(line)
    return not again


def _result(review: Review, choice: str, data: object) -> str:
    """The words of the web card. HTTP 200 also means: answered before, or not applied."""
    status = data.get("status") if isinstance(data, dict) else None
    if not isinstance(status, str) or not status:
        raise ApiError("invalid response")
    skipped = cards._r(data.get("applySkipped"))
    if status == "proposed":  # the server left it open
        raise ApiError(f"the server did not accept it ({skipped or 'no reason given'})")
    first = data.get("applied") is True if review.belief else data.get("idempotent") is not True
    if not first:
        return f"Already answered: {cards._r(status)}. Your answer changed nothing."
    if choice == "r":
        return "Rejected. Nothing changed." if review.belief else "Declined. Nothing changed."
    if review.belief:
        return "Confirmed."
    if data.get("applied") is not True:
        return f"Approved, but not applied ({skipped or 'no reason given'})."
    return "Applied."


def _edit(review: Review, edited: dict | None, ask) -> dict | None:
    """The new value for a later yes; an empty line keeps the value. It answers nothing by itself."""
    old = review.proposal.get("proposedValue")
    while True:
        text = cards._read(ask, f"new {'statement' if review.belief else 'value'} (Enter keeps it): ")
        if not text:
            return edited
        if review.belief:
            return None if text == review.proposal["statement"] else {"statement": text}
        if text == _shown(old):
            return None
        value = _number(text)
        if value is None and _number(_shown(old)) is not None:
            cards.out("type a number, for example 0.25")
            continue
        return {**(old if isinstance(old, dict) else {}), "value": text if value is None else value}


def _number(text: str) -> int | float | None:
    try:
        value = float(text)
    except ValueError:
        return None
    if not math.isfinite(value):
        return None
    return int(value) if value.is_integer() else value


def _scalar(value: object) -> bool:
    """The web field changes `value`. A proposal without it (an autonomy level) would ignore the change."""
    if isinstance(value, dict):
        value = value.get("value")
        return isinstance(value, (str, int, float))
    return True


def _shown(value: object) -> str:
    if isinstance(value, dict) and isinstance(value.get("value"), (str, int, float)):
        value = value["value"]
    if value is None:
        return "not set"
    return value if isinstance(value, str) else json.dumps(value, default=str)


def _lines(review: Review, edited: dict | None, full: bool = False) -> list[str]:
    """What Coco believes or proposes, the present value, and where it comes from."""
    safe = cards.redact_approval(review.proposal)
    if review.belief:
        lines = ["Confirm this learning? Coco found evidence for a belief it should remember before using it."]
        lines += cards._field("belief", safe["beliefKey"], full)
        lines += _proposed(review, edited, full)
        now, then = safe.get("currentValue"), safe.get("proposedValue")
        before = _confidence(now, "priorAlpha", "priorBeta") if now else "none, this belief is new"
        lines += cards._field("present confidence", before, full)
        lines += cards._field("confidence after a yes", _confidence(then, "alpha", "beta"), full)
        evidence = [_source(e) for e in safe.get("pendingEvidence") or [] if isinstance(e, dict)]
    else:
        knob = _words(safe["knobKey"])
        kind = cards._s(safe.get("strategyType"))
        title = cards._s(safe.get("title")) or (f"{kind}: {knob}" if kind else knob)
        lines = cards._field("setting", title, full)
        lines.insert(0, "Coco found enough evidence to tune this guardrail.")
        if title != safe["knobKey"]:
            lines += cards._field("key", safe["knobKey"], full)
        lines += cards._field("present value", _shown(safe.get("currentValue")), full)
        lines += _proposed(review, edited, full)
        evidence = _effects(safe)
    if cards._s(safe.get("rationale")):
        lines += cards._field("rationale", safe["rationale"], full)
    if evidence:
        hidden = 0 if full or not review.belief else len(evidence) - _EVIDENCE
        text = ", ".join(evidence[:_EVIDENCE] if hidden > 0 else evidence)
        lines += cards._field("evidence", text + (f", and {hidden} more" if hidden > 0 else ""), full)
    if cards._s(safe.get("proposedBy")):
        lines += cards._field("proposed by", safe["proposedBy"], full)
    return lines


def _proposed(review: Review, edited: dict | None, full: bool) -> list[str]:
    name = "statement" if review.belief else "proposed value"
    if edited is not None:
        name += " (yours)"
    if review.belief:
        return cards._field(name, (edited or review.proposal)["statement"], full)
    value = review.proposal.get("proposedValue") if edited is None else edited
    return cards._field(name, _shown(cards.redact_approval(value)), full)


def _confidence(value: object, alpha: str, beta: str) -> str:
    """The share that the server stores: alpha / (alpha + beta)."""
    pair = [_number(str(value.get(key))) for key in (alpha, beta)] if isinstance(value, dict) else [None]
    if None in pair or sum(pair) <= 0:
        return "unknown"
    return f"{math.floor(100 * pair[0] / sum(pair) + 0.5)}%"


def _words(name: object) -> str:
    """A server name in plain words. Redact first: without its underscores a token looks harmless."""
    return redact_text(cards._r(name)).replace("_", " ")


def _source(entry: dict) -> str:
    name = _words(entry.get("source_type")) or "evidence"
    weight = entry.get("weight")
    return f"{name} ({weight})" if isinstance(weight, (str, int, float)) else name


def _effects(proposal: dict) -> list[str]:
    summary = proposal.get("evidenceSummary")
    if isinstance(summary, str) and summary.strip():
        return [summary.strip()]
    if isinstance(summary, list):
        return [line.strip() for line in summary if isinstance(line, str) and line.strip()]
    effect = proposal.get("expectedEffect")
    if not isinstance(effect, dict):
        return []
    return [f"{_words(str(key))}: {_shown(value)}" for key, value in effect.items()]

"""Redacted terminal output. User-visible text goes through here."""

from __future__ import annotations

import json
import math
import os
import re
import sys
from collections.abc import Callable

from coco import crmcard, toolresult
from coco.markdown import Markdown

_COCO_TOKEN = re.compile(r"coco\.token\.\S+")
_CLI_TOKEN = re.compile(r"coco_cli_[A-Za-z0-9_-]+")
_JWT = re.compile(r"eyJ[\w-]+\.[\w-]+\.[\w-]*")
_AUTHORIZATION = re.compile(r"(?i)(Authorization:\s*)[^\n]*")
_SESSION_JSON = re.compile(r'("session_token"\s*:\s*")[^"]*"')
_SESSION_EQ = re.compile(r"(session_token=)\S+")
# a field of _AUTHORIZATION or _SESSION_JSON whose value can still come after the line break
_OPEN_FIELD = re.compile(r'(?:(?i:Authorization):\s*|"session_token"\s*:\s*(?:"[^"]*)?)\Z')


def redact_text(text: str) -> str:
    redacted = _COCO_TOKEN.sub("***", text)
    redacted = _CLI_TOKEN.sub("***", redacted)
    redacted = _JWT.sub("***", redacted)
    redacted = _AUTHORIZATION.sub(r"\1***", redacted)
    redacted = _SESSION_JSON.sub(r'\1***"', redacted)
    return _SESSION_EQ.sub(r"\1***", redacted)


_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_KEY = re.compile(r"(?i)(?:api[_-]?key|authorization|bearer|cookie|password|secret|session|token|verifier)")
_COUNTABLE = re.compile(r"(?i)session|token")  # also part of harmless names: sessionCostCredits, input_tokens
_WORDS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+")
_AMOUNT = frozenset(  # a number is shown only when its key says that it counts something
    {"tokens", "sessions", "cost", "costs", "price", "credit", "credits", "budget", "limit", "max", "min",
     "count", "total", "usage", "used", "remaining", "per", "percent", "ttl", "timeout", "duration",
     "seconds", "minutes", "hours", "days"}
)
_KEY_EXACT = re.compile(r"(?i)^(?:auth(?:orization)?[_-]?)?code$")  # bare code only: a substring hit eats statusCode
_VALUE = re.compile(
    r"(?i)\b(api[_-]?key|access[_-]?token|refresh[_-]?token|password|secret|session[_-]?token"
    r"|token)\b[\"']?\s*[:=]\s*[\"']?[^\"',\s}]+"
)
_HEADER = re.compile(
    r"(?i)\b((?:proxy-)?authorization|cookie|set-cookie"
    r"|[a-z0-9-]*(?:api[-_]?key|token|secret)[a-z0-9-]*)\s*:\s*[^\r\n]+"
)
_SECRET_ASSIGN = re.compile(
    r"(?i)\b(code[_-]?verifier|refresh[_-]?token)\b[\"']?(\s*[:=]\s*)[\"']?[^\"',;\s}]+"
)
_CODE_ASSIGN = re.compile(  # exact keys only: the lookbehind keeps statusCode / exit_code / country_code
    r"(?i)((?<![\w-])(?:auth(?:orization)?[_-]?)?code[\\\"']*\s*[:=]\s*[\\\"']*)[^&#\s\\\"'}]+"
)
_COOKIE = re.compile(
    r"(?i)\b(cookie|session(?:id|[_-]?token)?|sid|csrf(?:[_-]?token)?|xsrf(?:[_-]?token)?)\b"
    r"\s*=\s*[\"']?[^'\";,\s}]+"
)


def clean(text: str) -> str:
    """Drop terminal control chars (ESC, CSI, BEL, ...) from server text; keep newline and tab."""
    return _CONTROL.sub("", text)


def _harmless(key: str, value) -> bool:
    """A flag, count or price under a "session"/"token" key; any other number may be a credential."""
    if not isinstance(value, (bool, int, float)) or _KEY.search(_COUNTABLE.sub(" ", key)):
        return False
    return isinstance(value, bool) or any(word.lower() in _AMOUNT for word in _WORDS.findall(key))


def _secret(key: str, value) -> bool:
    return bool(_KEY_EXACT.match(key) or (_KEY.search(key) and not _harmless(key, value)))


def redact_approval(value):
    """Mirror the web approval card: sensitive keys and key=value text become [redacted]."""
    if isinstance(value, dict):
        return {
            key: "[redacted]" if _secret(str(key), item) else redact_approval(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact_approval(item) for item in value]
    if isinstance(value, str):
        if value.lstrip()[:1] in ("{", "["):
            try:
                return json.dumps(redact_approval(json.loads(value)), indent=2)
            except ValueError:
                pass
        text = _HEADER.sub(lambda m: f"{m.group(1)}: [redacted]", value)
        text = _VALUE.sub(lambda m: f"{m.group(1)}=[redacted]", text)
        text = _SECRET_ASSIGN.sub(lambda m: f"{m.group(1)}=[redacted]", text)
        text = _CLI_TOKEN.sub("[redacted]", text)
        text = _CODE_ASSIGN.sub(lambda m: f"{m.group(1)}[redacted]", text)
        return _COOKIE.sub(lambda m: f"{m.group(1)}=[redacted]", text)
    return value


_MAX_KEY = 256
_SECRET_KEYS = frozenset(
    {"apikey", "token", "accesstoken", "refreshtoken", "sessiontoken", "secret",
     "clientsecret", "password", "authorization", "codeverifier", "bearer"}
)


def redact_obj(value):
    """Mask secret-named keys and token-shaped strings, recursively, before serializing."""
    if isinstance(value, dict):
        result: dict = {}
        for key, item in value.items():
            if isinstance(key, str):
                secret = key.replace("_", "").replace("-", "").lower() in _SECRET_KEYS
                shown = "***" if len(key) > _MAX_KEY else redact_text(key)
                item = "***" if secret else redact_obj(item)
                while shown in result:  # masked keys must not overwrite siblings
                    shown += "'"
                result[shown] = item
            else:
                result[key] = redact_obj(item)
        return result
    if isinstance(value, list):
        return [redact_obj(item) for item in value]
    if isinstance(value, str):
        return redact_text(value)
    return value


class Lines:
    """Streamed plain text, cleaned and redacted per finished line: a secret split over two chunks is still found."""

    def __init__(self) -> None:
        self._part = ""  # text after the last line break, not shown yet

    def feed(self, text: str, end: str = "") -> str:
        """The finished lines; with `end`, also the open line and `end`."""
        text, self._part = self._part + text, ""
        if not end:
            head, brk, self._part = text.rpartition("\n")
            text = head + brk
            if field := _OPEN_FIELD.search(text):  # its value is not here yet: keep its lines too
                cut = text.rfind("\n", 0, field.start()) + 1
                text, self._part = text[:cut], text[cut:] + self._part
        return clean(redact_text(text)) + end

    def flush(self) -> str:
        """The open line, with no line break."""
        part, self._part = self._part, ""
        return clean(redact_text(part))


_midline = False  # streamed text left the cursor mid-line
_answer: Markdown | None = None  # the answer that is formatted now; its unfinished line is not shown yet
_plain = Lines()  # the answer when it is not formatted (a pipe, NO_COLOR, a dumb terminal)
before_output: Callable[[], None] | None = None  # `coco ask`: shows the open line of its answer


def _break_line() -> None:
    """Start the next line when streamed text left the cursor mid-line (never a blank line)."""
    global _midline
    if _answer is not None:  # other output comes in the answer: show what waits first, keep an open code block
        rest = _answer.flush()
        if rest:
            sys.stdout.write(rest + "\n")
            sys.stdout.flush()
    if before_output is not None:
        before_output()
    rest = _plain.flush()  # other output comes in a plain answer: show its open line first
    if rest:
        sys.stdout.write(rest + "\n")
        sys.stdout.flush()
        _midline = False
    if _midline:
        _midline = False
        sys.stdout.write("\n")
        sys.stdout.flush()


def out(text: str, end: str = "\n", *, redacted: bool = False) -> None:
    global _midline
    if text:
        _break_line() if end else None
    stream = sys.stdout
    shown = clean(text if redacted else redact_text(text))
    stream.write(shown)
    stream.write(end)
    stream.flush()
    if end:
        _midline = False
    elif shown:
        _midline = not shown.endswith("\n")


def styled() -> bool:
    """Format the answer: stdout is a terminal, NO_COLOR is not set and TERM is not dumb."""
    return sys.stdout.isatty() and not os.environ.get("NO_COLOR") and os.environ.get("TERM") != "dumb"


def answer(text: str, end: str = "\n") -> None:
    """Coco's answer on stdout. On a terminal its markdown is formatted per finished line; else plain, per line."""
    global _answer, _midline
    if _answer is None:
        if not styled():
            if text and end:
                _break_line()
            shown = _plain.feed(text, end)
            sys.stdout.write(shown)
            sys.stdout.flush()
            if shown:
                _midline = not shown.endswith("\n")
            return
        _break_line()
        _answer = Markdown(lambda: columns(), lambda line: clean(redact_text(line)))
    shown = _answer.feed(text)
    if end:
        shown += _answer.finish() + end
        _answer = None
    sys.stdout.write(shown)
    sys.stdout.flush()
    _midline = False


def end_answer() -> None:
    """Show the rest of an answer that did not end, before the next turn; the next answer starts afresh."""
    global _answer
    _break_line()
    _answer = None


def err(text: str) -> None:
    _break_line()
    stream = sys.stderr
    stream.write(clean(redact_text(text)) + "\n")
    stream.flush()


def columns() -> int:
    """The width of the terminal; 0 when stdout is not a terminal."""
    try:
        return os.get_terminal_size(sys.stdout.fileno()).columns
    except (OSError, ValueError):
        return 0


def _text(value) -> str:
    return value if isinstance(value, str) and value else ""


def _safe(value) -> str:
    """Server free text for one line: redacted like the approval card, then flattened."""
    return " ".join(redact_approval(_text(value)).split())


def _num(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _size(value) -> str:
    if not _num(value) or value < 0:
        return ""
    if value < 1024:
        return f"{value} B"
    if value < 1024 * 1024:
        return f"{value / 1024:.1f} KB"
    return f"{value / (1024 * 1024):.1f} MB"


def balance(value: float) -> str:
    return f"Available credits: {value:,}"


def _result_line(tool: str, result: object, names: dict[str, str]) -> str:
    label, text = toolresult.read(result)
    data = toolresult.data(text) if label == "ok" else text
    done = crmcard.finished(tool, data, names)
    if done is not None:
        return _cut(f"{done[0]} {_safe(done[1])}".strip())
    if isinstance(data, str):
        first = _safe(data.strip().split("\n")[0])
    else:
        first = " ".join(toolresult.words(redact_approval(data)).split())
    return f"{label} {tool}: {_cut(first)}" if first else f"{label} {tool}"


def _cut(line: str) -> str:
    return line if len(line) <= 120 else line[:117] + "..."


def describe(
    frame: dict, web_url: str = "", command: str = "", names: dict[str, str] | None = None
) -> str | None:
    """One short readable line for an activity frame; None when the frame lacks its key fields.

    `command` is what saves the file of an `artifact_ready` frame. `names`: see crmcard.names.
    """
    kind = frame.get("type")
    get = frame.get
    if kind == "tool_start" and _text(get("toolName")):
        line = f"> {get('toolName')}"
        return f"{line}: {_safe(get('description'))}" if _safe(get("description")) else line
    if kind == "tool_progress" and _text(get("toolName")) and _safe(get("line")):
        return f"  {get('toolName')}: {_safe(get('line'))}"
    if kind == "tool_result" and _text(get("toolName")):
        return _result_line(get("toolName"), get("result"), names or {})
    if kind == "assistant_status" and _safe(get("content")):
        line = _safe(get("content"))
        return f"{line} (resets {_safe(get('resetsAt'))})" if _safe(get("resetsAt")) else line
    if kind == "credit_estimate" and _num(get("estimatedCredits")):
        line = f"~{get('estimatedCredits')} credits"
        return f"{line}: {_safe(get('description'))}" if _safe(get("description")) else line
    if kind == "balance_update" and _num(get("balance")):
        return balance(get("balance"))
    file = get("file")
    if kind == "artifact_ready" and isinstance(file, dict) and _safe(file.get("displayName")):
        meta = ", ".join(x for x in (_safe(file.get("kind")), _size(file.get("sizeBytes"))) if x)
        line = f"File ready: {_safe(file['displayName'])}" + (f" ({meta})" if meta else "")
        line += f" - save it: {command}" if command else ""
        return f"{line} - open in web: {web_url}" if web_url else line
    if kind == "onboarding_progress" and _num(get("phase")):
        line = f"Onboarding step {get('phase')}"
        done, total, pct = get("questionsAnswered"), get("totalQuestions"), get("percentComplete")
        if _num(done) and _num(total):
            line += f": {done}/{total}"
        return f"{line} ({pct}%)" if _num(pct) else line
    if kind == "onboarding_complete" and _safe(get("tier")):
        credits = get("creditBalance")
        line = f"Onboarding complete: {_safe(get('tier'))}"
        return f"{line}, {credits:,} credits" if _num(credits) else line
    if kind == "crm_write_decision" and get("state") in ("approved", "denied"):
        return f"CRM write {get('state')}"
    if kind == "activity_event" and _safe(get("title")):
        return f"{_safe(get('title'))}: {_safe(get('description'))}" if _safe(get("description")) else _safe(get("title"))
    return None


def notice(kind: str, line: str | None = None) -> None:
    _break_line()
    stream = sys.stderr
    label = clean(redact_text(line if line is not None else f"[{kind}]"))
    if stream.isatty():
        label = f"\x1b[2m{label}\x1b[0m"
    stream.write(label + "\n")
    stream.flush()

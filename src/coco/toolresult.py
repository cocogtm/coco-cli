"""What a tool result says: the rules of the web app (stepOutcome.ts), and the reason in words."""

from __future__ import annotations

import json
import re

_UNCLEAR = ("unclear", "the result is not readable")
_NO_REASON = "no reason given"
_MAX_CELL = 60  # characters of one value in a result line
_REFUSALS = {  # the stable codes of the approval gates; the text after them is written for the model
    "approval_denied": "not approved, so it did not run",
    "denied_by_user": "not approved, so it did not run",
    "approval_timed_out": "no answer in time, so it did not run",
    "approval_unavailable": "the approval card was not answered, so it did not run",
    "approval_required": "it needs an approval, so it did not run",
}
_REASONS = ("error", "message", "reason", "note", "result", "errorClass", "error_class")
_DECODER = json.JSONDecoder()
_BROKEN = object()
# clayLinks.ts: the wrapper that marks a result as data
_WRAPPER = re.compile(
    r'<untrusted_tool_result source="[^"\n]*">\n[^\n]*\n'
    r"(?:Detected untrusted-content threats: [^\n]*\n)?\n"
    r"(.*?)(?:\n</untrusted_tool_result>)?",
    re.DOTALL,
)
# reconnectIntegration.ts
_REAUTH = re.compile(r'oauth_reauthorization_required|reauthorization_required\\?"\s*:\s*true')
_PROVIDER = re.compile(r'(provider_(?:display_)?name)\\?"\s*:\s*\\?"([^"\\]+)')
_CRASH = re.compile(r"Error executing tool [^\n:]*:\s*")


def expired(result: object) -> tuple[str, str] | None:
    """(name, display name) of a tool that needs a new sign-in, each "" when missing; server text."""
    result = json.dumps(result) if isinstance(result, dict) else result
    if not isinstance(result, str) or not _REAUTH.search(result):
        return None
    found = dict(reversed(_PROVIDER.findall(result)))  # the first one of each counts
    return found.get("provider_name", ""), found.get("provider_display_name", "")


def read(result: object) -> tuple[str, str]:
    """(label, text) of one tool result; the text is server text and not redacted yet."""
    if isinstance(result, dict):
        result = json.dumps(result)
    if not isinstance(result, str):
        return _UNCLEAR
    text = _unwrap(result).strip()
    reconnect = expired(result)
    if reconnect is not None:
        return "failed", f"{reconnect[1] or reconnect[0]} connection expired".strip()
    if text.startswith("Not run"):
        return "not run", text.removeprefix("Not run:").strip() or _NO_REASON
    if text.startswith(("Error executing tool", "[Tool execution")):
        return "failed", _CRASH.sub("", text, count=1) or _NO_REASON
    data = _parse(text)
    for _ in range(3):  # MCP handlers wrap the provider's own answer as {"result": "<text>"}
        if data is _BROKEN:
            return _UNCLEAR
        if not isinstance(data, dict):
            break
        if data.get("queued_for_approval") is True:
            return "waiting", "needs your approval"
        if data.get("denied") is True or data.get("not_run") is True:
            return "not run", _reason(data)
        if (
            any(_truthy(data.get(key)) for key in ("error", "errorClass", "error_class"))
            or data.get("success") is False
            or data.get("ok") is False
            or data.get("isError") is True
        ):
            return "failed", _reason(data)
        data = _parse(data.get("result"))
    return "ok", text


def data(text: str) -> object:
    """What an "ok" text holds: the JSON inside the {"result": ...} wrappers, else text. Not redacted yet."""
    value = _json(text)
    for _ in range(3):
        if not isinstance(value, dict) or value.get("result") is None:
            break
        value = _json(value["result"])
    return _filled(value)


def _filled(value: object) -> object:
    """Without the empty fields: the redaction would show `next_page_token: null` as a hidden secret."""
    if not isinstance(value, dict):
        return value
    return {key: _filled(item) for key, item in value.items() if item is not None}


def words(value: object) -> str:
    """One line for an answer in JSON (redacted), never the JSON itself: `name: Acme, deals: 3` (the length)."""
    for _ in range(3):  # {"deal": {...}}: the name of the one object says nothing more than the tool name
        inner = _json(next(iter(value.values()))) if isinstance(value, dict) and len(value) == 1 else None
        if not isinstance(inner, dict):
            break
        value = inner
    if isinstance(value, list):
        return f"{len(value)} item{'' if len(value) == 1 else 's'}"
    if not isinstance(value, dict):
        return value if isinstance(value, str) else json.dumps(value)
    cells = []
    for key in sorted(value, key=lambda key: key == "id"):  # the id last: it says the least
        item = _json(value[key])
        if isinstance(item, list):
            cells.append(f"{key}: {len(item)}")
        elif isinstance(item, str) and item.strip():
            item = " ".join(item.split())
            cells.append(f"{key}: {item if len(item) <= _MAX_CELL else item[: _MAX_CELL - 3] + '...'}")
        elif isinstance(item, (bool, int, float)):
            cells.append(f"{key}: {json.dumps(item)}")
    return ", ".join(cells)


def _json(value: object) -> object:
    """The object or the list that a text holds; the text itself when it is not JSON."""
    if not isinstance(value, str) or value.lstrip()[:1] not in ("{", "["):
        return value
    if value.lstrip()[0] == "{":
        found = _parse(value)
        return value if found is _BROKEN else found
    try:
        return json.loads(value)  # the whole text: "[1] see below" is not a list
    except (ValueError, RecursionError):
        return value


def _unwrap(result: str) -> str:
    match = _WRAPPER.fullmatch(result)
    if match is None:
        return result
    return match[1].replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")


def _parse(value: object) -> object:
    """The JSON object in a result (text may follow it), None for plain text, or _BROKEN."""
    if isinstance(value, str) and value.lstrip().startswith("{"):
        try:
            return _DECODER.raw_decode(value.lstrip())[0]
        except (ValueError, RecursionError):
            return _BROKEN
    return value if isinstance(value, dict) else None


def _truthy(value: object) -> bool:
    return isinstance(value, (dict, list)) or bool(value)  # as in JavaScript: {} and [] count


def _reason(data: dict) -> str:
    error = _words(data.get("error"))
    for code, plain in _REFUSALS.items():
        if code in error:
            return plain
    found = [text for text in (_words(data.get(key)) for key in _REASONS) if text]
    sentences = [text for text in found if " " in text]  # a sentence says more than a code
    reason = (sentences or found or [_NO_REASON])[0]
    return reason.removeprefix("Not run:").strip() or _NO_REASON


def _words(value: object) -> str:
    if isinstance(value, dict):
        value = next((value[k] for k in ("message", "detail", "code") if isinstance(value.get(k), str)), "")
    return value.strip() if isinstance(value, str) else ""

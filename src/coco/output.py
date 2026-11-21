"""Redacted terminal output. User-visible text goes through here."""

from __future__ import annotations

import json
import re
import sys
import unicodedata
import urllib.parse

_COCO_TOKEN = re.compile(r"coco\.token\.\S+")
_CLI_TOKEN = re.compile(r"coco_cli_[A-Za-z0-9_-]+")
_JWT = re.compile(r"eyJ[\w-]+\.[\w-]+\.[\w-]*")
_AUTHORIZATION = re.compile(r"(?i)(Authorization:\s*)[^\n]*")
_SESSION_JSON = re.compile(r'("session_token"\s*:\s*")[^"]*"')
_SESSION_EQ = re.compile(r"(session_token=)\S+")


def redact_text(text: str) -> str:
    redacted = _COCO_TOKEN.sub("***", text)
    redacted = _CLI_TOKEN.sub("***", redacted)
    redacted = _JWT.sub("***", redacted)
    redacted = _AUTHORIZATION.sub(r"\1***", redacted)
    redacted = _SESSION_JSON.sub(r'\1***"', redacted)
    return _SESSION_EQ.sub(r"\1***", redacted)


_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_KEY = re.compile(r"(?i)(?:api[_-]?key|authorization|bearer|cookie|password|secret|session|token|verifier)")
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


def _credential_name(name: object) -> bool:
    return isinstance(name, str) and bool(_KEY.search(name) or _KEY_EXACT.match(name))


_JSON_LINE = re.compile(r"^(\s*[\w-]+:\s*)([{\[].*)$", re.MULTILINE)  # `Body: {...}`: a label before serialized JSON


def _redact_json_line(m: re.Match) -> str:
    try:
        return m.group(1) + json.dumps(redact_approval(json.loads(m.group(2))))
    except ValueError:
        return m.group(0)


def redact_approval(value):
    """Mirror the web approval card: sensitive keys and key=value text become [redacted]."""
    if isinstance(value, dict):
        named = any(_credential_name(value.get(field)) for field in ("name", "key", "field"))  # a form entry
        return {
            key: "[redacted]"
            if _credential_name(str(key)) or (named and key in ("value", "body", "content"))
            else redact_approval(item)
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
        text = _JSON_LINE.sub(_redact_json_line, value)
        text = _HEADER.sub(lambda m: f"{m.group(1)}: [redacted]", text)
        text = _VALUE.sub(lambda m: f"{m.group(1)}=[redacted]", text)
        text = _SECRET_ASSIGN.sub(lambda m: f"{m.group(1)}=[redacted]", text)
        text = _CLI_TOKEN.sub("[redacted]", text)
        text = _CODE_ASSIGN.sub(lambda m: f"{m.group(1)}[redacted]", text)
        return _guard_lines(_COOKIE.sub(lambda m: f"{m.group(1)}=[redacted]", text))
    return value


_GUARD_KEY = re.compile(  # left boundary keeps statuscode / exit_code / country_code / zipcode
    r"(?<![a-z0-9_])(?:code|auth_code|authorization_code|code_verifier|codeverifier|verifier"
    r"|api[_-]?key|access[_-]?token|refresh[_-]?token|session[_-]?token|client[_-]?secret"
    r"|token|secret|password|authorization|cookie|bearer)[\"']*\s*+[=:]\s*+"
)
_GUARD_OPEN = re.compile(r"[\"']?$")  # the key's value starts on the next line
_UNICODE_ESCAPE = re.compile(r"(?<!\\)\\+u([0-9a-fA-F]{4})")  # anchored at a run start: linear
_GUARD_MARK = "[redacted: line contains a credential field]"


def _guard_view(line: str) -> str | None:
    """The line as a decoder would read it (inspection only); None when decoding never settles."""

    def strip(text: str) -> str:
        return "".join(c for c in text if unicodedata.category(c) not in ("Cc", "Cf"))

    view = _UNICODE_ESCAPE.sub(lambda m: chr(int(m.group(1), 16)), strip(line))
    for _ in range(8):
        decoded = urllib.parse.unquote_plus(view)
        if decoded == view:
            return unicodedata.normalize("NFKC", strip(view).replace("\\", "")).casefold()
        view = decoded
    return None


_PART_NAME = re.compile(r"content-disposition[^\n]*?\bname\s*=\s*[\"']?([^\"';\s]+)", re.IGNORECASE)
_PART_HEADER = re.compile(r"[a-z-]+:", re.IGNORECASE)


def _secret_part(view: str) -> bool:
    """A multipart part header naming a credential field: its body is the secret."""
    m = _PART_NAME.search(view)
    return m is not None and (_credential_name(m.group(1)) or _GUARD_KEY.search(m.group(1) + "=") is not None)


def _guard_lines(text: str) -> str:
    """Fail closed: a line still showing a credential key after the targeted redactors is dropped whole,
    and so is the next line when the key's value continues there. A backslash-newline continuation is
    joined first, and a multipart part named for a credential loses its body."""
    physical = text.split("\n")
    lines = []
    carry = False
    part = None  # None | "head" (in a secret part's headers) | "body"
    i = 0
    while i < len(physical):
        group = [physical[i]]
        while group[-1].rstrip("\r").endswith("\\") and i + len(group) < len(physical):
            group.append(physical[i + len(group)])
        i += len(group)
        line = "".join(g.rstrip("\r") if k < len(group) - 1 else g for k, g in enumerate(group))
        view = _guard_view(line)
        hit = None if view is None else list(_GUARD_KEY.finditer(view))
        in_part = part == "body" and line.strip() and not line.startswith("--")
        if part == "head" and not line.strip():
            part = "body"
        elif part == "head" and not _PART_HEADER.match(line):
            part, in_part = "body", True
        elif part and line.startswith("--"):
            part = None
        if view is not None and _secret_part(view):
            part = "head"
        if view is None or hit or in_part or (carry and line.strip()):
            mark = line[: len(line) - len(line.lstrip())] + _GUARD_MARK
            carry = view is None or any(_GUARD_OPEN.match(view[h.end():]) for h in hit or ())
            lines.append(mark)
        else:
            if line.strip():
                carry = False
            lines.extend(group)
    return "\n".join(lines)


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


def out(text: str, end: str = "\n", *, redacted: bool = False) -> None:
    stream = sys.stdout
    stream.write(clean(text if redacted else redact_text(text)))
    stream.write(end)
    stream.flush()


def err(text: str) -> None:
    stream = sys.stderr
    stream.write(clean(redact_text(text)) + "\n")
    stream.flush()


def notice(kind: str) -> None:
    stream = sys.stderr
    label = clean(redact_text(f"[{kind}]"))
    if stream.isatty():
        label = f"\x1b[2m{label}\x1b[0m"
    stream.write(label + "\n")
    stream.flush()

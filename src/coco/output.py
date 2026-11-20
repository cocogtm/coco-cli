"""Redacted terminal output. User-visible text goes through here."""

from __future__ import annotations

import json
import re
import sys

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
_URL_CODE = re.compile(r"(?i)([?&]code)=[^&\s\"']+")
_COOKIE = re.compile(
    r"(?i)\b(cookie|session(?:id|[_-]?token)?|sid|csrf(?:[_-]?token)?|xsrf(?:[_-]?token)?)\b"
    r"\s*=\s*[\"']?[^'\";,\s}]+"
)


def clean(text: str) -> str:
    """Drop terminal control chars (ESC, CSI, BEL, ...) from server text; keep newline and tab."""
    return _CONTROL.sub("", text)


def redact_approval(value):
    """Mirror the web approval card: sensitive keys and key=value text become [redacted]."""
    if isinstance(value, dict):
        return {
            key: "[redacted]" if _KEY.search(str(key)) else redact_approval(item)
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
        text = _URL_CODE.sub(lambda m: f"{m.group(1)}=[redacted]", text)
        return _COOKIE.sub(lambda m: f"{m.group(1)}=[redacted]", text)
    return value


def out(text: str, end: str = "\n") -> None:
    stream = sys.stdout
    stream.write(clean(redact_text(text)))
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

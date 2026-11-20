"""Redacted terminal output. User-visible text goes through here."""

from __future__ import annotations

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


def out(text: str, end: str = "\n") -> None:
    stream = sys.stdout
    stream.write(redact_text(text))
    stream.write(end)
    stream.flush()


def err(text: str) -> None:
    stream = sys.stderr
    stream.write(redact_text(text) + "\n")
    stream.flush()


def notice(kind: str) -> None:
    stream = sys.stderr
    label = redact_text(f"[{kind}]")
    if stream.isatty():
        label = f"\x1b[2m{label}\x1b[0m"
    stream.write(label + "\n")
    stream.flush()

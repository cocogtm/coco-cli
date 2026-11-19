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
    stream.write(text if redacted else redact_text(text))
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

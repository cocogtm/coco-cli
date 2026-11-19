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

_SECRET_PARTS = (
    "authorization",
    "access_token",
    "api_key",
    "id_token",
    "jwt",
    "password",
    "refresh_token",
    "secret",
    "session_token",
    "token",
)
_COUNTERS = frozenset(
    {
        "input_tokens",
        "output_tokens",
        "total_tokens",
        "prompt_tokens",
        "completion_tokens",
        "cache_creation_input_tokens",
        "cache_read_input_tokens",
        "max_tokens",
    }
)


def redact_text(text: str) -> str:
    redacted = _COCO_TOKEN.sub("***", text)
    redacted = _CLI_TOKEN.sub("***", redacted)
    redacted = _JWT.sub("***", redacted)
    redacted = _AUTHORIZATION.sub(r"\1***", redacted)
    redacted = _SESSION_JSON.sub(r'\1***"', redacted)
    return _SESSION_EQ.sub(r"\1***", redacted)


def redact_secrets(value):
    if isinstance(value, dict):
        redacted = {}
        for key, item in value.items():
            if isinstance(key, str) and _secret_key(key) and not _keep_counter(key, item):
                redacted[key] = "***"
            else:
                redacted[key] = redact_secrets(item)
        return redacted
    if isinstance(value, list):
        return [redact_secrets(item) for item in value]
    return value


def _secret_key(key: str) -> bool:
    folded = key.casefold()
    return any(part in folded for part in _SECRET_PARTS)


def _keep_counter(key: str, item: object) -> bool:
    return key.casefold() in _COUNTERS and type(item) is int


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

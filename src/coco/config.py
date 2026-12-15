"""App origin and process exit codes."""

from __future__ import annotations

import os
from enum import IntEnum
from urllib.parse import urlsplit

DEFAULT_APP = "https://app.joinco.co"
_LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_APP_URL = "app URL must use https (http is allowed only for localhost)"


class ConfigError(Exception):
    """User-safe configuration failure."""


class Exit(IntEnum):
    OK = 0
    BACKEND = 1
    AUTH = 2
    TIMEOUT = 3
    PROTOCOL = 4
    CONFIG = 5
    STOPPED = 6  # `coco ask`: the answer stopped before its end (Ctrl-C gives 130)
    REFUSED = 7  # `coco ask`: a card was refused, or it needs a person
    USAGE = 64  # a wrong option or argument (argparse uses 2, which is AUTH here)


def normalize_app(value: str) -> str:
    text = value.strip().rstrip("/")
    if text == "":
        return DEFAULT_APP
    try:
        parsed = urlsplit(text)
        host = parsed.hostname
    except ValueError:
        raise ConfigError(_APP_URL) from None
    if parsed.scheme == "https" or (
        parsed.scheme == "http" and host in _LOCAL_HOSTS
    ):
        return text
    raise ConfigError(_APP_URL)


def resolve_app(flag: str | None) -> str:
    if flag is not None:
        chosen = flag
    else:
        chosen = os.environ.get("COCO_APP_URL")
        if chosen is None:
            chosen = DEFAULT_APP
    return normalize_app(chosen)

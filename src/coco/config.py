"""App origin and process exit codes."""

from __future__ import annotations

import os
from enum import IntEnum

DEFAULT_APP = "https://app.joinco.co"


class Exit(IntEnum):
    OK = 0
    BACKEND = 1
    AUTH = 2
    TIMEOUT = 3
    PROTOCOL = 4
    CONFIG = 5


def normalize_app(value: str) -> str:
    text = value.strip().rstrip("/")
    return text or DEFAULT_APP


def resolve_app(flag: str | None) -> str:
    if flag is not None:
        chosen = flag
    else:
        chosen = os.environ.get("COCO_APP_URL")
        if chosen is None:
            chosen = DEFAULT_APP
    return normalize_app(chosen)

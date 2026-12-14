"""Open a same-origin app page."""

from __future__ import annotations

import contextlib
import re
import webbrowser

from coco.config import Exit
from coco.output import err, out

_NAMES = (
    "coco",
    "chats",
    "tasks",
    "runs",
    "dashboard",
    "assets",
    "insights",
    "strategies",
    "skills",
    "integrations",
    "account",
    "marketplace",
    "members",
    "relationships",
    "notifications",
)
PAGES = ", ".join(_NAMES)
ALIASES = {name: f"/{name}" for name in _NAMES}
_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")


def resolve(page: str) -> str:
    if (
        page == ""
        or any(ord(char) < 32 or ord(char) == 127 for char in page)
        or "\\" in page
        or "://" in page
        or _SCHEME.match(page) is not None
    ):
        raise ValueError("invalid page")
    if page in ALIASES:
        return ALIASES[page]
    if not page.startswith("/") or page.startswith("//"):
        raise ValueError("invalid page")
    return page


def open_page(app: str, page: str, opener=webbrowser.open) -> int:
    try:
        path = resolve(page)
    except ValueError:
        err(f"unknown page '{page}'; use one of: {PAGES}; or a path such as /strategies/<id>")
        return Exit.CONFIG
    url = f"{app}{path}"
    out(url)
    with contextlib.suppress(webbrowser.Error, OSError):
        opener(url)
    return Exit.OK

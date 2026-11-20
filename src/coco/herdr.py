"""Optional herdr pane status. No-op unless HERDR_ENV=1 and the pane id is safe."""

from __future__ import annotations

import os
import re
import subprocess

_PANE_ID = re.compile(r"^[A-Za-z0-9][\w:.@-]*$")
_STATES = frozenset({"idle", "working", "blocked"})


def _pane_id() -> str | None:
    if os.environ.get("HERDR_ENV") != "1":
        return None
    pane_id = os.environ.get("HERDR_PANE_ID")
    if not isinstance(pane_id, str) or _PANE_ID.fullmatch(pane_id) is None:
        return None
    return pane_id


def _run(argv: list[str]) -> None:
    try:
        subprocess.run(argv, timeout=1, check=False, capture_output=True)
    except Exception:  # noqa: BLE001
        return


def report(state: str) -> None:
    pane_id = _pane_id()
    if pane_id is None or state not in _STATES:
        return
    _run(
        [
            "herdr",
            "pane",
            "report-agent",
            "--source",
            "coco-cli",
            "--agent",
            "coco",
            "--state",
            state,
            pane_id,
        ]
    )


def release() -> None:
    pane_id = _pane_id()
    if pane_id is None:
        return
    _run(
        [
            "herdr",
            "pane",
            "release-agent",
            "--source",
            "coco-cli",
            "--agent",
            "coco",
            pane_id,
        ]
    )

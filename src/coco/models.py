"""The models for a chat, with the groups, the order and the words of the web app (ModelPicker.tsx)."""

from __future__ import annotations

import re
from dataclasses import dataclass

from coco.authapi import AccessToken, ApiError
from coco.output import _num, _safe

_OWN_ACCOUNT = re.compile(r"(?:codex|openai|anthropic):.")  # isByokModelId
_EU, _PERSONAL = "eu", "your account"
DEFAULT = "default"  # `/model default`: back to no choice
NONE = "No model is chosen: Coco uses the model saved with this chat, or your default."
# The server refuses these before the turn starts, so the message did not reach Coco.
REFUSED = frozenset(
    {"model_not_allowed", "model_unavailable", "byok_credential_missing", "byok_credential_suppressed"}
)
UNCHECKED = "model_selection_unavailable"  # the same, but only for now: the model can be good


@dataclass(frozen=True)
class Model:
    id: str
    label: str
    badges: tuple[str, ...]
    locked: bool
    reason: str
    turns: float | None


def lookup(access: AccessToken, timeout: float) -> list[Model]:
    data = access.request("GET", "/api/models", timeout=timeout)
    rows = data.get("models") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise ApiError("invalid response")
    return [_model(row) for row in rows if isinstance(row, dict) and isinstance(row.get("id"), str)]


def _model(row: dict) -> Model:
    badges, turns = row.get("badges"), row.get("estTurnsRemaining")
    return Model(
        id=row["id"],
        label=_safe(row.get("label")) or _safe(row["id"]),
        badges=tuple(b for b in badges if isinstance(b, str)) if isinstance(badges, list) else (),
        locked=bool(row.get("locked")),
        reason=_safe(row.get("lockReason")) or "not available now",
        turns=turns if _num(turns) else None,
    )


def _groups(models: list[Model]) -> list[tuple[str, list[Model]]]:
    """groupModelsForPicker and sortModelsForPicker; without own accounts there is one group with no title."""
    own = [m for m in models if _OWN_ACCOUNT.match(m.id)]
    own.sort(key=lambda m: (m.locked, _PERSONAL not in m.badges, m.id.partition(":")[2], m.id))
    coco = [m for m in models if not _OWN_ACCOUNT.match(m.id)]
    coco.sort(key=lambda m: (m.locked, -(-1 if m.turns is None else m.turns)))
    return [("Your accounts" if own else "", own), ("Coco models" if own else "", coco)]


def lines(models: list[Model], active: Model | None) -> list[str]:
    """The list as the web app shows it; `*` marks the active model."""
    shown = []
    for title, group in _groups(models):
        shown += [title] if title and group else []
        for m in group:
            mark = "*" if active is not None and m.id == active.id else " "
            first = m.badges[0] if m.badges and m.badges[0] != _EU else ""
            badges = "".join(f" [{b}]" for b in (_safe(first), "EU" if _EU in m.badges else "") if b)
            state = f"locked: {m.reason}" if m.locked else _runway(m.turns)
            shown.append(f"{mark} {m.label} ({_safe(m.id)}){badges} - {state}")
    return shown


def _runway(turns: float | None) -> str:
    if turns is None:
        return "Runway unavailable"
    return "About 1 turn left" if turns == 1 else f"About {turns:,} turns left"


def named(models: list[Model], name: str) -> list[Model]:
    """The models that a typed id or shown name means, in any letter case. An id wins."""
    wanted = _plain(name)
    return [m for m in models if _plain(m.id) == wanted] or [m for m in models if _plain(m.label) == wanted]


def _plain(text: str) -> str:
    return " ".join(text.split()).casefold()

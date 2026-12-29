"""Copy a shared or listed asset into the workspace, at most once: `coco shares accept`, `coco marketplace install`.

The server needs an Idempotency-Key and gives the first copy back for a key that it knows. The key is made from the
user, the workspace and the source, so the same command makes no second copy, also after a timeout.
"""

from __future__ import annotations

import uuid

from coco import cards, resources
from coco.authapi import AccessToken, ApiError
from coco.commands import _jwt_payload
from coco.config import Exit
from coco.output import _safe, err, out

_SPACE = uuid.UUID("5b0f4a52-6a0e-4a7e-9a53-2c1f7f0c2389")
_WAIT = 60  # seconds: the server copies the asset before it answers
_CTA = {"connected": "connected", "connect": "not connected yet"}  # else "Soon", as ShareAccept.tsx


def request_id(access: AccessToken, source: str, again: bool) -> str:
    if again:
        return str(uuid.uuid4())
    claims = _jwt_payload(access.get()) or {}
    user, tenant = claims.get("sub"), claims.get("tenant_id")
    if not isinstance(user, str) or not isinstance(tenant, str):
        raise ApiError("no user and workspace in the login; run `coco login` again")
    return str(uuid.uuid5(_SPACE, f"{user}\n{tenant}\n{source}"))


def dependency_lines(rows: object) -> list[str]:
    """Which tools the asset needs, and if the user has them."""
    rows = [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []
    if not rows:
        return cards._field("tools", "nothing more to connect", True)
    lines = []
    for row in rows:
        name = _safe(row.get("provider_name")) or _safe(row.get("tool_name")) or "Integration"
        reason = _safe(row.get("reason"))
        lines += cards._field(
            "needs", f"{name} - {_CTA.get(row.get('cta'), 'not available yet')}" + (f" ({reason})" if reason else ""), True
        )
    return lines


def copy(access: AccessToken, path: str, source: str, args) -> int:
    """POST once. The question was asked before."""
    key = request_id(access, source, args.again)
    try:
        data = access.request("POST", path, timeout=_WAIT, headers={"Idempotency-Key": key})
        if not isinstance(data, dict) or not isinstance(data.get("new_asset_id"), str) or not data["new_asset_id"]:
            raise ApiError("invalid response")
    except ApiError as exc:
        if exc.status is not None and exc.status < 500:
            raise plan(access, exc) from None
        hint = ("Look for the copy in the web app before you run it with --again once more." if args.again
                else "Run the command again: it makes no second copy.")
        raise type(exc)(f"{exc}. The copy may exist all the same. {hint}") from None
    if args.json:
        shown = ("new_asset_id", "deep_link", "existing", "renamed", "would_stage_steps")
        resources.print_json({key: data.get(key) for key in shown})
        return Exit.OK
    if data.get("existing") is True:
        out(f"You have this copy already: {_link(access, data)}")
        err("Nothing was copied. For another copy, for example after you deleted the first one, add --again.")
        return Exit.OK
    out(f"copied to your workspace: {_link(access, data)}")
    for row in data["renamed"] if isinstance(data.get("renamed"), list) else []:
        if isinstance(row, dict) and _safe(row.get("from")) and _safe(row.get("to")):
            out(f"renamed: {_safe(row['from'])} is now {_safe(row['to'])}")
    waiting = data.get("would_stage_steps")
    if isinstance(waiting, list) and waiting:
        out(f"{len(waiting)} {'step waits' if len(waiting) == 1 else 'steps wait'} for a connection or a review.")
    return Exit.OK


def _link(access: AccessToken, data: dict) -> str:
    link = data.get("deep_link")
    if isinstance(link, str) and link.startswith("/") and not link.startswith("//"):
        return access.app + _safe(link)
    return _safe(data["new_asset_id"])


def plan(access: AccessToken, exc: ApiError) -> ApiError:
    """A plan limit also says where the plans are."""
    if exc.code != "entitlement_denied":
        return exc
    failed = ApiError(f"{exc}. See the plans: {access.app}/account?tab=billing")
    failed.status, failed.code = exc.status, exc.code
    return failed

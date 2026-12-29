"""Share links for strategies: the dialog in pages/StrategyDetail.tsx and the page pages/ShareAccept.tsx."""

from __future__ import annotations

import argparse
import re
from datetime import UTC, date, datetime
from urllib.parse import urlsplit

from coco import cards, install, resources, strategies
from coco.authapi import AccessToken, ApiError
from coco.config import Exit
from coco.output import _num, _safe, err, out

_PATH = "/api/shares"
_USES = 5  # what the web dialog proposes
_TOKEN = re.compile(r"[A-Za-z0-9_-]{16,200}")
_NOUNS = ("share link", "shares", "share links")
_GONE = (
    "This link does not work: it is wrong, revoked, ended, or used up. "
    "If you accepted it before, the copy is in your workspace."
)
_ONLY_DRAFTS = "Only a draft with steps can be shared. `coco strategies duplicate <id>` makes a draft of another strategy."


def _uses(text: str) -> int:
    if not text.isdecimal() or int(text) < 1:
        raise argparse.ArgumentTypeError("type a number from 1")
    return int(text)


def _day(text: str) -> date:
    try:
        day = date.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError("type a date, for example 2027-01-31") from None
    if day < datetime.now(UTC).date():
        raise argparse.ArgumentTypeError("this date is in the past")
    return day


def add_parsers(sub, group, read_parser, write_parser, strategy_help: str) -> None:
    shares = group(sub, "shares", "Create, list, revoke and accept share links.")
    read_parser(shares, "list", "List the share links that you made in this workspace, newest first.")
    create = write_parser(shares, "create", "Create a link that lets others copy a strategy draft.")
    create.add_argument("id", help=strategy_help)
    create.add_argument("--uses", type=_uses, default=_USES, help=f"how many copies it permits (default {_USES})")
    create.add_argument(
        "--expires", type=_day, metavar="DATE", help="last day of the link in UTC, for example 2027-01-31 (default: no end)"
    )
    write_parser(shares, "revoke", "End a share link. Copies that exist stay.").add_argument(
        "id", help="id of the link from `coco shares list`, or its first characters (at least 4)"
    )
    accept = write_parser(shares, "accept", "Show what a share link has, and copy it to your workspace after a question.")
    accept.add_argument("link", help="the link that you got, for example https://app.joinco.co/s/...")
    accept.add_argument("--again", action="store_true", help="make another copy when you have one already")


def run(app: str, args) -> int:
    return resources.guarded(app, lambda access: _COMMANDS[args.sub](access, args))


def _rows(access: AccessToken) -> list[dict]:
    data = access.request("GET", _PATH)
    if not isinstance(data, dict) or not isinstance(data.get("shares"), list):
        raise ApiError("invalid response")
    return [{**r, "title": _name(r)} for r in data["shares"] if isinstance(r, dict) and isinstance(r.get("id"), str)]


def _summary(data: dict) -> dict:
    return data["asset_summary"] if isinstance(data.get("asset_summary"), dict) else {}


def _name(data: dict) -> str:
    return _safe(_summary(data).get("name")) or "(no name)"


def _state(row: dict) -> str:
    """The server knows only active and revoked; a link that ended or is used up does not work either."""
    if row.get("status") != "active":
        return _safe(row.get("status")) or "unknown"
    if _ended(row.get("expires_at")):
        return "ended"
    used, most = row.get("uses_count"), row.get("max_uses")
    return "used up" if _num(used) and _num(most) and used >= most else "active"


def _ended(value: object) -> bool:
    try:
        end = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return False
    return (end if end.tzinfo else end.replace(tzinfo=UTC)) <= datetime.now(UTC)


def _count(row: dict) -> str:
    used, most = row.get("uses_count"), row.get("max_uses")
    return f"{used if _num(used) else '?'} of {most if _num(most) else 'any number of'} uses"


def _list(access: AccessToken, args) -> int:
    rows = _rows(access)
    if args.json:
        resources.print_json({"shares": [{k: v for k, v in row.items() if k != "title"} for row in rows]})
        return Exit.OK
    if not rows:
        resources._say_empty("no share links in this workspace")
    for row in rows:
        ends = f"ends: {strategies._when(row.get('expires_at'), 'no end time')}"
        out("\t".join((_safe(row["id"]), _state(row), _count(row), ends, _safe(row.get("asset_kind")) or "-", row["title"])))
    return Exit.OK


def _create(access: AccessToken, args) -> int:
    strategy = resources._find_strategy(access, args.id.strip())
    name = resources._named(strategy)
    ends = f"until {args.expires} (UTC)" if args.expires else "with no end date"
    many = "1 copy" if args.uses == 1 else f"{args.uses} copies"
    err(f"Each person with the link can copy this strategy to their own workspace: {many}, {ends}.")
    stopped = resources.confirm(f"create a share link for {name}? [y/N] ", args.yes)
    if stopped is not None:
        return stopped
    body = {
        "assetKind": "strategy", "assetId": strategy["id"], "maxUses": args.uses,
        "expiresAt": f"{args.expires}T23:59:59.000Z" if args.expires else None,
    }
    try:
        data = access.request("POST", _PATH, body)
    except ApiError as exc:
        if exc.status == 409 and "not shareable" in str(exc):
            raise ApiError(f"{name} cannot be shared. {_ONLY_DRAFTS}") from None
        raise install.plan(access, exc) from None
    link = data.get("link") if isinstance(data, dict) else None
    if not isinstance(link, str) or not link.startswith("/s/") or not _TOKEN.fullmatch(link[3:]):
        raise ApiError("invalid response; if `coco shares list` shows a new link, revoke it: its address is lost")
    link = access.app + link
    if args.json:
        resources.print_json({"link": link, "share": data.get("share")})
        return Exit.OK
    out(link)
    err("Copy the link now: the server does not show it again. To end it: coco shares revoke <id>.")
    return Exit.OK


def _revoke(access: AccessToken, args) -> int:
    ref = args.id.strip()
    resources._long_enough(ref, _NOUNS[0])
    row = resources._one_match(ref, _rows(access), _NOUNS, ("id", "asset_kind"))
    if row.get("status") == "revoked":
        raise ApiError(f"the link for '{row['title']}' is revoked already; nothing was changed")
    stopped = resources.confirm(
        f"revoke the share link for '{row['title']}' ({_count(row)})? It cannot be made active again. [y/N] ", args.yes
    )
    if stopped is not None:
        return stopped
    data = access.request("DELETE", f"{_PATH}/{resources._quote(row['id'])}")
    if not isinstance(data, dict) or data.get("ok") is not True:
        raise ApiError("invalid response")
    if args.json:
        resources.print_json({"id": row["id"], "status": "revoked"})
    else:
        out(f"revoked the share link for '{row['title']}'")
    return Exit.OK


def token(app: str, link: str) -> str:
    """The secret part of a link of this app, or of the bare code. A link of another server is never opened here."""
    text = link.strip()
    if "/" in text:
        try:
            url = urlsplit(text)
        except ValueError:
            raise ApiError("this is not a share link; it looks like " + app + "/s/...") from None
        if (url.scheme or url.netloc) and f"{url.scheme}://{url.netloc}".lower() != app.lower():
            raise ApiError(f"this link is not for {app}; for another server add --app <address>")
        head, _, text = url.path.rstrip("/").rpartition("/")
        text = text if head == "/s" else ""
    if not _TOKEN.fullmatch(text):
        raise ApiError("this is not a share link; it looks like " + app + "/s/...")
    return text


def _accept(access: AccessToken, args) -> int:
    code = token(access.app, args.link)
    try:
        preview = access.request("GET", f"{_PATH}/preview/{code}")
    except ApiError as exc:
        if exc.status == 404:
            raise ApiError(_GONE) from None
        raise install.plan(access, exc) from None
    share = preview.get("share") if isinstance(preview, dict) else None
    if not isinstance(share, dict) or not isinstance(share.get("id"), str):
        raise ApiError("invalid response")
    lines = _preview_lines(preview, share)
    if args.json:
        for line in lines:  # stdout has only the JSON of the result
            err(line)
    else:
        cards._print(lines)
    stopped = resources.confirm(f"copy '{_name(preview)}' to your workspace? [y/N] ", args.yes)
    if stopped is not None:
        return stopped
    try:
        return install.copy(access, f"{_PATH}/redeem/{code}", f"share {share['id']}", args)
    except ApiError as exc:
        if exc.status == 404:
            raise ApiError(_GONE) from None
        raise


def _preview_lines(preview: dict, share: dict) -> list[str]:
    kind = _safe(preview.get("kind")) or "asset"
    lines = [f"SHARED {kind.upper()}  {_name(preview)}"]
    lines += cards._field("from", _safe(preview.get("owner_display")) or "unknown", True)
    for label, key in (("type", "type"), ("category", "category")):
        if _safe(_summary(preview).get(key)):
            lines += cards._field(label, _safe(_summary(preview)[key]), True)
    lines += cards._field("source version", str(share.get("source_version") or "unknown"), True)
    lines += cards._field("copies until now", str(preview.get("clone_count", "unknown")), True)
    tree = preview.get("subtree_summary") if isinstance(preview.get("subtree_summary"), dict) else {}
    parts = [_safe(c.get("name")) for c in tree.get("children") or [] if isinstance(c, dict)]
    if parts:
        lines += cards._field("also has", ", ".join(parts), True)
    lines += install.dependency_lines(preview.get("dependencies"))
    waiting = preview.get("would_stage_steps")
    if isinstance(waiting, list) and waiting:
        noun = "step waits" if len(waiting) == 1 else "steps wait"
        lines.append(f"  {len(waiting)} {noun} for a connection or a review.")
    else:
        lines.append("  The copy is a private draft for your review.")
    return lines


_COMMANDS = {"list": _list, "create": _create, "revoke": _revoke, "accept": _accept}

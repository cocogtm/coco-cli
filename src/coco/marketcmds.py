"""`coco skills` and `coco marketplace`: pages/SkillDetail.tsx and pages/Marketplace.tsx. Publishing stays there."""

from __future__ import annotations

import argparse
import uuid

from coco import cards, install, resources, strategies
from coco.authapi import AccessToken, ApiError
from coco.config import Exit
from coco.output import _num, _safe, clean, err, out, redact_text

_LISTINGS = "/api/marketplace/listings"
_GONE = "this listing is not on the marketplace; see `coco marketplace search`"


def _listing(text: str) -> str:
    try:
        return str(uuid.UUID(text.strip()))
    except ValueError:
        raise argparse.ArgumentTypeError("type the full id from `coco marketplace search`") from None


def _limit(text: str) -> int:
    if not text.isdecimal() or not 1 <= int(text) <= 100:
        raise argparse.ArgumentTypeError("type a number from 1 to 100")
    return int(text)


def add_parsers(sub, group, read_parser, write_parser, version) -> None:
    skills = group(sub, "skills", "Show, personalize and restore the skills of Coco.")
    show = read_parser(skills, "show", "Show the text of a skill and your own values in it.")
    versions = read_parser(skills, "versions", "List the saved versions of a skill, newest first.")
    restore = write_parser(skills, "restore", "Put a saved version of your own skill back.")
    change = read_parser(skills, "set", "Set your own value for one field of a skill. Only you get this value.")
    for parser in (show, versions, restore, change):
        parser.add_argument("name", help="name of the skill, for example marketing or marketing.outbound-sequence")
    restore.add_argument("version", type=version, help="number of the version, from `coco skills versions`")
    change.add_argument("field", help="name of the field, from `coco skills show`")
    change.add_argument("value", help="the new value; put it in quotes when it has spaces")

    market = group(sub, "marketplace", "Search the marketplace and install skills and strategies.")
    search = read_parser(market, "search", "Search the listings; without a text, list them all.")
    search.add_argument("text", nargs="?", help="words to look for")
    search.add_argument("--kind", choices=("skill", "strategy"), help="only this kind")
    search.add_argument("--category", help="only this category")
    search.add_argument("--tag", help="only this tag")
    search.add_argument("--official", action="store_true", help="only the listings that Coco promotes")
    search.add_argument(
        "--sort", choices=("installs", "recent"), default="installs", help="most installs first (default), or newest first"
    )
    search.add_argument("--limit", type=_limit, default=20, help="how many to show, 1 to 100 (default 20)")
    search.add_argument("--cursor", help="show the next page: the text that the page before gave")
    detail = read_parser(market, "show", "Show one listing and the tools that it needs.")
    add = write_parser(market, "install", "Show a listing, and copy it to your workspace after a question.")
    for parser in (detail, add):
        parser.add_argument("id", type=_listing, help="id of the listing from `coco marketplace search`")
    add.add_argument("--again", action="store_true", help="make another copy when you have one already")


def run(app: str, args) -> int:
    return resources.guarded(app, lambda access: _COMMANDS[args.cmd, args.sub](access, args))


# --- skills --------------------------------------------------------------------------------


def _path(name: str) -> str:
    if name.strip() in ("", ".", ".."):
        raise ApiError("type the name of a skill")
    return "/api/skills/" + resources._quote(name.strip())


def _skill(data: object) -> dict:
    if not isinstance(data, dict) or not isinstance(data.get("name"), str) or not isinstance(data.get("content"), str):
        raise ApiError("invalid response")
    return data


def _dicts(value: object) -> list[dict]:
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _fields(skill: dict) -> list[tuple[str, str, object, object, bool]]:
    """(target, name, own value, default, required) of each field that the user can set."""
    own = skill.get("personalization") if isinstance(skill.get("personalization"), dict) else {}
    found = [(f"knob:{f.get('name')}", f.get("name"), f.get("value"), f.get("default"), f.get("required") is True)
             for f in _dicts(own.get("fields"))]
    found += [(f"region:{r.get('id')}", r.get("id"), r.get("value"), r.get("default_prose"), False)
              for r in _dicts(own.get("custom_text"))]
    return [row for row in found if isinstance(row[1], str)]


def _skill_show(access: AccessToken, args) -> int:
    skill = _skill(access.request("GET", _path(args.name)))
    if args.json:
        resources.print_json(skill)
        return Exit.OK
    kind = "a skill of Coco" if skill.get("is_system") is True else "a skill of your workspace"
    out(f"{_safe(skill['name'])} - {kind}")
    out(clean(redact_text(skill["content"])))
    missing = {(u.get("kind"), u.get("marker")) for u in _dicts(skill.get("unresolved"))}
    fields = _fields(skill)
    lines = ["", "YOUR VALUES  change one with: coco skills set <name> <field> <value>"] if fields else []
    for target, name, value, default, required in fields:
        if isinstance(value, str):
            text = value
        elif tuple(target.split(":", 1)) in missing or (required and not default):
            text = "(not set; this skill needs it)"
        else:
            text = f"{default} (default)" if isinstance(default, str) and default.strip() else "(not set)"
        lines += cards._field(name, text, True)
    own = skill.get("personalization") if isinstance(skill.get("personalization"), dict) else {}
    profile = [row for row in _dicts(own.get("from_profile")) if isinstance(row.get("field"), str)]
    if profile:
        lines += ["", "FROM YOUR PROFILE"]
    for row in profile:
        lines += cards._field(row["field"], row["value"] if isinstance(row.get("value"), str) else "(not set)", True)
    cards._print(lines)
    return Exit.OK


def _versions(access: AccessToken, name: str) -> dict:
    try:
        data = access.request("GET", _path(name) + "/versions")
    except ApiError as exc:
        if exc.status == 404 and "versions not found" in str(exc):  # a skill that nobody changed
            return {"target": {"type": "skill", "name": name.strip()}, "versions": []}
        raise
    if not isinstance(data, dict) or not isinstance(data.get("versions"), list):
        raise ApiError("invalid response")
    return data


def _skill_versions(access: AccessToken, args) -> int:
    data = _versions(access, args.name)
    if args.json:
        resources.print_json(data)
        return Exit.OK
    rows = _dicts(data["versions"])
    if not rows:
        resources._say_empty("no saved versions; one is saved each time the skill changes")
    for row in rows:
        when = strategies._when(row.get("captured_at") or row.get("created_at"))
        out("\t".join((f"v{row.get('version')}", _safe(row.get("change_type")) or "-", _safe(row.get("author")) or "-", when)))
    return Exit.OK


def _skill_restore(access: AccessToken, args) -> int:
    skill = _skill(access.request("GET", _path(args.name)))
    name = _safe(skill["name"])
    if skill.get("can_restore_playbook") is not True:
        raise ApiError(f"you can restore only your own skills; '{name}' is not one")
    if args.version not in [row.get("version") for row in _dicts(_versions(access, skill["name"])["versions"])]:
        raise ApiError(f"'{name}' has no version {args.version}; see `coco skills versions {name}`")
    stopped = resources.confirm(
        f"put version {args.version} of '{name}' back? It replaces the text that Coco uses now. [y/N] ", args.yes
    )
    if stopped is not None:
        return stopped
    data = access.request("POST", f"{_path(skill['name'])}/versions/{args.version}/restore")
    if not isinstance(data, dict) or data.get("success") is not True:
        raise ApiError("invalid response")
    if args.json:
        resources.print_json(data)
        return Exit.OK
    out(f"restored version {args.version} of '{name}'")
    unused = data.get("orphaned_fills")
    if isinstance(unused, list) and unused:
        out(f"your values are kept; this version does not use {len(unused)} of them")
    return Exit.OK


def _skill_set(access: AccessToken, args) -> int:
    if not args.value.strip():  # as FillEditor.tsx: it would hide the default, and nothing brings that back
        raise ApiError("the value is empty; the server has no way to clear a field")
    skill = _skill(access.request("GET", _path(args.name)))
    name, fields = _safe(skill["name"]), _fields(skill)
    asked = args.field.strip()
    found = [row for row in fields if asked == row[0]] or [row for row in fields if asked.casefold() == row[1].casefold()]
    if len(found) != 1:
        if not fields:
            raise ApiError(f"'{name}' has no fields that you can set")
        if found:
            raise ApiError(f"'{name}' has more than one field '{asked}'; type one of: " + ", ".join(r[0] for r in found))
        raise ApiError(f"'{name}' has no field '{asked}'; its fields: " + ", ".join(_safe(row[1]) for row in fields))
    target, field, before = found[0][:3]
    data = _skill(access.request("PUT", _path(skill["name"]) + "/fills", {"target": target, "value": args.value}))
    now = next((row[2] for row in _fields(data) if row[0] == target), None)
    if now != args.value:
        raise ApiError(f"the server did not save the value; look at it with `coco skills show {name}`")
    if args.json:
        resources.print_json(data)
        return Exit.OK
    lines = [f"saved for '{name}'", *cards._field(field, now, True)]
    if isinstance(before, str) and before != now:
        lines += cards._field("before", before, True)
    cards._print(lines)
    return Exit.OK


# --- marketplace ---------------------------------------------------------------------------


def _installs(row: dict) -> str:
    count = row.get("installCount")
    return f"{count if _num(count) else '?'} {'install' if count == 1 else 'installs'}"


def _search(access: AccessToken, args) -> int:
    query = {
        "q": (args.text or "").strip() or None, "kind": args.kind, "category": args.category, "tag": args.tag,
        "sort": args.sort, "limit": args.limit, "cursor": args.cursor, "official": "true" if args.official else None,
    }
    data = access.request("GET", "/api/marketplace/discovery", query=query)
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise ApiError("invalid response")
    if args.json:
        resources.print_json(data)
        return Exit.OK
    rows = _dicts(data["items"])
    if not rows:
        resources._say_empty("no listing matches")
    for row in rows:
        mark = " (official)" if row.get("official") is True else ""
        cells = [_safe(row.get("id")), _safe(row.get("assetKind")), _installs(row), _safe(row.get("authorDisplay"))]
        out("\t".join([*(cell or "-" for cell in cells), (_safe(row.get("title")) or "(no title)") + mark]))
    if isinstance(data.get("nextCursor"), str) and data["nextCursor"]:
        total = f" of {data['total']}" if _num(data.get("total")) else ""
        err(f"{len(rows)}{total} listings shown. For the next page run the same command with --cursor "
            + _safe(data["nextCursor"]))
    return Exit.OK


def _detail(access: AccessToken, ident: str) -> dict:
    try:
        data = access.request("GET", f"{_LISTINGS}/{ident}")
    except ApiError as exc:
        if exc.status == 404:
            raise ApiError(_GONE) from None
        raise
    if not isinstance(data, dict) or data.get("id") != ident:
        raise ApiError("invalid response")
    return data


def _detail_lines(listing: dict) -> list[str]:
    kind = _safe(listing.get("assetKind")) or "listing"
    lines = [f"{kind.upper()}  {_title(listing)}"]
    lines += cards._field("by", _safe(listing.get("authorDisplay")) or "unknown", True)
    if listing.get("official") is True:
        lines += cards._field("official", "promoted by Coco", True)
    lines += cards._field("used", _installs(listing), True)
    tags = listing.get("tags") if isinstance(listing.get("tags"), list) else []
    for label, value in (
        ("category", listing.get("category")), ("tags", ", ".join(t for t in tags if isinstance(t, str))),
        ("summary", listing.get("summary")), ("description", listing.get("description")),
    ):
        if isinstance(value, str) and value.strip():
            lines += cards._field(label, value, True)
    return lines + install.dependency_lines(listing.get("dependencies"))


def _title(listing: dict) -> str:
    return _safe(listing.get("title")) or "(no title)"


def _market_show(access: AccessToken, args) -> int:
    listing = _detail(access, args.id)
    if args.json:
        resources.print_json(listing)
    else:
        cards._print(_detail_lines(listing))
    return Exit.OK


def _market_install(access: AccessToken, args) -> int:
    listing = _detail(access, args.id)
    for line in _detail_lines(listing) if args.json else ():
        err(line)  # stdout has only the JSON of the result
    if not args.json:
        cards._print(_detail_lines(listing))
    stopped = resources.confirm(f"install '{_title(listing)}' in your workspace? [y/N] ", args.yes)
    if stopped is not None:
        return stopped
    try:
        return install.copy(access, f"{_LISTINGS}/{args.id}/install", f"listing {args.id}", args)
    except ApiError as exc:
        if exc.status == 404:
            raise ApiError(_GONE) from None
        raise


_COMMANDS = {
    ("skills", "show"): _skill_show, ("skills", "versions"): _skill_versions,
    ("skills", "restore"): _skill_restore, ("skills", "set"): _skill_set,
    ("marketplace", "search"): _search, ("marketplace", "show"): _market_show,
    ("marketplace", "install"): _market_install,
}

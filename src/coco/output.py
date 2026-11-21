"""Redacted terminal output. User-visible text goes through here."""

from __future__ import annotations

import json
import re
import sys
import unicodedata
import urllib.parse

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


_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_KEY = re.compile(r"(?i)(?:api[_-]?key|authorization|bearer|cookie|password|secret|session|token|verifier)")
_KEY_EXACT = re.compile(r"(?i)^(?:(?:auth(?:orization)?|device)[_-]?)?code$")  # bare code only: a substring hit eats statusCode
_VALUE = re.compile(
    r"(?i)\b(api[_-]?key|access[_-]?token|refresh[_-]?token|password|secret|session[_-]?token"
    r"|token)\b[\"']?\s*[:=]\s*[\"']?[^\"',\s}]+"
)
_HEADER = re.compile(
    r"(?i)\b((?:proxy-)?authorization|cookie|set-cookie"
    r"|[a-z0-9-]*(?:api[-_]?key|token|secret)[a-z0-9-]*)\s*:\s*[^\r\n]+"
)
_SECRET_ASSIGN = re.compile(
    r"(?i)\b(code[_-]?verifier|refresh[_-]?token)\b[\"']?(\s*[:=]\s*)[\"']?[^\"',;\s}]+"
)
_CODE_ASSIGN = re.compile(  # exact keys only: the lookbehind keeps statusCode / exit_code / country_code
    r"(?i)((?<![\w-])(?:auth(?:orization)?[_-]?)?code[\\\"']*\s*[:=]\s*[\\\"']*)[^&#\s\\\"'}]+"
)
_COOKIE = re.compile(
    r"(?i)\b(cookie|session(?:id|[_-]?token)?|sid|csrf(?:[_-]?token)?|xsrf(?:[_-]?token)?)\b"
    r"\s*=\s*[\"']?[^'\";,\s}]+"
)


def clean(text: str) -> str:
    """Drop terminal control chars (ESC, CSI, BEL, ...) from server text; keep newline and tab."""
    return _CONTROL.sub("", text)


def _credential_name(name: object) -> bool:
    return isinstance(name, str) and bool(_KEY.search(name) or _KEY_EXACT.match(name))


_JSON_START = re.compile(r"[{\[]")
_JSON = json.JSONDecoder()
_MAX_BAD_JSON = 64  # a failed decode may scan to the end of the text: bound the retries, then fail closed
_PLAIN_NAME = re.compile(r"[\w.-]{1,64}")


def _redact_json(text: str) -> str:
    """Find JSON anywhere in the text (any label or none), decode it whole and mask credentials. A start
    that never decodes (truncated body) is cut to the end when the rest names a credential."""
    parts, pos, scan, bad, clean_tail = [], 0, 0, 0, False
    while (m := _JSON_START.search(text, scan)) is not None:
        start = m.start()
        try:
            value, end = _JSON.raw_decode(text, start)
        except (ValueError, RecursionError):
            if not clean_tail:  # a clean tail makes every later (shorter) tail clean: look once
                view = _guard_view(text[start:])
                if view is None or _GUARD_NAME.search(view):
                    parts.append(text[pos:start])
                    return "".join(parts) + _GUARD_MARK
                clean_tail = True
            bad += 1
            if bad > _MAX_BAD_JSON:
                return _GUARD_MARK
            scan = start + 1
            continue
        masked = redact_approval(value)
        if masked != value:
            shape = {"indent": 2} if "\n" in text[start:end] else {}  # a pretty-printed value stays line-per-field
            parts.append(text[pos:start] + json.dumps(masked, ensure_ascii=False, **shape))
            pos = end
        scan = end
    return "".join(parts) + text[pos:]


def redact_approval(value):
    """Mirror the web approval card: sensitive keys and key=value text become [redacted]."""
    if isinstance(value, dict):
        named = any(_credential_name(value.get(field)) for field in ("name", "key", "field"))  # a form entry
        return {
            key: "[redacted]"
            if _credential_name(str(key)) or (named and key in ("value", "body", "content"))
            else redact_approval(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        pair = (  # a [name, value] pair: the name's value follows it
            len(value) > 1 and isinstance(value[0], str) and _PLAIN_NAME.fullmatch(value[0]) and _credential_name(value[0])
        )
        return [value[0]] + ["[redacted]"] * (len(value) - 1) if pair else [redact_approval(item) for item in value]
    if isinstance(value, str):
        if value.lstrip()[:1] in ("{", "["):
            try:
                return json.dumps(redact_approval(json.loads(value)), indent=2)
            except ValueError:
                pass
        orig = _redact_json(value)
        text = _HEADER.sub(lambda m: f"{m.group(1)}: [redacted]" + _newlines(m), orig)
        text = _VALUE.sub(lambda m: f"{m.group(1)}=[redacted]" + _newlines(m), text)
        text = _SECRET_ASSIGN.sub(lambda m: f"{m.group(1)}=[redacted]" + _newlines(m), text)
        text = _CLI_TOKEN.sub("[redacted]", text)
        text = _CODE_ASSIGN.sub(lambda m: f"{m.group(1)}[redacted]", text)
        text = _COOKIE.sub(lambda m: f"{m.group(1)}=[redacted]" + _newlines(m), text)
        return _guard_lines(orig, text)
    return value


def _newlines(m: re.Match) -> str:
    """Keep the physical line count: the guard reads the original and the masked text side by side."""
    return "\n" * m.group(0).count("\n")


_GUARD_NAMES = (
    r"(?:code|device[_-]?code|auth_code|authorization_code|code_verifier|codeverifier|verifier"
    r"|api[_-]?key|access[_-]?token|refresh[_-]?token|session[_-]?token|client[_-]?secret"
    r"|token|secret|password|authorization|cookie|bearer)"
)
_GUARD_KEY = re.compile(rf"(?<![a-z0-9_]){_GUARD_NAMES}[\"']*\s*+[=:]\s*+")  # left boundary keeps statuscode / zipcode
_GUARD_NAME = re.compile(rf"(?<![a-z0-9_]){_GUARD_NAMES}(?![a-z0-9_])")  # a bare name, for truncated JSON
_GUARD_OPEN = re.compile(r"[\"']?$")  # the key's value starts on the next line
_UNICODE_ESCAPE = re.compile(r"(?<!\\)\\+u([0-9a-fA-F]{4})")  # anchored at a run start: linear
_GUARD_MARK = "[redacted: line contains a credential field]"


def _guard_view(line: str) -> str | None:
    """The line as a decoder would read it (inspection only); None when decoding never settles."""

    def strip(text: str) -> str:
        return "".join(c for c in text if unicodedata.category(c) not in ("Cc", "Cf"))

    view = _UNICODE_ESCAPE.sub(lambda m: chr(int(m.group(1), 16)), strip(line))
    for _ in range(8):
        decoded = urllib.parse.unquote_plus(view)
        if decoded == view:
            return unicodedata.normalize("NFKC", strip(view).replace("\\", "")).casefold()
        view = decoded
    return None


_PART_NAME = re.compile(r"content-disposition[^\n]*?\bname\s*=\s*[\"']?([^\"';\s]+)", re.IGNORECASE)
_PART_HEADER = re.compile(r"[a-z-]+:", re.IGNORECASE)
_PART_START = re.compile(r"\s*content-disposition\s*:", re.IGNORECASE)


def _secret_part(view: str) -> bool:
    """A multipart part header naming a credential field: its body is the secret."""
    m = _PART_NAME.search(view)
    return m is not None and (_credential_name(m.group(1)) or _GUARD_KEY.search(m.group(1) + "=") is not None)


def _groups(physical: list[str]) -> list[tuple[int, int]]:
    """[start, end) physical-line ranges: a backslash-newline continuation or a folded
    Content-Disposition header (continuation lines start with a blank) is one logical line."""
    spans, i = [], 0
    while i < len(physical):
        end, fold = i + 1, _PART_START.match(physical[i]) is not None
        while end < len(physical) and (
            physical[end - 1].rstrip("\r").endswith("\\") or (fold and physical[end][:1] in (" ", "\t"))
        ):
            end += 1
        spans.append((i, end))
        i = end
    return spans


def _join(group: list[str]) -> str:
    return "".join(g.rstrip("\r") if k < len(group) - 1 else g for k, g in enumerate(group))


def _guard_lines(original: str, text: str) -> str:
    """Fail closed: a logical line showing a credential key after the targeted redactors, or one that
    showed it BEFORE them (original), is dropped whole, and so is the next line when the key's value
    continues there. Every physical line and the joined logical line are inspected, in both texts.
    A multipart part named for a credential loses its body up to the declared boundary line."""
    before, physical = original.split("\n"), text.split("\n")
    if len(before) != len(physical):
        return _GUARD_MARK
    seen: dict[str, str | None] = {}  # unchanged lines and their joins repeat across the four views: normalise once

    def view_of(piece: str) -> str | None:
        if piece not in seen:
            seen[piece] = _guard_view(piece)
        return seen[piece]

    lines = []
    carry = False
    depth = 0  # open [ / { still to close after a credential key whose value is a multi-line block
    part = None  # None | "head" (in a secret part's headers) | "body"
    boundary = None  # the `--<boundary>` line that opened the first part
    for start, end in _groups(physical):
        group = physical[start:end]
        line = _join(group)
        views = [view_of(piece) for piece in (*before[start:end], _join(before[start:end]), *group, line)]
        hits = [h for v in views if v is not None for h in _GUARD_KEY.finditer(v)]
        view = views[-1]
        filled = any(g.strip() for g in (*before[start:end], *group))  # blank only if blank in both texts
        if boundary is None and start and _PART_START.match(line) and physical[start - 1].startswith("--"):
            boundary = physical[start - 1].rstrip("\r")
        is_boundary = boundary is not None and line.rstrip("\r") in (boundary, boundary + "--")
        in_part = part == "body" and filled and not is_boundary
        if part == "head" and not line.strip():
            part = "body"
        elif part == "head" and not _PART_HEADER.match(line):
            part, in_part = "body", True
        elif part and is_boundary:
            part = None
        if view is not None and _secret_part(view):
            part = "head"
        if None in views or hits or in_part or depth or (carry and filled):
            original = _join(before[start:end])  # the masking above may have eaten the opening bracket
            if filled and (depth or (carry and original.lstrip()[:1] in ("{", "["))):
                depth = max(0, depth + sum(map(original.count, "[{")) - sum(map(original.count, "]}")))
            mark = line[: len(line) - len(line.lstrip())] + _GUARD_MARK
            carry = None in views or any(
                _GUARD_OPEN.match(v[h.end():]) for v in views if v is not None for h in _GUARD_KEY.finditer(v)
            )
            lines.append(mark)
        else:
            if filled:
                carry = False
            lines.extend(group)
    return "\n".join(lines)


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
    stream.write(clean(text if redacted else redact_text(text)))
    stream.write(end)
    stream.flush()


def err(text: str) -> None:
    stream = sys.stderr
    stream.write(clean(redact_text(text)) + "\n")
    stream.flush()


def notice(kind: str) -> None:
    stream = sys.stderr
    label = clean(redact_text(f"[{kind}]"))
    if stream.isatty():
        label = f"\x1b[2m{label}\x1b[0m"
    stream.write(label + "\n")
    stream.flush()

"""Your own AI accounts: ChatGPT (Codex), an OpenAI key and an Anthropic key.

The routes, the states and the words are those of the web page Account > AI accounts:
PersonalAiAccounts.tsx and CodexDeviceCodeModal.tsx, on /api/tenants/{tenant}/llm/me (routes/tenant_llm.py).
The workspace accounts of the admins (/api/tenants/{tenant}/llm) stay in the web app.
The server answers an error only with a code; the CLI shows the sentence of the web page for it.
"""

from __future__ import annotations

import getpass
import re
import sys
import time
import urllib.parse
import warnings
import webbrowser
from dataclasses import dataclass
from datetime import datetime

from coco import resources
from coco.authapi import AccessToken, ApiError, WorkspaceLost, _post_json
from coco.commands import _jwt_payload
from coco.config import Exit
from coco.output import _safe, err, out


@dataclass(frozen=True)
class Provider:
    id: str  # of the server
    name: str  # of the CLI
    label: str
    vendor: str


PROVIDERS = (  # BYOK_PROVIDERS of the web app, in its order
    Provider("openai-codex", "chatgpt", "ChatGPT (Codex)", "OpenAI"),
    Provider("openai", "openai", "OpenAI API key", "OpenAI"),
    Provider("anthropic", "anthropic", "Anthropic API key", "Anthropic"),
)
NAMES = tuple(p.name for p in PROVIDERS)
KEY_NAMES = ("openai", "anthropic")  # the providers that PUT .../key accepts
_BY_NAME = {p.name: p for p in PROVIDERS}
CODEX = _BY_NAME["chatgpt"]

_ASK_ADMIN = "Ask your admin to allow personal accounts."
_NOT_ENABLED = "This provider is not enabled for your workspace."
_AGAIN = "Something went wrong. Please try again."
_REASONS = {  # mutationError of PersonalAiAccounts.tsx, and the codes of tenant_llm.py
    "byok_provider_not_allowed": _NOT_ENABLED,
    "byok_member_credentials_disabled": _ASK_ADMIN,
    "byok_role_not_allowed": "With your role in this workspace you cannot connect a personal AI account.",
    "tenant_access_denied": "Your login is for another workspace. Run `coco login` again.",
    "byok_auth_rate_limited": "Too many tries. Wait a minute and try again.",
    "device_flow_unavailable": "This code expired. Run `coco ai-accounts connect chatgpt` again.",
}
_NO_SIGN_IN = "Coco couldn’t reach ChatGPT sign-in. Try again."
_LOGIN = "Your login has no workspace. Run `coco login` again."

_WAIT = 15 * 60.0  # seconds; the server keeps a code at most as long
_MIN_INTERVAL, _MAX_BACKOFF = 1.0, 30.0  # seconds, as the web app
_MAX_KEY = 4096  # DirectKeyRequest
_CODE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{2,63}")
_LAST4 = re.compile(r"[\x21-\x7e]{1,8}")
_SIGINT = 130
_MODELS = "Type /model in a chat to choose a model of your account."

# Patched by the tests.
_open = webbrowser.open
_clock = time.monotonic
_pause = time.sleep


def run(app: str, args) -> int:
    return resources.guarded(app, lambda access: _COMMANDS[args.sub](access, args))


def _base(access: AccessToken) -> str:
    tenant = (_jwt_payload(access.get()) or {}).get("tenant_id")
    if not isinstance(tenant, str) or not tenant.strip():
        raise ApiError(_LOGIN)
    return f"/api/tenants/{urllib.parse.quote(tenant, safe='')}/llm/me"


def _reason(exc: ApiError, provider: Provider | None = None, default: str = "") -> str:
    """The sentence of the web page for a code of the server; else the text that authapi made."""
    if exc.code == "byok_key_invalid" and provider is not None:
        return f"That key was rejected by {provider.vendor}."
    if exc.code in _REASONS:
        return _REASONS[exc.code]
    if default and (exc.status is None or exc.status >= 500):
        return default
    return str(exc)


def _refused(exc: ApiError, provider: Provider | None = None, default: str = "") -> ApiError:
    failed = ApiError(_reason(exc, provider, default))
    failed.status, failed.code = exc.status, exc.code
    return failed


@dataclass(frozen=True)
class Account:
    provider: Provider
    state: str
    connected: bool
    last4: str


@dataclass(frozen=True)
class Status:
    members: bool  # the admin allows personal accounts
    allowed: tuple[str, ...]
    accounts: list[Account]


def _status(access: AccessToken) -> Status:
    try:
        data = access.request("GET", _base(access))
    except ApiError as exc:
        raise _refused(exc) from None
    if not isinstance(data, dict):
        raise ApiError("invalid response")
    allowed = data.get("allowedProviders")
    allowed = tuple(p for p in allowed if isinstance(p, str)) if isinstance(allowed, list) else ()
    personal = data.get("personal") if isinstance(data.get("personal"), dict) else {}
    members = data.get("allowMemberCredentials") is True
    accounts = []
    for provider in PROVIDERS:  # only those that the web page shows
        row = personal.get(provider.id)
        row = row if isinstance(row, dict) else None
        if provider.id not in allowed and row is None:
            continue
        last4 = _safe(row.get("keyLast4")) if row else ""
        accounts.append(Account(
            provider, _pill(row, members, provider.id in allowed), row is not None,
            last4 if _LAST4.fullmatch(last4) else "",
        ))
    return Status(members, allowed, accounts)


def _pill(row: dict | None, members: bool, allowed: bool) -> str:
    """personalPill of the web page."""
    if row is not None and not allowed:
        return "Not allowed for your workspace"
    if not members:
        return "Disabled by your admin"
    if row is None:
        return "Not connected"
    marker = row.get("marker") if isinstance(row.get("marker"), dict) else {}
    if marker.get("kind") == "auth_failed":
        return "Needs reconnect"
    if marker.get("kind") == "rate_limited":
        until = _until(marker.get("until"))
        return f"Rate limited · until {until}" if until else "Rate limited"
    return f"Connected · {_safe(row.get('label')) or 'connected'}"


def _until(value: object) -> str:
    """formatResetTime: HH:MM in the local time zone."""
    if not isinstance(value, str):
        return ""
    try:
        when = datetime.fromisoformat(value)
    except ValueError:
        return ""
    return when.astimezone().strftime("%H:%M") if when.tzinfo else ""


def _mask(last4: str) -> str:
    return f"•••• {last4}" if last4 else ""


def _check(status: Status, provider: Provider) -> None:
    """The web page shows no Connect and no Save then; the server would refuse the same."""
    if not status.members:
        raise ApiError(_ASK_ADMIN)
    if provider.id not in status.allowed:
        raise ApiError(_NOT_ENABLED)


# --- the commands --------------------------------------------------------------------------


def _list(access: AccessToken, args) -> int:
    status = _status(access)
    if args.json:
        rows = [
            {
                "name": a.provider.name, "provider": a.provider.id, "label": a.provider.label,
                "state": a.state, "connected": a.connected, **({"keyLast4": a.last4} if a.last4 else {}),
            }
            for a in status.accounts
        ]
        resources.print_json({"allowMemberCredentials": status.members, "accounts": rows})
        return Exit.OK
    if not status.members:
        err(_ASK_ADMIN)
    if not status.accounts:
        resources._say_empty("no AI account can be connected for your workspace")
    for a in status.accounts:
        out("\t".join((a.provider.name, a.provider.label, a.state, _mask(a.last4) or "-")))
    return Exit.OK


def _connect(access: AccessToken, args) -> int:
    _check(_status(access), CODEX)
    base = _base(access)
    try:
        started = access.request("POST", f"{base}/codex/device-start")
    except ApiError as exc:
        raise _refused(exc, CODEX, _NO_SIGN_IN) from None
    if not isinstance(started, dict):
        raise ApiError("invalid response")
    nonce, code, link = (started.get(k) for k in ("nonce", "userCode", "verificationUrl"))
    if not isinstance(nonce, str) or not nonce or not isinstance(code, str) or not _CODE.fullmatch(code):
        err("the server sent a sign-in code that the CLI cannot show")
        return Exit.PROTOCOL
    interval = started.get("interval")
    interval = interval if isinstance(interval, int) and not isinstance(interval, bool) else 5
    err(f"Connect {CODEX.label}")
    err("Open ChatGPT, sign in, and enter this code to let Coco use your account.")
    out(code, redacted=True)  # it matched _CODE: nothing to mask
    safe = safe_verification_url(link)
    if safe:
        out(f"Open ChatGPT sign-in: {safe}", redacted=True)
    else:
        err("The server sent no safe link to ChatGPT sign-in; nothing was opened.")
    try:
        if safe and resources._interactive():
            try:
                _open(safe)
            except (webbrowser.Error, OSError):
                pass  # the link is printed above
        err(f"Waiting for you to approve the sign-in, at most {_WAIT / 60:.0f} minutes. Ctrl-C stops the wait.")
        return _wait(access, f"{base}/codex/device-poll", nonce, max(_MIN_INTERVAL, float(interval)))
    except KeyboardInterrupt:
        err(f"stopped waiting. {CODEX.label} is not connected; run `coco ai-accounts connect chatgpt` again.")
        return _SIGINT


def safe_verification_url(value: object) -> str:
    """safeVerificationUrl of the web app: https on auth.openai.com, no user, no password, no port."""
    if not isinstance(value, str) or not value or any(ch.isspace() or not ch.isprintable() for ch in value):
        return ""
    try:
        url = urllib.parse.urlsplit(value)
        port = url.port
    except ValueError:
        return ""
    if url.scheme != "https" or url.hostname != "auth.openai.com" or url.username is not None:
        return ""
    if url.password is not None or port is not None or url.netloc != "auth.openai.com":
        return ""
    return value


def _wait(access: AccessToken, path: str, nonce: str, interval: float) -> int:
    """Poll as the web app: the interval after an answer, twice the last pause after a passing error."""
    deadline, delay = _clock() + _WAIT, interval
    while (left := deadline - _clock()) > 0:
        _pause(min(delay, left))
        try:
            result = access.request("POST", path, {"nonce": nonce})
        except WorkspaceLost:
            raise
        except ApiError as exc:
            if exc.status is not None and exc.status < 500:
                raise _refused(exc, CODEX, _NO_SIGN_IN) from None
            delay = min(delay * 2, _MAX_BACKOFF)
            continue
        if isinstance(result, dict) and result.get("status") == "connected":
            out(f"{CODEX.label} is connected. {_MODELS}")
            return Exit.OK
        delay = interval
    err(f"stopped waiting: the code expired. {CODEX.label} is not connected.")
    return Exit.TIMEOUT


def _set_key(access: AccessToken, args) -> int:
    provider = _BY_NAME[args.provider]
    terminal = resources._interactive()
    if not terminal and not args.stdin:
        err("The key is read only from a terminal, without echo. A script pipes it and adds --stdin.")
        return Exit.USAGE
    status = _status(access)
    _check(status, provider)
    old = next((a for a in status.accounts if a.provider is provider and a.connected), None)
    if old is not None:
        err(f"This replaces your {provider.label}" + (f" {_mask(old.last4)}." if old.last4 else "."))
    try:
        if terminal:
            with warnings.catch_warnings():  # as login: getpass would read the key with echo
                warnings.simplefilter("error", getpass.GetPassWarning)
                key = getpass.getpass(f"Paste your {provider.label} (it is not shown): ", stream=sys.stderr)
        else:
            key = sys.stdin.readline()
    except getpass.GetPassWarning:
        err("cannot read the key without echo; nothing was sent")
        return Exit.CONFIG
    except (KeyboardInterrupt, EOFError):
        err("stopped; nothing was sent")
        return _SIGINT
    key = key.strip()
    if not key or len(key) > _MAX_KEY:
        raise ApiError(f"the key is empty or longer than {_MAX_KEY} characters; nothing was sent")
    url = access.app.rstrip("/") + f"{_base(access)}/{provider.id}/key"
    try:  # once: AccessToken.request would send it again after a 401
        _post_json(url, {"key": key}, access.get(), method="PUT", allow_list=True, resource=True)
    except ApiError as exc:
        raise _refused(exc, provider, _AGAIN) from None
    out(f"{provider.label} is connected. {_MODELS}")
    return Exit.OK


def _remove(access: AccessToken, args) -> int:
    provider = _BY_NAME[args.provider]
    if not any(a.provider is provider and a.connected for a in _status(access).accounts):
        raise ApiError(f"{provider.label} is not connected")
    prompt = f"Disconnect your personal {provider.label}? Coco will stop using this account. [y/N] "
    stopped = resources.confirm(prompt, args.yes)
    if stopped is not None:
        return stopped
    try:
        access.request("DELETE", f"{_base(access)}/{provider.id}")
    except ApiError as exc:
        failed = _refused(exc, provider, _AGAIN)
        try:  # the delete can be saved before the server fails to stop the sessions (the web page reloads)
            still = any(a.provider is provider and a.connected for a in _status(access).accounts)
        except ApiError:
            still = True
        if still:
            raise failed from None
        err(f"warning: the server reported an error after the disconnect: {failed}")
    if args.json:
        resources.print_json({"name": provider.name, "provider": provider.id, "status": "disconnected"})
    else:
        out(f"disconnected {provider.label}")
    return Exit.OK


_COMMANDS = {"list": _list, "connect": _connect, "set-key": _set_key, "remove": _remove}

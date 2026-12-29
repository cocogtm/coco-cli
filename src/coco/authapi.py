"""CLI auth HTTP calls. Error text never includes tokens or request bodies."""

from __future__ import annotations

import base64
import http.client
import json
import math
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

from coco import creds
from coco.config import ConfigError
from coco.output import _safe, err, redact_text


class AuthError(Exception):
    def __init__(self, status: int = 401) -> None:
        super().__init__("authentication failed")
        self.status = status


class InvalidGrant(AuthError):
    """Refresh token is dead (revoked, expired or idle): re-login, never retry."""


class ApiError(Exception):
    status: int | None = None  # the HTTP status of a failed resource request
    code: str | None = None  # the machine code in the answer; the text need not contain it


class ApiTimeout(ApiError):
    pass


class WorkspaceLost(ApiError):
    """The chosen workspace is gone. The request did not run: it was meant for that workspace."""


_NOT_SENT = "This request was not sent. Repeat it to work in your login workspace."


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)

_MASK_WINDOW = 2000
_MAX_LINES = 5  # errors shown of one 422
_SENTENCES = {
    403: "you are not allowed to do this",
    404: "this does not exist, or you have no access to it",
    409: "this is not possible in the current state",
    422: "the server refused a value, but its reason is not readable",
}
_PLAN = "your plan does not include this"
_LOGIN_REFUSED = "the login service refused the request"
_FIELD = re.compile(r"[A-Za-z_][\w-]{0,63}")
_SHOULD = re.compile(r"^[A-Z]\w*(?: \w+)? should ")
_CODE = re.compile(r"[a-z][a-z0-9_]{0,63}")
_ACCESS_TOKEN = re.compile(r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]*")


def is_access_token(token: object) -> bool:
    """JWT shape check shared by REST bearer and WebSocket subprotocol use."""
    return isinstance(token, str) and _ACCESS_TOKEN.fullmatch(token) is not None


def _visible_message(message: str | None) -> str:
    if not isinstance(message, str):
        return ""
    stripped = "".join(ch for ch in message if unicodedata.category(ch) != "Cc")
    if len(stripped) > _MASK_WINDOW:
        return ""  # oversized server text is never shown; masking it is unbounded and lossy
    return redact_text(stripped)[:200]


def _has_text(message: str | None) -> bool:
    return isinstance(message, str) and any(
        unicodedata.category(ch) != "Cc" and not ch.isspace() for ch in message
    )


def _validation_lines(items: list) -> list[str]:
    """`field: reason` for each error of a FastAPI 422. The rejected `input` is never shown."""
    lines: dict[str, None] = {}  # ordered, without repeats
    for item in items:
        item = {"msg": item} if isinstance(item, str) else item
        if not isinstance(item, dict) or not ("msg" in item or "loc" in item):
            continue
        loc = item.get("loc") if isinstance(item.get("loc"), list) else []
        names = [x for x in loc[1:] if isinstance(x, str) and _FIELD.fullmatch(x)]  # loc[0]: body, query
        field = _visible_message(".".join(names[:4]))
        reason = _visible_message(item.get("msg")).strip()
        reason = _SHOULD.sub("must ", reason.removeprefix("Value error, "))
        reason = re.sub(r"'([\w -]+)'", r"\1", reason)
        reason = "is required" if reason == "Field required" else reason
        if field:
            lines[f"{field}: {reason or 'is not valid'}"] = None
        else:
            lines[reason or "a value is not valid"] = None
    shown = list(lines)
    more = len(shown) - _MAX_LINES
    return shown if more <= 0 else [*shown[:_MAX_LINES], f"and {more} more"]


def _error_detail(err: urllib.error.HTTPError) -> tuple[str | None, str | list[str] | None]:
    """One body read. `detail` is a code, a message, {code, message}, or the list of a 422."""
    try:
        raw = err.read()
    except TimeoutError:
        raise ApiTimeout("request timed out") from None
    except (OSError, http.client.HTTPException):
        return None, None
    finally:
        err.close()
    try:
        body = json.loads(raw) if raw else None
    except (ValueError, TypeError):
        return None, None
    if not isinstance(body, dict):
        return None, None
    code: str | None = None
    message: str | list[str] | None = None
    detail = body.get("detail")
    if isinstance(detail, str):
        if _CODE.fullmatch(detail):
            code = detail
        else:
            message = detail
    elif isinstance(detail, dict):
        raw_code = detail.get("code")
        raw_message = detail.get("message")
        if isinstance(raw_code, str) and _CODE.fullmatch(raw_code):
            code = raw_code
        if isinstance(raw_message, str):
            message = raw_message
    elif isinstance(detail, list) and err.code == 422:
        message = _validation_lines(detail)
    if code is None:
        for key in ("code", "error"):
            value = body.get(key)
            if isinstance(value, str) and _CODE.fullmatch(value):
                code = value
                break
    return code, message


def _sentence(status: int, code: str | None, message: str | list[str] | None) -> str:
    """The server's text when it is made for people, else a sentence of the CLI."""
    if isinstance(message, list) and message:
        return "\n".join(message)
    text = _visible_message(message).strip()
    bare = text.casefold() == http.client.responses.get(status, "").casefold()  # "Not Found"
    if len(text.split()) > 1 and text[0] not in "<{[" and not bare:
        return text
    if code == "entitlement_denied":
        return _PLAN
    return _SENTENCES[status] + (f" ({code})" if code else "")


def _http_error_text(status: int, code: str | None, message: str | list[str] | None) -> str:
    if status in _SENTENCES:
        return _sentence(status, code, message)
    public = _visible_message(message)
    if code and public:
        return f"HTTP {status} {code}: {public}"
    if public:
        return f"HTTP {status}: {public}"
    if code:
        return f"HTTP {status} {code}"
    return f"HTTP {status}"


def _join(app: str, path: str) -> str:
    return app.rstrip("/") + path


def _post_json(
    url: str,
    body: dict | None,
    bearer: str | None = None,
    *,
    method: str = "POST",
    allow_list: bool = False,
    timeout: float = 10,
    resource: bool = False,
    lines: bool = False,
    extra: dict[str, str] | None = None,
) -> dict | list:
    """`resource` requests may surface the server's message; credential calls never do.

    `lines`: the answer is one JSON value on each line (NDJSON); the result is their list.
    """
    headers = {**(extra or {}), "Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if bearer:
        if not is_access_token(bearer):
            raise AuthError(0)
        headers["Authorization"] = f"Bearer {bearer}"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with _OPENER.open(request, timeout=timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as err:
        if 300 <= err.code < 400:
            err.close()
            raise ApiError("unexpected redirect") from None
        code, message = _error_detail(err)
        usable = bool(code) or _has_text(message)
        if not resource:
            message = None
            if code not in ("invalid_grant", "not_found"):
                code = None  # auth endpoints echo no server text, not even code-shaped detail
        if code == "invalid_grant" and err.code in (400, 401):
            raise InvalidGrant(err.code) from None
        # 403 with a server code/message is an API failure (exit 1), not a dead login.
        # invalid_grant stays an auth failure on every status that carries it.
        auth_403 = err.code == 403 and (code == "invalid_grant" or not usable)
        if err.code == 401 or auth_403:
            raise AuthError(err.code) from None
        login = not resource and err.code in _SENTENCES
        failed = ApiError(_LOGIN_REFUSED if login else _http_error_text(err.code, code, message))
        failed.status = err.code if resource else None  # a failed token refresh has none
        failed.code = code
        raise failed from None
    except TimeoutError:
        raise ApiTimeout("request timed out") from None
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            raise ApiTimeout("request timed out") from None
        raise ApiError("request failed") from None
    except (OSError, http.client.HTTPException):
        raise ApiError("request failed") from None
    if lines:
        return [_parse_body(line) for line in raw.splitlines() if line.strip()]
    if not raw.strip():
        return {}
    parsed = _parse_body(raw)
    if isinstance(parsed, dict):
        return parsed
    if allow_list and isinstance(parsed, list):
        return parsed
    raise ApiError("invalid response")


def _parse_body(raw: bytes):
    try:
        return json.loads(raw)
    except ValueError:
        raise ApiError("invalid response") from None


def _with_query(url: str, query: dict | None) -> str:
    if not query:
        return url
    pairs: list[tuple[str, object]] = []
    for key, value in query.items():
        if value is None:
            continue
        if isinstance(value, list):
            kept = [item for item in value if item is not None]
            if not kept:
                continue
            pairs.append((key, kept))
            continue
        pairs.append((key, value))
    if not pairs:
        return url
    return url + "?" + urllib.parse.urlencode(pairs, doseq=True)


def exchange(app: str, code: str, verifier: str) -> dict:
    return _post_json(
        _join(app, "/api/auth/cli/token"),
        {"code": code, "codeVerifier": verifier},
    )


def refresh(app: str, refresh_token: str, timeout: float = 10) -> dict:
    return _post_json(
        _join(app, "/api/auth/cli/refresh"),
        {"refreshToken": refresh_token},
        timeout=timeout,
    )


def revoke(app: str, login_id: str, access_token: str) -> dict:
    quoted = urllib.parse.quote(login_id, safe="")
    return _post_json(
        _join(app, f"/api/auth/cli/logins/{quoted}/revoke"),
        {},
        access_token,
    )


def settings(app: str, user_id: str, access_token: str) -> dict:
    """The signed-in user's profile (name, email, companyName) from the web app."""
    quoted = urllib.parse.quote(user_id, safe="")
    result = _post_json(
        _join(app, f"/api/settings/{quoted}"),
        None,
        access_token,
        method="GET",
        resource=True,
    )
    if not isinstance(result, dict):
        raise ApiError("invalid response")
    return result


def workspaces(app: str, access_token: str, timeout: float = 10) -> list[dict]:
    """The workspaces of the signed-in user; the same rows for a token of each of them."""
    data = _post_json(
        _join(app, "/api/workspaces"), None, access_token, method="GET", timeout=timeout, resource=True
    )
    rows = data.get("workspaces") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise ApiError("invalid response")
    needed = ("workspace_id", "workspace_name", "org_id", "tenant_id")
    return [r for r in rows if isinstance(r, dict) and all(isinstance(r.get(k), str) and r[k] for k in needed)]


def switch(app: str, chosen: dict, access_token: str, timeout: float = 10) -> tuple[str, float]:
    """(token, seconds) for another workspace. A token of a CLI login keeps its end time."""
    data = _post_json(
        _join(app, "/api/context/switch"),
        {"orgId": chosen["orgId"], "tenantId": chosen["tenantId"]},
        access_token,
        timeout=timeout,
        resource=True,
    )
    token, seconds = data.get("token"), data.get("expires_in")
    if not isinstance(token, str) or token == "" or isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
        raise ApiError("invalid response")
    if _place(token) != (chosen["orgId"], chosen["tenantId"]):
        raise ApiError("the server opened another workspace")  # never work in the wrong one
    return token, float(seconds)


def in_workspace(rows: list[dict], place: tuple) -> dict | None:
    return next((r for r in rows if (r["org_id"], r["tenant_id"]) == place), None)


def _claims(token: str) -> dict:
    """The payload of our own access JWT, without a signature check; empty when it is not readable."""
    parts = token.split(".")
    if len(parts) != 3:
        return {}
    try:
        payload = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
    except (ValueError, UnicodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _place(token: str) -> tuple:
    claims = _claims(token)
    return claims.get("org_id"), claims.get("tenant_id")


def _jwt_exp(token: str) -> float | None:
    """`exp` of our own access JWT; it is only a refresh hint."""
    exp = _claims(token).get("exp")
    if isinstance(exp, bool) or not isinstance(exp, (int, float)):
        return None
    try:
        value = float(exp)
    except OverflowError:
        return None
    return value if math.isfinite(value) else None


class AccessToken:
    def __init__(self, app: str, refresh_token: str, clock=time.time, workspace: dict | None = None) -> None:
        """`workspace`: the choice of the user (creds.workspace); each refresh gives the login workspace."""
        self.app = app
        self.workspace = workspace
        self.lost = False  # the chosen workspace is gone: what is still sent was meant for it
        self.login_is_fine = False  # after a loss: go on in the login workspace, else refuse each request
        self.refresh_token = refresh_token
        self.clock = clock
        self._token: str | None = None
        self._expiry = 0.0

    def _pull(self, timeout: float = 10) -> None:
        end = time.monotonic() + timeout
        data = refresh(self.app, self.refresh_token, timeout)
        token = data.get("token")
        if not isinstance(token, str) or token == "":
            raise ApiError("invalid response")
        try:
            expires_in = float(data["expiresIn"])
        except (KeyError, TypeError, ValueError):
            raise ApiError("invalid response") from None
        lost = self.lost and not self.login_is_fine  # found in another thread, or caught by the caller
        if self.workspace is not None:
            try:
                token, expires_in = switch(self.app, self.workspace, token, max(0.1, end - time.monotonic()))
            except (ApiError, AuthError) as exc:
                if exc.status != 403:  # a passing failure: never go on in another workspace
                    raise
                self._check_lost(token, exc, max(0.1, end - time.monotonic()))
                lost = True
        self._token = token
        self._expiry = self.clock() + expires_in
        if lost:
            raise WorkspaceLost(_NOT_SENT)

    def _check_lost(self, token: str, refused: Exception, timeout: float) -> None:
        """Leave the workspace when the server does not list it any more; else raise."""
        rows = workspaces(self.app, token, timeout)
        chosen = self.workspace
        if in_workspace(rows, (chosen["orgId"], chosen["tenantId"])) is not None:
            raise ApiError(f"could not open the workspace '{_safe(chosen['name'])}': {refused}")
        self.leave(rows, token)

    def leave(self, rows: list[dict], token: str) -> None:
        """Back to the login workspace, here and on disk. Said at once: some callers show no error."""
        lost, self.workspace, self.lost = self.workspace, None, True
        home = in_workspace(rows, _place(token))
        name = f": '{_safe(home['workspace_name'])}'" if home else ""
        err(f"You have no access to the workspace '{_safe(lost['name'])}' any more. "
            f"The CLI now uses your login workspace{name}.")
        try:
            if creds.workspace(creds.load(self.app)) == lost:  # not a choice of another terminal
                creds.choose_workspace(self.app, self.refresh_token, None)
        except ConfigError as exc:
            err(str(exc))

    def seconds_left(self) -> float:
        """Lifetime left on the cached JWT: its own `exp`, else the server's `expiresIn`."""
        token = self._token
        if token is None:
            return 0.0
        exp = _jwt_exp(token)
        if exp is None:
            return self._expiry - self.clock()
        return exp - self.clock()

    def invalidate(self) -> None:
        """Drop the cached access token so the next get() refreshes it."""
        self._token = None

    def get(self, timeout: float = 10) -> str:
        if self.lost and not self.login_is_fine:
            raise WorkspaceLost(_NOT_SENT)
        now = self.clock()
        if self._token is None or self._expiry - now < 60:
            self._pull(timeout)
        if self._token is None:
            raise ApiError("invalid response")
        return self._token

    def request(
        self,
        method: str,
        path: str,
        body: dict | None = None,
        *,
        query: dict | None = None,
        timeout: float = 10,
        lines: bool = False,
        headers: dict[str, str] | None = None,
    ) -> dict | list:
        """`headers` go out again unchanged after a 401, so an Idempotency-Key stays the same."""
        url = _with_query(_join(self.app, path), query)
        bearer = self.get()
        try:
            return _post_json(
                url, body, bearer, method=method, allow_list=True, timeout=timeout,
                resource=True, lines=lines, extra=headers,
            )
        except AuthError as err:
            if err.status != 401 or isinstance(err, InvalidGrant):
                raise
            self._pull()
            return _post_json(
                url, body, self._token, method=method, allow_list=True, timeout=timeout,
                resource=True, lines=lines, extra=headers,
            )

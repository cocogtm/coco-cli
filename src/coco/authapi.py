"""CLI auth HTTP calls. Error text never includes tokens or request bodies."""

from __future__ import annotations

import base64
import http.client
import json
import math
import re
import time
import urllib.error
import urllib.parse
import urllib.request


class AuthError(Exception):
    def __init__(self, status: int = 401) -> None:
        super().__init__("authentication failed")
        self.status = status


class InvalidGrant(AuthError):
    """Refresh token is dead (revoked, expired or idle): re-login, never retry."""


class ApiError(Exception):
    pass


class ApiTimeout(ApiError):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)

_CODE = re.compile(r"[a-z][a-z0-9_]{0,63}")


def _error_code(err: urllib.error.HTTPError) -> str | None:
    """Error code from `{"detail": "<code>"}`; the old `code`/`error` keys are still read."""
    try:
        body = json.loads(err.read())
    except (ValueError, OSError):
        return None
    if not isinstance(body, dict):
        return None
    for key in ("detail", "code", "error"):
        value = body.get(key)
        if isinstance(value, str) and _CODE.fullmatch(value):
            return value
    return None


def _join(app: str, path: str) -> str:
    return app.rstrip("/") + path


def _post_json(
    url: str,
    body: dict | None,
    bearer: str | None = None,
    *,
    method: str = "POST",
) -> dict:
    headers = {"Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with _OPENER.open(request, timeout=10) as response:
            raw = response.read()
    except urllib.error.HTTPError as err:
        if 300 <= err.code < 400:
            err.close()
            raise ApiError("unexpected redirect") from None
        code = _error_code(err)
        err.close()
        if code == "invalid_grant" and err.code in (400, 401):
            raise InvalidGrant(err.code) from None
        if err.code in (401, 403):
            raise AuthError(err.code) from None
        raise ApiError(f"HTTP {err.code}" + (f" {code}" if code else "")) from None
    except TimeoutError:
        raise ApiTimeout("request timed out") from None
    except (OSError, http.client.HTTPException):
        raise ApiError("request failed") from None
    if not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        raise ApiError("invalid response") from None
    if not isinstance(parsed, dict):
        raise ApiError("invalid response")
    return parsed


def exchange(app: str, code: str, verifier: str) -> dict:
    return _post_json(
        _join(app, "/api/auth/cli/token"),
        {"code": code, "codeVerifier": verifier},
    )


def refresh(app: str, refresh_token: str) -> dict:
    return _post_json(
        _join(app, "/api/auth/cli/refresh"),
        {"refreshToken": refresh_token},
    )


def revoke(app: str, login_id: str, access_token: str) -> dict:
    quoted = urllib.parse.quote(login_id, safe="")
    return _post_json(
        _join(app, f"/api/auth/cli/logins/{quoted}/revoke"),
        {},
        access_token,
    )


def _jwt_exp(token: str) -> float | None:
    """`exp` of our own access JWT; no signature check, it is only a refresh hint."""
    parts = token.split(".")
    if len(parts) != 3:
        return None
    try:
        payload = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
    except (ValueError, UnicodeError):
        return None
    exp = payload.get("exp") if isinstance(payload, dict) else None
    if isinstance(exp, bool) or not isinstance(exp, (int, float)):
        return None
    try:
        value = float(exp)
    except OverflowError:
        return None
    return value if math.isfinite(value) else None


class AccessToken:
    def __init__(self, app: str, refresh_token: str, clock=time.time) -> None:
        self.app = app
        self.refresh_token = refresh_token
        self.clock = clock
        self._token: str | None = None
        self._expiry = 0.0

    def _pull(self) -> None:
        data = refresh(self.app, self.refresh_token)
        token = data.get("token")
        if not isinstance(token, str) or token == "":
            raise ApiError("invalid response")
        try:
            expires_in = float(data["expiresIn"])
        except (KeyError, TypeError, ValueError):
            raise ApiError("invalid response") from None
        self._token = token
        self._expiry = self.clock() + expires_in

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

    def get(self) -> str:
        now = self.clock()
        if self._token is None or self._expiry - now < 60:
            self._pull()
        if self._token is None:
            raise ApiError("invalid response")
        return self._token

"""CLI auth HTTP calls. Error text never includes tokens or request bodies."""

from __future__ import annotations

import json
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


_SECRET = re.compile(r"coco_cli_[A-Za-z0-9_-]+")


def mask(text: str) -> str:
    return _SECRET.sub("coco_cli_***", text)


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
        with urllib.request.urlopen(request, timeout=10) as response:
            raw = response.read()
    except urllib.error.HTTPError as err:
        code = _error_code(err)
        err.close()
        if code == "invalid_grant" and err.code in (400, 401):
            raise InvalidGrant(err.code) from None
        if err.code in (401, 403):
            raise AuthError(err.code) from None
        raise ApiError(f"HTTP {err.code}" + (f" {code}" if code else "")) from None
    except urllib.error.URLError:
        raise ApiError("request failed") from None
    except TimeoutError:
        raise ApiTimeout("request timed out") from None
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

    def request(self, method: str, path: str, body: dict | None = None) -> dict:
        url = _join(self.app, path)
        try:
            return _post_json(url, body, self.get(), method=method)
        except AuthError as err:
            if err.status != 401 or isinstance(err, InvalidGrant):
                raise
            self._pull()
            return _post_json(url, body, self._token, method=method)

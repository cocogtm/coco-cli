"""Credential file and access-token retry."""

import json
import stat

import pytest

from coco.authapi import AccessToken, AuthError, exchange
from coco.creds import path, save


def test_save_two_origins_locks_down_file_and_drops_token(cfg_home) -> None:
    first = {
        "refreshToken": "r1",
        "loginId": "L1",
        "name": "ada",
        "createdAt": "2026-01-01T00:00:00Z",
        "token": "jwt-secret",
    }
    second = {
        "refreshToken": "r2",
        "name": "grace",
        "createdAt": "2026-01-02T00:00:00Z",
        "token": "other-jwt",
    }
    save("https://app.joinco.co", first)
    save("https://other.example", second)

    cred = path()
    assert stat.S_IMODE(cred.stat().st_mode) == 0o600
    assert stat.S_IMODE(cred.parent.stat().st_mode) == 0o700
    assert [item.name for item in cred.parent.iterdir()] == ["credentials.json"]

    stored = json.loads(cred.read_text(encoding="utf-8"))
    assert set(stored) == {"https://app.joinco.co", "https://other.example"}
    assert stored["https://app.joinco.co"] == {
        "refreshToken": "r1",
        "loginId": "L1",
        "name": "ada",
        "createdAt": "2026-01-01T00:00:00Z",
    }
    assert stored["https://other.example"] == {
        "refreshToken": "r2",
        "name": "grace",
        "createdAt": "2026-01-02T00:00:00Z",
    }
    assert "token" not in stored["https://app.joinco.co"]
    assert b"jwt-secret" not in cred.read_bytes()


def test_exchange_is_not_persisted_and_request_retries_one_401(fake_api, cfg_home) -> None:
    app = fake_api.url
    issued = exchange(app, "the-code", "the-verifier")
    save(
        app,
        {
            "refreshToken": issued["refreshToken"],
            "loginId": issued["loginId"],
            "name": "ada",
            "createdAt": "2026-01-01T00:00:00Z",
            "token": issued["token"],
        },
    )
    assert b"jwt1" not in path().read_bytes()

    calls = {"n": 0}

    def once_unauthorized(_request: dict) -> tuple[int, dict]:
        calls["n"] += 1
        if calls["n"] == 1:
            return 401, {"error": "expired"}
        return 200, {"ok": True}

    fake_api.handlers["/v1/me"] = once_unauthorized
    access = AccessToken(app, issued["refreshToken"], clock=lambda: 1_000_000.0)
    access.get()
    fake_api.requests.clear()

    assert access.request("POST", "/v1/me", {"x": 1}) == {"ok": True}
    refreshes = [row for row in fake_api.requests if row["path"] == "/api/auth/cli/refresh"]
    hits = [row for row in fake_api.requests if row["path"] == "/v1/me"]
    assert len(refreshes) == 1
    assert len(hits) == 2
    assert all(row["headers"]["Authorization"].startswith("Bearer ") for row in hits)

    def always_unauthorized(_request: dict) -> tuple[int, dict]:
        return 401, {"error": "no"}

    fake_api.handlers["/v1/deny"] = always_unauthorized
    fake_api.requests.clear()
    sentinel = "body-secret-value"
    with pytest.raises(AuthError) as raised:
        access.request("POST", "/v1/deny", {"code": sentinel})
    message = str(raised.value)
    assert "jwt" not in message
    assert issued["refreshToken"] not in message
    assert sentinel not in message
    deny_hits = [row for row in fake_api.requests if row["path"] == "/v1/deny"]
    deny_refreshes = [row for row in fake_api.requests if row["path"] == "/api/auth/cli/refresh"]
    assert len(deny_hits) == 2
    assert len(deny_refreshes) == 1

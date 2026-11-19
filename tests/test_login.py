"""Browser login and revoke-before-delete logout."""

import socket
import threading
import urllib.error
import urllib.request
from urllib.parse import parse_qs, quote, urlsplit

from coco.commands import logout
from coco.creds import load, save
from coco.login import device_name, login
from coco.pkce import challenge


def test_login_rejects_bad_state_then_stores_refresh_token(fake_api, cfg_home) -> None:
    app = fake_api.url
    host = socket.gethostname().split(".")[0]
    assert device_name() == f"CLI on {host}"[:60]
    assert len(device_name()) <= 60

    seen: dict = {}

    def opener(url: str) -> bool:
        parts = urlsplit(url)
        query = parse_qs(parts.query)
        port = query["port"][0]
        state = query["state"][0]
        seen["challenge"] = query["challenge"][0]
        seen["name"] = query["name"][0]
        assert parts.path == "/cli/authorize"
        assert port.isdigit()

        def callback(state_value: str) -> tuple[int, str]:
            target = (
                f"http://127.0.0.1:{port}/callback?code=C&state="
                f"{quote(state_value, safe='')}"
            )
            try:
                with urllib.request.urlopen(target, timeout=8) as response:
                    return response.status, response.read().decode("utf-8")
            except urllib.error.HTTPError as err:
                body = err.read().decode("utf-8", errors="replace")
                return err.code, body

        def worker() -> None:
            try:
                wrong_status, _body = callback("WRONG")
                seen["wrong"] = wrong_status
                seen["creds_after_wrong"] = load(app)
                right_status, right_body = callback(state)
                seen["right"] = right_status
                seen["body"] = right_body
            except Exception as exc:
                seen["error"] = exc

        thread = threading.Thread(target=worker, daemon=True)
        seen["thread"] = thread
        thread.start()
        return True

    result = login(app, opener=opener, timeout=8)
    seen["thread"].join(timeout=8)
    assert seen.get("error") is None

    assert seen["wrong"] == 400
    assert seen["creds_after_wrong"] is None
    assert seen["right"] == 200
    assert "Signed in. You can close this tab." in seen["body"]
    assert seen["name"] == device_name()
    assert result == 0

    stored = load(app)
    assert stored is not None
    assert stored["refreshToken"] == "rt1"
    assert stored["loginId"] == "L1"
    assert "token" not in stored
    raw = (cfg_home / "coco" / "credentials.json").read_bytes()
    assert b"jwt1" not in raw

    token_calls = [row for row in fake_api.requests if row["path"] == "/api/auth/cli/token"]
    assert len(token_calls) == 1
    body = token_calls[0]["body"]
    assert body["code"] == "C"
    assert challenge(body["codeVerifier"]) == seen["challenge"]


def test_logout_revokes_before_delete_and_keeps_file_on_500(fake_api, cfg_home) -> None:
    app = fake_api.url
    entry = {
        "refreshToken": "rt1",
        "loginId": "L1",
        "name": "ada",
        "createdAt": "2026-01-01T00:00:00Z",
    }
    save(app, entry)

    def revoke(request: dict) -> tuple[int, dict]:
        assert load(app) == {
            "refreshToken": "rt1",
            "loginId": "L1",
            "name": "ada",
            "createdAt": "2026-01-01T00:00:00Z",
        }
        headers = {key.lower(): value for key, value in request["headers"].items()}
        assert request["method"] == "POST"
        assert request["path"] == "/api/auth/cli/logins/L1/revoke"
        assert headers["authorization"] == "Bearer jwt2"
        return 200, {}

    fake_api.handlers["/api/auth/cli/logins/{login_id}/revoke"] = revoke
    assert logout(app) == 0
    assert load(app) is None
    paths = [row["path"] for row in fake_api.requests]
    assert paths.index("/api/auth/cli/refresh") < paths.index(
        "/api/auth/cli/logins/L1/revoke"
    )

    save(app, entry)
    fake_api.handlers["/api/auth/cli/logins/{login_id}/revoke"] = lambda _request: (
        500,
        {"error": "no"},
    )
    assert logout(app) == 1
    assert load(app) == {
        "refreshToken": "rt1",
        "loginId": "L1",
        "name": "ada",
        "createdAt": "2026-01-01T00:00:00Z",
    }

"""Browser login and revoke-before-delete logout."""

import socket
import threading
import urllib.error
import urllib.request
from urllib.parse import parse_qs, quote, urlsplit

from coco.commands import logout, whoami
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
        # contract: the loopback port is already bound when the browser is opened
        with socket.create_connection(("127.0.0.1", int(port)), timeout=3):
            pass
        assert "port" in query

        def callback(state_value: str) -> tuple[int, str]:
            target = (
                f"http://127.0.0.1:{port}/callback?code=C&state="
                f"{quote(state_value, safe='')}"
            )
            try:
                with urllib.request.urlopen(target, timeout=8) as response:
                    seen["headers"] = dict(response.headers)
                    return response.status, response.read().decode("utf-8")
            except urllib.error.HTTPError as err:
                body = err.read().decode("utf-8", errors="replace")
                return err.code, body

        def worker() -> None:
            try:
                wrong_status, _body = callback("WRONG")
                seen["wrong"] = wrong_status
                post = urllib.request.Request(
                    f"http://127.0.0.1:{port}/callback?code=C&state={state}", data=b"x"
                )
                try:
                    urllib.request.urlopen(post, timeout=8)
                except urllib.error.HTTPError as post_err:
                    seen["post"] = post_err.code
                seen["creds_after_wrong"] = load(app)
                right_status, right_body = callback(state)
                seen["right"] = right_status
                seen["body"] = right_body
            except Exception as exc:  # noqa: BLE001
                seen["error"] = exc

        thread = threading.Thread(target=worker, daemon=True)
        seen["thread"] = thread
        thread.start()
        return True

    result = login(app, opener=opener, timeout=8)
    seen["thread"].join(timeout=8)
    assert seen.get("error") is None

    assert seen["wrong"] == 404
    assert seen["post"] == 404
    assert seen["creds_after_wrong"] is None
    assert seen["right"] == 200
    assert seen["headers"]["Cache-Control"] == "no-store"
    assert seen["headers"]["Referrer-Policy"] == "no-referrer"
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


def test_logout_revokes_before_delete_and_deletes_file_even_when_revoke_fails(fake_api, cfg_home) -> None:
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
        {"detail": "server_error"},
    )
    errors: list[str] = []
    assert logout(app, err=errors.append) == 0
    assert load(app) is None
    assert any("revoke failed" in line for line in errors)

    save(app, entry)
    fake_api.handlers["/api/auth/cli/logins/{login_id}/revoke"] = lambda _request: (
        404,
        {"detail": "not_found"},
    )
    errors = []
    assert logout(app, err=errors.append) == 0
    assert load(app) is None
    assert errors == []


def test_invalid_grant_means_relogin_exit_2(fake_api, cfg_home) -> None:
    app = fake_api.url
    save(app, {"refreshToken": "coco_cli_abc", "loginId": "L1", "name": "ada"})
    fake_api.handlers["/api/auth/cli/refresh"] = lambda _req: (401, {"detail": "invalid_grant"})
    errors: list[str] = []
    assert whoami(app, err=errors.append) == 2
    assert errors == ["Your CLI login expired or was revoked. Run `coco login`."]
    refreshes = [r for r in fake_api.requests if r["path"] == "/api/auth/cli/refresh"]
    assert len(refreshes) == 1


def test_token_exchange_invalid_grant_is_auth_exit(fake_api, cfg_home) -> None:
    fake_api.handlers["/api/auth/cli/token"] = lambda _req: (400, {"detail": "invalid_grant"})
    assert login(fake_api.url, no_browser=True, prompt=lambda _p: "C", out=lambda _m: None) == 2
    assert load(fake_api.url) is None

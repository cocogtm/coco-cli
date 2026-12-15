"""Browser login and revoke-before-delete logout."""

import base64
import json
import socket
import threading
import urllib.error
import urllib.request
from urllib.parse import parse_qs, quote, urlsplit

import pytest

from coco.authapi import ApiError, refresh
from coco.commands import logout, whoami
from coco.creds import load, path, save
from coco.login import _Handler, device_name, login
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


def test_logout_revokes_before_delete_and_deletes_file_even_when_revoke_fails(
    fake_api, cfg_home, capsys
) -> None:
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
        assert headers["authorization"] == "Bearer jwt2.payload.sig"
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
    assert logout(app) == 0
    assert load(app) is None
    assert "revoke failed" in capsys.readouterr().err

    save(app, entry)
    fake_api.handlers["/api/auth/cli/logins/{login_id}/revoke"] = lambda _request: (
        404,
        {"detail": "not_found"},
    )
    assert logout(app) == 0
    assert load(app) is None
    assert "revoke failed" not in capsys.readouterr().err


def test_invalid_grant_means_relogin_exit_2(fake_api, cfg_home, capsys) -> None:
    app = fake_api.url
    save(app, {"refreshToken": "coco_cli_abc", "loginId": "L1", "name": "ada"})
    fake_api.handlers["/api/auth/cli/refresh"] = lambda _req: (401, {"detail": "invalid_grant"})
    assert whoami(app) == 2
    assert (
        capsys.readouterr().err.strip()
        == "Your CLI login expired or was revoked. Run `coco login`."
    )
    refreshes = [r for r in fake_api.requests if r["path"] == "/api/auth/cli/refresh"]
    assert len(refreshes) == 1


def test_token_exchange_invalid_grant_is_auth_exit(fake_api, cfg_home) -> None:
    fake_api.handlers["/api/auth/cli/token"] = lambda _req: (400, {"detail": "invalid_grant"})
    assert login(fake_api.url, no_browser=True, prompt=lambda _p: "C") == 2
    assert load(fake_api.url) is None


def test_refresh_does_not_follow_redirects(fake_api) -> None:
    def redirected(_request: dict) -> tuple[int, dict, dict]:
        return 302, {}, {"Location": f"{fake_api.url}/gone"}

    fake_api.handlers["/api/auth/cli/refresh"] = redirected
    fake_api.handlers["/gone"] = lambda _request: (200, {"token": "stolen", "expiresIn": 9})
    with pytest.raises(ApiError, match="unexpected redirect"):
        refresh(fake_api.url, "coco_cli_rt")
    assert [row["path"] for row in fake_api.requests] == ["/api/auth/cli/refresh"]


def test_dropped_connection_is_request_failed() -> None:
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]

    def accept_close() -> None:
        try:
            conn, _addr = listener.accept()
        except OSError:
            return
        conn.close()

    thread = threading.Thread(target=accept_close, daemon=True)
    thread.start()
    try:
        with pytest.raises(ApiError, match="^request failed$") as raised:
            refresh(f"http://127.0.0.1:{port}", "rt")
        assert "Traceback" not in str(raised.value)
        assert type(raised.value).__name__ == "ApiError"
    finally:
        listener.close()
        thread.join(timeout=2)


def test_login_returns_config_when_credentials_cannot_be_written(
    fake_api, tmp_path, monkeypatch, capsys
) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(blocker / "xdg"))
    code = login(fake_api.url, no_browser=True, prompt=lambda _prompt: "C")
    assert code == 5
    assert "cannot write credentials" in capsys.readouterr().err
    assert not path().exists()


def test_login_requires_login_id(fake_api, cfg_home, capsys) -> None:
    fake_api.handlers["/api/auth/cli/token"] = lambda _request: (
        200,
        {"refreshToken": "rt1", "token": "jwt1", "expiresIn": 900},
    )
    assert login(fake_api.url, no_browser=True, prompt=lambda _prompt: "C") == 4
    captured = capsys.readouterr()
    assert "invalid response" in captured.err
    assert load(fake_api.url) is None

    fake_api.handlers["/api/auth/cli/token"] = lambda _request: (
        200,
        {"refreshToken": "rt1", "token": "jwt1", "expiresIn": 900, "loginId": ""},
    )
    assert login(fake_api.url, no_browser=True, prompt=lambda _prompt: "C") == 4
    assert load(fake_api.url) is None


def test_handler_timeout_is_ten_seconds() -> None:
    assert _Handler.timeout == 10


def test_bind_failure_uses_paste_flow(fake_api, cfg_home, monkeypatch) -> None:
    def broken(_state: str) -> None:
        raise OSError("no bind")

    monkeypatch.setattr("coco.login._Server", broken)
    prompted: list[str] = []

    def prompt(label: str) -> str:
        prompted.append(label)
        return "C"

    def opener(_url: str) -> bool:
        raise AssertionError("browser")

    assert login(fake_api.url, prompt=prompt, opener=opener) == 0
    assert prompted == ["Paste code: "]
    stored = load(fake_api.url)
    assert stored is not None
    assert stored["refreshToken"] == "rt1"


def test_opener_false_uses_paste_flow(fake_api, cfg_home, capsys) -> None:
    prompted: list[str] = []

    def prompt(label: str) -> str:
        prompted.append(label)
        return "C"

    def opener(url: str) -> bool:
        assert "port=" in url
        return False

    assert login(fake_api.url, prompt=prompt, opener=opener, timeout=1) == 0
    assert prompted == ["Paste code: "]
    printed = capsys.readouterr().out
    assert any("/cli/authorize?" in line and "port=" not in line for line in printed.splitlines())
    assert load(fake_api.url) is not None


def test_successful_browser_open_still_prints_url(fake_api, cfg_home, capsys) -> None:
    def opener(url: str) -> bool:
        query = parse_qs(urlsplit(url).query)
        port = query["port"][0]
        state = query["state"][0]

        def worker() -> None:
            urllib.request.urlopen(
                f"http://127.0.0.1:{port}/callback?code=C&state={quote(state, safe='')}",
                timeout=8,
            )

        thread = threading.Thread(target=worker, daemon=True)
        opener.thread = thread  # type: ignore[attr-defined]
        thread.start()
        return True

    assert login(fake_api.url, opener=opener, timeout=8) == 0
    opener.thread.join(timeout=8)  # type: ignore[attr-defined]
    assert "/cli/authorize?" in capsys.readouterr().out


def test_getpass_warning_is_config(fake_api, cfg_home, capsys) -> None:
    import getpass

    def prompt(_label: str) -> str:
        raise getpass.GetPassWarning("echo")

    assert login(fake_api.url, no_browser=True, prompt=prompt) == 5
    assert "cannot read the code without echo; use a terminal" in capsys.readouterr().err
    assert load(fake_api.url) is None


def test_whoami_prints_email_and_sub(fake_api, cfg_home, capsys) -> None:
    payload = base64.urlsafe_b64encode(
        json.dumps({"email": "a@b.co", "sub": "u1"}).encode()
    ).rstrip(b"=").decode()
    token = f"h.{payload}.s"
    fake_api.handlers["/api/auth/cli/refresh"] = lambda _request: (
        200,
        {"token": token, "expiresIn": 900},
    )
    save(fake_api.url, {"refreshToken": "rt", "loginId": "L1", "name": "ada"})
    assert whoami(fake_api.url) == 0
    text = capsys.readouterr().out
    assert "email: a@b.co" in text
    assert "sub: u1" in text


def test_logout_deletes_credentials_when_revoke_times_out(
    fake_api, cfg_home, capsys, monkeypatch
) -> None:
    import time

    from coco import authapi

    app = fake_api.url
    save(app, {"refreshToken": "rt1", "loginId": "L1", "name": "ada"})

    class ShortOpener:
        def open(self, request, timeout=None):
            return authapi._OPENER_REAL.open(request, timeout=0.2)

    monkeypatch.setattr(authapi, "_OPENER_REAL", authapi._OPENER, raising=False)
    monkeypatch.setattr(authapi, "_OPENER", ShortOpener())

    def slow_revoke(_request: dict) -> tuple[int, dict]:
        time.sleep(1)
        return 200, {}

    fake_api.handlers["/api/auth/cli/logins/{login_id}/revoke"] = slow_revoke
    assert logout(app) == 0
    assert load(app) is None
    assert "revoke failed" in capsys.readouterr().err


def _sub_org_token(sub: str = "u-1", org: str = "o-1") -> str:
    payload = base64.urlsafe_b64encode(
        json.dumps({"sub": sub, "org_id": org}).encode()
    ).rstrip(b"=").decode()
    return f"h.{payload}.s"


def test_whoami_shows_name_email_and_company_from_settings(
    fake_api, cfg_home, capsys
) -> None:
    token = _sub_org_token()
    fake_api.handlers["/api/auth/cli/refresh"] = lambda _request: (
        200,
        {"token": token, "expiresIn": 900},
    )
    fake_api.handlers["/api/settings/u-1"] = lambda _request: (
        200,
        {"name": "Ada Lovelace", "email": "ada@example.com", "companyName": "Analytical"},
    )
    save(fake_api.url, {"refreshToken": "rt", "loginId": "L1", "name": "ada"})
    assert whoami(fake_api.url) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines == [
        fake_api.url,
        "name: Ada Lovelace",
        "email: ada@example.com",
        "company: Analytical",
        "sub: u-1",
        "org_id: o-1",
    ]
    settings = [r for r in fake_api.requests if r["path"] == "/api/settings/u-1"]
    assert len(settings) == 1
    assert settings[0]["method"] == "GET"
    assert settings[0]["headers"]["Authorization"] == f"Bearer {token}"


def test_whoami_keeps_token_claims_when_settings_fail(fake_api, cfg_home, capsys) -> None:
    fake_api.handlers["/api/auth/cli/refresh"] = lambda _request: (
        200,
        {"token": _sub_org_token(), "expiresIn": 900},
    )
    fake_api.handlers["/api/settings/u-1"] = lambda _request: (500, {"detail": "boom"})
    save(fake_api.url, {"refreshToken": "rt", "loginId": "L1", "name": "ada"})
    assert whoami(fake_api.url) == 0
    captured = capsys.readouterr()
    assert captured.out.splitlines() == [fake_api.url, "sub: u-1", "org_id: o-1"]
    assert captured.err == ""


def test_whoami_invalid_grant_survives_unwritable_creds_store(fake_api, cfg_home, capsys, monkeypatch) -> None:
    app = fake_api.url
    save(app, {"refreshToken": "coco_cli_abc", "loginId": "L1", "name": "ada"})
    fake_api.handlers["/api/auth/cli/refresh"] = lambda _req: (401, {"detail": "invalid_grant"})

    def boom(*_a, **_k):
        raise OSError("read-only store")

    monkeypatch.setattr("coco.creds.delete", boom)
    assert whoami(app) == 2
    assert "coco login" in capsys.readouterr().err


_WAITING = "Waiting for the browser. If it does not come back here, open the link again."
_STOPPED = "stopped waiting; you are not signed in. Run `coco login` again."


def test_the_wait_for_the_browser_says_what_to_do(fake_api, cfg_home, capsys) -> None:
    def opener(url: str) -> bool:
        query = parse_qs(urlsplit(url).query)
        target = f"http://127.0.0.1:{query['port'][0]}/callback?code=C&state={quote(query['state'][0], safe='')}"
        thread = threading.Thread(target=lambda: urllib.request.urlopen(target, timeout=8), daemon=True)
        opener.thread = thread  # type: ignore[attr-defined]
        thread.start()
        return True

    assert login(fake_api.url, opener=opener, timeout=8) == 0
    opener.thread.join(timeout=8)  # type: ignore[attr-defined]
    shown = capsys.readouterr()
    assert _WAITING in shown.err
    assert "/cli/authorize?" in shown.out


def test_no_wait_text_when_no_browser_opened(fake_api, cfg_home, capsys) -> None:
    assert login(fake_api.url, opener=lambda _url: False, prompt=lambda _p: "", timeout=1) != 0
    assert _WAITING not in capsys.readouterr().err


def test_ctrl_c_while_login_waits_is_one_line_and_exit_130(fake_api, cfg_home, capsys) -> None:
    import os
    import signal

    def opener(_url: str) -> bool:
        threading.Timer(0.3, lambda: os.kill(os.getpid(), signal.SIGINT)).start()
        return True

    assert login(fake_api.url, opener=opener, timeout=8) == 130
    shown = capsys.readouterr()
    assert shown.err.splitlines() == [_WAITING, _STOPPED]
    assert "Traceback" not in shown.out + shown.err
    assert load(fake_api.url) is None
    assert not [row for row in fake_api.requests if row["path"] == "/api/auth/cli/token"]


def test_ctrl_c_at_the_code_prompt_is_one_line_and_exit_130(fake_api, cfg_home, capsys) -> None:
    def prompt(_text: str) -> str:
        raise KeyboardInterrupt

    assert login(fake_api.url, no_browser=True, prompt=prompt) == 130
    shown = capsys.readouterr()
    assert shown.err.splitlines() == [_STOPPED]
    assert load(fake_api.url) is None


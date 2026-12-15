"""COC-2269 r1 hardening: TTY confirmation, redaction before serialize, shared token check."""

import json
import sys
import urllib.error

import pytest

from coco import authapi, resources
from coco.__main__ import main
from coco.config import Exit
from coco.creds import save

S1 = "1a2b3c4d-0000-4000-8000-0000000000aa"
STRATEGY = "/api/strategies/" + S1
PAUSE = STRATEGY + "/pause"


def _sign_in(app: str) -> None:
    save(
        app,
        {"refreshToken": "coco_cli_rs", "loginId": "L1", "name": "a", "createdAt": "x"},
    )


def _hits(fake_api, path: str) -> list[dict]:
    return [r for r in fake_api.requests if r["path"].split("?")[0] == path]


def test_tty_prompts_even_with_yes(fake_api, cfg_home, capsys, monkeypatch) -> None:
    app = fake_api.url
    _sign_in(app)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr("builtins.input", lambda _p="": "n")
    fake_api.handlers[PAUSE] = lambda _r: (200, {})
    fake_api.handlers[STRATEGY] = lambda _r: (
        200, {"id": S1, "name": "Alpha", "status": "monitored"}
    )
    code = main(["strategies", "pause", S1, "--yes", "--app", app])
    captured = capsys.readouterr()
    assert code == 0
    assert _hits(fake_api, PAUSE) == []
    assert "pause strategy 'Alpha'? [y/N]" in captured.err
    assert "cancelled" in captured.err
    assert "pause strategy" not in captured.out


def test_abbreviated_yes_is_rejected(fake_api, cfg_home, capsys) -> None:
    _sign_in(fake_api.url)
    with pytest.raises(SystemExit) as exc:
        main(["strategies", "pause", S1, "--y", "--app", fake_api.url])
    assert exc.value.code == Exit.USAGE
    assert _hits(fake_api, PAUSE) == []
    with pytest.raises(SystemExit):
        main(["tasks", "list", "--jso", "--app", fake_api.url])


def test_missing_subcommand_is_usage_error(cfg_home, capsys) -> None:
    for cmd in ("tasks", "strategies", "chats"):
        with pytest.raises(SystemExit) as exc:
            main([cmd])
        assert exc.value.code == Exit.USAGE


def test_prompt_is_redacted_on_stderr_and_json_stdout_stays_valid(
    fake_api, cfg_home, capsys, monkeypatch
) -> None:
    app = fake_api.url
    _sign_in(app)
    monkeypatch.setattr("builtins.input", lambda _p="": "y")
    fake_api.handlers["/api/tasks"] = lambda _r: (200, {"task": {"ref": "T1"}})
    code = main(["tasks", "create", "x coco_cli_leakme y", "--json", "--app", app])
    captured = capsys.readouterr()
    assert code == 0
    assert json.loads(captured.out) == {"task": {"ref": "T1"}}
    assert "coco_cli_leakme" not in captured.err
    assert "create task" in captured.err


def test_json_redacts_nested_keys_and_authorization_text(
    fake_api, cfg_home, capsys
) -> None:
    app = fake_api.url
    _sign_in(app)
    payload = {
        "messages": [
            {"role": "user", "content": "Authorization: Bearer x", "meta": {"apiKey": "sk-secret"}}
        ],
        "other": "tail",
    }
    fake_api.handlers["/api/sessions/C1/messages"] = lambda _r: (200, payload)
    code = main(["chats", "show", "C1", "--json", "--app", app])
    captured = capsys.readouterr()
    parsed = json.loads(captured.out)
    assert code == 0
    assert "sk-secret" not in captured.out
    assert "Bearer x" not in captured.out
    assert parsed["other"] == "tail"
    code = main(["chats", "show", "C1", "--app", app])
    human = capsys.readouterr().out
    assert "Bearer x" not in human


def test_human_show_redacts_nested(fake_api, cfg_home, capsys) -> None:
    app = fake_api.url
    _sign_in(app)
    fake_api.handlers[STRATEGY] = lambda _r: (
        200,
        {"id": S1, "config": {"inputs": {"apiKey": "sk-secret"}, "note": "coco.token.abc123"}},
    )
    assert main(["strategies", "show", S1, "--full", "--app", app]) == 0
    out = capsys.readouterr().out
    assert "sk-secret" not in out
    assert "abc123" not in out


def test_preview_masks_then_truncates(fake_api, cfg_home, capsys) -> None:
    app = fake_api.url
    _sign_in(app)
    jwt = "eyJhbGciOi.eyJzdWIiOiIxMjM0NTY3ODkwIn0.signaturepart"
    fake_api.handlers["/api/conversations"] = lambda _r: (
        200,
        {"conversations": [{"session_id": "s", "preview": "x" * 45 + jwt}]},
    )
    assert main(["chats", "list", "--app", fake_api.url]) == 0
    out = capsys.readouterr().out
    assert "eyJ" not in out


def test_bad_token_shape_is_fixed_auth_error(fake_api, cfg_home, capsys) -> None:
    app = fake_api.url
    _sign_in(app)
    fake_api.handlers["/api/auth/cli/refresh"] = lambda _r: (
        200,
        {"token": "bad\nsecrettoken", "expiresIn": 900},
    )
    fake_api.handlers["/api/tasks"] = lambda _r: (200, {"tasks": []})
    code = main(["tasks", "list", "--app", app])
    captured = capsys.readouterr()
    assert code == 2
    assert "secrettoken" not in captured.out + captured.err
    assert _hits(fake_api, "/api/tasks") == []


def test_plain_401_on_refresh_does_not_refresh_twice(fake_api, cfg_home, capsys) -> None:
    app = fake_api.url
    _sign_in(app)
    fake_api.handlers["/api/auth/cli/refresh"] = lambda _r: (401, {"error": "x"})
    assert main(["tasks", "list", "--app", app]) == 2
    assert len(_hits(fake_api, "/api/auth/cli/refresh")) == 1


def test_auth_endpoint_error_message_is_not_echoed(fake_api, cfg_home) -> None:
    fake_api.handlers["/api/auth/cli/token"] = lambda _r: (
        400,
        {"detail": {"code": "bad_request", "message": "verifier=SECRETVERIFIER"}},
    )
    with pytest.raises(authapi.ApiError) as exc:
        authapi.exchange(fake_api.url, "c", "v")
    assert "SECRETVERIFIER" not in str(exc.value)


def test_message_masked_before_truncate() -> None:
    jwt = "eyJhbGciOi.eyJzdWIiOiIxMjM0NTY3ODkwIn0.signaturepart"
    text = authapi._visible_message("y" * 190 + jwt)
    assert "eyJ" not in text


def test_resource_timeout_exits_3(fake_api, cfg_home, capsys, monkeypatch) -> None:
    app = fake_api.url
    _sign_in(app)

    def boom(*_a, **_k):
        raise urllib.error.URLError(TimeoutError("timed out"))

    monkeypatch.setattr(authapi._OPENER, "open", boom)
    assert main(["tasks", "list", "--app", app]) == 3


def test_incomplete_read_and_bad_utf8_are_fixed_errors(fake_api, cfg_home, capsys) -> None:
    app = fake_api.url
    _sign_in(app)
    fake_api.handlers["/api/tasks"] = lambda _r: (200, {"tasks": []})
    import http.client

    class Bad:
        def read(self):
            raise http.client.IncompleteRead(b"x")

        def close(self):
            pass

    assert authapi._error_detail(Bad()) == (None, None)  # type: ignore[arg-type]
    with pytest.raises(authapi.ApiError):
        authapi._parse_body(b"\xff\xfe")
    assert resources  # imported for patch targets


# --- COC-2269 r2 ---------------------------------------------------------------


def test_human_show_keeps_fields_after_authorization_string(fake_api, cfg_home, capsys) -> None:
    app = fake_api.url
    _sign_in(app)
    fake_api.handlers[STRATEGY] = lambda _r: (
        200,
        {"id": S1, "config": {"meta": {"note": "Authorization: Bearer x", "after": "KEEPME"}}},
    )
    assert main(["strategies", "show", S1, "--full", "--app", app]) == 0
    text = capsys.readouterr().out
    assert "KEEPME" in text
    assert "Bearer x" not in text


def test_token_shaped_json_keys_are_masked(fake_api, cfg_home, capsys) -> None:
    app = fake_api.url
    _sign_in(app)
    ref = "todo:1a2b3c4d-0000-4000-8000-000000000001"
    fake_api.handlers["/api/tasks/by-ref/" + ref.replace(":", "%3A")] = lambda _r: (
        200,
        {"id": "T1", "meta": {"coco_cli_SECRETKEY123": 1}},
    )
    assert main(["tasks", "show", ref, "--json", "--app", app]) == 0
    assert "SECRETKEY123" not in capsys.readouterr().out


def test_auth_endpoint_code_shaped_detail_is_not_echoed(fake_api, cfg_home) -> None:
    fake_api.handlers["/api/auth/cli/token"] = lambda _r: (400, {"detail": "login_code_abc123"})
    with pytest.raises(authapi.ApiError) as exc:
        authapi.exchange(fake_api.url, "c", "v")
    assert "abc123" not in str(exc.value)


def test_error_body_read_timeout_exits_3(fake_api, cfg_home, monkeypatch) -> None:
    app = fake_api.url
    _sign_in(app)

    class Slow(urllib.error.HTTPError):
        def read(self, *_a):
            raise TimeoutError("timed out")

    def boom(*_a, **_k):
        raise Slow("http://x", 503, "unavailable", {}, None)  # type: ignore[arg-type]

    monkeypatch.setattr(authapi._OPENER, "open", boom)
    assert main(["tasks", "list", "--app", app]) == 3


def test_refresh_403_with_message_is_backend_error_exit_1(fake_api, cfg_home) -> None:
    app = fake_api.url
    _sign_in(app)
    fake_api.handlers["/api/auth/cli/refresh"] = lambda _r: (403, {"detail": "Policy denied this"})
    assert main(["tasks", "list", "--app", app]) == 1


def test_masking_long_candidate_prefixes_is_fast() -> None:
    import time

    start = time.monotonic()
    authapi._visible_message("eyJ" * 200_000)
    assert time.monotonic() - start < 2


def test_long_jwt_tail_beyond_window_never_leaks() -> None:
    jwt = "eyJhbGciOi." + "a" * 2500 + ".sig"
    assert authapi._visible_message("denied " + jwt) == ""


def test_controls_do_not_consume_message_window() -> None:
    assert authapi._visible_message("\x01" * 3000 + "Policy denied") == "Policy denied"


def test_table_folded_authorization_continuation_is_masked(fake_api, cfg_home, capsys) -> None:
    app = fake_api.url
    _sign_in(app)
    fake_api.handlers["/api/tasks"] = lambda _r: (
        200,
        {"tasks": [{"ref": "T1", "boardStatus": "todo", "urgency": "-", "title": "Authorization:\nBearer SECRETCRED"}]},
    )
    assert main(["tasks", "list", "--app", app]) == 0
    assert "SECRETCRED" not in capsys.readouterr().out


def test_masked_keys_do_not_collide_or_stall() -> None:
    import time

    from coco.output import redact_obj

    got = redact_obj({"coco_cli_AAA": 1, "coco_cli_BBB": 2, "eyJ" * 100_000: 3})
    assert sorted(got.values()) == [1, 2, 3]
    start = time.monotonic()
    redact_obj({"eyJ" * 200_000: 1})
    assert time.monotonic() - start < 2


def test_cut_session_token_value_with_space_is_masked() -> None:
    assert authapi._visible_message('x "session_token":"abc secret' + "y" * 3000) == ""


def test_403_long_unbroken_message_is_backend_error(fake_api, cfg_home) -> None:
    app = fake_api.url
    _sign_in(app)
    fake_api.handlers["/api/auth/cli/refresh"] = lambda _r: (403, {"detail": "z" * 5000})
    assert main(["tasks", "list", "--app", app]) == 1

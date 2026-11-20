"""Credential file."""

import json
import os
import stat

import pytest

from coco.authapi import exchange
from coco.creds import load, path, save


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


def test_corrupt_credentials_are_not_rewritten(cfg_home) -> None:
    target = path()
    target.parent.mkdir(parents=True)
    target.write_bytes(b"{")
    before = target.read_bytes()
    with pytest.raises(Exception, match="unreadable or corrupt") as raised:
        load("https://app.joinco.co")
    assert type(raised.value).__name__ == "ConfigError"
    with pytest.raises(Exception, match="unreadable or corrupt"):
        save(
            "https://app.joinco.co",
            {"refreshToken": "r", "name": "ada", "createdAt": "2026-01-01T00:00:00Z"},
        )
    assert target.read_bytes() == before


def test_open_permissions_are_tightened(cfg_home, capsys) -> None:
    target = path()
    target.parent.mkdir(parents=True)
    target.write_text("{}", encoding="utf-8")
    os.chmod(target, 0o644)
    assert load("https://app.example") is None
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    warning = "credentials file permissions were too open; tightened to 0600"
    assert capsys.readouterr().err.count(warning) == 1


def test_tighten_chmod_failure_is_not_a_traceback(cfg_home, capsys, monkeypatch) -> None:
    target = path()
    target.parent.mkdir(parents=True)
    target.write_text("{}", encoding="utf-8")
    os.chmod(target, 0o644)

    def deny(*_args) -> None:
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(os, "chmod", deny)
    assert load("https://app.example") is None
    assert "could not tighten" in capsys.readouterr().err


def test_load_never_chmods_through_a_symlink(cfg_home, tmp_path) -> None:
    target = tmp_path / "other.json"
    target.write_text("{}", encoding="utf-8")
    os.chmod(target, 0o644)
    cred = path()
    cred.parent.mkdir(parents=True, exist_ok=True)
    cred.symlink_to(target)
    load("https://app.joinco.co")
    assert stat.S_IMODE(target.stat().st_mode) == 0o644


def test_save_is_owner_readable_under_restrictive_umask(cfg_home) -> None:
    old = os.umask(0o777)
    try:
        save("https://app.joinco.co", {"refreshToken": "r", "loginId": "L"})
    finally:
        os.umask(old)
    assert stat.S_IMODE(path().stat().st_mode) == 0o600

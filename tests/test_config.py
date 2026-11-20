"""App URL normalization and the config exit."""

import pytest

from coco.__main__ import main
from coco.config import normalize_app


def test_normalize_app_allows_https_and_loopback_http() -> None:
    assert normalize_app("https://app.joinco.co") == "https://app.joinco.co"
    assert normalize_app("http://localhost:3000") == "http://localhost:3000"
    assert normalize_app("http://127.0.0.1:9") == "http://127.0.0.1:9"
    assert normalize_app("http://[::1]:9") == "http://[::1]:9"
    assert normalize_app("  ") == "https://app.joinco.co"


def test_normalize_app_rejects_non_https_remote_urls() -> None:
    for bad in ("http://example.com", "ftp://x", "app.joinco.co"):
        with pytest.raises(Exception, match="must use https") as raised:
            normalize_app(bad)
        assert type(raised.value).__name__ == "ConfigError"
        assert str(raised.value) == (
            "app URL must use https (http is allowed only for localhost)"
        )


def test_main_rejects_cleartext_remote_app(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert main(["--app", "http://example.com", "whoami"]) == 5
    assert (
        "app URL must use https (http is allowed only for localhost)"
        in capsys.readouterr().err
    )


def test_normalize_app_malformed_ipv6_is_a_config_error() -> None:
    from coco.config import ConfigError

    with pytest.raises(ConfigError):
        normalize_app("http://[::1")

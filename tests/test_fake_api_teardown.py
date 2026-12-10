"""The fake API must not leak a slow handler's failure into later tests."""

from __future__ import annotations

import threading
import time
import urllib.request

import pytest
from conftest import serve_fake_api


def test_slow_handler_does_not_outlive_teardown(capfd) -> None:
    def slow(_request: dict) -> tuple[int, dict]:
        time.sleep(0.5)
        return 200, {}

    before = set(threading.enumerate())
    with serve_fake_api() as api:
        api.handlers["/slow"] = slow
        with pytest.raises(OSError):
            urllib.request.urlopen(api.url + "/slow", timeout=0.1)
    time.sleep(0.7)
    leaked = [t for t in threading.enumerate() if t not in before and t.is_alive()]
    assert leaked == []
    assert capfd.readouterr().err == ""

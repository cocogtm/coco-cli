"""Herdr pane reports follow the REPL, and stay quiet when the env is off."""

from __future__ import annotations

import os

from coco.authapi import AccessToken
from coco.creds import save
from coco.repl import Repl

_SOURCE = "--source coco-cli --agent coco"


def _install(tmp_path, monkeypatch):
    log = tmp_path / "herdr.log"
    script = tmp_path / "herdr"
    script.write_text(
        "#!/bin/bash\n"
        f"printf '%s\\n' \"$*\" >> {log}\n"
    )
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    return log


def _run(fake_ws, fake_api) -> int:
    save(fake_ws.url, {"refreshToken": "coco_cli_RT"})
    lines = iter(["hello", "/quit"])
    return Repl(
        fake_ws.url,
        read_line=lambda _prompt: next(lines),
        access=AccessToken(fake_api.url, "coco_cli_RT"),
    ).run()


def test_herdr_reports_idle_working_and_release(
    fake_ws, fake_api, cfg_home, tmp_path, monkeypatch
) -> None:
    log = _install(tmp_path, monkeypatch)
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("HERDR_PANE_ID", "p1")
    assert _run(fake_ws, fake_api) == 0
    lines = log.read_text().splitlines()
    assert lines == [
        f"pane report-agent {_SOURCE} --state idle p1",
        f"pane report-agent {_SOURCE} --state working p1",
        f"pane report-agent {_SOURCE} --state idle p1",
        f"pane release-agent {_SOURCE} p1",
    ]
    for line in lines:
        assert line.endswith(" p1")
        assert _SOURCE in line
    blob = "\n".join(lines)
    assert "coco_cli_RT" not in blob
    assert "jwt2" not in blob
    assert "hello" not in blob


def test_herdr_inactive_without_env(
    fake_ws, fake_api, cfg_home, tmp_path, monkeypatch
) -> None:
    from coco import herdr

    log = _install(tmp_path, monkeypatch)
    monkeypatch.delenv("HERDR_ENV", raising=False)
    monkeypatch.setenv("HERDR_PANE_ID", "p1")
    assert _run(fake_ws, fake_api) == 0
    assert not log.exists()
    herdr.report("bogus")
    assert not log.exists()


def test_no_test_reaches_the_real_herdr() -> None:
    """conftest takes the herdr env away: Repl.run() in a test never reports to the developer's pane."""
    from coco import herdr

    assert "HERDR_ENV" not in os.environ and "HERDR_PANE_ID" not in os.environ
    assert herdr._pane_id() is None

"""A close the reader already recorded outranks a line that happens to be complete (no socket needed)."""

from __future__ import annotations

import asyncio

import pytest

from coco.authapi import AccessToken
from coco.config import Exit
from coco.creds import load, save
from coco.repl import Repl
from coco.ws_client import TokenExpired, classify_close

_REVOKED = "CLI login revoked"


class _Client:
    def __init__(self, first_close=None) -> None:
        self.first_close = first_close
        self.gone = asyncio.Event()

    def close_error(self):
        return None if self.first_close is None else classify_close(*self.first_close)

    async def close(self) -> None:
        pass


def _repl(app: str, **kwargs) -> Repl:
    save(app, {"refreshToken": "coco_cli_RT"})
    return Repl(app, access=AccessToken(app, "coco_cli_RT"), **kwargs)


def test_completed_card_read_loses_to_a_recorded_expiry_close(cfg_home) -> None:
    repl = _repl("http://x.invalid")

    async def go():
        repl._client = _Client((4401, "Token expired"))
        fut = asyncio.get_running_loop().create_future()
        watching = asyncio.create_task(repl._watch(fut, idle=False))
        await asyncio.sleep(0)  # the watcher is parked on both
        repl._client.gone.set()
        fut.set_result("y")  # the card answer was read in the same wakeup
        return await watching

    with pytest.raises(TokenExpired):
        asyncio.run(go())


def test_completed_idle_read_with_an_expiry_close_is_still_returned(cfg_home) -> None:
    repl = _repl("http://x.invalid")

    async def go():
        repl._client = _Client((4401, "Token expired"))
        fut = asyncio.get_running_loop().create_future()
        watching = asyncio.create_task(repl._watch(fut, idle=True))
        await asyncio.sleep(0)  # the watcher is parked on both
        repl._client.gone.set()
        fut.set_result("hello")
        return await watching

    assert asyncio.run(go()) == "hello"  # the next turn reconnects; idle keeps its line


def test_revoke_recorded_after_the_last_watch_never_reaches_dispatch(cfg_home, monkeypatch) -> None:
    app = "http://x.invalid"
    repl = _repl(app)
    client = _Client()
    repl._client = client
    dispatched: list[str] = []

    lines = iter(["/attach file.txt", "/quit"])

    async def prompt():
        client.first_close = (4401, _REVOKED)  # recorded after the watcher's final check
        return next(lines)

    async def no_refresh(_n):
        return None

    monkeypatch.setattr(repl, "_prompt", prompt)
    monkeypatch.setattr(repl, "_refresh_if_low", no_refresh)
    monkeypatch.setattr(repl, "_attach", dispatched.append)  # the upload handler
    monkeypatch.setattr(repl, "_report", lambda *_a, **_k: None)
    assert repl.run() == Exit.AUTH
    assert dispatched == []
    assert load(app) is None

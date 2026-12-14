"""COC-2374: edit the line, paste several lines and use the history, on a real pty."""

from __future__ import annotations

import os
import time

import pytest
from test_pty import _Session, one_origin  # noqa: F401 - one_origin is a fixture

from coco.creds import save


class _Terminal(_Session):
    """A terminal that marks a paste only while the program asks for it, as real ones do."""

    def type(self, data: bytes) -> None:
        os.write(self.fd, data)

    def paste(self, text: str) -> None:
        data = text.replace("\n", "\r").encode()
        on, off = (self.output.rfind(b"\x1b[?2004" + end) for end in (b"h", b"l"))
        self.type(b"\x1b[200~" + data + b"\x1b[201~" if on > off else data)

    def settle(self, seconds: float = 0.5) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.read()


def _chats(fake_ws) -> list[str]:
    return [f["message"] for c in fake_ws.conns for f in c["frames"] if f.get("type") == "chat"]


@pytest.fixture
def terminal(fake_ws, fake_api, one_origin, cfg_home):  # noqa: F811
    save(one_origin, {"refreshToken": "coco_cli_RT"})
    session = _Terminal(one_origin)
    try:
        session.wait_for(b"> ")
        yield session
    finally:
        os.close(session.fd)


@pytest.mark.parametrize("end", ["", "\n"], ids=["open-end", "trailing-line-break"])
def test_a_paste_with_three_lines_is_one_message_sent_by_enter(terminal, fake_ws, end) -> None:
    terminal.paste("one\ntwo\nthree" + end)
    terminal.settle()
    assert _chats(fake_ws) == []  # the paste alone sends nothing
    for line in (b"one", b"two", b"three"):
        assert line in terminal.output
    terminal.type(b"\r")
    terminal.wait_for(b"hi there")
    terminal.settle()
    assert _chats(fake_ws) == ["one\ntwo\nthree"]

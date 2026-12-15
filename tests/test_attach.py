"""/attach uploads a CSV through the signed-URL flow and queues it for the next chat."""

from __future__ import annotations

import hashlib
import os
import re

import pytest

CSV = b"email\na@example.com\n"
JWT = "jwt2.payload.sig"


def _wire(api, status=201, fail_upload=None):
    api.handlers["/api/files/uploads"] = lambda _r: (
        fail_upload or status,
        {"fileId": "F1", "uploadUrl": f"{api.url}/put/F1", "expiresInSeconds": 60},
    )
    api.handlers["/put/F1"] = lambda _r: (200, {})
    api.handlers["/api/files/F1/complete"] = lambda _r: (200, {"id": "F1"})


def _files(api) -> list[dict]:
    return [r for r in api.requests if r["path"].startswith(("/api/files", "/put"))]


def _csv(tmp_path, name="leads.csv", data=CSV):
    path = tmp_path / name
    path.write_bytes(data)
    return path


def test_attach_happy_path(drive, fake_api, tmp_path, capsys) -> None:
    _wire(fake_api)
    path = _csv(tmp_path)
    _c, frames, _p, _s = drive([], [], replies=0, mode=[f"/attach {path}"])
    reqs = _files(fake_api)
    assert [(r["method"], r["path"]) for r in reqs] == [
        ("POST", "/api/files/uploads"),
        ("PUT", "/put/F1"),
        ("POST", "/api/files/F1/complete"),
    ]
    assert reqs[0]["body"] == {"filename": "leads.csv", "mimeType": "text/csv", "sizeBytes": len(CSV)}
    assert reqs[0]["headers"]["Authorization"] == f"Bearer {JWT}"
    assert reqs[1]["raw"] == CSV
    assert reqs[1]["headers"]["Content-Type"] == "text/csv"
    assert "Authorization" not in reqs[1]["headers"]
    assert reqs[2]["body"] == {"sha256": hashlib.sha256(CSV).hexdigest()}
    chat = next(f for f in frames if f["type"] == "chat")
    assert chat["attachments"] == [
        {
            "fileId": "F1",
            "displayName": "leads.csv",
            "mimeType": "text/csv",
            "sizeBytes": len(CSV),
            "kind": "upload",
        }
    ]
    shown = capsys.readouterr()
    assert JWT not in shown.out + shown.err
    assert "/put/F1" not in shown.out + shown.err


def test_queue_cleared_after_chat(drive, fake_api, tmp_path) -> None:
    _wire(fake_api)
    path = _csv(tmp_path)
    _c, frames, _p, _s = drive([], ["again"], replies=0, mode=[f"/attach {path}"])
    chats = [f for f in frames if f["type"] == "chat"]
    assert "attachments" in chats[0] and "attachments" not in chats[1]


def test_attach_without_path_lists_queue(drive, fake_api, tmp_path, capsys) -> None:
    _wire(fake_api)
    path = _csv(tmp_path)
    drive([], [], replies=0, mode=[f"/attach {path}", "/attach"])
    assert "queued: leads.csv" in capsys.readouterr().out


def test_refused_before_any_http(drive, fake_api, tmp_path, capsys) -> None:
    _wire(fake_api)
    real = _csv(tmp_path)
    link = tmp_path / "link.csv"
    link.symlink_to(real)
    fifo = tmp_path / "pipe.csv"
    os.mkfifo(fifo)
    big = tmp_path / "big.csv"
    with open(big, "wb") as handle:
        handle.truncate(10_485_760 + 1)
    txt = _csv(tmp_path, "notes.txt")
    lines = [f"/attach {p}" for p in (link, fifo, big, txt, tmp_path, tmp_path / "gone.csv")]
    drive([], [], replies=0, mode=lines)
    assert _files(fake_api) == []
    assert capsys.readouterr().err.count("cannot attach") == 6


def test_413_maps_to_too_large(drive, fake_api, tmp_path, capsys) -> None:
    _wire(fake_api, fail_upload=413)
    path = _csv(tmp_path)
    _c, frames, _p, _s = drive([], [], replies=0, mode=[f"/attach {path}"])
    assert "file too large" in capsys.readouterr().err
    assert "attachments" not in next(f for f in frames if f["type"] == "chat")


def test_remote_http_upload_url_refused(cfg_home) -> None:
    import pytest

    from coco import files

    with pytest.raises(files.AttachError):
        files._put("http://127.0.0.1:1", "http://evil.example/put/F1", b"x")


def test_read_errors_become_attach_errors(tmp_path, monkeypatch) -> None:
    import os

    import pytest

    from coco import files

    with pytest.raises(files.AttachError):
        files.read_csv("bad\0name.csv")
    path = _csv(tmp_path)
    real = os.fstat

    def boom(fd):
        raise OSError("io")

    monkeypatch.setattr(os, "fstat", boom)
    with pytest.raises(files.AttachError):
        files.read_csv(str(path))
    monkeypatch.setattr(os, "fstat", real)


def test_queue_kept_when_chat_send_fails(cfg_home) -> None:
    import asyncio

    from coco.authapi import AuthError
    from coco.repl import Repl
    from coco.ws_client import WsClosed

    class Stub:
        closed = False
        session_token = None
        first_close = None

        async def send(self, _frame: dict) -> None:
            raise WsClosed("gone")

        async def close(self) -> None:
            return None

    repl = Repl("http://127.0.0.1:1", read_line=lambda _p: "")
    repl.attachments = [{"fileId": "F1", "displayName": "a.csv", "sizeBytes": 1}]
    repl._client = Stub()  # type: ignore[assignment]

    class NoAuth:
        def seconds_left(self) -> float:
            return 3600.0

        def get(self) -> str:
            raise AuthError("stop")

    repl.access = NoAuth()  # type: ignore[assignment]
    asyncio.run(repl._turn("hi"))
    assert repl.attachments and repl.attachments[0]["fileId"] == "F1"


def _finder(path) -> str:
    """The text that a drag from the Finder gives: a `\\` before each space or bracket, and a space at the end."""
    return re.sub(r"([ ()'&])", r"\\\1", str(path)) + " "


@pytest.mark.parametrize(
    "typed",
    [_finder, lambda p: f"'{p}'", lambda p: f'"{p}"', str],
    ids=["finder", "single-quotes", "double-quotes", "plain"],
)
def test_attach_takes_a_path_from_the_finder_or_in_quotes(drive, fake_api, tmp_path, capsys, typed) -> None:
    _wire(fake_api)
    path = _csv(tmp_path, "My file (2).csv")
    _c, frames, _p, _s = drive([], [], replies=0, mode=[f"/attach {typed(path)}"])
    assert "attached: My file (2).csv (" in capsys.readouterr().out
    chat = next(f for f in frames if f["type"] == "chat")
    assert [item["displayName"] for item in chat["attachments"]] == ["My file (2).csv"]


def test_a_path_that_cannot_be_read_says_why(drive, fake_api, tmp_path, capsys) -> None:
    _wire(fake_api)
    gone = tmp_path / "gone file.csv"
    drive([], [], replies=0, mode=[f"/attach {_finder(gone)}", f"/attach '{gone}'", f"/attach {tmp_path}/x.txt"])
    shown = capsys.readouterr().err
    assert shown.count(f"cannot attach: no such file: {gone}") == 2
    assert f"cannot attach: only .csv files: {tmp_path}/x.txt" in shown
    assert _files(fake_api) == []


@pytest.mark.parametrize(
    ("typed", "path"),
    [
        ("/tmp/x/My\\ file.csv", "/tmp/x/My file.csv"),
        ("/tmp/x/My\\ file.csv ", "/tmp/x/My file.csv"),
        ("'/tmp/x/My file.csv'", "/tmp/x/My file.csv"),
        ('"/tmp/x/My file.csv"', "/tmp/x/My file.csv"),
        ("/tmp/x/My file.csv", "/tmp/x/My file.csv"),
        ("/tmp/x/Bob's\\ file.csv", "/tmp/x/Bob's file.csv"),
        ("/tmp/x/Bob's file.csv", "/tmp/x/Bob's file.csv"),
        ("'/tmp/x/a.csv", "'/tmp/x/a.csv"),
    ],
)
def test_the_path_is_read_as_a_shell_would_read_one_word(typed, path) -> None:
    from coco import files

    assert files.attach_path(typed) == path


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every file")
def test_a_file_without_read_permission_says_so(tmp_path) -> None:
    from coco import files

    path = _csv(tmp_path)
    path.chmod(0)
    with pytest.raises(files.AttachError, match=f"^no permission to read: {re.escape(str(path))}$"):
        files.read_csv(str(path))

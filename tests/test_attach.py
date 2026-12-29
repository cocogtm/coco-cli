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
        lost = False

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


# --- one upload for each file, and none left after --clear (COC-2432) --------------------------


def _count_uploads(api, deleted=(200, {"success": True})) -> None:
    """Each upload gets its own id: F1, F2, ... and can be listed until it is deleted."""
    ids: list[str] = []
    gone: list[str] = []

    def create(_req):
        file_id = f"F{len(ids) + 1}"
        ids.append(file_id)
        api.handlers[f"/put/{file_id}"] = lambda _r: (200, {})
        api.handlers[f"/api/files/{file_id}/complete"] = lambda _r: (200, {"id": file_id})

        def delete(_r):
            if deleted[0] == 200:
                gone.append(file_id)
            return deleted

        api.handlers[f"/api/files/{file_id}"] = delete
        return 201, {"fileId": file_id, "uploadUrl": f"{api.url}/put/{file_id}"}

    api.handlers["/api/files/uploads"] = create
    api.handlers["/api/files"] = lambda _r: (200, {"files": [
        {"fileId": i, "originalFilename": "leads.csv", "status": "ready"} for i in ids if i not in gone
    ]})
    api.gone = gone


def _calls(api, method: str) -> list[str]:
    return [r["path"] for r in api.requests if r["method"] == method and r["path"].startswith("/api/files")]


def _sent_ids(frames: list[dict]) -> list[list[str]]:
    return [[a["fileId"] for a in f.get("attachments", [])] for f in frames if f["type"] == "chat"]


def test_clear_deletes_the_upload(drive, fake_api, tmp_path, capsys) -> None:
    _count_uploads(fake_api)
    path = _csv(tmp_path)
    _c, frames, _p, _s = drive([], [], replies=0, mode=[f"/attach {path}", "/attach --clear", "/attach --clear"])
    assert _calls(fake_api, "DELETE") == ["/api/files/F1"]
    assert _sent_ids(frames) == [[]]
    shown = capsys.readouterr().out
    assert "removed from your next message and deleted from Coco: leads.csv" in shown
    assert "no file is queued" in shown


def test_a_file_that_was_cleared_is_uploaded_again(drive, fake_api, tmp_path) -> None:
    _count_uploads(fake_api)
    path = _csv(tmp_path)
    _c, frames, _p, _s = drive([], [], replies=0, mode=[f"/attach {path}", "/attach --clear", f"/attach {path}"])
    assert _calls(fake_api, "DELETE") == ["/api/files/F1"]
    assert _sent_ids(frames) == [["F2"]]


@pytest.mark.parametrize("answer", [(500, {}), (200, {})], ids=["error", "not-confirmed"])
def test_a_delete_that_fails_is_said_and_the_file_is_not_sent(drive, fake_api, tmp_path, capsys, answer) -> None:
    _count_uploads(fake_api, deleted=answer)
    path = _csv(tmp_path)
    _c, frames, _p, _s = drive([], [], replies=0, mode=[f"/attach {path}", "/attach --clear"])
    assert _sent_ids(frames) == [[]]
    shown = capsys.readouterr()
    assert "leads.csv is still in Coco" in shown.err and "coco files delete F1" in shown.err
    assert "removed from your next message: leads.csv" in shown.out


def test_an_upload_that_is_gone_already_counts_as_deleted(drive, fake_api, tmp_path, capsys) -> None:
    _count_uploads(fake_api, deleted=(404, {"detail": "file not found"}))
    path = _csv(tmp_path)
    drive([], [], replies=0, mode=[f"/attach {path}", "/attach --clear"])
    shown = capsys.readouterr()
    assert "still in Coco" not in shown.err
    assert "removed from your next message and deleted from Coco: leads.csv" in shown.out


def test_clear_never_deletes_a_file_of_the_library(drive, fake_api, tmp_path, capsys) -> None:
    fake_api.handlers["/api/files"] = lambda _r: (200, {"files": [
        {"fileId": "L1", "originalFilename": "old.csv", "status": "ready", "mimeType": "text/csv"}]})
    drive([], [], replies=0, mode=["/attach --library", "1", "/attach --clear"])
    assert _calls(fake_api, "DELETE") == []
    assert "removed from your next message: old.csv" in capsys.readouterr().out


def test_the_same_file_twice_is_one_upload(drive, fake_api, tmp_path, capsys) -> None:
    _count_uploads(fake_api)
    path = _csv(tmp_path)
    _c, frames, _p, _s = drive([], [], replies=0, mode=[f"/attach {path}", f"/attach {path}"])
    assert _calls(fake_api, "POST") == ["/api/files/uploads", "/api/files/F1/complete"]
    assert _sent_ids(frames) == [["F1"]]
    assert "already attached: leads.csv" in capsys.readouterr().out


def test_a_changed_file_or_another_name_is_a_new_upload(drive, fake_api, tmp_path) -> None:
    _count_uploads(fake_api)
    first, other = _csv(tmp_path), _csv(tmp_path, "other.csv")
    changed = tmp_path / "new"
    changed.mkdir()
    lines = [f"/attach {p}" for p in (first, other, _csv(changed, data=CSV + b"b@example.com\n"))]
    _c, frames, _p, _s = drive([], [], replies=0, mode=lines)
    assert _sent_ids(frames) == [["F1", "F2", "F3"]]


def test_a_sent_file_is_used_again_and_clear_leaves_it(drive, fake_api, tmp_path) -> None:
    """The first chat message has this file: a second one takes the same upload, and nothing deletes it."""
    _count_uploads(fake_api)
    path = _csv(tmp_path)
    _c, frames, _p, _s = drive(
        [], [f"/attach {path}", "again", f"/attach {path}", "/attach --clear"], replies=0, mode=[f"/attach {path}"]
    )
    assert _sent_ids(frames) == [["F1"], ["F1"]]
    assert _calls(fake_api, "DELETE") == []


def test_a_sent_file_that_is_no_longer_in_coco_is_uploaded_again(drive, fake_api, tmp_path) -> None:
    _count_uploads(fake_api)
    path = _csv(tmp_path)
    fake_api.handlers["/api/files"] = lambda _r: (200, {"files": []})  # deleted in the web app
    _c, frames, _p, _s = drive([], [f"/attach {path}", "again"], replies=0, mode=[f"/attach {path}"])
    assert _sent_ids(frames) == [["F1"], ["F2"]]



def test_clear_keeps_a_file_when_the_send_failed_after_the_write(drive, fake_api, tmp_path, monkeypatch) -> None:
    """The server may have saved that message with its file, so the upload must stay in Coco."""
    from coco.ws_client import WsClient, WsClosed

    real_send = WsClient.send

    async def write_then_fail(self, frame: dict) -> None:
        await real_send(self, frame)
        if frame.get("type") == "chat":
            raise WsClosed("connection closed")

    monkeypatch.setattr(WsClient, "send", write_then_fail)
    _count_uploads(fake_api)
    _c, frames, _p, _s = drive([], ["/attach --clear"], replies=0, mode=[f"/attach {_csv(tmp_path)}"])
    assert _sent_ids(frames) == [["F1"]]
    assert _calls(fake_api, "DELETE") == []

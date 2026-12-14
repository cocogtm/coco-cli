"""COC-2379: list, download, rename, delete and attach the files that are in Coco."""

from __future__ import annotations

import io
import json
import os
import signal
import threading
from pathlib import Path

import pytest
from test_line_editing import _CTRL_C, _ENTER, _Terminal
from test_pty import one_origin  # noqa: F401 - a fixture

from coco.__main__ import main
from coco.creds import save

LEADS = "1a2b3c4d-0000-4000-8000-000000000001"
TWIN = "1a2b9999-0000-4000-8000-000000000002"
REPORT = "5e6f7a8b-0000-4000-8000-000000000003"
CSV = b"email\na@example.com\n"
PDF = b"%PDF-1.7 \x00\xff\r\n"
BODIES = {LEADS: CSV, TWIN: b"x\n", REPORT: PDF}
SIGNATURE = "X-Amz-Signature=5ignature"


def _file(ident: str, name: object, mime: str = "text/csv", kind: str = "upload", **extra) -> dict:
    return {
        "fileId": ident, "originSessionId": None, "kind": kind, "status": "ready",
        "originalFilename": name, "displayName": name, "mimeType": mime,
        "sizeBytes": len(BODIES.get(ident, b"")), "sha256": None, "createdBy": "user",
        "createdAt": "2026-12-14T09:30:00Z", "deletedAt": None, "metadata": {}, **extra,
    }


class _Keyboard(io.StringIO):
    def isatty(self) -> bool:
        return True


class _Library:
    """The fake API with three files, and the storage behind its signed addresses."""

    def __init__(self, api, capsys, monkeypatch, folder: Path) -> None:
        self.api, self.capsys, self.monkeypatch, self.folder = api, capsys, monkeypatch, folder
        self.files = [
            _file(LEADS, "leads.csv"), _file(TWIN, "twin.csv"),
            _file(REPORT, "report.pdf", "application/pdf", "artifact"),
        ]
        api.handlers["/api/files"] = lambda _req: (200, {"files": self.files})
        for ident, body in BODIES.items():
            api.handlers[f"/api/files/{ident}"] = lambda req, ident=ident: self.change(req, ident)
            self.sign(ident, f"{api.url}/signed/{ident}?{SIGNATURE}")
            self.store(ident, (body,), len(body))

    def change(self, req: dict, ident: str) -> tuple[int, dict]:
        if req["method"] == "DELETE":
            return 200, {"success": True}
        row = next(row for row in self.files if row["fileId"] == ident)
        return 200, {**row, "displayName": req["body"]["displayName"]}

    def sign(self, ident: str, url: object) -> None:
        self.api.handlers[f"/api/files/{ident}/download-url"] = lambda _req: (
            200, {"downloadUrl": url, "expiresInSeconds": 300}
        )

    def store(self, ident: str, parts, length: int | None, status: int = 200, **headers) -> None:
        """`parts` is a tuple or a generator of bytes, not a list: that would be JSON."""
        extra = headers if length is None else {"Content-Length": length, **headers}
        self.api.handlers[f"/signed/{ident}"] = lambda _req: (status, parts, extra)

    def run(self, *argv: str, typed: str = "y\n", terminal: bool = True):
        self.monkeypatch.setattr("sys.stdin", (_Keyboard if terminal else io.StringIO)(typed))
        code = main(["files", *argv, "--app", self.api.url])
        shown = self.capsys.readouterr()
        assert SIGNATURE not in shown.out + shown.err
        return code, shown.out, shown.err

    def writes(self) -> list[tuple]:
        return [
            (row["method"], row["path"], row["body"])
            for row in self.api.requests
            if row["method"] != "GET" and row["path"].startswith("/api/files")
        ]

    def saved(self) -> dict[str, bytes]:
        """Each file in the folder of the user, hidden files too."""
        return {p.name: p.read_bytes() for p in self.folder.iterdir()}


@pytest.fixture
def library(fake_api, cfg_home, capsys, monkeypatch, tmp_path):
    folder = tmp_path / "work"
    folder.mkdir()
    monkeypatch.chdir(folder)
    save(fake_api.url, {"refreshToken": "coco_cli_RT"})
    return _Library(fake_api, capsys, monkeypatch, folder)


# --- list, rename, delete ------------------------------------------------------------------


def test_list_shows_each_file(library) -> None:
    code, out, _err = library.run("list")
    assert code == 0
    assert out.splitlines() == [
        f"{LEADS}\t2026-12-14 09:30 UTC\t{len(CSV)} B\tleads.csv",
        f"{TWIN}\t2026-12-14 09:30 UTC\t2 B\ttwin.csv",
        f"{REPORT}\t2026-12-14 09:30 UTC\t{len(PDF)} B\treport.pdf",
    ]


def test_list_json_is_the_answer_of_the_server(library) -> None:
    code, out, _err = library.run("list", "--json")
    assert code == 0
    assert json.loads(out) == {"files": library.files}


def test_list_cleans_the_names_and_says_when_it_is_empty(library, monkeypatch) -> None:
    library.files = [_file(LEADS, "a\x1b[31m\nb coco_cli_secret")]
    assert library.run("list")[1].endswith("\ta[31m b ***\n")
    library.files = []
    assert library.run("list") == (0, "", "")
    monkeypatch.setattr("sys.stdout.isatty", lambda: True, raising=False)
    assert library.run("list")[1] == "no files found\n"


CHANGES = [
    (("rename", LEADS, " new.csv "), "rename file 'leads.csv' to 'new.csv'? [y/N] ",
     "renamed file 'leads.csv' to 'new.csv'\n",
     ("PATCH", f"/api/files/{LEADS}", {"displayName": "new.csv"})),
    (("delete", LEADS),
     "This cannot be undone: delete file 'leads.csv' from your workspace? [y/N] ",
     "deleted file 'leads.csv'\n", ("DELETE", f"/api/files/{LEADS}", None)),
]
each_change = pytest.mark.parametrize(
    "argv,question,result,write", CHANGES, ids=[row[0][0] for row in CHANGES]
)


@each_change
def test_a_change_names_the_file_and_asks_first(library, argv, question, result, write) -> None:
    code, out, err = library.run(*argv, typed="n\n")
    assert (code, out, err) == (0, "", question + "cancelled\n")
    assert library.writes() == []
    assert library.run(*argv) == (0, result, question)
    assert library.writes() == [write]


@each_change
def test_without_a_terminal_a_change_needs_yes(library, argv, question, result, write) -> None:
    code, out, err = library.run(*argv, typed="", terminal=False)
    assert (code, out) == (1, "")
    assert "pass --yes" in err
    assert library.writes() == []
    code, out, _err = library.run(*argv, "--yes", "--json", typed="", terminal=False)
    assert code == 0
    assert json.loads(out) == library.change({"method": write[0], "body": write[2]}, LEADS)[1]
    assert library.writes() == [write]


def test_a_delete_that_the_server_does_not_confirm_is_an_error(library) -> None:
    library.api.handlers[f"/api/files/{LEADS}"] = lambda _req: (200, {"success": False})
    code, out, err = library.run("delete", LEADS)
    assert (code, out) == (1, "")
    assert "did not confirm" in err


@pytest.mark.parametrize("name", ["", "  ", "a/b.csv", "a\\b.csv", "x" * 256])
def test_a_name_that_the_server_would_change_is_refused(library, name) -> None:
    code, _out, err = library.run("rename", LEADS, name)
    assert code == 1
    assert "[y/N]" not in err
    assert library.writes() == []


# --- short id ------------------------------------------------------------------------------


@pytest.mark.parametrize("argv", [("delete",), ("rename", "n.csv"), ("download",)], ids=lambda a: a[0])
def test_a_short_id_finds_one_file_or_lists_the_matches(library, argv) -> None:
    sub, *rest = argv
    code, out, err = library.run(sub, "1a2b", *rest)
    assert (code, out) == (1, "")
    assert err.splitlines() == [
        "2 files match '1a2b'; type more characters of the id:",
        f"{LEADS}\tupload\tleads.csv", f"{TWIN}\tupload\ttwin.csv",
    ]
    assert "too short" in library.run(sub, "1a2", *rest)[2]
    assert library.run(sub, "ffff", *rest)[2] == "no file matches 'ffff'; see `coco files list`\n"
    assert library.writes() == [] and library.saved() == {}
    assert library.run(sub, "1A2B3", *rest)[0] == 0


# --- download ------------------------------------------------------------------------------


def test_download_saves_the_file_and_says_where(library) -> None:
    code, out, err = library.run("download", REPORT)
    assert (code, err) == (0, "")
    assert out == f"saved: {library.folder}/report.pdf ({len(PDF)} B)\n"
    assert library.saved() == {"report.pdf": PDF}


def test_download_to_a_path_or_a_folder(library) -> None:
    sub = library.folder / "sub"
    sub.mkdir()
    assert library.run("download", LEADS, "-o", "sub")[0] == 0
    assert library.run("download", LEADS, "--output", "sub/.mine")[0] == 0
    assert {p.name: p.read_bytes() for p in sub.iterdir()} == {"leads.csv": CSV, ".mine": CSV}
    for path in ("gone/x.csv", "gone/"):
        code, _out, err = library.run("download", LEADS, "-o", path)
        assert (code, err) == (1, "no such folder: gone\n")


def test_the_token_goes_to_the_api_and_never_to_the_signed_address(library) -> None:
    library.run("download", LEADS)
    sent = {r["path"].split("?")[0]: r["headers"] for r in library.api.requests}
    assert sent[f"/api/files/{LEADS}/download-url"]["Authorization"].startswith("Bearer ")
    signed = sent[f"/signed/{LEADS}"]
    assert "Authorization" not in signed and "Cookie" not in signed


def test_a_redirect_of_the_signed_address_is_not_followed(library) -> None:
    library.store(LEADS, (), 0, 302, Location=f"{library.api.url}/elsewhere?{SIGNATURE}")
    code, out, err = library.run("download", LEADS)
    assert (code, out) == (1, "")
    assert err == "download from 127.0.0.1 failed (HTTP 302)\n"
    assert not [r for r in library.api.requests if r["path"].startswith("/elsewhere")]
    assert library.saved() == {}


@pytest.mark.parametrize(
    "url", ["http://evil.example/x", "ftp://127.0.0.1/x", "file:///etc/passwd", "http://[bad", "", None, 7]
)
def test_only_a_https_address_is_opened(library, url) -> None:
    library.sign(LEADS, f"{url}?{SIGNATURE}" if isinstance(url, str) and url else url)
    code, out, err = library.run("download", LEADS)
    assert (code, out) == (1, "")
    assert len(err.splitlines()) == 1
    assert library.saved() == {}


@pytest.mark.parametrize("status", [403, 404, 500])
def test_a_storage_error_names_only_the_host(library, status) -> None:
    library.store(LEADS, (SIGNATURE.encode(),), None, status)
    assert library.run("download", LEADS) == (
        1, "", f"download from 127.0.0.1 failed (HTTP {status})\n"
    )
    assert library.saved() == {}


@pytest.mark.parametrize(
    "parts,length",
    [((CSV[:5],), len(CSV)), ((CSV[:5],), 5), ((CSV, b"more"), len(CSV) + 4), ((CSV, b"more"), None)],
    ids=["cut", "short", "long", "long-without-length"],
)
def test_a_size_that_does_not_match_is_an_error(library, parts, length) -> None:
    library.store(LEADS, parts, length)
    code, out, err = library.run("download", LEADS)
    assert (code, out) == (1, "")
    assert "size does not match" in err and "leads.csv" in err
    assert library.saved() == {}


def test_a_big_file_gets_a_line_before_it_arrives(library) -> None:
    big = b"x" * (2 * 1024 * 1024)
    library.files[0]["sizeBytes"] = len(big)
    library.store(LEADS, (big,), len(big))
    code, _out, err = library.run("download", LEADS)
    assert (code, err) == (0, "downloading leads.csv (2.0 MB)...\n")
    assert library.saved() == {"leads.csv": big}


# --- an existing file ----------------------------------------------------------------------


def test_an_existing_file_is_replaced_only_after_a_yes(library) -> None:
    mine = library.folder / "leads.csv"
    mine.write_text("mine")
    mine.chmod(0o600)
    for typed in ("n\n", "\n", ""):
        code, out, err = library.run("download", LEADS, typed=typed)
        assert (code, out) == (0, "")
        assert err.startswith(f"{mine} exists. Replace it? [y/N] ")
        assert library.saved() == {"leads.csv": b"mine"}
    assert not [r for r in library.api.requests if r["path"].startswith("/signed")]
    assert library.run("download", LEADS)[0] == 0
    assert library.saved() == {"leads.csv": CSV}
    assert mine.stat().st_mode & 0o777 == 0o600


def test_without_a_terminal_an_existing_file_stays(library) -> None:
    (library.folder / "leads.csv").write_text("mine")
    code, out, err = library.run("download", LEADS, terminal=False)
    assert (code, out) == (1, "")
    assert "exists" in err and "-o" in err and "[y/N]" not in err
    assert library.saved() == {"leads.csv": b"mine"}


def test_a_link_or_a_pipe_is_never_replaced(library) -> None:
    (library.folder / "real").write_text("mine")
    (library.folder / "leads.csv").symlink_to("real")
    os.mkfifo(library.folder / "pipe")
    for argv in ((), ("-o", "pipe")):
        code, _out, err = library.run("download", LEADS, *argv)
        assert code == 1
        assert "not a normal file" in err
    assert (library.folder / "real").read_text() == "mine"


@pytest.mark.parametrize("links", [True, False], ids=["hard-links", "no-hard-links"])
def test_a_file_that_appears_during_the_download_stays(library, monkeypatch, links) -> None:
    def body():
        (library.folder / "leads.csv").write_text("mine")
        yield CSV

    def no_links(*_args, **_kwargs):
        raise PermissionError(1, "Operation not permitted")

    if not links:
        monkeypatch.setattr(os, "link", no_links)
        assert library.run("download", TWIN)[0] == 0  # the normal case works there too
        (library.folder / "twin.csv").unlink()
    library.store(LEADS, body(), len(CSV))
    code, out, err = library.run("download", LEADS)
    assert (code, out) == (1, "")
    assert "exists" in err
    assert library.saved() == {"leads.csv": b"mine"}


def test_without_hard_links_the_name_is_taken_before_the_rename(library, monkeypatch) -> None:
    def no_links(*_args, **_kwargs):
        raise PermissionError(1, "Operation not permitted")

    def replace(_temporary, path) -> None:
        with pytest.raises(FileExistsError):  # no other program can create it now
            os.close(os.open(path, os.O_CREAT | os.O_EXCL))
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(os, "link", no_links)
    monkeypatch.setattr(os, "replace", replace)
    code, out, err = library.run("download", LEADS)
    assert (code, out) == (1, "")
    assert err == f"cannot write {library.folder}/leads.csv: Input/output error\n"
    assert library.saved() == {}


# --- the name from the server --------------------------------------------------------------


@pytest.mark.parametrize(
    "name,safe",
    [
        ("../../x", "x"), ("/etc/passwd", "passwd"), ("C:\\Users\\ada\\q.csv", "q.csv"), ("C:q.csv", "q.csv"),
        ("..\\..\\x.csv", "x.csv"), (".bashrc", "bashrc"), ("\x00.\x1b.profile", "profile"),
        ("a\x1b[31m\nb\N{RIGHT-TO-LEFT OVERRIDE}.csv", "a[31mb.csv"), (" . .x", "x"),
        ("K\xe4ufer 1.csv", "K\xe4ufer 1.csv"),
        ("", "coco-file"), ("..", "coco-file"), ("a/", "coco-file"), ("\n", "coco-file"), (None, "coco-file"),
    ],
)
def test_only_a_safe_base_name_is_used(library, name, safe) -> None:
    library.files[0].update(displayName=name, originalFilename=None)
    code, out, _err = library.run("download", LEADS)
    assert code == 0
    assert library.saved() == {safe: CSV}
    assert out == f"saved: {library.folder}/{safe} ({len(CSV)} B)\n"


def test_a_long_name_keeps_its_end(library) -> None:
    library.files[0]["displayName"] = "\xfc" * 255 + ".csv"
    assert library.run("download", LEADS)[0] == 0
    (name,) = library.saved()
    assert name.startswith("\xfc\xfc") and name.endswith("\xfc.csv")


# --- Ctrl-C --------------------------------------------------------------------------------


def _half_then_ctrl_c(library, seen: list):
    """The first bytes arrive, then the user presses Ctrl-C; the rest would come much later."""
    main_thread, stop = threading.main_thread().ident, threading.Event()

    def body():
        yield CSV[:5]
        for _ in range(500):
            if library.saved():
                break
            stop.wait(0.01)
        seen.append(set(library.saved()))
        signal.pthread_kill(main_thread, signal.SIGINT)
        stop.wait(1)
        yield CSV[5:]

    library.store(LEADS, body(), len(CSV))


def test_ctrl_c_stops_the_download_and_leaves_nothing(library) -> None:
    seen: list = []
    _half_then_ctrl_c(library, seen)
    code, out, err = library.run("download", LEADS)
    assert (code, out) == (130, "")
    assert err == "cancelled; no file was saved\n"
    assert len(seen[0]) == 1 and "leads.csv" not in seen[0]  # only the temporary file was there
    assert library.saved() == {}


# --- the chat: /download -------------------------------------------------------------------


def _ready(ident: str, name: str, size: int | None = None) -> dict:
    size = len(BODIES[ident]) if size is None else size
    return {"type": "artifact_ready", "file": {
        "fileId": ident, "displayName": name, "mimeType": "text/csv", "sizeBytes": size, "kind": "artifact",
    }}


TWO = [_ready(LEADS, "leads.csv"), _ready(REPORT, "report.pdf")]


def test_file_ready_names_the_command(library, drive) -> None:
    drive(TWO, [], replies=0)
    err = library.capsys.readouterr().err
    assert "File ready: leads.csv (artifact, 20 B) - save it: /download - open in web: " in err
    assert "File ready: report.pdf (artifact, 13 B) - save it: /download 2 - open in web: " in err


@pytest.mark.parametrize(
    "line,name,body",
    [
        ("/download", "report.pdf", PDF), ("/download 1", "leads.csv", CSV),
        ("/download 2", "report.pdf", PDF), ("/download Leads.csv", "leads.csv", CSV),
    ],
)
def test_download_in_the_chat(library, drive, line, name, body) -> None:
    _c, frames, _p, _s = drive(TWO, [line], replies=0)
    shown = library.capsys.readouterr()
    assert f"saved: {library.folder}/{name} ({len(body)} B)\n" in shown.out
    assert SIGNATURE not in shown.out + shown.err
    assert library.saved() == {name: body}
    assert [f["message"] for f in frames if f["type"] == "chat"] == ["hello"]


def test_an_unknown_choice_lists_the_files_of_the_chat(library, drive) -> None:
    drive(TWO, ["/download 3", "/new", "/download"], replies=0)
    err = library.capsys.readouterr().err
    assert "no file '3' in this chat; its files are:\n1. leads.csv\n2. report.pdf\n" in err
    assert "no file in this chat yet" in err  # /new forgets them
    assert library.saved() == {}


def test_open_knows_the_files_of_the_chat(library, drive) -> None:
    rows = [
        {"role": "user", "content": "go", "attachments": [TWO[0]["file"]]},
        {"role": "assistant", "content": "done", "artifacts": [TWO[1]["file"], "junk", {"fileId": 7}]},
    ]
    library.api.handlers["/api/sessions/A/messages"] = lambda _req: (200, {"messages": rows})
    drive([], [], replies=0, mode=["/open A", "/download", "/open C9", "/download"])
    shown = library.capsys.readouterr()
    assert "files in this chat: 1 (save the last one: /download)" in shown.out
    assert shown.err.count("no file in this chat yet") == 1
    assert library.saved() == {"report.pdf": PDF}


def test_the_chat_asks_before_it_replaces_a_file(library, drive) -> None:
    (library.folder / "leads.csv").write_text("mine")
    question = f"{library.folder}/leads.csv exists. Replace it? [y/N] "
    _c, _f, prompts, _s = drive(TWO[:1], ["/download", "n"], replies=0)
    assert question in prompts
    assert library.saved() == {"leads.csv": b"mine"}
    drive(TWO[:1], ["/download"], replies=0, interactive=False)
    assert "exists" in library.capsys.readouterr().err
    assert library.saved() == {"leads.csv": b"mine"}
    drive(TWO[:1], ["/download", "y"], replies=0)
    assert library.saved() == {"leads.csv": CSV}


def test_ctrl_c_stops_only_the_download_of_the_chat(library, drive) -> None:
    seen: list = []
    _half_then_ctrl_c(library, seen)
    code, frames, _p, _s = drive(TWO[:1], ["/download", "again"], replies=0)
    assert code == 0
    assert "cancelled; no file was saved" in library.capsys.readouterr().err
    assert len(seen[0]) == 1
    assert library.saved() == {}
    assert [f["message"] for f in frames if f["type"] == "chat"] == ["hello", "again"]


def test_an_unknown_size_in_the_frame_is_not_a_mismatch(library, drive) -> None:
    drive([_ready(LEADS, "leads.csv", 0)], ["/download"], replies=0)  # the server sends 0 for unknown
    assert library.saved() == {"leads.csv": CSV}


# --- the chat: /attach --library and --clear -----------------------------------------------


def _attachment(ident: str, name: str, mime: str = "text/csv", kind: str = "upload") -> dict:
    return {
        "fileId": ident, "displayName": name, "mimeType": mime,
        "sizeBytes": len(BODIES.get(ident, b"")), "kind": kind,
    }


def test_attach_from_the_library_sends_what_the_web_app_sends(library, drive) -> None:
    _c, frames, prompts, _s = drive(
        [], ["again"], replies=0, mode=["/attach --library", "9", "2", "/attach --library", "2"]
    )
    shown = library.capsys.readouterr()
    assert "1. leads.csv (20 B)\n2. twin.csv (2 B)\n" in shown.out
    assert "report.pdf" not in shown.out  # the web app attaches only CSV files
    assert "type a number from 1 to 2" in shown.err
    assert "attached: twin.csv (2 bytes)" in shown.out
    assert prompts.count("attach file number (empty cancels): ") == 3
    chats = [f for f in frames if f["type"] == "chat"]
    assert chats[0]["attachments"] == [_attachment(TWIN, "twin.csv")]  # chosen twice, sent once
    assert "attachments" not in chats[1]


def test_the_library_offers_the_files_that_are_csv_for_the_web_app(library, drive) -> None:
    library.files = [
        _file(LEADS, "renamed", "application/vnd.ms-excel", originalFilename="Leads.CSV"),
        _file(TWIN, "no ending"), _file(REPORT, "chart.png", "image/png", "artifact"),
        _file("7", "late.csv", status="pending"),
    ]
    drive([], [], replies=0, mode=["/attach --library", ""])
    out = library.capsys.readouterr().out
    assert "1. renamed (20 B)\n2. no ending (2 B)\n" in out
    assert "chart.png" not in out and "late.csv" not in out


def test_an_empty_library_and_a_failed_list(library, drive) -> None:
    library.files = []
    drive([], [], replies=0, mode=["/attach --library"])
    assert "no CSV files in Coco yet" in library.capsys.readouterr().out
    library.api.handlers["/api/files"] = lambda _req: (503, {"detail": "file storage is not configured"})
    drive([], [], replies=0, mode=["/attach --library"])
    assert "could not load the files: HTTP 503: file storage" in library.capsys.readouterr().err


def test_without_a_terminal_the_library_is_only_listed(library, drive) -> None:
    _c, frames, prompts, _s = drive(
        [], [], replies=0, mode=["/attach --library"], interactive=False
    )
    assert "1. leads.csv (20 B)" in library.capsys.readouterr().out
    assert "attach file number (empty cancels): " not in prompts
    assert "attachments" not in next(f for f in frames if f["type"] == "chat")


def test_clear_removes_the_queued_files(library, drive) -> None:
    _c, frames, _p, _s = drive(
        [], [], replies=0, mode=["/attach --library", "1", "/attach --clear", "/attach --clear"]
    )
    out = library.capsys.readouterr().out
    assert "removed from your next message: leads.csv\n" in out
    assert "no file is queued\n" in out
    assert "attachments" not in next(f for f in frames if f["type"] == "chat")


# --- on a real terminal --------------------------------------------------------------------


def test_ctrl_c_at_a_question_keeps_the_session(library, fake_ws, one_origin) -> None:  # noqa: F811
    async def on_chat(ws, _frame: dict) -> None:
        await ws.send(json.dumps(TWO[0]))
        await ws.send(json.dumps({"type": "complete", "conversationId": "C1", "message": "hi there"}))

    fake_ws.on_chat = on_chat
    save(one_origin, {"refreshToken": "coco_cli_RT"})
    (library.folder / "leads.csv").write_text("mine")
    terminal = _Terminal(one_origin)
    try:
        terminal.wait_for(b"> ")
        terminal.send("go")
        for line, question in ((b"/download", b"Replace it?"), (b"/attach --library", b"file number")):
            start = len(terminal.output)
            terminal.type(line, _ENTER)
            terminal.wait_after(start, question)
            terminal.settle()
            terminal.type(_CTRL_C)
            terminal.wait_after(start, b"cancelled")
            terminal.settle()
        start = len(terminal.output)
        terminal.type("/download", _ENTER)
        terminal.wait_after(start, b"Replace it?")
        terminal.settle()
        terminal.type("y", _ENTER)
        terminal.wait_after(start, b"saved: ")
        terminal.settle()
        terminal.type("/quit", _ENTER)
        assert terminal.finish() == 0
        terminal.assert_restored()
    finally:
        os.close(terminal.fd)
    assert library.saved() == {"leads.csv": CSV}

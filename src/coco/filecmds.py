"""The files that are in Coco: list, download, rename and delete them, or attach one to a message.

A download trusts nothing that comes with the file: not its name, not its size and not its address.
"""

from __future__ import annotations

import http.client
import ntpath
import os
import secrets
import shutil
import stat
import sys
import unicodedata
import urllib.error
import urllib.request
from contextlib import suppress

from coco import authapi, cards, files, resources, strategies
from coco.authapi import AccessToken, ApiError
from coco.config import Exit
from coco.output import _size, clean, err, out, redact_text

CANCELLED = "cancelled; no file was saved"
YES = frozenset({"y", "yes"})
_SIGINT = 130
_CHUNK = 64 * 1024
_BIG = 1024 * 1024  # from this size on, a line says that the download runs
_MAX_NAME = 255  # characters on the server, bytes on most disks


class FileError(ApiError):
    """A download or a choice that cannot go on; the commands show it like an API error."""


# --- the files of the server ---------------------------------------------------------------


def known(row: object) -> dict | None:
    """One file as the CLI uses it: with a `name`, as the web app picks it. None: not usable."""
    if not isinstance(row, dict) or not isinstance(row.get("fileId"), str) or not row["fileId"]:
        return None
    names = (row.get("displayName"), row.get("originalFilename"))
    return {**row, "name": next((n for n in names if isinstance(n, str) and n), "")}


def _rows(payload: object) -> list[dict]:
    return [row for item in resources._rows(payload, "files") if (row := known(item))]


def shown(row: dict) -> str:
    """The name for the screen: one clean line."""
    return resources._title(row) or "Untitled file"


def _bytes(row: dict) -> int | None:
    """The size that the server promises; it sends 0 when it does not know it."""
    size = row.get("sizeBytes")
    return size if type(size) is int and size > 0 else None


def line(row: dict) -> str:
    return f"{shown(row)} ({_size(_bytes(row) or 0)})"


def library(access: AccessToken, timeout: float) -> list[dict]:
    """The files that can be attached: ready, and CSV by the rule of the web app (isCsvFile)."""
    return [
        row
        for row in _rows(access.request("GET", "/api/files", timeout=timeout))
        if row.get("status") == "ready" and (
            row.get("mimeType") == "text/csv"
            or str(row.get("originalFilename") or row["name"]).lower().endswith(".csv")
        )
    ]


def queued(item: dict) -> str:
    return f"{shown({'name': item['displayName']})} ({item['sizeBytes']} bytes)"


def of_history(history: object) -> list[dict]:
    """The files that Coco made in an opened chat, oldest first."""
    found = []
    for message in resources._rows(history, "messages"):
        found += [row for item in resources._rows(message, "artifacts") if (row := known(item))]
    return found


def attachment(row: dict) -> dict:
    """What the web app sends for a file of the library (fileRecordToAttachment)."""
    return {
        "fileId": row["fileId"],
        "displayName": row["name"] or "Untitled CSV",
        "mimeType": row.get("mimeType") or "text/csv",
        "sizeBytes": _bytes(row) or 0,
        "kind": row.get("kind") or "upload",
    }


def choose(of_chat: list[dict], which: str) -> dict:
    """The file that `/download` means: the last one, or one by its number or name."""
    if not of_chat:
        raise FileError("no file in this chat yet; `coco files list` shows all your files")
    if not which:
        return of_chat[-1]
    number = cards._index(which, 1, len(of_chat))
    if number is not None:
        return of_chat[number - 1]
    named = [r for r in of_chat if which.casefold() in (r["name"].casefold(), shown(r).casefold())]
    if named:
        return named[-1]
    rows = [f"{number}. {shown(row)}" for number, row in enumerate(of_chat, 1)]
    raise FileError("\n".join([f"no file '{cards._clip(which, 40)}' in this chat; its files are:", *rows]))


# --- download ------------------------------------------------------------------------------


def safe_name(name: str) -> str:
    """Only the base name, without control or invisible characters and without a dot in front."""
    name = "".join(ch for ch in name if unicodedata.category(ch)[0] != "C")
    name = ntpath.basename(name).strip().lstrip(". ")  # ntpath: it knows /, \\ and C:
    stem, end = os.path.splitext(name)
    end = end if len(end.encode()) <= 20 else ""
    stem = name.removesuffix(end).encode()[: _MAX_NAME - len(end.encode())].decode(errors="ignore")
    return stem + end or "coco-file"


def target(row: dict, output: str | None = None) -> tuple[str, bool]:
    """(where the file goes, True when a file is there already)."""
    path = output or ""
    if not path or os.path.isdir(path):
        path = os.path.join(path, safe_name(row["name"]))
    folder = os.path.dirname(path)
    if folder and not os.path.isdir(folder):
        raise FileError(f"no such folder: {folder}")
    path = os.path.join(os.path.realpath(folder), os.path.basename(path))
    try:
        mode = os.lstat(path).st_mode
    except FileNotFoundError:
        return path, False
    except (OSError, ValueError):
        raise FileError(f"cannot write {path}") from None
    if not stat.S_ISREG(mode):
        raise FileError(f"{path} exists and is not a normal file. Nothing was replaced")
    return path, True


def in_the_way(path: str) -> FileError:
    return FileError(f"{path} exists. Nothing was replaced")


def question(path: str) -> str:
    return clean(redact_text(f"{path} exists. Replace it? [y/N] "))


def signed_url(access: AccessToken, row: dict) -> object:
    answer = access.request("GET", f"/api/files/{resources._quote(row['fileId'])}/download-url")
    return answer.get("downloadUrl") if isinstance(answer, dict) else None


def save(app: str, url: object, row: dict, path: str, replace: bool) -> str:
    """Download to a temporary file beside `path`, then rename it. Returns the line for the user.

    Call it on the main thread: Ctrl-C then ends the wait for the network, and the temporary file goes.
    """
    size = _bytes(row)
    if size is None or size >= _BIG:
        err(f"downloading {shown(row)}" + (f" ({_size(size)})..." if size else "..."))
    temporary = os.path.join(os.path.dirname(path), f".coco-{secrets.token_hex(8)}.part")
    try:
        with open(temporary, "xb") as handle:
            if replace:
                shutil.copymode(path, temporary)  # a private file stays private
            count = _receive(app, url, handle, row)
        _put_in_place(temporary, path, replace)
    except OSError as exc:
        raise FileError(f"cannot write {path}: {exc.strerror}") from None
    finally:
        with suppress(OSError):
            os.unlink(temporary)
    return f"saved: {path} ({_size(count)})"


def _put_in_place(temporary: str, path: str, replace: bool) -> None:
    if not replace:
        try:
            os.link(temporary, path)  # unlike a rename, it never replaces a file that came meanwhile
            return
        except FileExistsError:
            raise in_the_way(path) from None
        except OSError:  # a disk without hard links: take the name first, then rename over it
            _rename_to_new(temporary, path)
            return
    os.replace(temporary, path)


def _rename_to_new(temporary: str, path: str) -> None:
    try:
        open(path, "xb").close()
    except FileExistsError:
        raise in_the_way(path) from None
    try:
        os.replace(temporary, path)
    except BaseException:  # also Ctrl-C: the empty file must not stay
        with suppress(OSError):
            os.unlink(path)
        raise


def _receive(app: str, url: object, handle, row: dict) -> int:
    """Write the bytes of the signed address to `handle`. No token, no redirect, no address in an error."""
    try:
        url, host = files.signed_address(app, url)
    except ValueError:
        raise FileError("the download address is not https") from None
    count, expected = 0, _bytes(row)
    try:
        with authapi._OPENER.open(urllib.request.Request(url), timeout=60) as response:
            sizes = {expected, response.length} - {None}
            while chunk := response.read(_CHUNK):
                count += len(chunk)
                if sizes and count > max(sizes):
                    break
                try:
                    handle.write(chunk)
                except OSError as exc:  # a full disk is not a network error
                    raise FileError(f"cannot write the file: {exc.strerror}") from None
    except urllib.error.HTTPError as exc:
        exc.close()
        raise FileError(f"download from {host} failed (HTTP {exc.code})") from None
    except (OSError, http.client.HTTPException, ValueError):
        raise FileError(f"download from {host} failed") from None
    if sizes - {count}:
        raise FileError(f"the size does not match: {shown(row)} is not complete or not the right file. "
                        "No file was saved; try again")
    return count


def delete(access: AccessToken, file_id: str) -> object:
    answer = access.request("DELETE", f"/api/files/{resources._quote(file_id)}")
    if not (isinstance(answer, dict) and answer.get("success") is True):
        raise FileError("the server did not confirm the delete; look at `coco files list`")
    return answer


# --- the commands --------------------------------------------------------------------------


def run(app: str, args) -> int:
    return resources.guarded(app, lambda access: _COMMANDS[args.sub](access, args))


def _find(access: AccessToken, ref: str) -> dict:
    ref = ref.strip()
    resources._long_enough(ref, "file")
    rows = _rows(access.request("GET", "/api/files"))
    return resources._one_match(ref, rows, ("file", "files"), ("fileId", "kind"))


def _list(access: AccessToken, args) -> int:
    payload = access.request("GET", "/api/files")
    if args.json:
        resources.print_json(payload)
        return Exit.OK
    rows = _rows(payload)
    if not rows:
        resources._say_empty("no files found")
    for row in rows:
        when = strategies._when(row.get("createdAt"))
        out("\t".join((resources._cell(row, "fileId"), when, _size(_bytes(row) or 0), shown(row))))
    return Exit.OK


def _download(access: AccessToken, args) -> int:
    try:
        row = _find(access, args.id)
        path, exists = target(row, args.output)
        if exists:
            if not resources._interactive():
                raise FileError(f"{in_the_way(path)}; -o gives the file another name")
            sys.stderr.write(question(path))
            sys.stderr.flush()
            try:
                answer = input()
            except EOFError:
                answer = ""
            if answer.strip().casefold() not in YES:
                err(CANCELLED)
                return Exit.OK
        out(save(access.app, signed_url(access, row), row, path, exists))
    except KeyboardInterrupt:
        err(CANCELLED)
        return _SIGINT
    return Exit.OK


def _rename(access: AccessToken, args) -> int:
    name = args.name.strip()
    if not name:
        raise FileError("Name is required")
    if "/" in name or "\\" in name or len(name) > _MAX_NAME:  # the server would cut it and not say so
        raise FileError(f"A name has no / and no \\, and at most {_MAX_NAME} characters")
    row = _find(access, args.id)
    change = f"file '{shown(row)}' to '{name}'"
    return _change(access, args, row, f"rename {change}", "PATCH", {"displayName": name}, f"renamed {change}")


def _delete(access: AccessToken, args) -> int:
    row = _find(access, args.id)
    text = f"This cannot be undone: delete file '{shown(row)}' from your workspace"
    return _change(access, args, row, text, "DELETE", None, f"deleted file '{shown(row)}'")


def _change(access: AccessToken, args, row: dict, text: str, method: str, body, done: str) -> int:
    stopped = resources.confirm(f"{text}? [y/N] ", args.yes)
    if stopped is not None:
        return stopped
    if method == "DELETE":
        answer = delete(access, row["fileId"])
    else:
        answer = access.request(method, f"/api/files/{resources._quote(row['fileId'])}", body)
    if args.json:
        resources.print_json(answer)
    else:
        out(done)
    return Exit.OK


_COMMANDS = {"list": _list, "download": _download, "rename": _rename, "delete": _delete}

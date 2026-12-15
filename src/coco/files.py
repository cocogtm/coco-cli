"""CSV attachments: signed-URL upload as the web app does (files.py routes on the backend)."""

from __future__ import annotations

import errno
import hashlib
import http.client
import os
import re
import stat
import urllib.error
import urllib.parse
import urllib.request

from coco import authapi
from coco.config import _LOCAL_HOSTS

MAX_BYTES = 10_485_760


class AttachError(Exception):
    pass


def attach_path(text: str) -> str:
    """The path in `/attach <text>`: in quotes, as the Finder gives it (`My\\ file.csv`), or plain."""
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "'\"":
        return text[1:-1]
    return re.sub(r"\\(.)", r"\1", text)


def _why(exc: OSError) -> str:
    if exc.errno in (errno.ENOENT, errno.ENOTDIR):
        return "no such file"
    if exc.errno in (errno.EACCES, errno.EPERM):
        return "no permission to read"
    return "cannot read file"


def read_csv(path: str) -> tuple[bytes, str]:
    """Return (bytes, basename) of a regular, non-symlink .csv no larger than the cap."""
    name = os.path.basename(path)
    if not name.lower().endswith(".csv"):
        raise AttachError(f"only .csv files: {path}")
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            raise AttachError(f"not a regular file: {path}")
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise AttachError(f"not a regular file: {path}")
            if info.st_size > MAX_BYTES:
                raise AttachError("file too large (10 MiB max)")
            data = handle.read(MAX_BYTES + 1)
    except OSError as exc:
        raise AttachError(f"{_why(exc)}: {path}") from None
    except ValueError:
        raise AttachError("cannot read file") from None
    if len(data) > MAX_BYTES:
        raise AttachError("file too large (10 MiB max)")
    return data, name


def _api(call, *args) -> dict:
    try:
        return call(*args, resource=True)
    except authapi.AuthError as exc:  # the cause stays: `coco ask` chooses its exit code by it
        raise AttachError("authentication failed; run `coco login`") from exc
    except authapi.ApiError as exc:
        text = str(exc)
        if text.startswith("HTTP 413"):
            raise AttachError("file too large") from exc
        if text.startswith("HTTP 503"):
            raise AttachError("file storage not configured") from exc
        raise AttachError(text) from exc


def signed_address(app: str, url: object) -> tuple[str, str]:
    """(full address, host). ValueError when it is not https (http: only a local test server)."""
    url = url if isinstance(url, str) else ""
    if url.startswith("/"):
        url = app.rstrip("/") + url
    parts = urllib.parse.urlsplit(url)
    local = parts.scheme == "http" and parts.hostname in _LOCAL_HOSTS
    if not parts.hostname or not (parts.scheme == "https" or local):
        raise ValueError("not https")
    return url, parts.hostname


def _put(app: str, url: str, data: bytes) -> None:
    try:
        url, host = signed_address(app, url)
    except ValueError:
        raise AttachError("upload URL is not https") from None
    # signed URL: never send our bearer token to it
    request = urllib.request.Request(
        url, data=data, headers={"Content-Type": "text/csv"}, method="PUT"
    )
    try:
        with authapi._OPENER.open(request, timeout=60):
            return
    except (urllib.error.URLError, OSError, http.client.HTTPException):
        raise AttachError(f"upload to {host} failed") from None


def upload(app: str, token: str, path: str) -> dict:
    data, name = read_csv(path)
    created = _api(
        authapi._post_json,
        app.rstrip("/") + "/api/files/uploads",
        {"filename": name, "mimeType": "text/csv", "sizeBytes": len(data)},
        token,
    )
    file_id = created.get("fileId") or created.get("id")
    upload_url = created.get("uploadUrl")
    if not isinstance(file_id, str) or not file_id or not isinstance(upload_url, str):
        raise AttachError("invalid response")
    _put(app, upload_url, data)
    quoted = urllib.parse.quote(file_id, safe="")
    _api(
        authapi._post_json,
        app.rstrip("/") + f"/api/files/{quoted}/complete",
        {"sha256": hashlib.sha256(data).hexdigest()},
        token,
    )
    return {
        "fileId": file_id,
        "displayName": name,
        "mimeType": "text/csv",
        "sizeBytes": len(data),
        "kind": "upload",
    }

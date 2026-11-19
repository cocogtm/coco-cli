"""On-disk refresh credentials. The access JWT is never written."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

_KEEP = ("refreshToken", "loginId", "name", "createdAt")


def path() -> Path:
    configured = os.environ.get("XDG_CONFIG_HOME")
    root = Path(configured) if configured else Path.home() / ".config"
    return root / "coco" / "credentials.json"


def _keep(entry: dict) -> dict:
    kept: dict = {}
    for key in _KEEP:
        if key not in entry:
            continue
        value = entry[key]
        if key == "loginId" and value is None:
            continue
        kept[key] = value
    return kept


def _read_store() -> dict[str, dict]:
    target = path()
    try:
        text = target.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return {}
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return {}
    if not isinstance(data, dict):
        return {}
    store: dict[str, dict] = {}
    for key, entry in data.items():
        if isinstance(key, str) and isinstance(entry, dict):
            store[key] = _keep(entry)
    return store


def _write_store(store: dict[str, dict]) -> None:
    target = path()
    directory = target.parent
    directory.mkdir(parents=True, mode=0o700, exist_ok=True)
    os.chmod(directory, 0o700)
    descriptor, tmp_name = tempfile.mkstemp(prefix=".credentials-", dir=directory)
    temporary = Path(tmp_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            os.chmod(temporary, 0o600)
            json.dump(store, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    except Exception:
        if temporary.exists():
            temporary.unlink()
        raise
    os.chmod(target, 0o600)


def load(app: str) -> dict | None:
    entry = _read_store().get(app)
    if entry is None:
        return None
    return dict(entry)


def save(app: str, entry: dict) -> None:
    store = _read_store()
    store[app] = _keep(entry)
    _write_store(store)


def delete(app: str) -> bool:
    store = _read_store()
    if app not in store:
        return False
    del store[app]
    _write_store(store)
    return True

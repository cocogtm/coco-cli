"""On-disk refresh credentials. The access JWT is never written."""

from __future__ import annotations

import json
import os
import stat
import tempfile
from pathlib import Path

from coco.config import ConfigError
from coco.output import err

_KEEP = ("refreshToken", "loginId", "name", "createdAt", "workspace")
_WORKSPACE = ("orgId", "tenantId", "name")  # the choice of `coco workspace switch`
_CORRUPT = "credentials file is unreadable or corrupt; fix or remove it"
_UNWRITABLE = "cannot write credentials"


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


def _tighten(target: Path) -> None:
    try:
        if target.is_symlink():
            return  # never chmod through a link to someone else's file
        if stat.S_IMODE(target.stat().st_mode) & 0o077:
            os.chmod(target, 0o600)
            err("credentials file permissions were too open; tightened to 0600")
        directory = target.parent
        if stat.S_IMODE(directory.stat().st_mode) & 0o077:
            os.chmod(directory, 0o700)
    except OSError as exc:
        err(f"could not tighten credentials permissions: {exc.strerror or exc}")


def _read_store() -> dict[str, dict]:
    target = path()
    try:
        text = target.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeError):
        raise ConfigError(_CORRUPT) from None
    _tighten(target)
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        raise ConfigError(_CORRUPT) from None
    if not isinstance(data, dict):
        raise ConfigError(_CORRUPT)
    store: dict[str, dict] = {}
    for key, entry in data.items():
        if isinstance(key, str) and isinstance(entry, dict):
            store[key] = _keep(entry)
    return store


def _discard(temporary: Path | None) -> None:
    if temporary is None or not temporary.exists():
        return
    try:
        temporary.unlink()
    except OSError:
        return


def _write_store(store: dict[str, dict]) -> None:
    target = path()
    directory = target.parent
    temporary: Path | None = None
    try:
        directory.mkdir(parents=True, mode=0o700, exist_ok=True)
        os.chmod(directory, 0o700)
        descriptor, tmp_name = tempfile.mkstemp(prefix=".credentials-", dir=directory)
        temporary = Path(tmp_name)
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(store, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
        temporary = None
    except OSError:
        _discard(temporary)
        raise ConfigError(_UNWRITABLE) from None
    except Exception:
        _discard(temporary)
        raise


def load(app: str) -> dict | None:
    entry = _read_store().get(app)
    if entry is None:
        return None
    return dict(entry)


def save(app: str, entry: dict) -> None:
    try:
        store = _read_store()
    except ConfigError:
        # A missing path (parent is not a directory) is a write failure.
        # An existing file stays corrupt and is never rewritten.
        if path().exists():
            raise
        store = {}
    store[app] = _keep(entry)
    _write_store(store)


def workspace(entry: dict | None) -> dict | None:
    """The workspace that the user chose; None is the workspace of the login.

    A choice that is not readable is an error: the login workspace would be the wrong place for a write.
    """
    chosen = entry.get("workspace") if isinstance(entry, dict) else None
    if chosen is None:
        return None
    if not isinstance(chosen, dict) or not all(isinstance(chosen.get(k), str) and chosen[k] for k in _WORKSPACE):
        raise ConfigError("the workspace in the credentials file is not readable; run `coco login` again")
    return {key: chosen[key] for key in _WORKSPACE}


def choose_workspace(app: str, refresh_token: str, chosen: dict | None) -> bool:
    """Keep the choice with its login; False when another login is stored by now."""
    store = _read_store()
    entry = store.get(app)
    if entry is None or entry.get("refreshToken") != refresh_token:
        return False
    entry.pop("workspace", None)
    if chosen is not None:
        entry["workspace"] = {key: chosen[key] for key in _WORKSPACE}
    _write_store(store)
    return True


def delete(app: str, only_if_refresh: str | None = None) -> bool:
    """Remove the entry; with `only_if_refresh`, only while that refresh token is still stored."""
    store = _read_store()
    if app not in store:
        return False
    if only_if_refresh is not None and store[app].get("refreshToken") != only_if_refresh:
        return False
    del store[app]
    _write_store(store)
    return True

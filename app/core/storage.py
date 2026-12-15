"""Uploaded files on local disk (`settings.uploads_dir`; a Docker volume in production).

Plumbing only: features decide what may be stored (type, size) and keep the returned key in their
own table. Keys are generated here, never taken from the client, so a key cannot leave the folder.
"""

import secrets
from pathlib import Path

from app.core.config import get_settings


def _folder(area: str) -> Path:
    folder = Path(get_settings().uploads_dir) / area
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _path(area: str, key: str) -> Path:
    if not key or "/" in key or "\\" in key or key.startswith("."):
        raise ValueError("Bad storage key")
    return _folder(area) / key


def save(area: str, data: bytes, extension: str) -> str:
    """Write `data` under a new random name in `area`; returns the key to keep."""
    key = f"{secrets.token_hex(16)}{extension}"
    _path(area, key).write_bytes(data)
    return key


def path_of(area: str, key: str) -> Path:
    return _path(area, key)


def delete(area: str, key: str | None) -> None:
    """Remove a stored file; a missing file is not an error."""
    if key:
        _path(area, key).unlink(missing_ok=True)

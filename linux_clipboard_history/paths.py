"""XDG paths used by the application."""

from __future__ import annotations

import logging
import os
import stat
from pathlib import Path

log = logging.getLogger(__name__)

APP_DIR_NAME = "linux-clipboard-history"


def _xdg_dir(env_var: str, default: str) -> Path:
    value = os.environ.get(env_var) or os.path.expanduser(default)
    return Path(value)


def _runtime_base(fallback: Path | None = None) -> Path:
    """Return a per-user runtime base directory.

    Prefer ``XDG_RUNTIME_DIR`` (created by the login session with mode 0700,
    owned by the user). When it is unset, fall back to ``/tmp/<uid>`` but treat
    it as untrusted: ``/tmp`` is world-writable, so another user could have
    pre-created a directory at that predictable path. Create it with mode 0700
    and refuse to use it unless it is a real directory owned by us with no
    access for group or other. Clipboard capture spools briefly land here, so
    the permission check matters for privacy.
    """
    xdg = os.environ.get("XDG_RUNTIME_DIR")
    if xdg:
        return Path(xdg)

    if fallback is None:
        fallback = Path(f"/tmp/{os.getuid()}")
    try:
        # Create it ourselves if it does not exist; fails if a symlink or file
        # already occupies the path.
        fallback.mkdir(mode=0o700, exist_ok=True)
    except FileExistsError:
        pass
    except OSError as exc:
        raise RuntimeError(
            f"XDG_RUNTIME_DIR is unset and {fallback} could not be created: {exc}"
        ) from exc

    try:
        info = os.lstat(fallback)
    except OSError as exc:
        raise RuntimeError(f"Cannot stat runtime fallback {fallback}: {exc}") from exc

    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise RuntimeError(
            f"Runtime fallback {fallback} is not a plain directory; "
            "set XDG_RUNTIME_DIR"
        )
    if info.st_uid != os.getuid():
        raise RuntimeError(
            f"Runtime fallback {fallback} is not owned by this user; "
            "set XDG_RUNTIME_DIR"
        )
    if info.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        # Tighten overly permissive modes on a directory we own rather than
        # leaking clipboard spools to other users.
        try:
            os.chmod(fallback, 0o700)
        except OSError as exc:
            raise RuntimeError(
                f"Runtime fallback {fallback} is accessible to other users "
                f"and could not be tightened: {exc}"
            ) from exc
        log.warning("Tightened permissions on %s to 0700", fallback)

    return fallback


DATA_DIR = _xdg_dir("XDG_DATA_HOME", "~/.local/share") / APP_DIR_NAME
CONFIG_DIR = _xdg_dir("XDG_CONFIG_HOME", "~/.config") / APP_DIR_NAME
RUNTIME_DIR = _runtime_base() / APP_DIR_NAME

DB_PATH = DATA_DIR / "history.db"
CONFIG_PATH = CONFIG_DIR / "config.json"

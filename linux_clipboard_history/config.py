"""Small JSON configuration file, with environment overrides."""

from __future__ import annotations

import json
import logging
import os
import tempfile
from pathlib import Path
from typing import Any

from .paths import CONFIG_PATH

log = logging.getLogger(__name__)

DEFAULTS: dict[str, Any] = {
    # "auto" copies the selected entry, closes the popup and pastes it at the
    # cursor; "copy" only puts it back on the clipboard.
    "paste_mode": "auto",
    # "auto" uses Ctrl+Shift+V in X11 terminals and Ctrl+V elsewhere.
    "paste_shortcut": "auto",
    # "auto" picks the best backend for the session: the XWayland mirror on
    # GNOME Wayland, Gdk.Clipboard on X11.
    "monitor": "auto",
    "max_items": 50,
    "close_on_focus_loss": True,
}

_VALID = {
    "paste_mode": {"copy", "auto"},
    "paste_shortcut": {"auto", "ctrl+v", "ctrl+shift+v"},
    "monitor": {"auto", "gdk", "xwayland", "wl-paste"},
}


def _validate(cfg: dict[str, Any]) -> dict[str, Any]:
    out = dict(DEFAULTS)
    for key, value in cfg.items():
        if key in out:
            out[key] = value
        else:
            log.warning("Ignoring unknown config key %r", key)

    for key, allowed in _VALID.items():
        if out[key] not in allowed:
            log.warning("Ignoring invalid %s=%r, using %r", key, out[key], DEFAULTS[key])
            out[key] = DEFAULTS[key]

    try:
        out["max_items"] = max(1, min(1000, int(out["max_items"])))
    except (TypeError, ValueError):
        out["max_items"] = DEFAULTS["max_items"]

    out["close_on_focus_loss"] = bool(out["close_on_focus_loss"])
    return out


def load_config() -> dict[str, Any]:
    cfg: dict[str, Any] = {}
    try:
        with CONFIG_PATH.open("r", encoding="utf-8") as fh:
            loaded = json.load(fh)
        if isinstance(loaded, dict):
            cfg = loaded
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as exc:
        log.warning("Could not read %s: %s", CONFIG_PATH, exc)

    cfg = _validate(cfg)

    env_paste = os.environ.get("CLIPBOARD_HISTORY_PASTE_MODE")
    if env_paste:
        cfg["paste_mode"] = _validate({"paste_mode": env_paste})["paste_mode"]

    env_shortcut = os.environ.get("CLIPBOARD_HISTORY_PASTE_SHORTCUT")
    if env_shortcut:
        cfg["paste_shortcut"] = _validate(
            {"paste_shortcut": env_shortcut}
        )["paste_shortcut"]

    env_monitor = os.environ.get("CLIPBOARD_HISTORY_MONITOR")
    if env_monitor:
        cfg["monitor"] = _validate({"monitor": env_monitor})["monitor"]

    return cfg


def save_config(cfg: dict[str, Any]) -> None:
    cfg = _validate(cfg)
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    # Write to a unique temp file in the same directory, then atomically
    # rename, so two concurrent saves cannot clobber a shared temp file.
    fd, tmp_name = tempfile.mkstemp(
        dir=str(CONFIG_PATH.parent), prefix=".config-", suffix=".tmp"
    )
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, indent=2)
            fh.write("\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, CONFIG_PATH)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise

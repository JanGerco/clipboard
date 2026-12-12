"""Clipboard writes and Ctrl+V / Ctrl+Shift+V synthesis.

Paste keys are synthesized with a tool that already exists on the session:

* Wayland: ``ydotool`` (needs a running ``ydotoold``), then ``wtype``.
* X11: ``xdotool``.

``xdotool`` is deliberately never used on Wayland: it would target an XWayland
window instead of the window that actually holds focus.

The terminal shortcut (``Ctrl+Shift+V``) is detected on X11 by asking X for the
class of the active window. Wayland does not expose another client's window
class, so ``auto`` falls back to ``Ctrl+V`` there; set ``paste_shortcut`` to
``ctrl+shift+v`` if the popup is only used in a terminal.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
from typing import Sequence

import gi

gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, GLib  # noqa: E402

from .store import Item  # noqa: E402

log = logging.getLogger(__name__)

_warned_no_paste = False

SHORTCUTS = ("auto", "ctrl+v", "ctrl+shift+v")

# Window classes reported by `xdotool getactivewindow getwindowclassname`.
_TERMINAL_CLASSES = {
    "alacritty",
    "cool-retro-term",
    "foot",
    "guake",
    "hyper",
    "kgx",
    "kitty",
    "konsole",
    "lxterminal",
    "qterminal",
    "sakura",
    "st",
    "terminator",
    "terminology",
    "tilix",
    "urxvt",
    "wezterm",
    "xfce4-terminal",
    "xterm",
}

# Substrings for classes that are namespaced (eg. "gnome-terminal-server").
_TERMINAL_TOKENS = (
    "terminal",
    "alacritty",
    "kitty",
    "konsole",
    "wezterm",
    "xterm",
    "urxvt",
    "tilix",
)


def _provider_for_text(text: str) -> Gdk.ContentProvider:
    data = text.encode("utf-8")
    return Gdk.ContentProvider.new_union(
        [
            Gdk.ContentProvider.new_for_bytes(
                "text/plain;charset=utf-8", GLib.Bytes.new(data)
            ),
            Gdk.ContentProvider.new_for_bytes("text/plain", GLib.Bytes.new(data)),
        ]
    )


def _provider_for_image(png: bytes) -> Gdk.ContentProvider:
    return Gdk.ContentProvider.new_for_bytes("image/png", GLib.Bytes.new(png))


def write_item(item: Item, payload: str | bytes) -> bool:
    """Put an item back on both selection buffers.

    Linux has two independent selections: CLIPBOARD (read by Ctrl+V) and
    PRIMARY (read by a middle-mouse-button click). Both are written so either
    paste gesture reproduces the item.

    Text is written to CLIPBOARD and PRIMARY. Images are written to CLIPBOARD
    only: PRIMARY is a text mechanism and middle-click cannot paste a PNG. A
    failure writing PRIMARY never clears or fails the CLIPBOARD write.

    An external tool (wl-copy / xclip / xsel) owns each selection in a detached
    background process, which is necessary on GNOME Wayland where Mutter drops
    an in-process selection write once the popup loses focus. The in-process
    GDK write is the fallback when no such tool is installed.
    """
    is_text = item.kind == "text"
    text = str(payload) if is_text else None
    png = None if is_text else bytes(payload)  # type: ignore[arg-type]

    # Prefer external tools: they survive the popup losing focus.
    clipboard_ok = _write_selection_external("clipboard", text, png)
    if is_text and text is not None:
        # Best-effort PRIMARY; its failure must not affect CLIPBOARD success.
        _write_selection_external("primary", text, None)

    if clipboard_ok:
        return True

    # Fallback: in-process GDK write (reliable on X11, weaker on GNOME Wayland).
    return _write_item_gdk(item, text, png)


def _write_item_gdk(item: Item, text: str | None, png: bytes | None) -> bool:
    display = Gdk.Display.get_default()
    if display is None:
        log.error("No GDK display available")
        return False

    if text is not None:
        provider = _provider_for_text(text)
    else:
        provider = _provider_for_image(png or b"")

    try:
        display.get_clipboard().set_content(provider)
    except Exception as exc:  # pragma: no cover - defensive
        log.error("Could not write clipboard: %s", exc)
        return False

    if text is not None:
        _write_primary(display, text)
    return True


def _write_primary(display: Gdk.Display, text: str) -> None:
    """In-process GDK write of the PRIMARY selection (fallback path only)."""
    try:
        primary = display.get_primary_clipboard()
    except Exception as exc:  # pragma: no cover - backend dependent
        log.debug("No primary clipboard available: %s", exc)
        return
    if primary is None:
        return
    try:
        primary.set_content(_provider_for_text(text))
    except Exception as exc:  # pragma: no cover - defensive
        log.debug("Could not write primary selection: %s", exc)


def _selection_command(selection: str, mime: str) -> list[str] | None:
    """Return a command that reads content on stdin and owns `selection`.

    `selection` is "clipboard" or "primary".
    """
    if _is_wayland():
        if shutil.which("wl-copy"):
            cmd = ["wl-copy", "--type", mime]
            if selection == "primary":
                cmd.insert(1, "--primary")
            return cmd
        return None
    if os.environ.get("DISPLAY"):
        if shutil.which("xclip"):
            return ["xclip", "-selection", selection]
        if shutil.which("xsel"):
            flag = "--primary" if selection == "primary" else "--clipboard"
            return ["xsel", flag, "--input"]
    return None


def _write_selection_external(
    selection: str, text: str | None, png: bytes | None
) -> bool:
    """Set `selection` ("clipboard"/"primary") via an external tool.

    Returns False when no suitable tool exists so the caller can fall back to
    the GDK write. PRIMARY is text only; a PNG request for PRIMARY is ignored.
    """
    if text is not None:
        mime = "text/plain;charset=utf-8"
        data = text.encode("utf-8")
    elif png is not None and selection == "clipboard":
        mime = "image/png"
        data = png
    else:
        return False

    command = _selection_command(selection, mime)
    if not command:
        return False
    try:
        subprocess.run(
            command,
            input=data,
            check=False,
            timeout=3,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log.debug("Could not set %s selection via %s: %s", selection, command[0], exc)
        return False
    return True


# Kept for the tests and the GDK fallback path.
def _primary_command() -> list[str] | None:
    """A command that reads text on stdin and sets the PRIMARY selection."""
    return _selection_command("primary", "text/plain;charset=utf-8")


def _write_primary_external(text: str) -> bool:
    return _write_selection_external("primary", text, None)


# --------------------------------------------------------------- paste keys


def _is_wayland() -> bool:
    return bool(os.environ.get("WAYLAND_DISPLAY"))


def _active_x11_window_class() -> str | None:
    """Return the class of the active X11 window, if xdotool can tell us."""
    xdotool = shutil.which("xdotool")
    if not xdotool:
        return None
    try:
        result = subprocess.run(
            [xdotool, "getactivewindow", "getwindowclassname"],
            check=False,
            timeout=1,
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log.debug("Could not query the active window: %s", exc)
        return None
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def is_terminal_active() -> bool:
    """True when the active X11 window looks like a terminal emulator."""
    if _is_wayland():
        # Wayland hides other clients' window classes from us.
        return False
    class_name = _active_x11_window_class()
    if not class_name:
        return False
    lowered = class_name.lower()
    if lowered in _TERMINAL_CLASSES:
        return True
    return any(token in lowered for token in _TERMINAL_TOKENS)


def resolve_shortcut(shortcut: str = "auto") -> str:
    """Choose between Ctrl+V and Ctrl+Shift+V."""
    if shortcut in ("ctrl+v", "ctrl+shift+v"):
        return shortcut
    if is_terminal_active():
        return "ctrl+shift+v"
    return "ctrl+v"


def _wtype_command(keys: str) -> list[str]:
    modifiers = [part for part in ("ctrl", "shift") if part in keys.split("+")]
    command = ["wtype"]
    for modifier in modifiers:
        command += ["-M", modifier]
    command += ["-k", "v"]
    for modifier in reversed(modifiers):
        command += ["-m", modifier]
    return command


def paste_command(shortcut: str = "auto") -> list[str] | None:
    """Return a command that synthesizes the paste shortcut, if possible."""
    keys = resolve_shortcut(shortcut)
    if _is_wayland():
        if shutil.which("ydotool"):
            return ["ydotool", "key", keys]
        if shutil.which("wtype"):
            return _wtype_command(keys)
        return None
    if os.environ.get("DISPLAY") and shutil.which("xdotool"):
        return ["xdotool", "key", "--clearmodifiers", keys]
    return None


def can_auto_paste(shortcut: str = "auto") -> bool:
    return paste_command(shortcut) is not None


def send_paste(shortcut: str = "auto") -> bool:
    global _warned_no_paste
    command: Sequence[str] | None = paste_command(shortcut)
    if not command:
        if not _warned_no_paste:
            log.info(
                "Auto-paste requested but no tool found "
                "(Wayland: ydotool/wtype, X11: xdotool); item was only copied"
            )
            _warned_no_paste = True
        return False
    try:
        result = subprocess.run(
            list(command),
            check=False,
            timeout=3,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("Auto-paste failed: %s", exc)
        return False
    if result.returncode != 0:
        log.warning("Auto-paste command exited with %s", result.returncode)
        return False
    return True

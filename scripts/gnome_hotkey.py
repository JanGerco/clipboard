#!/usr/bin/env python3
"""Install/remove a GNOME custom keybinding for clipboard-history.

GNOME Shell uses <Super>v for the notification tray by default, so on install
that binding is moved aside (with a backup) unless --keep-shell-binding is
given, in which case <Super><Shift>v is used instead.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

MEDIA_KEYS = "org.gnome.settings-daemon.plugins.media-keys"
SLOT_SCHEMA = MEDIA_KEYS + ".custom-keybinding"
SHELL_SCHEMA = "org.gnome.shell.keybindings"
SHELL_KEY = "toggle-message-tray"
CONFIG_HOME = Path(
    os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
)
BACKUP = CONFIG_HOME / "linux-clipboard-history" / "shell-toggle-message-tray.bak"
DEFAULT_BINDING = "<Super>v"
FALLBACK_BINDING = "<Super><Shift>v"


def _run(args: list[str]) -> str:
    result = subprocess.run(args, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(
            f"{' '.join(args)} failed: {result.stderr.strip() or result.returncode}"
        )
    return result.stdout.strip()


def gs_get(schema: str, key: str) -> str:
    return _run(["gsettings", "get", schema, key])


def gs_set(schema: str, key: str, value: str) -> None:
    _run(["gsettings", "set", schema, key, value])


def parse_str(raw: str) -> str:
    try:
        value = ast.literal_eval(raw)
    except (ValueError, SyntaxError):
        return raw.strip("'\"")
    return value if isinstance(value, str) else str(value)


def parse_list(raw: str) -> list[str]:
    raw = raw.strip()
    if raw.startswith("@as "):
        raw = raw[4:].strip()
    if raw in ("", "[]", "@as []"):
        return []
    try:
        value = ast.literal_eval(raw)
    except (ValueError, SyntaxError):
        return []
    if not isinstance(value, list):
        return []
    return [str(item) for item in value]


def set_list(schema: str, key: str, values: list[str]) -> None:
    gs_set(schema, key, "[]" if not values else str(values))


def slot_attr(path: str, key: str) -> str:
    return parse_str(gs_get(f"{SLOT_SCHEMA}:{path}", key))


def find_our_slot(slots: list[str]) -> str | None:
    for path in slots:
        try:
            command = slot_attr(path, "command")
        except RuntimeError:
            continue
        if "clipboard-history" in command and "--toggle" in command:
            return path
    return None


def next_slot(slots: list[str]) -> str:
    for index in range(1000):
        path = f"/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/custom{index}/"
        if path not in slots:
            return path
    raise RuntimeError("no free custom keybinding slot")


def load_backup() -> list[str] | None:
    try:
        data = json.loads(BACKUP.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    bindings = data.get("bindings")
    return [str(b) for b in bindings] if isinstance(bindings, list) else None


def save_backup(bindings: list[str]) -> None:
    BACKUP.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    BACKUP.write_text(
        json.dumps({"bindings": bindings}, indent=2) + "\n", encoding="utf-8"
    )
    os.chmod(BACKUP, 0o600)


def install(args: argparse.Namespace) -> int:
    slots = parse_list(gs_get(MEDIA_KEYS, "custom-keybindings"))
    ours = find_our_slot(slots)
    binding = args.binding

    shell_bindings = parse_list(gs_get(SHELL_SCHEMA, SHELL_KEY))
    if binding in shell_bindings:
        if args.keep_shell_binding:
            binding = args.binding if args.binding != DEFAULT_BINDING else FALLBACK_BINDING
            print(
                f"Note: {DEFAULT_BINDING} belongs to GNOME's notification tray; "
                f"using {binding} instead."
            )
        else:
            save_backup(shell_bindings)
            remaining = [b for b in shell_bindings if b != binding]
            set_list(SHELL_SCHEMA, SHELL_KEY, remaining)
            print(
                f"Note: removed {binding} from GNOME's '{SHELL_KEY}' shortcut "
                f"(original saved in {BACKUP})."
            )

    for path in slots:
        if path == ours:
            continue
        try:
            if slot_attr(path, "binding") == binding:
                print(
                    f"Error: {binding} is already used by the custom shortcut "
                    f"'{slot_attr(path, 'name')}' ({path}). Nothing changed.\n"
                    f"Choose another key with --binding, e.g. --binding '<Super><Shift>v'.",
                    file=sys.stderr,
                )
                return 3
        except RuntimeError:
            continue

    if ours is None:
        ours = next_slot(slots)
        slots.append(ours)

    command = f"{shlex.quote(args.command)} --toggle"
    gs_set(MEDIA_KEYS, "custom-keybindings", str(slots))
    gs_set(f"{SLOT_SCHEMA}:{ours}", "name", "Clipboard History")
    gs_set(f"{SLOT_SCHEMA}:{ours}", "command", command)
    gs_set(f"{SLOT_SCHEMA}:{ours}", "binding", binding)

    print(f"Bound {binding} to '{command}'")
    return 0


def remove(_args: argparse.Namespace) -> int:
    slots = parse_list(gs_get(MEDIA_KEYS, "custom-keybindings"))
    ours = find_our_slot(slots)
    if ours is not None:
        slots = [path for path in slots if path != ours]
        gs_set(MEDIA_KEYS, "custom-keybindings", str(slots))
        print(f"Removed custom shortcut {ours}")

    original = load_backup()
    if original is not None:
        current = parse_list(gs_get(SHELL_SCHEMA, SHELL_KEY))
        merged = current + [b for b in original if b not in current]
        set_list(SHELL_SCHEMA, SHELL_KEY, merged)
        try:
            BACKUP.unlink()
        except OSError:
            pass
        print(f"Restored GNOME '{SHELL_KEY}' shortcut: {merged}")
    return 0


def main(argv: list[str]) -> int:
    if not shutil.which("gsettings"):
        print("Error: gsettings not found; this is not a GNOME session.", file=sys.stderr)
        return 4

    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--install", action="store_true")
    group.add_argument("--remove", action="store_true")
    parser.add_argument("--command", default="clipboard-history")
    parser.add_argument("--binding", default=DEFAULT_BINDING)
    parser.add_argument(
        "--keep-shell-binding",
        action="store_true",
        help="do not touch the notification-tray shortcut; use <Super><Shift>v",
    )
    args = parser.parse_args(argv)

    try:
        if args.install:
            return install(args)
        return remove(args)
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 5


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

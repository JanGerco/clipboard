#!/usr/bin/env bash
#
# Install the clipboard history manager for the current user.
# No root session is needed; sudo is used only for missing apt packages.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
APP_NAME="linux-clipboard-history"
CMD_NAME="clipboard-history"

DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
CONFIG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}"
INSTALL_DIR="$DATA_HOME/$APP_NAME"
BIN_DIR="${XDG_BIN_HOME:-$HOME/.local/bin}"
CONFIG_DIR="$CONFIG_HOME/$APP_NAME"
SYSTEMD_DIR="$CONFIG_HOME/systemd/user"
DESKTOP_DIR="$DATA_HOME/applications"
LAUNCHER="$BIN_DIR/$CMD_NAME"
UNIT="$SYSTEMD_DIR/$APP_NAME.service"
DESKTOP_FILE="$DESKTOP_DIR/org.local.ClipboardHistory.desktop"

BIND_HOTKEY=1
KEEP_SHELL_BINDING=0
BINDING="<Super>v"
AUTO_PASTE=0
MONITOR=""
START_SERVICE=1

say() { printf '\n==> %s\n' "$*"; }
warn() { printf 'warning: %s\n' "$*" >&2; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

usage() {
  cat <<'EOF'
Usage: ./install.sh [options]

  --no-hotkey            do not touch GNOME keyboard shortcuts
  --keep-shell-binding   keep GNOME's notification shortcut; bind <Super><Shift>v
  --binding 'KEY'        custom binding, default '<Super>v'
  --auto-paste           install ydotool helpers for paste-at-cursor
                         (paste_mode already defaults to auto)
  --monitor MODE         'auto' (default), 'gdk', 'xwayland' or 'wl-paste'
  --no-service           install files but do not start the systemd service
  -h, --help             show this help

After installing: press Super+V (or the binding you chose).
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --no-hotkey) BIND_HOTKEY=0 ;;
    --keep-shell-binding) KEEP_SHELL_BINDING=1 ;;
    --binding)
      [[ $# -ge 2 ]] || die "--binding needs a value"
      BINDING="$2"; shift ;;
    --auto-paste) AUTO_PASTE=1 ;;
    --monitor)
      [[ $# -ge 2 ]] || die "--monitor needs a value"
      MONITOR="$2"; shift ;;
    --no-service) START_SERVICE=0 ;;
    -h|--help) usage; exit 0 ;;
    *) usage; die "unknown option: $1" ;;
  esac
  shift
done

[[ "$MONITOR" =~ ^(auto|gdk|xwayland|wl-paste)$ ]] || [[ -z "$MONITOR" ]] || die "--monitor must be auto, gdk, xwayland or wl-paste"
[[ $EUID -ne 0 ]] || die "run this as your normal user, not with sudo/root"

if [[ -r /etc/os-release ]]; then
  # shellcheck disable=SC1091
  . /etc/os-release
  if [[ "${ID:-}" != "ubuntu" && "${ID_LIKE:-}" != *debian* && "${ID_LIKE:-}" != *ubuntu* ]]; then
    warn "this installer targets Ubuntu/Debian; continuing anyway"
  fi
fi

# --------------------------------------------------------------- dependencies

REQUIRED_PACKAGES=(python3 python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 gir1.2-gdkpixbuf-2.0)
# wl-clipboard provides wl-paste (the wlroots capture backend) and wl-copy,
# which sets the PRIMARY selection so middle-click paste reproduces an item.
# On Wayland it is useful on GNOME too, so pull it in for any Wayland session.
NEED_WL_CLIPBOARD=0
if [[ "$MONITOR" == "wl-paste" ]]; then
  NEED_WL_CLIPBOARD=1
elif [[ -z "$MONITOR" && -n "${WAYLAND_DISPLAY:-}" ]]; then
  NEED_WL_CLIPBOARD=1
fi
OPTIONAL_PACKAGES=()
[[ $NEED_WL_CLIPBOARD -eq 1 ]] && OPTIONAL_PACKAGES=(wl-clipboard)

apt_install() {
  if [[ $EUID -eq 0 ]]; then
    apt-get install -y "$@"
  elif command -v sudo >/dev/null 2>&1; then
    sudo apt-get install -y "$@"
  else
    return 1
  fi
}

is_installed() {
  dpkg-query -W -f='${Status}' "$1" 2>/dev/null | grep -q "install ok installed"
}

MISSING=()
for pkg in "${REQUIRED_PACKAGES[@]}"; do
  is_installed "$pkg" || MISSING+=("$pkg")
done
MISSING_OPTIONAL=()
for pkg in "${OPTIONAL_PACKAGES[@]}"; do
  is_installed "$pkg" || MISSING_OPTIONAL+=("$pkg")
done

if [[ ${#MISSING[@]} -gt 0 || ${#MISSING_OPTIONAL[@]} -gt 0 ]]; then
  if ! command -v apt-get >/dev/null 2>&1; then
    [[ ${#MISSING[@]} -eq 0 ]] || die "missing packages: ${MISSING[*]} (apt-get not found)"
    warn "apt-get not found; optional packages skipped: ${MISSING_OPTIONAL[*]}"
  else
    say "Installing missing packages: ${MISSING[*]:-} ${MISSING_OPTIONAL[*]:-}"
    if ! apt_install "${MISSING[@]}" "${MISSING_OPTIONAL[@]}"; then
      say "apt update, then retry"
      if [[ $EUID -eq 0 ]]; then apt-get update; else sudo apt-get update; fi
      apt_install "${MISSING[@]}" "${MISSING_OPTIONAL[@]}" || true
    fi
  fi
fi

for pkg in "${REQUIRED_PACKAGES[@]}"; do
  is_installed "$pkg" || die "required package '$pkg' is not installed"
done
if [[ $NEED_WL_CLIPBOARD -eq 1 ]] && ! is_installed wl-clipboard; then
  warn "wl-clipboard is not installed; the wl-paste backend is unavailable"
fi

python3 - <<'PY' || die "PyGObject/GTK4 is not usable with this python3"
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gtk, Adw, GdkPixbuf  # noqa: F401
PY

# ------------------------------------------------------- stop existing daemon

if command -v systemctl >/dev/null 2>&1 && systemctl --user show-environment >/dev/null 2>&1; then
  systemctl --user stop "$APP_NAME.service" 2>/dev/null || true
fi
if [[ -x "$LAUNCHER" && ( -n "${WAYLAND_DISPLAY:-}" || -n "${DISPLAY:-}" ) ]]; then
  "$LAUNCHER" --quit >/dev/null 2>&1 || true
fi

# ----------------------------------------------------------------- copy files

say "Installing application files to $INSTALL_DIR"
install -d -m 700 "$INSTALL_DIR" "$CONFIG_DIR"
rm -rf "$INSTALL_DIR/linux_clipboard_history"
cp -R "$SCRIPT_DIR/linux_clipboard_history" "$INSTALL_DIR/"
find "$INSTALL_DIR/linux_clipboard_history" -type d -name __pycache__ -prune -exec rm -rf {} + 2>/dev/null || true
install -m 644 "$SCRIPT_DIR/README.md" "$INSTALL_DIR/README.md"

install -d -m 755 "$BIN_DIR"
install -m 755 "$SCRIPT_DIR/bin/clipboard-history" "$LAUNCHER"

say "Writing configuration"
python3 - "$CONFIG_DIR/config.json" "$MONITOR" "$AUTO_PASTE" <<'PY'
import json
import os
import sys

path, monitor, auto_paste = sys.argv[1], sys.argv[2], sys.argv[3] == "1"
config = {}
try:
    with open(path, "r", encoding="utf-8") as fh:
        loaded = json.load(fh)
    if isinstance(loaded, dict):
        config = loaded
except (OSError, ValueError):
    pass

defaults = {
    "paste_mode": "auto",
    "paste_shortcut": "auto",
    "monitor": "auto",
    "max_items": 50,
    "close_on_focus_loss": True,
}
for key, value in defaults.items():
    config.setdefault(key, value)
if monitor:
    config["monitor"] = monitor
if auto_paste:
    config["paste_mode"] = "auto"

os.makedirs(os.path.dirname(path), exist_ok=True, mode=0o700)
with open(path, "w", encoding="utf-8") as fh:
    json.dump(config, fh, indent=2)
    fh.write("\n")
os.chmod(path, 0o600)
PY

# ------------------------------------------------------------------- service

say "Installing systemd user service"
install -d -m 755 "$SYSTEMD_DIR"
sed -e "s|@LAUNCHER@|$LAUNCHER|g" \
    -e "s|@INSTALL_DIR@|$INSTALL_DIR|g" \
    "$SCRIPT_DIR/data/$APP_NAME.service.in" > "$UNIT"
chmod 644 "$UNIT"

# ------------------------------------------------------------- desktop entry

say "Installing desktop entry"
install -d -m 755 "$DESKTOP_DIR"
sed -e "s|@LAUNCHER@|$LAUNCHER|g" \
    "$SCRIPT_DIR/data/org.local.ClipboardHistory.desktop.in" > "$DESKTOP_FILE"
chmod 644 "$DESKTOP_FILE"
if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$DESKTOP_DIR" >/dev/null 2>&1 || true
fi

# ------------------------------------------------------------------ hotkey

if [[ $BIND_HOTKEY -eq 1 ]]; then
  if [[ "${XDG_CURRENT_DESKTOP:-}" == *GNOME* ]] && command -v gsettings >/dev/null 2>&1; then
    say "Configuring the GNOME keyboard shortcut ($BINDING)"
    HOTKEY_ARGS=(--install --command "$LAUNCHER" --binding "$BINDING")
    [[ $KEEP_SHELL_BINDING -eq 1 ]] && HOTKEY_ARGS+=(--keep-shell-binding)
    if ! python3 "$SCRIPT_DIR/scripts/gnome_hotkey.py" "${HOTKEY_ARGS[@]}"; then
      warn "could not set the shortcut; add it manually in Settings > Keyboard > Custom Shortcuts"
    fi
  else
    warn "not a GNOME session; skipping the global shortcut"
  fi
fi

# --------------------------------------------------------------- auto-paste

if [[ $AUTO_PASTE -eq 1 ]]; then
  if ! command -v ydotool >/dev/null 2>&1; then
    say "Installing ydotool for auto-paste"
    apt_install ydotool || warn "could not install ydotool"
  fi
  if command -v ydotool >/dev/null 2>&1; then
    if ! command -v ydotoold >/dev/null 2>&1; then
      warn "Ubuntu's ydotool package has no ydotoold; auto-paste will fall back to copying until you run a ydotoold daemon (see README.md)"
    else
      warn "auto-paste is enabled, but ydotoold must be running and able to access /dev/uinput; see README.md"
    fi
  else
    warn "auto-paste is enabled but ydotool is missing; items will only be copied"
  fi
fi

# ------------------------------------------------------------------- start

if [[ $START_SERVICE -eq 1 ]]; then
  if command -v systemctl >/dev/null 2>&1 && systemctl --user show-environment >/dev/null 2>&1; then
    say "Starting the background service"
    systemctl --user daemon-reload
    systemctl --user enable "$APP_NAME.service" 2>/dev/null || warn "could not enable the service"
    if systemctl --user restart "$APP_NAME.service"; then
      sleep 1
      if systemctl --user is-active --quiet "$APP_NAME.service"; then
        echo "Service is running: $APP_NAME.service"
      else
        warn "service is not running; inspect with: journalctl --user -u $APP_NAME.service -n 50"
      fi
    else
      warn "could not start the service; run: systemctl --user start $APP_NAME.service"
    fi
  else
    warn "user systemd is unavailable; start the daemon manually: $LAUNCHER --daemon"
  fi
fi

case ":$PATH:" in
  *":$BIN_DIR:"*) ;;
  *) warn "$BIN_DIR is not on PATH (the shortcut uses an absolute path, so it still works)" ;;
esac

say "Done"
cat <<EOF
  App data      : $INSTALL_DIR
  Config        : $CONFIG_DIR/config.json
  Launcher      : $LAUNCHER
  Shortcut      : ${BINDING}  (change in Settings > Keyboard > Custom Shortcuts)
  Service       : $APP_NAME.service (user)
  Clipboard data: $INSTALL_DIR/history.db
  Logs          : journalctl --user -u $APP_NAME.service -f

Press the shortcut to open the popup. If it does not appear, try logging out
and back in once so GNOME reloads its shortcut settings.
EOF

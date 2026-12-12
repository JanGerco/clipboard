#!/usr/bin/env bash
#
# Remove the clipboard history app. Clipboard history and config are kept
# unless --purge is given.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
APP_NAME="linux-clipboard-history"
CMD_NAME="clipboard-history"

DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
CONFIG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}"
INSTALL_DIR="$DATA_HOME/$APP_NAME"
CONFIG_DIR="$CONFIG_HOME/$APP_NAME"
BIN_DIR="${XDG_BIN_HOME:-$HOME/.local/bin}"
LAUNCHER="$BIN_DIR/$CMD_NAME"
UNIT="$CONFIG_HOME/systemd/user/$APP_NAME.service"
DESKTOP_FILE="$DATA_HOME/applications/org.local.ClipboardHistory.desktop"

PURGE=0
KEEP_HOTKEY=0

say() { printf '\n==> %s\n' "$*"; }
warn() { printf 'warning: %s\n' "$*" >&2; }

usage() {
  cat <<'EOF'
Usage: ./uninstall.sh [--purge] [--keep-hotkey]

  --purge        also delete clipboard history and configuration
  --keep-hotkey  leave the GNOME custom shortcut in place
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --purge) PURGE=1 ;;
    --keep-hotkey) KEEP_HOTKEY=1 ;;
    -h|--help) usage; exit 0 ;;
    *) usage; exit 2 ;;
  esac
  shift
done

if command -v systemctl >/dev/null 2>&1 && systemctl --user show-environment >/dev/null 2>&1; then
  say "Stopping the service"
  systemctl --user disable --now "$APP_NAME.service" 2>/dev/null || true
  rm -f "$UNIT"
  systemctl --user daemon-reload
fi

rm -f "$UNIT"
rm -f "$LAUNCHER"
rm -f "$DESKTOP_FILE"
if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$DATA_HOME/applications" >/dev/null 2>&1 || true
fi

if [[ $KEEP_HOTKEY -eq 0 ]] && command -v gsettings >/dev/null 2>&1; then
  say "Removing the GNOME shortcut"
  python3 "$SCRIPT_DIR/scripts/gnome_hotkey.py" --remove || warn "shortcut cleanup failed"
fi

say "Removing application files"
rm -rf "$INSTALL_DIR/linux_clipboard_history" "$INSTALL_DIR/README.md"

if [[ $PURGE -eq 1 ]]; then
  say "Purging history and configuration"
  rm -rf "$INSTALL_DIR" "$CONFIG_DIR"
  rmdir "$INSTALL_DIR" 2>/dev/null || true
else
  echo "Kept clipboard history in $INSTALL_DIR"
  echo "Kept configuration in $CONFIG_DIR"
  echo "Use --purge to delete both."
fi

say "Uninstalled"

# Linux Clipboard History

A lightweight clipboard manager for Linux, inspired by Windows Clipboard History (`Win`+`V`). It runs as a background service that records what you copy — text and PNG images — and gives you a searchable popup (`Super`+`V`) to find and reuse earlier entries.

Built for Ubuntu 24.04+ on GNOME (Wayland and X11), with fallbacks for wlroots compositors (Sway, Hyprland).

![status](https://img.shields.io/badge/platform-Linux-informational)
![desktop](https://img.shields.io/badge/desktop-GNOME%20%7C%20X11%20%7C%20Wayland-blue)
![license](https://img.shields.io/badge/license-MIT-green)

---

## Features

- **Automatic capture** — Records text and PNG images the moment you copy them, with SHA-256 deduplication so the same content never appears twice.
- **Persistent SQLite storage** — History lives in `~/.local/share/linux-clipboard-history/`. Keeps the 50 most recent unpinned items by default (configurable), auto-pruning older ones. Pinned items are never pruned.
- **Searchable popup** — A GTK 4 / libadwaita window with a live search filter, four-line text previews, image thumbnails, and full keyboard navigation.
- **Per-item actions** — Copy without closing the popup, pin/unpin to keep an item, delete a single entry, or clear all unpinned history.
- **Paste the way you expect** — A selected item goes to both the `CLIPBOARD` selection (`Ctrl`+`V`) and the `PRIMARY` selection (middle-click). Optional paste-at-cursor types the shortcut for you.
- **Desktop integration** — Installs a systemd user service, a desktop entry, and a GNOME `Super`+`V` shortcut.
- **Private by default** — Database and files use restricted permissions (`0600` / `0700`); nothing leaves your machine.

---

## Requirements

- **OS:** Ubuntu 24.04+ or a Debian-based distribution (other distros may work; the installer targets apt).
- **Session:** GNOME on Wayland or X11. wlroots compositors are supported via the `wl-paste` backend.
- **Core packages** (installed automatically by `install.sh`):
  `python3`, `python3-gi`, `gir1.2-gtk-4.0`, `gir1.2-adw-1`, `gir1.2-gdkpixbuf-2.0`.
- **Optional, for middle-click paste and the wlroots backend:** `wl-clipboard` (Wayland) or `xclip` / `xsel` (X11).
- **Optional, for auto paste-at-cursor:** `ydotool` (with a running `ydotoold`) or `wtype` on Wayland; `xdotool` on X11.

---

## Installation

```bash
git clone https://github.com/JanGerco/clipboard.git
cd clipboard
./install.sh
```

The installer sets up the files under your home directory. It never needs a root session; `sudo` is used only to install missing apt packages.

### Install options

| Option | Effect |
| --- | --- |
| `--no-hotkey` | Do not touch GNOME keyboard shortcuts |
| `--keep-shell-binding` | Keep GNOME's notification shortcut; bind `Super`+`Shift`+`V` instead |
| `--binding '<KEY>'` | Use a custom binding (default `<Super>v`) |
| `--auto-paste` | Install `ydotool` helpers for paste-at-cursor |
| `--monitor MODE` | Force a capture backend: `auto` (default), `gdk`, `xwayland`, `wl-paste` |
| `--no-service` | Install files but do not start the systemd service |

### Uninstall

```bash
./uninstall.sh                 # remove the app, keep history and config
./uninstall.sh --purge         # also delete history and config
./uninstall.sh --keep-hotkey   # leave the GNOME shortcut in place
```

---

## Usage

Press `Super`+`V` (or your configured shortcut) to toggle the popup.

| Key | Action |
| --- | --- |
| Type | Filter the list |
| `↑` / `↓` | Move the selection |
| `Page Up` / `Page Down` | Jump five rows |
| `Enter` | Copy the item, close the popup, and paste at the cursor |
| `Ctrl`+`P` | Pin / unpin the selected item |
| `Delete` | Remove the selected item |
| `Esc` | Close the popup |

Each row also has buttons: **Copy** (copy to the clipboard without closing), a **pin** toggle, and a **delete** button.

### Pasting

Selecting or copying an item writes it to both Linux selection buffers:

- `Ctrl`+`V` pastes from the `CLIPBOARD` selection.
- Middle-click pastes from the `PRIMARY` selection.

Middle-click support needs `wl-clipboard` on Wayland or `xclip` / `xsel` on X11, and applies to text items only (the `PRIMARY` selection cannot hold an image). Without one of those tools, middle-click falls back to pasting the last text you highlighted.

### Command line

```bash
clipboard-history --toggle          # show or hide the popup (default action)
clipboard-history --show            # show the popup
clipboard-history --hide            # hide the popup
clipboard-history --pause           # pause capture
clipboard-history --resume          # resume capture
clipboard-history --clear           # delete all unpinned items
clipboard-history --quit            # stop the background daemon
clipboard-history --daemon          # run in the background (used by the service)
clipboard-history --paste-mode MODE # override paste mode for this run (copy|auto)
clipboard-history --version         # print the version
```

### Managing the service

```bash
systemctl --user status linux-clipboard-history.service
systemctl --user restart linux-clipboard-history.service
journalctl --user -u linux-clipboard-history.service -f   # follow logs
```

---

## Configuration

Settings live in `~/.config/linux-clipboard-history/config.json`:

```json
{
  "paste_mode": "auto",
  "paste_shortcut": "auto",
  "monitor": "auto",
  "max_items": 50,
  "close_on_focus_loss": true
}
```

| Key | Values | Description |
| --- | --- | --- |
| `paste_mode` | `copy`, `auto` | `auto` pastes at the cursor after `Enter`; `copy` only puts the item on the clipboard |
| `paste_shortcut` | `auto`, `ctrl+v`, `ctrl+shift+v` | Keys synthesized for auto paste; `auto` detects terminals (uses `Ctrl`+`Shift`+`V`) |
| `monitor` | `auto`, `gdk`, `xwayland`, `wl-paste` | Clipboard capture backend |
| `max_items` | `1`–`1000` | Number of unpinned entries to keep |
| `close_on_focus_loss` | `true`, `false` | Hide the popup when it loses focus |

Unknown keys are ignored with a warning in the log. Changing `max_items` takes effect after a service restart:

```bash
systemctl --user restart linux-clipboard-history.service
```

### Environment overrides

These override the config file for one run (useful for the service unit or testing):

| Variable | Equivalent key |
| --- | --- |
| `CLIPBOARD_HISTORY_PASTE_MODE` | `paste_mode` |
| `CLIPBOARD_HISTORY_PASTE_SHORTCUT` | `paste_shortcut` |
| `CLIPBOARD_HISTORY_MONITOR` | `monitor` |
| `CLIPBOARD_HISTORY_DEBUG` | enable debug logging when set |

---

## How it works

The daemon is a single-instance GTK application. It owns the clipboard selection and dispatches CLI commands (`--toggle`, `--pause`, …) to the already-running instance, so pressing the shortcut never starts a second copy.

Capture uses one of three backends, chosen automatically per session:

- **`gdk`** — In-process `Gdk.Clipboard` monitoring. Works well on X11.
- **`xwayland`** — On GNOME Wayland, Mutter mirrors the Wayland selection onto the X11 clipboard; a small helper process reads that mirror so capture works in the background while the popup stays a native Wayland window.
- **`wl-paste`** — For wlroots compositors (Sway, Hyprland) via `wl-paste --watch`.

Text and image payloads are stored in SQLite with content-hash deduplication; images are also written to disk with generated thumbnails. Pruning removes the oldest unpinned rows beyond `max_items`.

---

## Privacy

- The database and all files are created with `0600` / `0700` permissions.
- Clipboard contents never leave your machine — there is no network component.
- `--clear` (or the clear button) deletes all unpinned items; pinned items survive until you unpin or delete them. Use `./uninstall.sh --purge` to remove everything.

---

## Troubleshooting

- **The shortcut does nothing after install.** Log out and back in once so GNOME reloads its custom shortcuts.
- **Middle-click pastes old text, not the selected item.** Install `wl-clipboard` (Wayland) or `xclip` / `xsel` (X11), then `systemctl --user restart linux-clipboard-history.service`.
- **Auto paste-at-cursor does nothing.** Install `ydotool` + a running `ydotoold` (or `wtype`) on Wayland, or `xdotool` on X11. Without a tool, items are copied but not typed.
- **Nothing is captured on GNOME Wayland.** Make sure the `xwayland` backend is active (`monitor: auto`); background capture needs an X11/XWayland display.
- **Inspect logs:** `journalctl --user -u linux-clipboard-history.service -n 50`.

---

## License

MIT. See [`LICENSE`](LICENSE).

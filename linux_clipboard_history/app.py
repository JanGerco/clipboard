"""Gtk.Application: single instance, clipboard monitoring and command dispatch."""

from __future__ import annotations

import argparse
import logging
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from . import __version__, config, paste  # noqa: E402
from .cli import add_arguments  # noqa: E402
from .monitor import create_monitor  # noqa: E402
from .paths import DATA_DIR, RUNTIME_DIR  # noqa: E402
from .store import Item, Store  # noqa: E402
from .window import PopupWindow  # noqa: E402

log = logging.getLogger(__name__)

APP_ID = "org.local.ClipboardHistory"


class ClipboardApplication(Adw.Application):
    def __init__(self):
        super().__init__(
            application_id=APP_ID,
            flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE,
        )
        self.config = config.load_config()
        # The store and monitor are created in do_startup so that short-lived
        # remote instances (which only forward a command) never touch the DB.
        self.store: Store | None = None
        self._paused = False
        self._window: PopupWindow | None = None
        self._monitor = None

    # -------------------------------------------------------------- lifecycle

    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        if Gdk.Display.get_default() is None:
            log.error(
                "No GDK display is available. Check that WAYLAND_DISPLAY or "
                "DISPLAY is set in the user systemd environment."
            )
            GLib.idle_add(self._quit_idle)
            return
        # Keep the primary process (and the clipboard selection it owns) alive
        # even while no popup window is mapped. Remote instances never reach
        # do_startup, so a forwarded `--pause` or `--clear` still exits.
        self.hold()
        self._load_css()
        self.store = Store(DATA_DIR, self.config["max_items"])
        self._window = PopupWindow(self)
        self._window.update_pause_state(self._paused)

        self._monitor = create_monitor(
            self._capture_text,
            self._capture_image,
            self.config["monitor"],
            RUNTIME_DIR,
            should_capture=lambda: not self._paused,
        )
        try:
            self._monitor.start()
        except Exception as exc:  # pragma: no cover - depends on session
            log.error("Clipboard monitoring could not start: %s", exc)

    def do_shutdown(self) -> None:
        if self._monitor is not None:
            try:
                self._monitor.stop()
            except Exception as exc:  # pragma: no cover - defensive
                log.debug("Monitor shutdown failed: %s", exc)
        if self.store is not None:
            self.store.close()
        Adw.Application.do_shutdown(self)

    def do_activate(self) -> None:
        # Reached when something DBus-activates the app without a command line.
        self.show_popup()

    # ---------------------------------------------------------------- commands

    def do_command_line(self, command_line: Gio.ApplicationCommandLine) -> int:
        args = command_line.get_arguments()[1:]
        parser = argparse.ArgumentParser(prog="clipboard-history", add_help=False)
        add_arguments(parser)
        try:
            ns, unknown = parser.parse_known_args(args)
        except SystemExit:
            return 2
        if unknown:
            log.warning("Ignoring unknown arguments: %s", " ".join(unknown))

        if ns.paste_mode:
            self.config["paste_mode"] = ns.paste_mode
        if ns.paste_shortcut:
            self.config["paste_shortcut"] = ns.paste_shortcut

        if ns.quit:
            log.info("Quit requested")
            self.quit()
            return 0

        if ns.clear:
            removed = self.clear_history()
            log.info("Cleared %d unpinned item(s)", removed)
            # Keep the daemon running; only --quit stops it.
            return 0

        if ns.pause:
            if not self._paused:
                self.toggle_paused()
            return 0
        if ns.resume:
            if self._paused:
                self.toggle_paused()
            return 0

        if ns.hide:
            self.hide_popup()
            return 0
        if ns.show:
            self.show_popup()
            return 0
        if ns.toggle:
            self.toggle_popup()
            return 0

        if ns.daemon:
            log.info("Clipboard history daemon ready")
            return 0

        # No explicit action: behave like a shortcut toggle.
        self.toggle_popup()
        return 0

    # ------------------------------------------------------------ operations

    def _quit_idle(self) -> bool:
        self.quit()
        return False

    def show_popup(self) -> None:
        if self._window is not None:
            self._window.show_popup()

    def hide_popup(self) -> None:
        if self._window is not None:
            self._window.hide_popup()

    def toggle_popup(self) -> None:
        if self._window is not None:
            self._window.toggle()

    def toggle_paused(self) -> None:
        self._paused = not self._paused
        if self._window is not None:
            self._window.update_pause_state(self._paused)
        log.info("Clipboard capture %s", "paused" if self._paused else "resumed")

    def clear_history(self) -> int:
        if self.store is None:
            return 0
        removed = self.store.clear_unpinned()
        if self._window is not None and self._window.get_visible():
            self._window.reload()
        return removed

    def delete_item(self, item_id: int) -> None:
        if self.store is not None:
            self.store.delete(item_id)

    def copy_item(self, item: Item) -> bool:
        """Copy an item and move it to index 0 without hiding or pasting.

        The monitor is told to ignore the notification caused by our own write,
        so the item keeps its single row instead of being captured again.
        """
        if self.store is None:
            return False
        payload = self.store.read_payload(item)
        if payload is None:
            log.warning("Item %s has no payload", item.id)
            return False

        if self._monitor is not None:
            self._monitor.suppress_hash(item.hash)

        if not paste.write_item(item, payload):
            return False

        self.store.touch(item.id)
        return True

    def activate_item(self, item: Item) -> None:
        """Enter/row activation: copy, close the popup and paste at the cursor."""
        if not self.copy_item(item):
            return

        self.hide_popup()
        if self.config.get("paste_mode") == "auto":
            shortcut = self.config.get("paste_shortcut", "auto")
            GLib.timeout_add(140, self._auto_paste, shortcut)

    def _auto_paste(self, shortcut: str = "auto") -> bool:
        paste.send_paste(shortcut)
        return False

    # -------------------------------------------------------------- captures

    def _capture_text(self, text: str) -> None:
        if self._paused or self.store is None:
            return
        item = self.store.add_text(text)
        if item is not None:
            self._refresh_visible()

    def _capture_image(self, png: bytes) -> None:
        if self._paused or self.store is None:
            return
        item = self.store.add_image(png)
        if item is not None:
            self._refresh_visible()

    def _refresh_visible(self) -> None:
        if self._window is not None and self._window.get_visible():
            self._window.reload()

    # ---------------------------------------------------------------- helpers

    def _load_css(self) -> None:
        display = Gdk.Display.get_default()
        if display is None:
            return
        css_path = Path(__file__).with_name("style.css")
        provider = Gtk.CssProvider()
        try:
            provider.load_from_path(str(css_path))
        except GLib.Error as exc:
            log.warning("Could not load stylesheet: %s", exc)
            return
        Gtk.StyleContext.add_provider_for_display(
            display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

    @staticmethod
    def version() -> str:
        return __version__

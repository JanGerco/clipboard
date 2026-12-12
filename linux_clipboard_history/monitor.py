"""Clipboard monitoring backends.

On a normal X11 session, `GdkMonitor` receives clipboard ownership changes
directly. On GNOME Wayland that signal is only delivered while the application
has keyboard focus, and Mutter does not implement the wlroots data-control
protocol, so background capture needs another route: Mutter mirrors the Wayland
selection onto the X11 clipboard, which an X11 client can read at any time.
`XwaylandMonitor` runs a small helper process (see ximonitor.py) that watches
that mirror while the UI stays a native Wayland window.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable

import gi

gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, GLib  # noqa: E402

from .store import (  # noqa: E402
    IMAGE_BYTE_LIMIT,
    PNG_MAGIC,
    TEXT_BYTE_LIMIT,
    image_digest,
    text_digest,
)

log = logging.getLogger(__name__)


class MonitorError(RuntimeError):
    pass


class GdkMonitor:
    """In-process monitoring through Gdk.Clipboard::changed.

    Fully functional on X11. On Wayland the signal is focus-dependent, so this
    is only a fallback when XWayland is unavailable.
    """

    def __init__(
        self,
        on_text: Callable[[str], None],
        on_image: Callable[[bytes], None],
        should_capture: Callable[[], bool] | None = None,
    ):
        self._on_text = on_text
        self._on_image = on_image
        self._should_capture = should_capture or (lambda: True)
        self._clipboard: Gdk.Clipboard | None = None
        self._handler_id = 0
        self._busy = False
        self._pending = False
        self._suppressed: dict[str, float] = {}

    def start(self) -> None:
        display = Gdk.Display.get_default()
        if display is None:
            raise MonitorError("No GDK display available")
        self._clipboard = display.get_clipboard()
        self._handler_id = self._clipboard.connect("changed", self._on_changed)
        backend = "Wayland" if os.environ.get("WAYLAND_DISPLAY") else "X11"
        log.info("Monitoring clipboard via Gdk.Clipboard (%s)", backend)
        if os.environ.get("WAYLAND_DISPLAY"):
            log.warning(
                "On GNOME Wayland, GDK only reports clipboard changes while a "
                "window is focused; use the default 'auto' backend for "
                "background capture"
            )

    def stop(self) -> None:
        if self._clipboard is not None and self._handler_id:
            try:
                self._clipboard.disconnect(self._handler_id)
            except (TypeError, GLib.Error):
                pass
        self._clipboard = None
        self._handler_id = 0

    def suppress_hash(self, digest: str) -> None:
        self._suppressed[digest] = time.monotonic() + 3.0

    def _is_suppressed(self, digest: str) -> bool:
        expires = self._suppressed.pop(digest, None)
        return expires is not None and expires >= time.monotonic()

    def _on_changed(self, clipboard: Gdk.Clipboard) -> None:
        if not self._should_capture():
            return
        if self._busy:
            self._pending = True
            return

        formats = clipboard.get_formats()
        if (
            formats.contain_mime_type("text/plain;charset=utf-8")
            or formats.contain_mime_type("text/plain")
        ):
            self._read_text(clipboard)
        elif formats.contain_mime_type("image/png"):
            self._read_image(clipboard)

    def _read_text(self, clipboard: Gdk.Clipboard) -> None:
        self._busy = True
        clipboard.read_text_async(None, self._text_ready)

    def _text_ready(self, clipboard: Gdk.Clipboard, result: Gio.AsyncResult) -> None:
        text: str | None = None
        try:
            text = clipboard.read_text_finish(result)
        except GLib.Error as exc:
            log.debug("Text read failed: %s", exc)
        finally:
            self._finish()

        if not text:
            return
        raw = text.encode("utf-8")
        if len(raw) > TEXT_BYTE_LIMIT:
            log.debug("Skipping oversized text (%d bytes)", len(raw))
            return
        digest = text_digest(text)
        if self._is_suppressed(digest):
            return
        self._on_text(text)

    def _read_image(self, clipboard: Gdk.Clipboard) -> None:
        self._busy = True
        clipboard.read_async(
            ["image/png"], GLib.PRIORITY_LOW, None, self._image_stream_ready
        )

    def _image_stream_ready(
        self, clipboard: Gdk.Clipboard, result: Gio.AsyncResult
    ) -> None:
        try:
            value = clipboard.read_finish(result)
        except GLib.Error as exc:
            log.debug("Image read failed: %s", exc)
            self._finish()
            return

        # GTK 4 exposes `out_mime_type`, so PyGObject returns
        # `(stream, mime_type)`; older bindings return the stream directly.
        stream = value[0] if isinstance(value, tuple) else value
        if stream is None:
            self._finish()
            return
        stream.read_bytes_async(
            IMAGE_BYTE_LIMIT + 1,
            GLib.PRIORITY_LOW,
            None,
            self._image_bytes_ready,
        )

    def _image_bytes_ready(self, stream: Gio.InputStream, result: Gio.AsyncResult) -> None:
        data = b""
        try:
            chunk = stream.read_bytes_finish(result)
            if chunk is not None:
                data = bytes(chunk.get_data())
        except GLib.Error as exc:
            log.debug("Image data read failed: %s", exc)
        finally:
            try:
                stream.close(None)
            except (GLib.Error, OSError):
                pass
            self._finish()

        if not data or len(data) > IMAGE_BYTE_LIMIT:
            return
        if not data.startswith(PNG_MAGIC):
            return
        digest = image_digest(data)
        if self._is_suppressed(digest):
            return
        self._on_image(data)

    def _finish(self) -> None:
        self._busy = False
        if self._pending:
            self._pending = False
            GLib.idle_add(self._recheck)

    def _recheck(self) -> bool:
        if self._clipboard is not None:
            self._on_changed(self._clipboard)
        return False


class _SpoolMonitor:
    """Common machinery for monitors that run in a child process and deliver
    items by atomically dropping files into a spool directory."""

    name = "spool"

    def __init__(
        self,
        on_text: Callable[[str], None],
        on_image: Callable[[bytes], None],
        runtime_dir: Path,
        should_capture: Callable[[], bool] | None = None,
    ):
        self._on_text = on_text
        self._on_image = on_image
        self._should_capture = should_capture or (lambda: True)
        self._incoming = Path(runtime_dir) / "incoming"
        self._file_monitor: Gio.FileMonitor | None = None
        self._processes: list[subprocess.Popen] = []
        self._watchdog_id = 0
        self._suppressed: dict[str, float] = {}

    def start(self) -> None:
        self._incoming.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            os.chmod(self._incoming, 0o700)
        except OSError:
            pass
        for stale in list(self._incoming.glob("*.bin")) + list(
            self._incoming.glob(".tmp-*")
        ):
            try:
                stale.unlink()
            except OSError:
                pass

        self._file_monitor = Gio.File.new_for_path(
            str(self._incoming)
        ).monitor_directory(Gio.FileMonitorFlags.WATCH_MOVES, None)
        self._file_monitor.connect("changed", self._on_file_event)
        self._spawn()
        self._watchdog_id = GLib.timeout_add_seconds(20, self._ensure_children)

    def stop(self) -> None:
        if self._watchdog_id:
            GLib.source_remove(self._watchdog_id)
            self._watchdog_id = 0
        if self._file_monitor is not None:
            self._file_monitor.cancel()
            self._file_monitor = None
        for process in self._processes:
            if process.poll() is None:
                process.terminate()
        for process in self._processes:
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
        self._processes = []

    def suppress_hash(self, digest: str) -> None:
        self._suppressed[digest] = time.monotonic() + 3.0

    def _is_suppressed(self, digest: str) -> bool:
        expires = self._suppressed.pop(digest, None)
        return expires is not None and expires >= time.monotonic()

    def _spawn(self) -> None:
        raise NotImplementedError

    def _ensure_children(self) -> bool:
        if not self._processes or any(p.poll() is not None for p in self._processes):
            log.warning("%s monitor exited; restarting it", self.name)
            for process in self._processes:
                if process.poll() is None:
                    process.terminate()
            self._processes = []
            self._spawn()
        return True

    def _on_file_event(
        self,
        _monitor: Gio.FileMonitor,
        file: Gio.File,
        other: Gio.File | None,
        event: Gio.FileMonitorEvent,
    ) -> None:
        # Writers create a temporary file and atomically rename it to the final
        # name, so a within-directory rename is reported as RENAMED with the
        # new name in `other`. Handle both that and the plain-creation events.
        if event == Gio.FileMonitorEvent.RENAMED and other is not None:
            path = other.get_path()
        elif event in (
            Gio.FileMonitorEvent.CREATED,
            Gio.FileMonitorEvent.MOVED_IN,
            Gio.FileMonitorEvent.CHANGES_DONE_HINT,
        ):
            path = file.get_path()
        else:
            return
        if not path or not path.endswith(".bin") or path.rsplit("/", 1)[-1].startswith("."):
            return
        GLib.idle_add(self._consume, Path(path))

    def _consume(self, path: Path) -> bool:
        try:
            data = path.read_bytes()
        except OSError:
            return False
        finally:
            try:
                path.unlink()
            except OSError:
                pass

        if not self._should_capture():
            return False

        kind = path.name.split("-", 1)[0]
        if kind == "text":
            if len(data) > TEXT_BYTE_LIMIT:
                return False
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                return False
            if not text.strip():
                return False
            digest = text_digest(text)
            if self._is_suppressed(digest):
                return False
            self._on_text(text)
        elif kind == "image":
            if len(data) > IMAGE_BYTE_LIMIT or not data.startswith(PNG_MAGIC):
                return False
            digest = image_digest(data)
            if self._is_suppressed(digest):
                return False
            self._on_image(data)
        return False


class WlPasteMonitor(_SpoolMonitor):
    """Fallback for wlroots compositors (Sway, Hyprland, ...).

    Mutter does not implement the data-control protocol, so this does not work
    on GNOME; the Xwayland backend is used there instead.
    """

    name = "wl-paste"

    def start(self) -> None:
        if not shutil.which("wl-paste"):
            raise MonitorError("wl-paste is not installed")
        super().start()
        log.info("Monitoring clipboard via wl-paste --watch")

    def _spawn(self) -> None:
        script = Path(__file__).with_name("capture.py")
        specs = (
            ("text", "text", ["--no-newline"]),
            ("image", "image/png", []),
        )
        for kind, mime, extra in specs:
            command = [
                "wl-paste",
                "--type",
                mime,
                *extra,
                "--watch",
                sys.executable,
                str(script),
                kind,
                str(self._incoming),
            ]
            try:
                self._processes.append(
                    subprocess.Popen(
                        command,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                )
            except OSError as exc:
                log.error("Could not start wl-paste watcher: %s", exc)


class XwaylandMonitor(_SpoolMonitor):
    """GNOME Wayland backend: read the X11 clipboard mirror that Mutter keeps
    in sync with the Wayland selection. The UI process stays on Wayland."""

    name = "xwayland"

    def start(self) -> None:
        if not os.environ.get("DISPLAY"):
            raise MonitorError("no X11/XWayland display available")
        super().start()
        log.info("Monitoring clipboard via the XWayland mirror (X11 clipboard)")

    def _spawn(self) -> None:
        env = os.environ.copy()
        env["GDK_BACKEND"] = "x11"
        package_parent = str(Path(__file__).resolve().parent.parent)
        existing = env.get("PYTHONPATH")
        env["PYTHONPATH"] = (
            package_parent + (os.pathsep + existing if existing else "")
        )
        command = [
            sys.executable,
            "-m",
            "linux_clipboard_history.ximonitor",
            str(self._incoming),
        ]
        try:
            self._processes.append(
                subprocess.Popen(
                    command,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                )
            )
        except OSError as exc:
            log.error("Could not start the XWayland clipboard monitor: %s", exc)


def create_monitor(
    on_text: Callable[[str], None],
    on_image: Callable[[bytes], None],
    backend: str,
    runtime_dir: Path,
    should_capture: Callable[[], bool] | None = None,
):
    if backend == "auto":
        if os.environ.get("WAYLAND_DISPLAY"):
            desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").upper()
            if "GNOME" in desktop and os.environ.get("DISPLAY"):
                backend = "xwayland"
            elif shutil.which("wl-paste"):
                backend = "wl-paste"
            elif os.environ.get("DISPLAY"):
                backend = "xwayland"
            else:
                backend = "gdk"
        else:
            backend = "gdk"

    if backend == "xwayland":
        if os.environ.get("DISPLAY"):
            return XwaylandMonitor(on_text, on_image, runtime_dir, should_capture)
        log.warning("XWayland is not available; falling back to Gdk")
    elif backend == "wl-paste":
        if shutil.which("wl-paste"):
            return WlPasteMonitor(on_text, on_image, runtime_dir, should_capture)
        log.warning("wl-paste not found; falling back to Gdk")
    elif backend != "gdk":
        log.warning("Unknown monitor backend %r; using gdk", backend)

    return GdkMonitor(on_text, on_image, should_capture)

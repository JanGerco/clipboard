"""XWayland clipboard monitor.

On GNOME Wayland, ``Gdk.Clipboard::changed`` is only delivered to the focused
application, and Mutter does not implement the wlroots data-control protocol,
so neither a background GTK app nor ``wl-paste --watch`` can capture copies.
Mutter does keep the Wayland selection mirrored onto the X11 clipboard that
XWayland exposes, which any X11 client can read without holding focus.

This module is started by the daemon with ``GDK_BACKEND=x11``. It watches that
X11 mirror through GTK (XFixes selection notifications are event-driven on
X11) and drops changed items into the daemon's spool directory. The popup
itself stays a native Wayland window.

A slow formats poll acts as a safety net for missed signals; it never re-reads
clipboard contents unless the advertised formats actually changed.
"""

from __future__ import annotations

import logging
import os
import sys
import uuid
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

from .store import (  # noqa: E402
    IMAGE_BYTE_LIMIT,
    PNG_MAGIC,
    TEXT_BYTE_LIMIT,
    image_digest,
    text_digest,
)

# Safety-net poll. Clipboard contents are only read when the formats change or
# when Gdk emits ``changed``; this merely guards against a missed notification.
POLL_MS = 1500
INITIAL_READ_MS = 150

log = logging.getLogger("ximonitor")


class Poller:
    def __init__(self, outdir: Path):
        self.outdir = Path(outdir)
        display = Gdk.Display.get_default()
        if display is None:
            raise RuntimeError("no X11 display available")
        self.clipboard = display.get_clipboard()
        self.busy = False
        self.pending = False
        # Content that was already on the clipboard when we started is not
        # imported; the first successful read only primes the digest.
        self.primed = False
        self.last_digest: str | None = None
        self.last_formats = ""

    def start(self) -> None:
        self.clipboard.connect("changed", self._on_changed)
        GLib.timeout_add(INITIAL_READ_MS, self._initial_read)
        GLib.timeout_add(POLL_MS, self._poll)

    # --------------------------------------------------------------- triggers

    def _initial_read(self) -> bool:
        self._read(force=True)
        return False

    def _on_changed(self, _clipboard: Gdk.Clipboard) -> None:
        # An ownership change may reuse the same formats (text -> text), so a
        # notification always forces a read.
        self._read(force=True)

    def _poll(self) -> bool:
        self._read(force=False)
        return True

    # ------------------------------------------------------------------ reads

    def _read(self, *, force: bool) -> None:
        if self.busy:
            self.pending = True
            return

        formats = self.clipboard.get_formats()
        signature = formats.to_string()
        if not force and signature == self.last_formats:
            return

        if (
            formats.contain_mime_type("text/plain;charset=utf-8")
            or formats.contain_mime_type("text/plain")
        ):
            kind = "text"
        elif formats.contain_mime_type("image/png"):
            kind = "image"
        else:
            # Empty or unsupported clipboard; remember it so the poll does not
            # spin on the same state.
            self.last_formats = signature
            if not self.primed:
                self.primed = True
            return

        self.last_formats = signature
        self.busy = True
        if kind == "text":
            self.clipboard.read_text_async(None, self._text_ready)
        else:
            self.clipboard.read_async(
                ["image/png"], GLib.PRIORITY_LOW, None, self._image_stream_ready
            )

    def _text_ready(self, clipboard: Gdk.Clipboard, result) -> None:
        text = None
        try:
            text = clipboard.read_text_finish(result)
        except GLib.Error as exc:
            log.debug("Text read failed: %s", exc)
        finally:
            self._finish()

        if text is None or not text.strip():
            return
        if len(text.encode("utf-8")) > TEXT_BYTE_LIMIT:
            return
        self._deliver("text", text_digest(text), text.encode("utf-8"))

    def _image_stream_ready(self, clipboard: Gdk.Clipboard, result) -> None:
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
            IMAGE_BYTE_LIMIT + 1, GLib.PRIORITY_LOW, None, self._image_bytes_ready
        )

    def _image_bytes_ready(self, stream, result) -> None:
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

        if not data or len(data) > IMAGE_BYTE_LIMIT or not data.startswith(PNG_MAGIC):
            return
        self._deliver("image", image_digest(data), data)

    def _finish(self) -> None:
        self.busy = False
        if self.pending:
            self.pending = False
            GLib.idle_add(self._read_again)

    def _read_again(self) -> bool:
        self._read(force=True)
        return False

    # ---------------------------------------------------------------- deliver

    def _deliver(self, kind: str, digest: str, data: bytes) -> None:
        if not self.primed:
            # Whatever was on the clipboard before we started is ignored.
            self.primed = True
            self.last_digest = digest
            log.debug("Primed with existing %s clipboard content", kind)
            return
        if digest == self.last_digest:
            # Consecutive identical content (for example our own write) is not
            # reported again.
            return
        self.last_digest = digest

        self.outdir.mkdir(parents=True, exist_ok=True, mode=0o700)
        target = self.outdir / f"{kind}-{uuid.uuid4().hex}.bin"
        tmp = self.outdir / f".tmp-{uuid.uuid4().hex}"
        try:
            with tmp.open("wb") as fh:
                fh.write(data)
            os.chmod(tmp, 0o600)
            os.replace(tmp, target)
        except OSError as exc:
            log.warning("Could not deliver %s item: %s", kind, exc)
            try:
                tmp.unlink()
            except OSError:
                pass


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: ximonitor.py DIR", file=sys.stderr)
        return 2
    logging.basicConfig(
        level=logging.DEBUG if os.environ.get("CLIPBOARD_HISTORY_DEBUG") else logging.INFO,
        format="%(asctime)s %(levelname)s ximonitor: %(message)s",
    )
    os.umask(0o077)
    if not os.environ.get("DISPLAY"):
        log.error("No DISPLAY; the XWayland clipboard mirror is unavailable")
        return 1

    Gtk.init()
    try:
        poller = Poller(Path(argv[1]))
    except RuntimeError as exc:
        log.error("%s", exc)
        return 1

    log.info("Watching the XWayland clipboard mirror")
    poller.start()
    GLib.MainLoop().run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))

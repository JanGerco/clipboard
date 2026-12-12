"""Tests for choosing the clipboard backend. No display is needed."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from linux_clipboard_history import monitor


def build(backend: str = "auto"):
    return monitor.create_monitor(
        lambda _text: None,
        lambda _png: None,
        backend,
        Path(tempfile.gettempdir()),
        lambda: True,
    )


class AutoBackendTests(unittest.TestCase):
    def test_gnome_wayland_uses_xwayland(self) -> None:
        env = {
            "WAYLAND_DISPLAY": "wayland-0",
            "DISPLAY": ":0",
            "XDG_CURRENT_DESKTOP": "ubuntu:GNOME",
        }
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            monitor.shutil, "which", return_value=None
        ):
            self.assertIsInstance(build(), monitor.XwaylandMonitor)

    def test_wlroots_with_wl_paste_uses_wl_paste(self) -> None:
        env = {
            "WAYLAND_DISPLAY": "wayland-1",
            "DISPLAY": ":1",
            "XDG_CURRENT_DESKTOP": "sway",
        }
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            monitor.shutil, "which", return_value="/usr/bin/wl-paste"
        ):
            self.assertIsInstance(build(), monitor.WlPasteMonitor)

    def test_wayland_without_xwayland_or_wl_paste_uses_gdk(self) -> None:
        env = {"WAYLAND_DISPLAY": "wayland-0", "XDG_CURRENT_DESKTOP": "sway"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            monitor.shutil, "which", return_value=None
        ):
            self.assertIsInstance(build(), monitor.GdkMonitor)

    def test_x11_session_uses_gdk(self) -> None:
        with mock.patch.dict(os.environ, {"DISPLAY": ":0"}, clear=True):
            self.assertIsInstance(build(), monitor.GdkMonitor)

    def test_explicit_backend_is_honored(self) -> None:
        with mock.patch.dict(
            os.environ,
            {"WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":0"},
            clear=True,
        ):
            self.assertIsInstance(build("gdk"), monitor.GdkMonitor)


if __name__ == "__main__":
    unittest.main()

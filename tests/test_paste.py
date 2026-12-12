"""Tests for paste shortcut selection. No display or input tool is needed."""

from __future__ import annotations

import os
import unittest
from unittest import mock

from linux_clipboard_history import paste


def which_only(*names: str):
    def fake_which(name: str):
        return f"/usr/bin/{name}" if name in names else None

    return fake_which


class ShortcutResolutionTests(unittest.TestCase):
    def test_explicit_shortcuts_are_honored(self) -> None:
        with mock.patch.object(paste, "is_terminal_active", return_value=True):
            self.assertEqual(paste.resolve_shortcut("ctrl+v"), "ctrl+v")
            self.assertEqual(paste.resolve_shortcut("ctrl+shift+v"), "ctrl+shift+v")

    def test_auto_uses_terminal_shortcut_detected_on_x11(self) -> None:
        with mock.patch.object(paste, "is_terminal_active", return_value=True):
            self.assertEqual(paste.resolve_shortcut("auto"), "ctrl+shift+v")

    def test_auto_uses_ctrl_v_outside_a_terminal(self) -> None:
        with mock.patch.object(paste, "is_terminal_active", return_value=False):
            self.assertEqual(paste.resolve_shortcut("auto"), "ctrl+v")

    def test_terminal_class_detection(self) -> None:
        env = {"DISPLAY": ":0"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            paste, "_active_x11_window_class", return_value="gnome-terminal-server"
        ):
            self.assertTrue(paste.is_terminal_active())
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            paste, "_active_x11_window_class", return_value="firefox"
        ):
            self.assertFalse(paste.is_terminal_active())

    def test_wayland_does_not_detect_terminals(self) -> None:
        with mock.patch.dict(
            os.environ, {"WAYLAND_DISPLAY": "wayland-0"}, clear=True
        ), mock.patch.object(
            paste, "_active_x11_window_class", return_value="gnome-terminal-server"
        ):
            self.assertFalse(paste.is_terminal_active())


class PasteCommandTests(unittest.TestCase):
    def test_wayland_prefers_ydotool(self) -> None:
        env = {"WAYLAND_DISPLAY": "wayland-0"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            paste.shutil, "which", side_effect=which_only("ydotool", "wtype")
        ):
            self.assertEqual(
                paste.paste_command("ctrl+v"), ["ydotool", "key", "ctrl+v"]
            )

    def test_wayland_falls_back_to_wtype(self) -> None:
        env = {"WAYLAND_DISPLAY": "wayland-0"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            paste.shutil, "which", side_effect=which_only("wtype")
        ):
            self.assertEqual(
                paste.paste_command("ctrl+shift+v"),
                [
                    "wtype",
                    "-M",
                    "ctrl",
                    "-M",
                    "shift",
                    "-k",
                    "v",
                    "-m",
                    "shift",
                    "-m",
                    "ctrl",
                ],
            )

    def test_wayland_never_uses_xdotool(self) -> None:
        env = {"WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":0"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            paste.shutil, "which", side_effect=which_only("xdotool")
        ):
            self.assertIsNone(paste.paste_command("ctrl+v"))

    def test_x11_uses_xdotool(self) -> None:
        env = {"DISPLAY": ":0"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            paste.shutil, "which", side_effect=which_only("xdotool")
        ):
            self.assertEqual(
                paste.paste_command("ctrl+v"),
                ["xdotool", "key", "--clearmodifiers", "ctrl+v"],
            )


class WriteItemTests(unittest.TestCase):
    """write_item writes CLIPBOARD and PRIMARY. It prefers external tools
    (wl-copy/xclip/xsel) and falls back to the in-process GDK write only when
    no tool is installed."""

    def _display_with_clipboards(self):
        regular = mock.Mock()
        primary = mock.Mock()
        display = mock.Mock()
        display.get_clipboard.return_value = regular
        display.get_primary_clipboard.return_value = primary
        return display, regular, primary

    # ---- external-tool path (wl-copy / xclip / xsel present) --------------

    def test_text_writes_both_selections_via_external_tool(self) -> None:
        with mock.patch.dict(
            os.environ, {"WAYLAND_DISPLAY": "wayland-0"}, clear=True
        ), mock.patch.object(
            paste.shutil, "which", side_effect=which_only("wl-copy")
        ), mock.patch.object(paste.subprocess, "run") as run:
            run.return_value = mock.Mock(returncode=0)
            ok = paste.write_item(mock.Mock(kind="text"), "hello")
        self.assertTrue(ok)
        selections = [call.args[0] for call in run.call_args_list]
        # One call without --primary (CLIPBOARD), one with (PRIMARY).
        self.assertTrue(any("--primary" not in cmd for cmd in selections))
        self.assertTrue(any("--primary" in cmd for cmd in selections))
        self.assertEqual(len(selections), 2)

    def test_image_writes_only_clipboard_via_external_tool(self) -> None:
        with mock.patch.dict(
            os.environ, {"WAYLAND_DISPLAY": "wayland-0"}, clear=True
        ), mock.patch.object(
            paste.shutil, "which", side_effect=which_only("wl-copy")
        ), mock.patch.object(paste.subprocess, "run") as run:
            run.return_value = mock.Mock(returncode=0)
            ok = paste.write_item(mock.Mock(kind="image"), b"\x89PNG\r\n\x1a\n")
        self.assertTrue(ok)
        selections = [call.args[0] for call in run.call_args_list]
        # Exactly one CLIPBOARD call, no PRIMARY (images cannot go to PRIMARY).
        self.assertEqual(len(selections), 1)
        self.assertNotIn("--primary", selections[0])
        self.assertIn("image/png", selections[0])

    def test_primary_failure_does_not_fail_the_copy(self) -> None:
        # CLIPBOARD succeeds, PRIMARY raises: the copy still reports success.
        def run_side_effect(cmd, **_kwargs):
            if "--primary" in cmd:
                raise OSError("primary failed")
            return mock.Mock(returncode=0)

        with mock.patch.dict(
            os.environ, {"WAYLAND_DISPLAY": "wayland-0"}, clear=True
        ), mock.patch.object(
            paste.shutil, "which", side_effect=which_only("wl-copy")
        ), mock.patch.object(paste.subprocess, "run", side_effect=run_side_effect):
            ok = paste.write_item(mock.Mock(kind="text"), "hello")
        self.assertTrue(ok)

    # ---- GDK fallback path (no external tool) ------------------------------

    def test_text_falls_back_to_gdk_for_both_selections(self) -> None:
        display, regular, primary = self._display_with_clipboards()
        with mock.patch.dict(os.environ, {"DISPLAY": ":0"}, clear=True), mock.patch.object(
            paste.shutil, "which", return_value=None
        ), mock.patch.object(paste.Gdk.Display, "get_default", return_value=display):
            ok = paste.write_item(mock.Mock(kind="text"), "hello")
        self.assertTrue(ok)
        regular.set_content.assert_called_once()
        primary.set_content.assert_called_once()

    def test_image_fallback_only_touches_clipboard(self) -> None:
        display, regular, primary = self._display_with_clipboards()
        with mock.patch.dict(os.environ, {"DISPLAY": ":0"}, clear=True), mock.patch.object(
            paste.shutil, "which", return_value=None
        ), mock.patch.object(paste.Gdk.Display, "get_default", return_value=display):
            ok = paste.write_item(mock.Mock(kind="image"), b"\x89PNG\r\n\x1a\n")
        self.assertTrue(ok)
        regular.set_content.assert_called_once()
        primary.set_content.assert_not_called()


class PrimarySelectionTests(unittest.TestCase):
    def test_wayland_uses_wl_copy_primary(self) -> None:
        with mock.patch.dict(
            os.environ, {"WAYLAND_DISPLAY": "wayland-0"}, clear=True
        ), mock.patch.object(paste.shutil, "which", side_effect=which_only("wl-copy")):
            self.assertEqual(
                paste._primary_command(),
                ["wl-copy", "--primary", "--type", "text/plain;charset=utf-8"],
            )

    def test_wayland_without_wl_copy_has_no_command(self) -> None:
        with mock.patch.dict(
            os.environ, {"WAYLAND_DISPLAY": "wayland-0"}, clear=True
        ), mock.patch.object(paste.shutil, "which", return_value=None):
            self.assertIsNone(paste._primary_command())

    def test_x11_prefers_xclip(self) -> None:
        with mock.patch.dict(os.environ, {"DISPLAY": ":0"}, clear=True), mock.patch.object(
            paste.shutil, "which", side_effect=which_only("xclip", "xsel")
        ):
            self.assertEqual(
                paste._primary_command(), ["xclip", "-selection", "primary"]
            )

    def test_x11_falls_back_to_xsel(self) -> None:
        with mock.patch.dict(os.environ, {"DISPLAY": ":0"}, clear=True), mock.patch.object(
            paste.shutil, "which", side_effect=which_only("xsel")
        ):
            self.assertEqual(
                paste._primary_command(), ["xsel", "--primary", "--input"]
            )

    def test_external_write_feeds_text_on_stdin(self) -> None:
        with mock.patch.dict(
            os.environ, {"WAYLAND_DISPLAY": "wayland-0"}, clear=True
        ), mock.patch.object(
            paste.shutil, "which", side_effect=which_only("wl-copy")
        ), mock.patch.object(paste.subprocess, "run") as run:
            run.return_value = mock.Mock(returncode=0)
            self.assertTrue(paste._write_primary_external("hello"))
            run.assert_called_once()
            self.assertEqual(run.call_args.kwargs["input"], b"hello")

    def test_external_write_returns_false_without_a_tool(self) -> None:
        with mock.patch.dict(os.environ, {"DISPLAY": ":0"}, clear=True), mock.patch.object(
            paste.shutil, "which", return_value=None
        ):
            self.assertFalse(paste._write_primary_external("hello"))


if __name__ == "__main__":
    unittest.main()

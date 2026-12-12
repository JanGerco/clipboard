"""Tests for config defaults and validation. No files are read or written."""

from __future__ import annotations

import unittest

from linux_clipboard_history.config import DEFAULTS, _validate


class ConfigValidationTests(unittest.TestCase):
    def test_paste_defaults_to_auto(self) -> None:
        cfg = _validate({})
        self.assertEqual(cfg["paste_mode"], "auto")
        self.assertEqual(cfg["paste_shortcut"], "auto")
        self.assertEqual(DEFAULTS["paste_mode"], "auto")

    def test_invalid_paste_shortcut_falls_back_to_auto(self) -> None:
        self.assertEqual(
            _validate({"paste_shortcut": "nope"})["paste_shortcut"], "auto"
        )

    def test_valid_paste_shortcut_is_kept(self) -> None:
        self.assertEqual(
            _validate({"paste_shortcut": "ctrl+shift+v"})["paste_shortcut"],
            "ctrl+shift+v",
        )

    def test_paste_mode_copy_is_still_valid(self) -> None:
        self.assertEqual(_validate({"paste_mode": "copy"})["paste_mode"], "copy")

    def test_unknown_key_is_ignored_with_warning(self) -> None:
        with self.assertLogs("linux_clipboard_history.config", level="WARNING") as cm:
            cfg = _validate({"max_item": 100, "paste_mode": "copy"})
        self.assertNotIn("max_item", cfg)
        self.assertEqual(cfg["paste_mode"], "copy")
        self.assertTrue(any("max_item" in line for line in cm.output))

    def test_close_on_focus_loss_is_coerced_to_bool(self) -> None:
        self.assertIs(_validate({"close_on_focus_loss": 0})["close_on_focus_loss"], False)
        self.assertIs(_validate({"close_on_focus_loss": 1})["close_on_focus_loss"], True)

    def test_max_items_is_clamped(self) -> None:
        self.assertEqual(_validate({"max_items": 0})["max_items"], 1)
        self.assertEqual(_validate({"max_items": 99999})["max_items"], 1000)
        self.assertEqual(_validate({"max_items": "nope"})["max_items"], DEFAULTS["max_items"])


if __name__ == "__main__":
    unittest.main()

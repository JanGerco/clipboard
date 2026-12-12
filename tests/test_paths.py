"""Tests for the secure runtime-directory fallback in paths._runtime_base."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from linux_clipboard_history import paths


class RuntimeBaseTests(unittest.TestCase):
    def test_prefers_xdg_runtime_dir(self) -> None:
        with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": "/run/user/1234"}):
            self.assertEqual(paths._runtime_base(), Path("/run/user/1234"))

    def test_creates_missing_fallback_with_0700(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "new"
            with mock.patch.dict(os.environ, {}, clear=True):
                result = paths._runtime_base(fallback=target)
            self.assertEqual(result, target)
            self.assertTrue(target.is_dir())
            self.assertEqual(target.stat().st_mode & 0o777, 0o700)

    def test_accepts_own_0700_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            good = Path(tmp) / "mine"
            good.mkdir(mode=0o700)
            with mock.patch.dict(os.environ, {}, clear=True):
                self.assertEqual(paths._runtime_base(fallback=good), good)

    def test_rejects_directory_owned_by_other_user(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            other = Path(tmp) / "theirs"
            other.mkdir(mode=0o700)
            real_stat = os.lstat(other)

            class OtherOwner:
                st_mode = real_stat.st_mode
                st_uid = os.getuid() + 1

            with mock.patch.dict(os.environ, {}, clear=True), mock.patch.object(
                paths.os, "lstat", return_value=OtherOwner
            ):
                with self.assertRaises(RuntimeError):
                    paths._runtime_base(fallback=other)

    def test_rejects_symlink_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            real = Path(tmp) / "real"
            real.mkdir(mode=0o700)
            link = Path(tmp) / "link"
            link.symlink_to(real)
            with mock.patch.dict(os.environ, {}, clear=True):
                with self.assertRaises(RuntimeError):
                    paths._runtime_base(fallback=link)

    def test_tightens_world_accessible_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            loose = Path(tmp) / "loose"
            loose.mkdir(mode=0o755)
            with mock.patch.dict(os.environ, {}, clear=True):
                paths._runtime_base(fallback=loose)
            self.assertEqual(loose.stat().st_mode & 0o777, 0o700)


if __name__ == "__main__":
    unittest.main()

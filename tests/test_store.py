"""Tests for the storage layer. Run: python3 -m unittest discover -v tests"""

from __future__ import annotations

import base64
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from linux_clipboard_history.store import (
    IMAGE_BYTE_LIMIT,
    PNG_MAGIC,
    Store,
    image_digest,
    text_digest,
)

PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


class StoreTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.store = Store(self.base, max_unpinned=3)
        self.addCleanup(self.store.close)

    def add(self, text: str):
        item = self.store.add_text(text)
        self.assertIsNotNone(item)
        time.sleep(0.002)
        return item

    def test_text_dedupe_moves_item_to_top(self) -> None:
        first = self.add("alpha")
        second = self.add("beta")
        again = self.store.add_text("alpha")

        self.assertIsNotNone(again)
        self.assertEqual(first.id, again.id)
        items = self.store.items()
        self.assertEqual([item.id for item in items], [first.id, second.id])

    def test_prune_keeps_newest_unpinned(self) -> None:
        items = [self.add(f"item {index}") for index in range(6)]
        remaining = [item.id for item in self.store.items()]
        self.assertEqual(len(remaining), 3)
        self.assertEqual(remaining, [items[5].id, items[4].id, items[3].id])
        self.assertEqual(self.store.counts(), (0, 3))

    def test_pinned_items_are_exempt_from_prune_and_ordered_by_recency(self) -> None:
        pinned_a = self.add("pinned a")
        self.store.set_pinned(pinned_a.id, True)
        pinned_b = self.add("pinned b")
        self.store.set_pinned(pinned_b.id, True)
        for index in range(5):
            self.add(f"unpinned {index}")

        items = self.store.items()
        # Pins are kept even though only three unpinned rows survive pruning.
        self.assertEqual(len(items), 5)
        self.assertEqual(self.store.counts(), (2, 3))
        self.assertEqual(
            [item.content for item in items[:3]],
            ["unpinned 4", "unpinned 3", "unpinned 2"],
        )
        self.assertEqual({item.id for item in items[3:]}, {pinned_a.id, pinned_b.id})

    def test_touch_moves_pinned_item_to_top(self) -> None:
        pinned = self.add("pinned")
        self.store.set_pinned(pinned.id, True)
        self.add("newer")
        self.store.touch(pinned.id)
        self.assertEqual(self.store.items()[0].id, pinned.id)

    def test_touch_wins_even_when_the_clock_does_not_advance(self) -> None:
        with mock.patch("linux_clipboard_history.store.time.time", return_value=1000.0):
            first = self.store.add_text("first")
            self.store.add_text("second")
            self.store.touch(first.id)
            self.assertEqual(self.store.items()[0].id, first.id)

    def test_clear_unpinned_keeps_pinned(self) -> None:
        keep = self.add("keep me")
        self.store.set_pinned(keep.id, True)
        self.add("drop me")
        removed = self.store.clear_unpinned()
        self.assertEqual(removed, 1)
        items = self.store.items()
        self.assertEqual([item.id for item in items], [keep.id])

    def test_delete_removes_image_files(self) -> None:
        item = self.store.add_image(PNG_1X1)
        self.assertIsNotNone(item)
        self.assertTrue(Path(item.image_path).exists())

        self.store.delete(item.id)
        self.assertEqual(self.store.items(), [])
        self.assertFalse(Path(item.image_path).exists())
        if item.thumb_path:
            self.assertFalse(Path(item.thumb_path).exists())

    def test_clear_unpinned_removes_image_files(self) -> None:
        item = self.store.add_image(PNG_1X1)
        self.assertIsNotNone(item)
        self.store.clear_unpinned()
        self.assertFalse(Path(item.image_path).exists())

    def test_image_dedupe_and_payload(self) -> None:
        first = self.store.add_image(PNG_1X1)
        second = self.store.add_image(PNG_1X1)
        self.assertIsNotNone(first)
        self.assertEqual(first.id, second.id)
        self.assertEqual(len(self.store.items()), 1)
        self.assertEqual(self.store.read_payload(first), PNG_1X1)
        self.assertEqual(first.hash, image_digest(PNG_1X1))

    def test_invalid_image_rejected(self) -> None:
        self.assertIsNone(self.store.add_image(b"definitely not a png"))
        self.assertIsNone(self.store.add_image(PNG_MAGIC + b"\x00" * (IMAGE_BYTE_LIMIT + 1)))

    def test_empty_text_rejected(self) -> None:
        self.assertIsNone(self.store.add_text(""))
        self.assertIsNone(self.store.add_text("   \n\t  "))
        self.assertEqual(self.store.items(), [])

    def test_search_is_literal_and_text_only(self) -> None:
        self.store.max_unpinned = 10
        self.add("100% done")
        self.add("plain text")
        self.add("under_score")

        results = self.store.items("%")
        self.assertEqual([item.content for item in results], ["100% done"])

        results = self.store.items("_")
        self.assertEqual([item.content for item in results], ["under_score"])

        self.store.add_image(PNG_1X1)
        self.assertEqual(len(self.store.items("")), 4)
        self.assertTrue(all(not item.is_image for item in self.store.items("e")))

    def test_touch_moves_to_top(self) -> None:
        first = self.add("first")
        self.add("second")
        self.store.touch(first.id)
        self.assertEqual(self.store.items()[0].id, first.id)

    def test_text_digest_stable(self) -> None:
        self.assertEqual(text_digest("abc"), text_digest("abc"))
        self.assertNotEqual(text_digest("abc"), text_digest("abd"))

    def test_history_limit_from_constructor(self) -> None:
        small = Store(self.base / "small", max_unpinned=1)
        self.addCleanup(small.close)
        for index in range(4):
            small.add_text(f"value {index}")
        self.assertEqual(len(small.items()), 1)


if __name__ == "__main__":
    unittest.main()

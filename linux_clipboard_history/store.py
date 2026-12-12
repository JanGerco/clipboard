"""SQLite-backed clipboard history with content deduplication and pruning."""

from __future__ import annotations

import hashlib
import logging
import os
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

TEXT_BYTE_LIMIT = 1_000_000
IMAGE_BYTE_LIMIT = 20_000_000
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL CHECK (kind IN ('text', 'image')),
    hash TEXT NOT NULL UNIQUE,
    content TEXT,
    image_path TEXT,
    thumb_path TEXT,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    pinned INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    pinned_at REAL
);
DROP INDEX IF EXISTS idx_items_order;
CREATE INDEX IF NOT EXISTS idx_items_recent
    ON items (created_at DESC, id DESC);
"""

# Every row is ordered by recency only. Pinned entries are exempt from pruning
# but are not forced above newer items, so a copied/pasted entry really is the
# first row in the popup.
_ORDER = """
ORDER BY created_at DESC, id DESC
"""


@dataclass(frozen=True)
class Item:
    id: int
    kind: str
    hash: str
    content: str | None
    image_path: str | None
    thumb_path: str | None
    size_bytes: int
    pinned: bool
    created_at: float
    pinned_at: float | None

    @property
    def is_image(self) -> bool:
        return self.kind == "image"

    def preview_text(self, limit: int = 700) -> str:
        text = (self.content or "").strip()
        if len(text) <= limit:
            return text
        return text[: limit - 1].rstrip() + "\u2026"


def text_digest(text: str) -> str:
    return hashlib.sha256(b"text\0" + text.encode("utf-8")).hexdigest()


def image_digest(png: bytes) -> str:
    return hashlib.sha256(b"image\0" + png).hexdigest()


def _row_to_item(row: sqlite3.Row) -> Item:
    return Item(
        id=row["id"],
        kind=row["kind"],
        hash=row["hash"],
        content=row["content"],
        image_path=row["image_path"],
        thumb_path=row["thumb_path"],
        size_bytes=row["size_bytes"],
        pinned=bool(row["pinned"]),
        created_at=row["created_at"],
        pinned_at=row["pinned_at"],
    )


class Store:
    def __init__(self, base_dir: Path, max_unpinned: int = 50):
        self.base_dir = Path(base_dir)
        self.images_dir = self.base_dir / "images"
        self.thumbs_dir = self.base_dir / "thumbs"
        self.db_path = self.base_dir / "history.db"
        self.max_unpinned = max(1, int(max_unpinned))

        self.base_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.images_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.thumbs_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        for directory in (self.base_dir, self.images_dir, self.thumbs_dir):
            try:
                os.chmod(directory, 0o700)
            except OSError:
                pass

        self.conn = sqlite3.connect(self.db_path, timeout=5)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.executescript(_SCHEMA)
        self.conn.execute("PRAGMA user_version=1")
        self.conn.commit()
        self.prune()

    # ------------------------------------------------------------------ writes

    def add_text(self, text: str) -> Item | None:
        if not text or not text.strip():
            return None
        raw = text.encode("utf-8")
        if len(raw) > TEXT_BYTE_LIMIT:
            log.debug("Skipping oversized text (%d bytes)", len(raw))
            return None
        return self._add(
            kind="text",
            digest=text_digest(text),
            content=text,
            image_path=None,
            thumb_path=None,
            size_bytes=len(raw),
        )

    def add_image(self, png: bytes) -> Item | None:
        if not png or not png.startswith(PNG_MAGIC):
            return None
        if len(png) > IMAGE_BYTE_LIMIT:
            log.debug("Skipping oversized image (%d bytes)", len(png))
            return None

        digest = image_digest(png)
        image_path = self.images_dir / f"{digest}.png"
        thumb_path = self.thumbs_dir / f"{digest}.png"

        if not image_path.exists():
            try:
                self._write_atomic(image_path, png)
            except OSError as exc:
                log.warning("Could not store image: %s", exc)
                return None

        if not thumb_path.exists():
            if not self._make_thumbnail(image_path, thumb_path):
                thumb_path = None

        return self._add(
            kind="image",
            digest=digest,
            content=None,
            image_path=str(image_path),
            thumb_path=str(thumb_path) if thumb_path else None,
            size_bytes=len(png),
        )

    def _next_created_at(self) -> float:
        """Strictly increasing timestamp so recency ordering is unambiguous."""
        row = self.conn.execute("SELECT MAX(created_at) FROM items").fetchone()
        latest = float(row[0] or 0.0)
        return max(time.time(), latest + 0.000001)

    def _add(
        self,
        *,
        kind: str,
        digest: str,
        content: str | None,
        image_path: str | None,
        thumb_path: str | None,
        size_bytes: int,
    ) -> Item | None:
        with self.conn:
            now = self._next_created_at()
            row = self.conn.execute(
                "SELECT * FROM items WHERE hash = ?", (digest,)
            ).fetchone()
            if row is not None:
                # Same content already known: move it to the top instead of
                # creating a duplicate.
                self.conn.execute(
                    "UPDATE items SET created_at = ? WHERE id = ?",
                    (now, row["id"]),
                )
                item_id = row["id"]
            else:
                cur = self.conn.execute(
                    """
                    INSERT INTO items
                        (kind, hash, content, image_path, thumb_path,
                         size_bytes, pinned, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, 0, ?)
                    """,
                    (kind, digest, content, image_path, thumb_path, size_bytes, now),
                )
                item_id = int(cur.lastrowid)
                self._prune_unlocked()
        row = self.conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
        return _row_to_item(row) if row else None

    def touch(self, item_id: int) -> None:
        with self.conn:
            self.conn.execute(
                "UPDATE items SET created_at = ? WHERE id = ?",
                (self._next_created_at(), item_id),
            )

    def set_pinned(self, item_id: int, pinned: bool) -> None:
        with self.conn:
            self.conn.execute(
                "UPDATE items SET pinned = ?, pinned_at = ? WHERE id = ?",
                (1 if pinned else 0, time.time() if pinned else None, item_id),
            )

    def delete(self, item_id: int) -> None:
        with self.conn:
            row = self.conn.execute(
                "SELECT * FROM items WHERE id = ?", (item_id,)
            ).fetchone()
            if row is None:
                return
            self.conn.execute("DELETE FROM items WHERE id = ?", (item_id,))
        self._unlink_files(row)

    def clear_unpinned(self) -> int:
        with self.conn:
            rows = self.conn.execute(
                "SELECT * FROM items WHERE pinned = 0"
            ).fetchall()
            self.conn.execute("DELETE FROM items WHERE pinned = 0")
        for row in rows:
            self._unlink_files(row)
        return len(rows)

    def prune(self) -> int:
        with self.conn:
            return self._prune_unlocked()

    def _prune_unlocked(self) -> int:
        rows = self.conn.execute(
            """
            SELECT * FROM items
            WHERE pinned = 0
            ORDER BY created_at DESC, id DESC
            LIMIT -1 OFFSET ?
            """,
            (self.max_unpinned,),
        ).fetchall()
        if not rows:
            return 0
        self.conn.execute(
            "DELETE FROM items WHERE pinned = 0 ORDER BY created_at DESC, id DESC "
            "LIMIT -1 OFFSET ?",
            (self.max_unpinned,),
        )
        for row in rows:
            self._unlink_files(row)
        return len(rows)

    # ------------------------------------------------------------------- reads

    def get(self, item_id: int) -> Item | None:
        row = self.conn.execute(
            "SELECT * FROM items WHERE id = ?", (item_id,)
        ).fetchone()
        return _row_to_item(row) if row else None

    def items(self, query: str = "") -> list[Item]:
        query = (query or "").strip()
        if query:
            escaped = (
                query.replace("\\", "\\\\")
                .replace("%", "\\%")
                .replace("_", "\\_")
            )
            rows = self.conn.execute(
                "SELECT * FROM items WHERE kind = 'text' "
                "AND content LIKE ? ESCAPE '\\' " + _ORDER,
                (f"%{escaped}%",),
            ).fetchall()
        else:
            rows = self.conn.execute("SELECT * FROM items " + _ORDER).fetchall()
        return [_row_to_item(row) for row in rows]

    def counts(self) -> tuple[int, int]:
        row = self.conn.execute(
            "SELECT "
            "SUM(CASE WHEN pinned = 1 THEN 1 ELSE 0 END) AS pinned, "
            "SUM(CASE WHEN pinned = 0 THEN 1 ELSE 0 END) AS unpinned "
            "FROM items"
        ).fetchone()
        return int(row["pinned"] or 0), int(row["unpinned"] or 0)

    def read_payload(self, item: Item) -> str | bytes | None:
        if item.kind == "text":
            return item.content
        if item.image_path:
            try:
                return Path(item.image_path).read_bytes()
            except OSError as exc:
                log.warning("Could not read image %s: %s", item.image_path, exc)
        return None

    # ------------------------------------------------------------------ helpers

    @staticmethod
    def _write_atomic(path: Path, data: bytes) -> None:
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        with tmp.open("wb") as fh:
            fh.write(data)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)

    @staticmethod
    def _make_thumbnail(source: Path, target: Path) -> bool:
        try:
            import gi

            gi.require_version("GdkPixbuf", "2.0")
            from gi.repository import GdkPixbuf

            pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(
                str(source), 480, 320, True
            )
            pixbuf.savev(str(target), "png", [], [])
            os.chmod(target, 0o600)
            return True
        except Exception as exc:  # pragma: no cover - depends on GTK install
            log.debug("Thumbnail generation failed: %s", exc)
            return False

    @staticmethod
    def _unlink_files(row: sqlite3.Row) -> None:
        for key in ("image_path", "thumb_path"):
            path = row[key]
            if not path:
                continue
            try:
                Path(path).unlink()
            except FileNotFoundError:
                pass
            except OSError as exc:
                log.debug("Could not remove %s: %s", path, exc)

    def close(self) -> None:
        try:
            self.conn.close()
        except sqlite3.Error:
            pass

"""Clipboard helper used by `wl-paste --watch`.

Reads stdin, validates it, and atomically drops a file into the daemon's
incoming directory. Used only by the optional wl-clipboard backend.
"""

from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path

TEXT_LIMIT = 1_000_000
IMAGE_LIMIT = 20_000_000
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print("usage: capture.py {text|image} DIR", file=sys.stderr)
        return 2
    kind, directory = argv[1], Path(argv[2])
    if kind not in ("text", "image"):
        return 2

    limit = TEXT_LIMIT if kind == "text" else IMAGE_LIMIT
    data = sys.stdin.buffer.read(limit + 1)
    if not data or len(data) > limit:
        return 0
    if kind == "image" and not data.startswith(PNG_MAGIC):
        return 0
    if kind == "text":
        try:
            if not data.decode("utf-8").strip():
                return 0
        except UnicodeDecodeError:
            return 0

    os.umask(0o077)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = directory / f".tmp-{uuid.uuid4().hex}"
    final = directory / f"{kind}-{uuid.uuid4().hex}.bin"
    try:
        with tmp.open("wb") as fh:
            fh.write(data)
        os.replace(tmp, final)
    except OSError as exc:
        print(f"capture: {exc}", file=sys.stderr)
        try:
            tmp.unlink()
        except OSError:
            pass
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))

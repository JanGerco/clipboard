"""Command line entry point."""

from __future__ import annotations

import argparse
import logging
import os
import sys


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--toggle",
        action="store_true",
        help="show or hide the history popup (the default action)",
    )
    parser.add_argument("--show", action="store_true", help="show the popup")
    parser.add_argument("--hide", action="store_true", help="hide the popup")
    parser.add_argument(
        "--clear", action="store_true", help="delete all unpinned history items"
    )
    parser.add_argument("--pause", action="store_true", help="pause clipboard capture")
    parser.add_argument("--resume", action="store_true", help="resume clipboard capture")
    parser.add_argument("--quit", action="store_true", help="stop the background daemon")
    parser.add_argument(
        "--daemon",
        action="store_true",
        help="run in the background without opening the popup",
    )
    parser.add_argument(
        "--paste-mode",
        choices=["copy", "auto"],
        help="override paste behavior for this session",
    )
    parser.add_argument(
        "--paste-shortcut",
        choices=["auto", "ctrl+v", "ctrl+shift+v"],
        help="override the synthetic paste shortcut for this session",
    )
    parser.add_argument("--version", action="store_true", help="show the version")


def main(argv: list[str] | None = None) -> int:
    # Clipboard contents are sensitive; keep everything we create private.
    os.umask(0o077)

    raw = list(sys.argv[1:] if argv is None else argv)

    parser = argparse.ArgumentParser(
        prog="clipboard-history",
        description="Clipboard history popup for GNOME (Wayland and X11).",
    )
    add_arguments(parser)
    ns, unknown = parser.parse_known_args(raw)
    if unknown:
        parser.error("unrecognized arguments: " + " ".join(unknown))

    if ns.version:
        from . import __version__

        print(f"clipboard-history {__version__}")
        return 0

    if not os.environ.get("WAYLAND_DISPLAY") and not os.environ.get("DISPLAY"):
        print(
            "clipboard-history: no Wayland or X11 display found in the environment",
            file=sys.stderr,
        )
        return 1

    level = logging.DEBUG if os.environ.get("CLIPBOARD_HISTORY_DEBUG") else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    from .app import ClipboardApplication

    app = ClipboardApplication()
    return app.run([sys.argv[0], *raw])


if __name__ == "__main__":
    raise SystemExit(main())

"""Clean cross-platform launcher for the Nodecraft floating PySide6 panel.

Runnable via:
    python -m nodecraft
or imported from a DaVinci Resolve `Workspace > Scripts > Nodecraft` wrapper
without any hardcoded user paths.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

from PySide6 import QtCore, QtWidgets

from nodecraft import __version__
from nodecraft.engine.presets import PresetStore
from nodecraft.engine.resolve_bridge import ResolveBridge
from nodecraft.ui.main_window import NodecraftMainWindow


def launch(argv: Sequence[str] | None = None) -> int:
    """Start the Nodecraft PySide6 application."""
    parser = argparse.ArgumentParser(
        prog="nodecraft",
        description=(
            f"Nodecraft v{__version__} — Adaptive Native Node Grading Panel "
            "for DaVinci Resolve Studio"
        ),
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"nodecraft v{__version__}",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Launch panel UI without connecting to Resolve on startup",
    )
    parser.add_argument(
        "--presets-dir",
        type=Path,
        default=None,
        help="Override JSON preset storage directory",
    )
    parser.add_argument(
        "--tab",
        choices=("grade", "match"),
        default="grade",
        help="Initial active panel tab (default: grade)",
    )
    parser.add_argument(
        "--capture-panel",
        type=Path,
        default=None,
        help="Render and save a PNG screenshot of the panel window",
    )
    parser.add_argument(
        "--auto-close-ms",
        type=int,
        default=0,
        help="Automatically close the panel after N milliseconds (useful for QA)",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)

    app = QtWidgets.QApplication.instance()
    owns_app = app is None
    if app is None:
        app = QtWidgets.QApplication(sys.argv)

    bridge = ResolveBridge()
    store = PresetStore(args.presets_dir)
    window = NodecraftMainWindow(
        bridge=bridge,
        preset_store=store,
        connect_on_start=not args.offline,
    )
    if args.tab == "match":
        window.set_active_tab(1)
    window.show()

    if args.capture_panel is not None:
        target = args.capture_panel

        def _capture() -> None:
            target.parent.mkdir(parents=True, exist_ok=True)
            window.grab().save(str(target))

        QtCore.QTimer.singleShot(250, _capture)

    if args.auto_close_ms > 0:
        QtCore.QTimer.singleShot(args.auto_close_ms, app.quit)

    if owns_app:
        return int(app.exec())
    return 0


def main() -> int:
    return launch()


if __name__ == "__main__":
    raise SystemExit(main())

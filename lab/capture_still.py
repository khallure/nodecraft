"""Helper to capture a real .drx export from the active Resolve clip.

Usage:
    python lab/capture_still.py --name 00_baseline
    python lab/capture_still.py --name 01_exposure_plus1

Grabs a temporary still on the active timeline clip, exports it as `.drx` into
`lab/exports/`, cleans up the temporary still from the Resolve Gallery album,
and prints the exact `.drx` file path created.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from runtime_check import load_resolve_module


def export_current_clip_drx(output_dir: Path, prefix: str, keep_still: bool = False) -> Path:
    dvr = load_resolve_module()
    resolve = dvr.scriptapp("Resolve")
    if resolve is None:
        raise RuntimeError(
            "Could not connect to DaVinci Resolve Studio. "
            "Open Resolve Studio and ensure Preferences > System > General > "
            "External scripting using = Local."
        )

    pm = resolve.GetProjectManager()
    project = pm.GetCurrentProject()
    if project is None:
        raise RuntimeError("No active Resolve project loaded.")

    timeline = project.GetCurrentTimeline()
    if timeline is None:
        raise RuntimeError("No active timeline in current project.")

    gallery = project.GetGallery()
    album = gallery.GetCurrentStillAlbum()
    if album is None:
        albums = gallery.GetGalleryStillAlbums()
        if not albums:
            raise RuntimeError("No Gallery Still album available.")
        album = albums[0]
        gallery.SetCurrentStillAlbum(album)

    output_dir.mkdir(parents=True, exist_ok=True)
    before = {p.name for p in output_dir.glob("*.drx")}

    still = timeline.GrabStill()
    if still is None:
        raise RuntimeError(
            "GrabStill() returned None. Make sure the playhead is over a video clip "
            "and Resolve is on the Color page (or a valid clip is active)."
        )

    ok = False
    try:
        for attempt in range(2):
            time.sleep(0.25 if attempt == 0 else 0.5)
            ok = bool(album.ExportStills([still], str(output_dir), prefix, "drx"))
            if ok:
                break
    finally:
        if not keep_still:
            album.DeleteStills([still])

    if not ok:
        raise RuntimeError("ExportStills(..., 'drx') returned False.")

    after_files = sorted(
        (p for p in output_dir.glob("*.drx") if p.name not in before),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if not after_files:
        # Fallback: look for files starting with prefix
        after_files = sorted(
            output_dir.glob(f"{prefix}*.drx"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
    if not after_files:
        raise RuntimeError(f"ExportStills succeeded but no .drx found in {output_dir}")

    exported = after_files[0]
    target = output_dir / f"{prefix}.drx"
    if exported != target:
        if target.exists():
            target.unlink()
        exported.rename(target)
        exported = target

    # Clean up paired sidecar thumbnail (.dpx/.png/.jpg) if Resolve wrote one alongside .drx
    for sidecar in output_dir.glob(f"{prefix}*"):
        if sidecar.suffix.lower() != ".drx" and sidecar.is_file():
            sidecar.unlink()

    return exported


def main() -> int:
    parser = argparse.ArgumentParser(description="Capture current Resolve clip grade as .drx")
    parser.add_argument("--name", required=True, help="Output base name (without .drx)")
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path(__file__).resolve().parent / "exports",
        help="Destination folder (default: lab/exports)",
    )
    parser.add_argument("--keep-still", action="store_true", help="Do not delete temporary Gallery still")
    args = parser.parse_args()

    try:
        drx_path = export_current_clip_drx(args.out_dir, args.name, keep_still=args.keep_still)
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    print(f"Exported: {drx_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Step 2: Capture automated Resolve API .drx baselines.

Exports:
- 00_baseline.drx       : clean reset node graph
- 01_cdl.drx            : Node 1 modified via TimelineItem.SetCDL
- 02_node_disabled.drx  : clean reset node graph with Node 1 disabled
Then resets the clip cleanly for Step 3 UI captures.
"""

from __future__ import annotations

import sys
from pathlib import Path

from capture_still import export_current_clip_drx
from runtime_check import load_resolve_module


def main() -> int:
    lab_dir = Path(__file__).resolve().parent
    exports_dir = lab_dir / "exports"

    dvr = load_resolve_module()
    resolve = dvr.scriptapp("Resolve")
    if resolve is None:
        print("ERROR: Resolve scripting instance unavailable.", file=sys.stderr)
        return 1

    resolve.OpenPage("color")
    project = resolve.GetProjectManager().GetCurrentProject()
    timeline = project.GetCurrentTimeline() if project else None
    item = timeline.GetCurrentVideoItem() if timeline else None
    if item is None:
        print("ERROR: No active video item on timeline.", file=sys.stderr)
        return 1

    graph = item.GetNodeGraph()
    if graph is None:
        print("ERROR: Could not get node graph for current clip.", file=sys.stderr)
        return 1

    # 1. Clean baseline
    if not graph.ResetAllGrades():
        print("ERROR: ResetAllGrades() failed before 00_baseline.", file=sys.stderr)
        return 1
    p0 = export_current_clip_drx(exports_dir, "00_baseline")
    print(f"Captured: {p0}")

    # 2. CDL delta on Node 1
    cdl_ok = item.SetCDL(
        {
            "NodeIndex": "1",
            "Slope": "1.2 1.0 0.85",
            "Offset": "0.05 0.0 -0.02",
            "Power": "1.05 1.0 0.95",
            "Saturation": "1.15",
        }
    )
    if not cdl_ok:
        print("ERROR: SetCDL() returned False.", file=sys.stderr)
        return 1
    p1 = export_current_clip_drx(exports_dir, "01_cdl")
    print(f"Captured: {p1}")

    # 3. Node 1 disabled
    if not graph.ResetAllGrades():
        print("ERROR: ResetAllGrades() failed before 02_node_disabled.", file=sys.stderr)
        return 1
    if not graph.SetNodeEnabled(1, False):
        print("ERROR: SetNodeEnabled(1, False) returned False.", file=sys.stderr)
        return 1
    p2 = export_current_clip_drx(exports_dir, "02_node_disabled")
    print(f"Captured: {p2}")

    # Leave clip clean for Step 3
    if not graph.ResetAllGrades():
        print("ERROR: ResetAllGrades() failed during cleanup.", file=sys.stderr)
        return 1

    print("All API baseline .drx files captured and clip reset cleanly.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

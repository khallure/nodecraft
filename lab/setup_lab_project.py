"""Step 1: Create an isolated Resolve Studio sandbox project and test chart clip.

Generates a synthetic SMPTE color bars video (`lab/exports/test_chart.mp4`) if
absent, loads or creates `Nodecraft_Lab_Test`, creates `Lab_Timeline`, switches
to the Color Page, and prints active clip and node graph diagnostics.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from runtime_check import load_resolve_module


def ensure_test_chart(video_path: Path) -> Path:
    """Create a 5-second 1080p SMPTE test chart video via ffmpeg if missing."""
    video_path.parent.mkdir(parents=True, exist_ok=True)
    if video_path.exists() and video_path.stat().st_size > 0:
        return video_path

    cmd = [
        "ffmpeg",
        "-y",
        "-f",
        "lavfi",
        "-i",
        "smptehdbars=size=1920x1080:rate=24:duration=5",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        str(video_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed ({proc.returncode}): {proc.stderr.strip()}")
    return video_path


def main() -> int:
    lab_dir = Path(__file__).resolve().parent
    chart_path = ensure_test_chart(lab_dir / "exports" / "test_chart.mp4")
    print(f"Test chart ready: {chart_path}")

    dvr = load_resolve_module()
    resolve = dvr.scriptapp("Resolve")
    if resolve is None:
        print("ERROR: Resolve scripting instance unavailable.", file=sys.stderr)
        return 1

    pm = resolve.GetProjectManager()
    project = pm.LoadProject("Nodecraft_Lab_Test")
    if project is None:
        project = pm.CreateProject("Nodecraft_Lab_Test")
    if project is None:
        print("ERROR: Failed to load or create 'Nodecraft_Lab_Test'.", file=sys.stderr)
        return 1

    media_pool = project.GetMediaPool()
    root_folder = media_pool.GetRootFolder()
    clips = root_folder.GetClipList() or []
    if not clips:
        clips = media_pool.ImportMedia([str(chart_path)]) or []
    if not clips:
        print("ERROR: Failed to import test chart into Media Pool.", file=sys.stderr)
        return 1

    if project.GetTimelineCount() == 0:
        timeline = media_pool.CreateTimelineFromClips("Lab_Timeline", clips)
    else:
        timeline = project.GetCurrentTimeline() or project.GetTimelineByIndex(1)

    if timeline is None:
        print("ERROR: Failed to load or create 'Lab_Timeline'.", file=sys.stderr)
        return 1

    project.SetCurrentTimeline(timeline)
    resolve.OpenPage("color")

    current_page = resolve.GetCurrentPage()
    item = timeline.GetCurrentVideoItem()
    num_nodes = None
    item_name = None
    if item is not None:
        item_name = item.GetName()
        graph = item.GetNodeGraph()
        if graph is not None:
            num_nodes = graph.GetNumNodes()

    print(f"Project   : {project.GetName()}")
    print(f"Timeline  : {timeline.GetName()}")
    print(f"Page      : {current_page}")
    print(f"Clip      : {item_name}")
    print(f"NumNodes  : {num_nodes}")

    if current_page != "color" or item is None or not num_nodes or num_nodes < 1:
        print("ERROR: Color Page clip or node graph is not ready.", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

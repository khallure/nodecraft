"""Small helper for resetting and inspecting the active Resolve clip between UI captures."""

from __future__ import annotations

import argparse
import json
import sys

from runtime_check import load_resolve_module


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect or reset active Resolve Color clip.")
    parser.add_argument("action", choices=("status", "reset", "open_color"))
    args = parser.parse_args()

    dvr = load_resolve_module()
    resolve = dvr.scriptapp("Resolve")
    if resolve is None:
        print("ERROR: Resolve unavailable.", file=sys.stderr)
        return 1

    if args.action == "open_color":
        resolve.OpenPage("color")

    project = resolve.GetProjectManager().GetCurrentProject()
    timeline = project.GetCurrentTimeline() if project else None
    item = timeline.GetCurrentVideoItem() if timeline else None
    if item is None:
        print("ERROR: No active video item.", file=sys.stderr)
        return 1
    graph = item.GetNodeGraph()
    if graph is None:
        print("ERROR: No node graph.", file=sys.stderr)
        return 1

    if args.action == "reset":
        ok = bool(graph.ResetAllGrades())
        print(f"ResetAllGrades: {ok}")
        if not ok:
            return 1

    nodes = []
    count = graph.GetNumNodes()
    for idx in range(1, count + 1):
        nodes.append(
            {
                "index": idx,
                "label": graph.GetNodeLabel(idx),
                "tools": graph.GetToolsInNode(idx),
            }
        )
    print(
        json.dumps(
            {
                "project": project.GetName(),
                "timeline": timeline.GetName(),
                "page": resolve.GetCurrentPage(),
                "clip": item.GetName(),
                "num_nodes": count,
                "nodes": nodes,
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

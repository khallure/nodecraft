"""Gate 3: Safe round-trip native node merge verification against Resolve 20.3.2.9.

Verifies:
1. Byte-identical lossless Protobuf wire round-trip across all captured .drx files.
2. Live GrabStill -> ExportStills('drx') -> merge native Nodecraft nodes
   (`BASE`, `TONE`, `BW`, `CST OUT`) while preserving pre-existing manual user
   nodes (`USER_MANUAL`) -> ApplyGradeFromDRX.
3. In-place parameter updates preserving both `USER_MANUAL` and existing CDL /
   sibling parameters on Nodecraft nodes (`SetCDL` + `Tint` retained when `Temp`
   updates), plus instant `SetNodeEnabled`.
"""

from __future__ import annotations

import math
import sys
import time
from pathlib import Path

from capture_still import export_current_clip_drx
from drx_proto import (
    PARAM_CONTRAST,
    PARAM_HIGHLIGHTS,
    PARAM_PIVOT,
    PARAM_RGB_MIXER_MODE,
    PARAM_SATURATION,
    PARAM_SHADOWS,
    PARAM_SLOPE_R,
    PARAM_TEMP,
    PARAM_TINT,
    NodeSpec,
    make_cst_spec,
    merge_nodecraft_nodes,
    read_node_params,
    rename_node_in_drx,
    verify_lossless_roundtrip,
)
from runtime_check import load_resolve_module


def _approx(actual: float, expected: float, tol: float = 1e-3) -> bool:
    return math.isfinite(actual) and abs(actual - expected) <= tol


def main() -> int:
    lab_dir = Path(__file__).resolve().parent
    exports_dir = lab_dir / "exports"

    # 1. Offline lossless wire check on all baseline captures
    baseline_files = sorted(
        p
        for p in exports_dir.glob("*.drx")
        if not p.name.startswith(("rt_", "test_"))
    )
    assert baseline_files, "No baseline .drx files found in lab/exports/"
    for drx_path in baseline_files:
        ok = verify_lossless_roundtrip(drx_path)
        assert ok, f"Lossless round-trip failed on {drx_path.name}"
    print(f"[PASS] 1. Lossless Protobuf wire round-trip verified on {len(baseline_files)} .drx files.")

    # 2. Connect to live DaVinci Resolve Studio
    dvr = load_resolve_module()
    resolve = dvr.scriptapp("Resolve")
    if resolve is None:
        raise RuntimeError("Resolve scripting instance unavailable.")
    resolve.OpenPage("color")
    project = resolve.GetProjectManager().GetCurrentProject()
    timeline = project.GetCurrentTimeline()
    item = timeline.GetCurrentVideoItem()
    if item is None:
        raise RuntimeError("No active video item on timeline.")
    graph = item.GetNodeGraph()

    # Reset and simulate a pre-existing manual user node with CDL + custom label
    assert graph.ResetAllGrades(), "ResetAllGrades() failed"
    assert item.SetCDL(
        {
            "NodeIndex": "1",
            "Slope": "1.18 0.96 1.04",
            "Offset": "0.02 -0.01 0.01",
            "Power": "1.0 1.0 1.0",
            "Saturation": "1.12",
        }
    ), "SetCDL() on Node 1 failed"

    user_drx_path = export_current_clip_drx(exports_dir, "rt_01_user_only")
    labeled_user_xml = rename_node_in_drx(
        user_drx_path.read_text(encoding="utf-8"),
        target_ordinal=1,
        new_label="USER_MANUAL",
    )
    user_labeled_path = exports_dir / "rt_01_user_labeled.drx"
    user_labeled_path.write_text(labeled_user_xml, encoding="utf-8")
    assert graph.ApplyGradeFromDRX(str(user_labeled_path), 0), "ApplyGradeFromDRX failed for user node"
    time.sleep(0.35)
    graph = item.GetNodeGraph()
    assert graph.GetNodeLabel(1) == "USER_MANUAL", f"Unexpected label: {graph.GetNodeLabel(1)!r}"
    print("[PASS] 2. Pre-existing manual node 'USER_MANUAL' (with CDL) established.")

    # 3. Merge Pass 1: Add BASE, TONE, BW, CST OUT while keeping USER_MANUAL
    pass1_specs = [
        NodeSpec(label="BASE", float_params={PARAM_TEMP: 220.0, PARAM_TINT: 12.0}),
        NodeSpec(
            label="TONE",
            float_params={
                PARAM_CONTRAST: 1.20,
                PARAM_PIVOT: 0.42,
                PARAM_HIGHLIGHTS: -20.0,
                PARAM_SHADOWS: 18.0,
            },
        ),
        NodeSpec(label="BW", int_params={PARAM_RGB_MIXER_MODE: 4}, enabled=True),
        make_cst_spec(
            label="CST OUT",
            input_cs="DWG_COLORSPACE",
            input_gamma="DAV_INTER_OETF_GAMMA",
            output_cs="REC709_COLORSPACE",
            output_gamma="TWOPOINTFOUR_GAMMA",
            fwd_ootf=1,
        ),
    ]

    merged_xml, merge_summary = merge_nodecraft_nodes(labeled_user_xml, pass1_specs)
    merged_path = exports_dir / "rt_02_merged.drx"
    merged_path.write_text(merged_xml, encoding="utf-8")
    assert graph.ApplyGradeFromDRX(str(merged_path), 0), "ApplyGradeFromDRX failed on Pass 1 merge"
    time.sleep(0.35)
    graph = item.GetNodeGraph()

    num_nodes = graph.GetNumNodes()
    labels = [graph.GetNodeLabel(i) for i in range(1, num_nodes + 1)]
    assert labels == ["USER_MANUAL", "BASE", "TONE", "BW", "CST OUT"], f"Unexpected labels: {labels}"
    cst_tools = graph.GetToolsInNode(5) or []
    assert any("Color Space Transform" in t for t in cst_tools), f"Missing CST tool: {cst_tools}"

    readback2_path = export_current_clip_drx(exports_dir, "rt_02_readback")
    nodes2 = read_node_params(readback2_path.read_text(encoding="utf-8"))
    assert len(nodes2) == 5
    assert _approx(nodes2[0]["float_params"].get(PARAM_SATURATION, 0.0), 1.12), nodes2[0]
    assert _approx(nodes2[1]["float_params"].get(PARAM_TEMP, 0.0), 220.0), nodes2[1]
    assert _approx(nodes2[1]["float_params"].get(PARAM_TINT, 0.0), 12.0), nodes2[1]
    assert _approx(nodes2[2]["float_params"].get(PARAM_CONTRAST, 0.0), 1.20), nodes2[2]
    assert _approx(nodes2[2]["float_params"].get(PARAM_PIVOT, 0.0), 0.42), nodes2[2]
    assert _approx(nodes2[2]["float_params"].get(PARAM_HIGHLIGHTS, 0.0), -20.0), nodes2[2]
    assert _approx(nodes2[2]["float_params"].get(PARAM_SHADOWS, 0.0), 18.0), nodes2[2]
    assert nodes2[3]["int_params"].get(PARAM_RGB_MIXER_MODE) == 4, nodes2[3]
    assert nodes2[4]["ofx_plugin_id"] == "com.blackmagicdesign.resolvefx.colorspacetransformv2"
    print(f"[PASS] 3. Pass 1 safe merge verified live: {merge_summary}")

    # 4. Merge Pass 2: Simulate live SetCDL on BASE, then update BASE Temp only
    assert item.SetCDL(
        {
            "NodeIndex": "2",
            "Slope": "1.25 1.25 1.25",
            "Offset": "0.0 0.0 0.0",
            "Power": "1.0 1.0 1.0",
            "Saturation": "1.0",
        }
    ), "SetCDL on BASE failed"
    before_u_path = export_current_clip_drx(exports_dir, "rt_03_before_update")
    updated_xml, update_summary = merge_nodecraft_nodes(
        before_u_path.read_text(encoding="utf-8"),
        [NodeSpec(label="BASE", float_params={PARAM_TEMP: -180.0})],
        keep_missing_managed=True,
    )
    updated_path = exports_dir / "rt_03_updated.drx"
    updated_path.write_text(updated_xml, encoding="utf-8")
    assert graph.ApplyGradeFromDRX(str(updated_path), 0), "ApplyGradeFromDRX failed on Pass 2 update"
    time.sleep(0.35)
    graph = item.GetNodeGraph()

    labels2 = [graph.GetNodeLabel(i) for i in range(1, graph.GetNumNodes() + 1)]
    assert labels2 == ["USER_MANUAL", "BASE", "TONE", "BW", "CST OUT"], f"Unexpected labels: {labels2}"

    readback3_path = export_current_clip_drx(exports_dir, "rt_03_readback")
    nodes3 = read_node_params(readback3_path.read_text(encoding="utf-8"))
    assert _approx(nodes3[0]["float_params"].get(PARAM_SATURATION, 0.0), 1.12), nodes3[0]
    assert _approx(nodes3[1]["float_params"].get(PARAM_TEMP, 0.0), -180.0), nodes3[1]
    assert _approx(nodes3[1]["float_params"].get(PARAM_TINT, 0.0), 12.0), nodes3[1]
    assert _approx(nodes3[1]["float_params"].get(PARAM_SLOPE_R, 0.0), 1.25, tol=1e-2), nodes3[1]

    # Verify live instant node enable/disable without graph rebuild
    assert graph.SetNodeEnabled(4, False), "SetNodeEnabled(4, False) failed"
    assert graph.SetNodeEnabled(4, True), "SetNodeEnabled(4, True) failed"
    print(f"[PASS] 4. Pass 2 in-place update + CDL/user preservation verified: {update_summary}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

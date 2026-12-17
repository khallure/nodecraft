"""Incremental isolation probe for Gate 3 multi-node .drx merging."""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from capture_still import export_current_clip_drx
from drx_proto import (
    PARAM_CONTRAST,
    PARAM_HIGHLIGHTS,
    PARAM_PIVOT,
    PARAM_RGB_MIXER_MODE,
    PARAM_SHADOWS,
    PARAM_TEMP,
    PARAM_TINT,
    NodeSpec,
    make_cst_spec,
    merge_nodecraft_nodes,
    rename_node_in_drx,
)
from runtime_check import load_resolve_module


def _apply_and_verify(item, drx_path: Path, expected_labels: list[str], step_name: str) -> None:
    graph = item.GetNodeGraph()
    ok = bool(graph.ApplyGradeFromDRX(str(drx_path), 0))
    print(f"[{step_name}] ApplyGradeFromDRX -> {ok}", flush=True)
    if not ok:
        raise RuntimeError(f"{step_name}: ApplyGradeFromDRX returned False")
    time.sleep(0.35)
    graph = item.GetNodeGraph()
    count = graph.GetNumNodes()
    if count is None:
        raise RuntimeError(f"{step_name}: GetNumNodes() returned None after apply!")
    labels = [graph.GetNodeLabel(i) for i in range(1, count + 1)]
    tools = [graph.GetToolsInNode(i) for i in range(1, count + 1)]
    print(f"[{step_name}] count={count} labels={labels} tools={tools}", flush=True)
    if labels != expected_labels:
        raise AssertionError(f"{step_name}: expected labels {expected_labels}, got {labels}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Incremental probe for Gate 3 .drx merge.")
    parser.add_argument("--explicit-io", action="store_true", help="Attach explicit f9.f3 / f10.f3 links")
    args = parser.parse_args()

    exports_dir = Path(__file__).resolve().parent / "exports"
    dvr = load_resolve_module()
    resolve = dvr.scriptapp("Resolve")
    if resolve is None:
        raise RuntimeError("Resolve unavailable.")
    resolve.OpenPage("color")
    tl = resolve.GetProjectManager().GetCurrentProject().GetCurrentTimeline()
    item = tl.GetCurrentVideoItem()

    # Step A: real unmodified 03_two_nodes_labeled.drx
    _apply_and_verify(item, exports_dir / "03_two_nodes_labeled.drx", ["", "BASE"], "Step A (real 2-node)")

    # Step B: user CDL + rename to USER_MANUAL
    graph = item.GetNodeGraph()
    assert graph.ResetAllGrades()
    assert item.SetCDL(
        {
            "NodeIndex": "1",
            "Slope": "1.18 0.96 1.04",
            "Offset": "0.0 0.0 0.0",
            "Power": "1.0 1.0 1.0",
            "Saturation": "1.12",
        }
    )
    user_p = export_current_clip_drx(exports_dir, "rt_probe_user")
    user_xml = rename_node_in_drx(user_p.read_text(encoding="utf-8"), 1, "USER_MANUAL")
    user_lbl_p = exports_dir / "rt_probe_user_labeled.drx"
    user_lbl_p.write_text(user_xml, encoding="utf-8")
    _apply_and_verify(item, user_lbl_p, ["USER_MANUAL"], "Step B (user node)")

    # Step C: add 1 empty BASE node
    xml_c, _ = merge_nodecraft_nodes(user_xml, [NodeSpec("BASE")], explicit_io_links=args.explicit_io)
    p_c = exports_dir / "rt_probe_c.drx"
    p_c.write_text(xml_c, encoding="utf-8")
    _apply_and_verify(item, p_c, ["USER_MANUAL", "BASE"], "Step C (USER + empty BASE)")

    # Step D: USER_MANUAL + BASE(Temp/Tint)
    xml_d, _ = merge_nodecraft_nodes(
        user_xml,
        [NodeSpec("BASE", float_params={PARAM_TEMP: 220.0, PARAM_TINT: 12.0})],
        explicit_io_links=args.explicit_io,
    )
    p_d = exports_dir / "rt_probe_d.drx"
    p_d.write_text(xml_d, encoding="utf-8")
    _apply_and_verify(item, p_d, ["USER_MANUAL", "BASE"], "Step D (USER + BASE WB)")

    # Step E: USER_MANUAL + BASE + TONE + BW
    xml_e, _ = merge_nodecraft_nodes(
        user_xml,
        [
            NodeSpec("BASE", float_params={PARAM_TEMP: 220.0, PARAM_TINT: 12.0}),
            NodeSpec("TONE", float_params={PARAM_CONTRAST: 1.2, PARAM_PIVOT: 0.42, PARAM_HIGHLIGHTS: -20.0, PARAM_SHADOWS: 18.0}),
            NodeSpec("BW", int_params={PARAM_RGB_MIXER_MODE: 4}),
        ],
        explicit_io_links=args.explicit_io,
    )
    p_e = exports_dir / "rt_probe_e.drx"
    p_e.write_text(xml_e, encoding="utf-8")
    _apply_and_verify(item, p_e, ["USER_MANUAL", "BASE", "TONE", "BW"], "Step E (4 nodes)")

    # Step F: USER_MANUAL + BASE + TONE + BW + CST OUT
    xml_f, _ = merge_nodecraft_nodes(
        user_xml,
        [
            NodeSpec("BASE", float_params={PARAM_TEMP: 220.0, PARAM_TINT: 12.0}),
            NodeSpec("TONE", float_params={PARAM_CONTRAST: 1.2, PARAM_PIVOT: 0.42, PARAM_HIGHLIGHTS: -20.0, PARAM_SHADOWS: 18.0}),
            NodeSpec("BW", int_params={PARAM_RGB_MIXER_MODE: 4}),
            make_cst_spec("CST OUT", "DWG_COLORSPACE", "DAV_INTER_OETF_GAMMA", "REC709_COLORSPACE", "TWOPOINTFOUR_GAMMA", fwd_ootf=1),
        ],
        explicit_io_links=args.explicit_io,
    )
    p_f = exports_dir / "rt_probe_f.drx"
    p_f.write_text(xml_f, encoding="utf-8")
    _apply_and_verify(item, p_f, ["USER_MANUAL", "BASE", "TONE", "BW", "CST OUT"], "Step F (5 nodes + CST OUT)")
    print("ALL PROBE STEPS PASSED!", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

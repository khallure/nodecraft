"""Phase 1 Empirical Lab: Inspect & capture v1.3 non-serial Resolve graph & deep corrector schemas.

Zero-guesswork `.drx` analyzer and live DaVinci Resolve Studio 20.3.2+ probe tool.

Modes:
  1. Offline structured inspection & diff against baseline `.drx`:
       python lab/capture_v13_graph_schemas.py --analyze baseline.drx target.drx
       python lab/capture_v13_graph_schemas.py --analyze-dir lab/exports/v13_schemas
  2. Live sandbox capture & round-trip verification (strictly isolated to `Nodecraft_Lab_Test`):
       python lab/capture_v13_graph_schemas.py --probe-live
"""

from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes
import struct
import sys
import time
from pathlib import Path
from typing import Any

LAB_DIR = Path(__file__).resolve().parent
REPO_ROOT = LAB_DIR.parent
SRC_DIR = REPO_ROOT / "src"
for _p in (str(SRC_DIR), str(LAB_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from drx_diff import decode_protobuf_wire, diff_protobuf  # noqa: E402
from nodecraft.engine.drx_engine import (  # noqa: E402
    decode_clip_body,
    parse_fields,
)
from nodecraft.engine.resolve_bridge import ResolveBridge  # noqa: E402

DEFAULT_V13_DIR = LAB_DIR / "exports" / "v13_schemas"


def _format_scalar_leaf(entry: dict[str, Any]) -> str:
    if "f32" in entry:
        return f"f32={entry['f32']}"
    if "f64" in entry:
        return f"f64={entry['f64']}"
    if "varint" in entry:
        return f"varint={entry['varint']}"
    if "str" in entry:
        return f"str={entry['str']!r}"
    if "hex" in entry:
        hx = str(entry["hex"])
        return f"hex({len(hx)//2}B)={hx[:40]}{'...' if len(hx) > 40 else ''}"
    return repr(entry)


def _summarize_wire_tree(fields: list[dict[str, Any]] | None, depth: int = 0) -> str:
    if not fields:
        return "{}"
    if depth >= 4:
        return f"<{len(fields)} fields>"
    parts: list[str] = []
    for f in fields[:10]:
        fno = f["field"]
        if "msg" in f:
            parts.append(f"f{fno}:{{{_summarize_wire_tree(f['msg'], depth + 1)}}}")
        else:
            parts.append(f"f{fno}={_format_scalar_leaf(f)}")
    if len(fields) > 10:
        parts.append(f"...+{len(fields) - 10} more")
    return ", ".join(parts)


def inspect_drx_graph(drx_path: Path) -> dict[str, Any]:
    """Decode every node, parameter bag, metadata bag, edge, and I/O port from a `.drx` file."""
    xml = drx_path.read_text(encoding="utf-8")
    pb_bytes = decode_clip_body(xml)
    top_fields = parse_fields(pb_bytes)
    graph_raw = next((f.value for f in top_fields if f.field_no == 1 and isinstance(f.value, bytes)), None)
    if graph_raw is None:
        raise ValueError(f"Missing top-level Graph field in {drx_path}")

    graph_fields = parse_fields(graph_raw)
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    io_ports: dict[str, Any] = {}
    extra_graph_fields: list[dict[str, Any]] = []

    for gf in graph_fields:
        if gf.field_no == 7 and gf.wire_type == 2 and isinstance(gf.value, bytes):
            nf = parse_fields(gf.value)
            by_f = {x.field_no: x for x in nf}
            node_id = by_f[1].value if 1 in by_f else None
            ordinal = by_f[2].value if 2 in by_f else None
            x_pos = by_f[4].value if 4 in by_f else None
            y_pos = by_f[5].value if 5 in by_f else None
            label = (
                by_f[6].value.decode("utf-8", errors="replace")
                if 6 in by_f and isinstance(by_f[6].value, bytes)
                else ""
            )
            f7_flag = by_f[7].value if 7 in by_f else None
            node_type = by_f[8].value if 8 in by_f else None
            rev = by_f[12].value if 12 in by_f else None
            other_node_fields = [
                f"f{x.field_no}(w{x.wire_type})={x.value!r}"
                for x in nf
                if x.field_no not in (1, 2, 4, 5, 6, 7, 8, 9, 10, 12)
            ]

            params: list[dict[str, Any]] = []
            f9_raw = by_f.get(9)
            if f9_raw and isinstance(f9_raw.value, bytes):
                f9_tree = decode_protobuf_wire(f9_raw.value) or []
                for f1_item in f9_tree:
                    if f1_item["field"] != 1 or "msg" not in f1_item:
                        continue
                    for f6_item in f1_item["msg"]:
                        if f6_item["field"] != 6 or "msg" not in f6_item:
                            continue
                        for f2_item in f6_item["msg"]:
                            if f2_item["field"] != 2 or "msg" not in f2_item:
                                continue
                            for ent in f2_item["msg"]:
                                if ent["field"] != 3 or "msg" not in ent:
                                    continue
                                pid = next((c.get("varint") for c in ent["msg"] if c["field"] == 1), None)
                                pv = next((c.get("msg") for c in ent["msg"] if c["field"] == 2), None)
                                params.append(
                                    {
                                        "param_id": pid,
                                        "summary": _summarize_wire_tree(pv),
                                    }
                                )

            metas: list[dict[str, Any]] = []
            f10_raw = by_f.get(10)
            if f10_raw and isinstance(f10_raw.value, bytes):
                f10_tree = decode_protobuf_wire(f10_raw.value) or []
                for ent in f10_tree:
                    if ent["field"] != 1 or "msg" not in ent:
                        continue
                    mid = next((c.get("varint") for c in ent["msg"] if c["field"] == 1), None)
                    mv = next((c.get("msg") for c in ent["msg"] if c["field"] == 2), None)
                    metas.append(
                        {
                            "meta_id": mid,
                            "summary": _summarize_wire_tree(mv),
                        }
                    )

            nodes.append(
                {
                    "id": node_id,
                    "ordinal": ordinal,
                    "x": x_pos,
                    "y": y_pos,
                    "label": label,
                    "f7": f7_flag,
                    "node_type": node_type,
                    "rev": rev,
                    "other_fields": other_node_fields,
                    "params": params,
                    "metas": metas,
                }
            )
        elif gf.field_no == 8 and gf.wire_type == 2 and isinstance(gf.value, bytes):
            ef_tree = decode_protobuf_wire(gf.value) or []
            edge_map = {
                e["field"]: (e.get("varint") if "varint" in e else _format_scalar_leaf(e))
                for e in ef_tree
            }
            edges.append(
                {
                    "src": edge_map.get(1),
                    "src_port": edge_map.get(2),
                    "dst": edge_map.get(3),
                    "dst_port": edge_map.get(4),
                    "f5": edge_map.get(5),
                    "f6": edge_map.get(6),
                    "edge_id": edge_map.get(7),
                    "extra": {k: v for k, v in edge_map.items() if k not in (1, 2, 3, 4, 5, 6, 7)},
                }
            )
        elif gf.field_no in (9, 10) and gf.wire_type == 2 and isinstance(gf.value, bytes):
            key = "input_port_f9" if gf.field_no == 9 else "output_port_f10"
            io_ports[key] = _summarize_wire_tree(decode_protobuf_wire(gf.value))
        elif gf.field_no not in (1, 12):
            extra_graph_fields.append(
                {
                    "field": gf.field_no,
                    "wire": gf.wire_type,
                    "val": gf.value if isinstance(gf.value, int) else f"{len(gf.value)}B",
                }
            )

    return {
        "file": drx_path.name,
        "pb_bytes": pb_bytes,
        "nodes": nodes,
        "edges": edges,
        "io_ports": io_ports,
        "extra_graph_fields": extra_graph_fields,
    }


def _classify_edge(edge: dict[str, Any]) -> str:
    f5 = edge.get("f5")
    f6 = edge.get("f6")
    if f5 == 64 and f6 == 64 and not edge.get("src_port") and not edge.get("dst_port"):
        return "RGB"
    return f"PIPE(src_p={edge.get('src_port')}, dst_p={edge.get('dst_port')}, f5={f5}, f6={f6})"


def format_analysis_report(base_drx: Path, target_drx: Path) -> str:
    """Return a readable structural & diff report comparing `target_drx` vs `base_drx`."""
    base = inspect_drx_graph(base_drx)
    target = inspect_drx_graph(target_drx)

    lines: list[str] = [
        f"=== DRX GRAPH REPORT: {target['file']} (vs {base['file']}) ===",
        f"Nodes ({len(target['nodes'])}):",
    ]
    base_node_types = {n["node_type"] for n in base["nodes"]}
    base_param_ids = {p["param_id"] for n in base["nodes"] for p in n["params"]}
    base_meta_ids = {m["meta_id"] for n in base["nodes"] for m in n["metas"]}

    for n in target["nodes"]:
        type_tag = f"type={n['node_type']}"
        if n["node_type"] not in base_node_types:
            type_tag += " [NEW NODE TYPE]"
        extra_str = f" extra={n['other_fields']}" if n["other_fields"] else ""
        lines.append(
            f"  - Node id={n['id']} ord={n['ordinal']} ({n['x']},{n['y']}) "
            f"label={n['label']!r} {type_tag} f7={n['f7']}{extra_str}"
        )
        new_or_changed_params = [
            p for p in n["params"] if p["param_id"] not in base_param_ids or len(n["params"]) <= 25
        ]
        for p in new_or_changed_params:
            marker = " [NEW]" if p["param_id"] not in base_param_ids else ""
            lines.append(f"      param {p['param_id']}{marker}: {p['summary']}")
        for m in n["metas"]:
            marker = " [NEW]" if m["meta_id"] not in base_meta_ids else ""
            lines.append(f"      meta  {m['meta_id']}{marker}: {m['summary']}")

    lines.append(f"Edges ({len(target['edges'])}):")
    for e in target["edges"]:
        kind = _classify_edge(e)
        extra_e = f" extra={e['extra']}" if e["extra"] else ""
        lines.append(
            f"  - edge {e['edge_id']}: {e['src']} -> {e['dst']} [{kind}]{extra_e}"
        )

    for k, v in target["io_ports"].items():
        if v != base["io_ports"].get(k):
            lines.append(f"IO {k} [CHANGED]: {v}")
    if target["extra_graph_fields"] != base["extra_graph_fields"]:
        lines.append(f"Extra Graph Fields: {target['extra_graph_fields']}")

    pb_diff = diff_protobuf(base["pb_bytes"], target["pb_bytes"])
    if pb_diff and pb_diff.get("pb_decoded"):
        lines.append(
            f"Protobuf diff summary: +{len(pb_diff['added'])} added, "
            f"-{len(pb_diff['removed'])} removed, ~{len(pb_diff['changed'])} changed"
        )
    return "\n".join(lines)


def _find_lab_resolve_window() -> int | None:
    if sys.platform != "win32":
        return None
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
    user32 = ctypes.windll.user32
    found: list[int] = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)
    def _cb(hwnd: int, _lp: int) -> bool:
        if user32.IsWindowVisible(hwnd):
            n = user32.GetWindowTextLengthW(hwnd)
            if n > 0:
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                if "DaVinci Resolve" in buf.value and "Nodecraft_Lab_Test" in buf.value:
                    found.append(hwnd)
        return True

    user32.EnumWindows(_cb, 0)
    return found[0] if found else None


def _send_alt_shortcut(vk_char: int) -> None:
    if sys.platform != "win32":
        return
    user32 = ctypes.windll.user32
    vk_menu = 0x12
    user32.keybd_event(vk_menu, 0, 0, 0)
    time.sleep(0.04)
    user32.keybd_event(vk_char, 0, 0, 0)
    time.sleep(0.04)
    user32.keybd_event(vk_char, 0, 2, 0)
    time.sleep(0.04)
    user32.keybd_event(vk_menu, 0, 2, 0)
    time.sleep(0.20)


def _verify_roundtrip_probe(
    bridge: ResolveBridge,
    backup_drx_path: Path,
    probe_path: Path,
    label: str,
) -> None:
    _, _, _, g = bridge.get_active_handles()
    ok = bool(g.ApplyGradeFromDRX(str(probe_path), 0))
    time.sleep(0.35)
    snap = bridge.inspect_clip()
    print(f"  [{label}] ApplyGradeFromDRX ok={ok} | Resolve sees {len(snap.nodes)} nodes: {snap.strip_text}")
    if snap.nodes:
        toggle_ok = bool(bridge.get_active_handles()[3].SetNodeEnabled(1, False))
        bridge.get_active_handles()[3].SetNodeEnabled(1, True)
        print(f"  [{label}] SetNodeEnabled(1) ok={toggle_ok}")
    # Restore clean Node 1 between probes
    bridge.get_active_handles()[3].ApplyGradeFromDRX(str(backup_drx_path), 0)
    time.sleep(0.35)


def run_live_probes(out_dir: Path) -> int:
    """Connect strictly to `Nodecraft_Lab_Test`, probe topologies, verify round-trip, and restore."""
    bridge = ResolveBridge()
    if not bridge.connect():
        print(
            "DaVinci Resolve Studio is not running. Open Resolve Studio with project "
            "'Nodecraft_Lab_Test' and Color Page Gallery visible, then re-run --probe-live.",
            file=sys.stderr,
        )
        return 1

    snap0 = bridge.inspect_clip()
    if snap0.project_name != "Nodecraft_Lab_Test":
        raise RuntimeError(
            f"SAFETY ABORT: expected active project 'Nodecraft_Lab_Test', got {snap0.project_name!r}."
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    orig_drx = bridge.export_clip_drx()
    baseline_path = out_dir / "00_v13_baseline.drx"
    baseline_path.write_text(orig_drx, encoding="utf-8")
    print(f"Baseline captured: {baseline_path} (nodes={len(snap0.nodes)})")

    hwnd = _find_lab_resolve_window()
    try:
        # Automated graph topology shortcut probes when Resolve window is reachable on Windows.
        shortcut_probes = [
            ("01_parallel_mixer", [0x50]),          # Alt+P (Parallel Node + Parallel Mixer)
            ("02_layer_mixer_normal", [0x4C]),      # Alt+L (Layer Node + Layer Mixer)
            ("04_rgb_splitter_combiner", [0x59]),   # Alt+Y (RGB Splitter + Combiner)
            ("05_outside_node_key_pipe", [0x4F]),   # Alt+O (Outside Node + Key Pipe)
        ]
        if hwnd is not None and sys.platform == "win32":
            ctypes.windll.user32.SetForegroundWindow(hwnd)
            time.sleep(0.30)
            for name, keys in shortcut_probes:
                _, _, _, g = bridge.get_active_handles()
                g.ApplyGradeFromDRX(str(baseline_path), 0)
                time.sleep(0.30)
                for k in keys:
                    _send_alt_shortcut(k)
                captured = bridge.export_clip_drx()
                probe_path = out_dir / f"{name}.drx"
                probe_path.write_text(captured, encoding="utf-8")
                _verify_roundtrip_probe(bridge, baseline_path, probe_path, name)
                print(format_analysis_report(baseline_path, probe_path))
                print()

        # Also analyze any manually captured probe `.drx` files placed in `out_dir`.
        for drx_file in sorted(out_dir.glob("*.drx")):
            if drx_file.name == baseline_path.name:
                continue
            print(format_analysis_report(baseline_path, drx_file))
            print()
    finally:
        print("=== RESTORING SANDBOX TO CLEAN BASELINE ===")
        _, _, _, g = bridge.get_active_handles()
        ok = bool(g.ApplyGradeFromDRX(str(baseline_path), 0))
        time.sleep(0.35)
        restored = bridge.inspect_clip()
        print(f"Restore ok={ok} -> nodes={restored.strip_text} (count={len(restored.nodes)})")

    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Inspect & capture DaVinci Resolve 20.3.2+ v1.3 complex graph and corrector schemas."
    )
    parser.add_argument(
        "--analyze",
        nargs=2,
        metavar=("BASELINE_DRX", "TARGET_DRX"),
        help="Structurally decode and diff two .drx files offline.",
    )
    parser.add_argument(
        "--analyze-dir",
        type=Path,
        help="Analyze all .drx files in a folder against the first baseline file.",
    )
    parser.add_argument(
        "--probe-live",
        action="store_true",
        help="Run live isolated probes on Nodecraft_Lab_Test and verify ApplyGradeFromDRX round-trip.",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=DEFAULT_V13_DIR,
        help=f"Output folder for v1.3 probe .drx captures (default: {DEFAULT_V13_DIR})",
    )
    args = parser.parse_args(argv)

    if args.analyze:
        base_p, target_p = Path(args.analyze[0]), Path(args.analyze[1])
        print(format_analysis_report(base_p, target_p))
        return 0

    if args.analyze_dir:
        folder = Path(args.analyze_dir)
        files = sorted(folder.glob("*.drx"))
        if len(files) < 2:
            print(f"Need at least 2 .drx files in {folder} to diff.", file=sys.stderr)
            return 1
        base_p = files[0]
        for f in files[1:]:
            print(format_analysis_report(base_p, f))
            print()
        return 0

    if args.probe_live:
        return run_live_probes(args.out_dir)

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

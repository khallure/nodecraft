"""Phase 1 Live Round-Trip Verifier for v1.3 Non-Serial Graphs & Deep Corrector Schemas.

Strictly isolated to the `Nodecraft_Lab_Test` Resolve project. Always restores
`lab/exports/v13_schemas/00_v13_baseline.drx` inside `finally` unless `--showcase-hold`
is explicitly passed for visual inspection (which should be followed by `--restore-baseline`).
"""

from __future__ import annotations

import argparse
import struct
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

LAB_DIR = Path(__file__).resolve().parent
REPO_ROOT = LAB_DIR.parent
SRC_DIR = REPO_ROOT / "src"
for _p in (str(SRC_DIR), str(LAB_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from capture_v12_schemas import frame_mean_abs_diff  # noqa: E402
from capture_v13_graph_schemas import inspect_drx_graph  # noqa: E402
from drx_diff import decode_protobuf_wire  # noqa: E402
from nodecraft.engine.drx_engine import (  # noqa: E402
    META_NODE_ENABLED,
    NODE_DEFAULT_ORDER_BYTES,
    RawField,
    _bytes_field,
    _f32_field,
    _get_first,
    _get_varint,
    _msg_field,
    _set_or_replace,
    _str_field,
    _varint_field,
    decode_clip_body,
    parse_fields,
    replace_clip_body,
    serialize_fields,
)
from nodecraft.engine.palette import oklab_to_oklch, srgb_to_oklab  # noqa: E402
from nodecraft.engine.resolve_bridge import ResolveBridge  # noqa: E402

BASELINE_DRX = LAB_DIR / "exports" / "v13_schemas" / "00_v13_baseline.drx"
REQUIRED_PROJECT = "Nodecraft_Lab_Test"

NODE_TYPE_CORRECTOR = 44
NODE_TYPE_PARALLEL_MIXER = 68
NODE_TYPE_LAYER_MIXER = 90
NODE_TYPE_KEY_MIXER = 91
NODE_TYPE_COMBINER = 116
NODE_TYPE_SPLITTER = 117

PIPE_RGB = 64
PIPE_KEY = 16

META_LAYER_COMPOSITE_MODE = 3221225539
LAYER_COMPOSITE_MODES: dict[str, int | None] = {
    "Normal": None,
    "Multiply": 8,
    "Screen": 10,
    "Overlay": 12,
    "Softlight": 16,
    "Saturation": 30,
}

KEY_GROUP_PREFIXES = {
    204472347,
    204472348,
    204472349,
}
QUALIFIER_PARAM_IDS = {
    137363471,
    137363473,
    137363474,
    137363475,
    137363478,
    137363479,
    137363481,
    137363493,
    137363567,
    2284847105,
}


@dataclass(frozen=True)
class SynthNode:
    """Synthetic native DaVinci Resolve graph node."""

    key: str
    node_type: int = NODE_TYPE_CORRECTOR
    label: str = ""
    x: int = 190
    y: int = 180
    enabled: bool = True
    params: tuple[tuple[int, RawField], ...] = ()
    extra_metas: tuple[tuple[int, RawField], ...] = ()


@dataclass(frozen=True)
class SynthEdge:
    """Directed edge between two nodes (RGB or Key/Alpha pipe)."""

    src: str
    dst: str
    src_port: int | None = None
    dst_port: int | None = None
    src_pipe: int = PIPE_RGB
    dst_pipe: int = PIPE_RGB


def param_f32(param_id: int, value: float) -> tuple[int, RawField]:
    """Encode a `f1 = f32` parameter value container (`field 2`)."""
    return param_id, _msg_field(2, [_f32_field(1, float(value))])


def param_varint(param_id: int, value: int) -> tuple[int, RawField]:
    """Encode a `f2 = varint` parameter value container (`field 2`)."""
    return param_id, _msg_field(2, [_varint_field(2, int(value))])


def build_cubic_bezier_spline(
    anchors: list[tuple[float, float]],
    *,
    prepend_sentinel: bool = False,
) -> list[tuple[float, float]]:
    """Expand anchor `(x, y)` knots into Resolve's `3*segments + 1` piecewise cubic Bezier points."""
    if len(anchors) < 2:
        raise ValueError("Cubic Bezier spline requires at least 2 anchors.")
    for i in range(len(anchors) - 1):
        if anchors[i + 1][0] <= anchors[i][0]:
            raise ValueError(f"Anchors must have strictly increasing x: {anchors}")

    secants = [
        (anchors[i + 1][1] - anchors[i][1]) / (anchors[i + 1][0] - anchors[i][0])
        for i in range(len(anchors) - 1)
    ]
    slopes: list[float] = [secants[0]]
    for i in range(1, len(anchors) - 1):
        if secants[i - 1] * secants[i] <= 0.0:
            slopes.append(0.0)
        else:
            slopes.append(0.5 * (secants[i - 1] + secants[i]))
    slopes.append(secants[-1])

    pts: list[tuple[float, float]] = []
    if prepend_sentinel:
        pts.append((-1024.0, -1024.0))
    pts.append((float(anchors[0][0]), float(anchors[0][1])))

    for i in range(len(anchors) - 1):
        x0, y0 = float(anchors[i][0]), float(anchors[i][1])
        x1, y1 = float(anchors[i + 1][0]), float(anchors[i + 1][1])
        dx = x1 - x0
        pts.append((x0 + dx / 3.0, y0 + slopes[i] * dx / 3.0))
        pts.append((x1 - dx / 3.0, y1 - slopes[i + 1] * dx / 3.0))
        pts.append((x1, y1))
    return pts


def param_spline(param_id: int, points: list[tuple[float, float]]) -> tuple[int, RawField]:
    """Encode a spline parameter (`f2 -> f8 -> repeated f1 -> {f1: x, f2: y}`)."""
    pt_msgs: list[RawField] = []
    for x, y in points:
        coords: list[RawField] = []
        if abs(x) > 1e-7:
            coords.append(_f32_field(1, float(x)))
        if abs(y) > 1e-7:
            coords.append(_f32_field(2, float(y)))
        pt_msgs.append(_bytes_field(1, serialize_fields(coords)))
    return param_id, _msg_field(2, [_msg_field(8, pt_msgs)])


def _param_group_for_id(param_id: int) -> int:
    if param_id in KEY_GROUP_PREFIXES:
        return 9
    if param_id in QUALIFIER_PARAM_IDS:
        return 2
    return 1


def _build_corrector_f9(params: tuple[tuple[int, RawField], ...]) -> bytes:
    grouped: dict[int, list[tuple[int, RawField]]] = {}
    for pid, val_msg in params:
        grouped.setdefault(_param_group_for_id(pid), []).append((pid, val_msg))

    f9_children: list[RawField] = []
    for gid in sorted(grouped):
        entries = sorted(grouped[gid], key=lambda item: item[0])
        kv_msgs = [_msg_field(3, [_varint_field(1, pid), val_msg]) for pid, val_msg in entries]
        f6_msg = _msg_field(6, [_msg_field(2, [_varint_field(1, 1), *kv_msgs])])
        f9_children.append(
            _msg_field(1, [_varint_field(1, gid), _varint_field(3, 1), f6_msg])
        )

    f9_children.append(_bytes_field(2, NODE_DEFAULT_ORDER_BYTES))
    return serialize_fields(f9_children)


def _scan_baseline_graph_template(
    baseline_xml: str,
) -> tuple[list[RawField], bytes, list[RawField], int, int]:
    """Extract top-level fields, graph extra fields, `max_id`, and `old_rev` cleanly."""
    top_fields = parse_fields(decode_clip_body(baseline_xml))
    graph_field = _get_first(top_fields, 1)
    if graph_field is None or not isinstance(graph_field.value, bytes):
        raise ValueError("Missing top-level Graph field (field 1) in baseline .drx")

    graph_fields = parse_fields(graph_field.value)
    other_graph_fields: list[RawField] = []
    max_id = 0
    old_rev = 0

    for gf in graph_fields:
        if gf.field_no == 7 and gf.wire_type == 2 and isinstance(gf.value, bytes):
            nf = parse_fields(gf.value)
            nid = _get_varint(nf, 1, 0)
            nrev = _get_varint(nf, 12, 0)
            max_id = max(max_id, nid)
            old_rev = max(old_rev, nrev)
        elif gf.field_no == 8 and gf.wire_type == 2 and isinstance(gf.value, bytes):
            ef = parse_fields(gf.value)
            src = _get_varint(ef, 1, 0)
            dst = _get_varint(ef, 3, 0)
            eid = _get_varint(ef, 7, 0)
            max_id = max(max_id, src, dst, eid)
        elif gf.field_no in (9, 10) and gf.wire_type == 2 and isinstance(gf.value, bytes):
            pf = parse_fields(gf.value)
            port_id = _get_varint(pf, 1, 0)
            max_id = max(max_id, port_id)
            for item in pf:
                if item.field_no == 3 and item.wire_type == 2 and isinstance(item.value, bytes):
                    for cf in parse_fields(item.value):
                        if cf.field_no in (1, 3, 4) and cf.wire_type == 0 and isinstance(cf.value, int):
                            max_id = max(max_id, cf.value)
        elif gf.field_no in (1, 12):
            if gf.field_no == 12 and isinstance(gf.value, int):
                old_rev = max(old_rev, gf.value // 2)
        else:
            other_graph_fields.append(gf)

    if old_rev == 0:
        old_rev = 35195611125
    return top_fields, graph_field.value, other_graph_fields, max_id, old_rev


def synthesize_graph_drx(
    baseline_xml: str,
    nodes: list[SynthNode],
    edges: list[SynthEdge],
    input_targets: list[str],
    output_source: str,
) -> str:
    """Build a complete multi-node Resolve `.drx` document from empirical v1.3 primitives."""
    if not nodes:
        raise ValueError("Cannot synthesize a 0-node Resolve graph.")

    top_fields, _graph_raw, other_graph_fields, max_id, old_rev = _scan_baseline_graph_template(baseline_xml)
    rev = old_rev + 1000
    next_id = max(max_id + 1, 10)

    # Strict monotonic allocation invariant: node_ids < edge_ids < in_id < out_id < conn_ids.
    node_ids: dict[str, int] = {}
    for node in nodes:
        node_ids[node.key] = next_id
        next_id += 1

    node_fields: list[RawField] = []
    for ordinal, node in enumerate(nodes, start=1):
        nid = node_ids[node.key]
        body_bytes = _build_corrector_f9(node.params) if node.node_type == NODE_TYPE_CORRECTOR else b""

        enabled_val = 2 if node.enabled else 0
        meta_by_id: dict[int, RawField] = {
            META_NODE_ENABLED: _msg_field(
                1,
                [
                    _varint_field(1, META_NODE_ENABLED),
                    _msg_field(2, [_varint_field(2, enabled_val)]),
                ],
            )
        }
        for meta_id, meta_val in node.extra_metas:
            meta_by_id[meta_id] = _msg_field(1, [_varint_field(1, meta_id), meta_val])
        meta_entries = [meta_by_id[mid] for mid in sorted(meta_by_id)]

        node_children: list[RawField] = [
            _varint_field(1, nid),
            _varint_field(2, ordinal),
            _varint_field(4, node.x),
            _varint_field(5, node.y),
        ]
        if node.label:
            node_children.append(_str_field(6, node.label))
        node_children.extend(
            [
                _varint_field(7, 1),
                _varint_field(8, node.node_type),
                _bytes_field(9, body_bytes),
                _msg_field(10, meta_entries),
                _varint_field(12, rev),
            ]
        )
        node_fields.append(_msg_field(7, node_children))

    edge_fields: list[RawField] = []
    for edge in edges:
        edge_id = next_id
        next_id += 1
        ef: list[RawField] = [_varint_field(1, node_ids[edge.src])]
        if edge.src_port is not None:
            ef.append(_varint_field(2, edge.src_port))
        ef.append(_varint_field(3, node_ids[edge.dst]))
        if edge.dst_port is not None:
            ef.append(_varint_field(4, edge.dst_port))
        ef.extend(
            [
                _varint_field(5, edge.src_pipe),
                _varint_field(6, edge.dst_pipe),
                _varint_field(7, edge_id),
            ]
        )
        edge_fields.append(_msg_field(8, ef))

    in_id = next_id
    next_id += 1
    out_id = next_id
    next_id += 1

    in_links: list[RawField] = []
    for target in input_targets:
        conn_id = next_id
        next_id += 1
        in_links.append(
            _msg_field(
                3,
                [
                    _varint_field(1, conn_id),
                    _varint_field(2, PIPE_RGB),
                    _varint_field(3, in_id),
                    _varint_field(4, node_ids[target]),
                ],
            )
        )
    in_field = _msg_field(9, [_varint_field(1, in_id), _varint_field(2, 80), *in_links])

    out_conn_id = next_id
    next_id += 1
    out_link = _msg_field(
        3,
        [
            _varint_field(1, out_conn_id),
            _varint_field(2, PIPE_RGB),
            _varint_field(3, out_id),
            _varint_field(4, node_ids[output_source]),
        ],
    )
    out_field = _msg_field(10, [_varint_field(1, out_id), _varint_field(2, PIPE_RGB), out_link])

    selected_id = node_ids[nodes[0].key]
    new_graph_fields: list[RawField] = (
        [_varint_field(1, selected_id)]
        + [f for f in other_graph_fields if f.field_no < 7]
        + node_fields
        + edge_fields
        + [in_field, out_field]
        + [f for f in other_graph_fields if f.field_no > 10]
        + [_varint_field(12, rev * 2)]
    )
    new_graph_bytes = serialize_fields(new_graph_fields)

    new_top_fields = _set_or_replace(top_fields, _bytes_field(1, new_graph_bytes))
    new_top_fields = _set_or_replace(new_top_fields, _varint_field(4, rev * 2))
    top_pb = serialize_fields(new_top_fields)
    return replace_clip_body(baseline_xml, top_pb, has_correction=True)


def _apply_export_capture(
    bridge: ResolveBridge,
    drx_xml: str,
    tmp_dir: Path,
    tag: str,
) -> tuple[dict[str, Any], Image.Image, Any]:
    drx_path = (tmp_dir / f"{tag}.drx").resolve()
    drx_path.write_text(drx_xml, encoding="utf-8")

    _p, _t, item, graph = bridge.get_active_handles()
    ok = bool(graph.ApplyGradeFromDRX(str(drx_path), 0))
    if not ok:
        raise AssertionError(f"[{tag}] ApplyGradeFromDRX returned False")
    time.sleep(0.35)

    snap = bridge.inspect_clip()
    readback_xml = bridge.export_clip_drx()
    rb_path = (tmp_dir / f"{tag}_readback.drx").resolve()
    rb_path.write_text(readback_xml, encoding="utf-8")
    analysis = inspect_drx_graph(rb_path)
    _snap2, img = bridge.capture_current_frame_image()
    return analysis, img, snap


def _node_param_map(analysis: dict[str, Any], label: str) -> dict[int, str]:
    for n in analysis["nodes"]:
        if n["label"] == label:
            return {int(p["param_id"]): p["summary"] for p in n.get("params", [])}
    raise AssertionError(f"Missing node with label {label!r}")


def _mean_oklch_chroma(img: Image.Image) -> float:
    arr = np.asarray(img.convert("RGB"), dtype=np.float32) / 255.0
    oklab = srgb_to_oklab(arr)
    oklch = oklab_to_oklch(oklab)
    return float(np.mean(oklch[..., 1]))


def _build_showcase_drx(baseline_xml: str) -> str:
    """Build Test 6 combined showcase: USER_MANUAL -> BASE -> ParMix -> LayerMix(Softlight) + Blue Key."""
    nodes = [
        SynthNode(
            "user",
            NODE_TYPE_CORRECTOR,
            "USER_MANUAL",
            110,
            230,
            params=(param_f32(100663325, 1.03),),
        ),
        SynthNode(
            "base",
            NODE_TYPE_CORRECTOR,
            "BASE",
            270,
            230,
            params=(param_f32(100663421, 0.01),),
        ),
        SynthNode(
            "par_warm",
            NODE_TYPE_CORRECTOR,
            "PAR_WARM",
            450,
            130,
            params=(
                param_f32(100663325, 1.12),
                param_f32(100663327, 0.90),
            ),
        ),
        SynthNode(
            "par_cool",
            NODE_TYPE_CORRECTOR,
            "PAR_COOL",
            450,
            310,
            params=(
                param_f32(100663320, -0.02),
                param_f32(100663322, 0.03),
            ),
        ),
        SynthNode("par_mix", NODE_TYPE_PARALLEL_MIXER, "PAR MIX", 630, 210),
        SynthNode(
            "qual_key",
            NODE_TYPE_CORRECTOR,
            "SKIN_QUAL",
            450,
            450,
            params=(
                param_varint(2284847105, 0),
                param_f32(137363471, 0.54),
                param_f32(137363493, 0.54),
                param_f32(137363473, 0.0),
                param_f32(137363474, 0.90),
                param_f32(137363475, 0.12),
                param_f32(2248147025, 0.06),
            ),
        ),
        SynthNode(
            "top_grade",
            NODE_TYPE_CORRECTOR,
            "TOP_LOOK",
            630,
            370,
            params=(
                param_varint(204472347, 0),
                param_f32(100663330, 0.06),
                param_f32(100663332, -0.04),
                param_f32(204472349, 0.72),
            ),
        ),
        SynthNode(
            "layer_mix",
            NODE_TYPE_LAYER_MIXER,
            "LAYER MIX",
            820,
            230,
            extra_metas=(
                (META_LAYER_COMPOSITE_MODE, _msg_field(2, [_varint_field(2, 16)])),
            ),
        ),
    ]
    edges = [
        SynthEdge("user", "base"),
        SynthEdge("base", "par_warm"),
        SynthEdge("base", "par_cool"),
        SynthEdge("par_warm", "par_mix", dst_port=None),
        SynthEdge("par_cool", "par_mix", dst_port=1),
        SynthEdge("base", "qual_key"),
        SynthEdge("par_mix", "top_grade"),
        SynthEdge("qual_key", "top_grade", src_port=1, dst_port=1, src_pipe=PIPE_KEY, dst_pipe=PIPE_KEY),
        SynthEdge("par_mix", "layer_mix", dst_port=None),
        SynthEdge("top_grade", "layer_mix", dst_port=1),
    ]
    return synthesize_graph_drx(
        baseline_xml,
        nodes,
        edges,
        input_targets=["user"],
        output_source="layer_mix",
    )


def _build_scenario_specs() -> dict[str, tuple[list[SynthNode], list[SynthEdge], list[str], str]]:
    """Return shared synthetic DAG specs used by both `--offline-validate` and live tests."""
    specs: dict[str, tuple[list[SynthNode], list[SynthEdge], list[str], str]] = {}

    specs["t1_par3way"] = (
        [
            SynthNode("base", NODE_TYPE_CORRECTOR, "BASE", 140, 220, params=(param_f32(100663421, 0.01),)),
            SynthNode(
                "shd",
                NODE_TYPE_CORRECTOR,
                "SHADOW",
                360,
                100,
                params=(
                    param_f32(2248147138, -0.08),
                    param_f32(2248147140, 0.09),
                    param_f32(2248147147, 0.22),
                    param_f32(2248147148, 0.45),
                ),
            ),
            SynthNode(
                "mid",
                NODE_TYPE_CORRECTOR,
                "MID",
                360,
                220,
                params=(
                    param_f32(100663330, 0.04),
                    param_f32(100663332, -0.03),
                    param_f32(2248147141, 0.05),
                    param_f32(2248147143, -0.04),
                ),
            ),
            SynthNode(
                "hi",
                NODE_TYPE_CORRECTOR,
                "HIGH",
                360,
                340,
                params=(
                    param_f32(100663320, -0.02),
                    param_f32(100663322, 0.02),
                    param_f32(100663325, 1.15),
                    param_f32(100663327, 0.88),
                    param_f32(100663423, -0.02),
                    param_f32(2248147144, 0.06),
                    param_f32(2248147146, -0.05),
                ),
            ),
            SynthNode("pmix", NODE_TYPE_PARALLEL_MIXER, "PAR MIX", 600, 220),
        ],
        [
            SynthEdge("base", "shd"),
            SynthEdge("base", "mid"),
            SynthEdge("base", "hi"),
            SynthEdge("shd", "pmix", dst_port=None),
            SynthEdge("mid", "pmix", dst_port=1),
            SynthEdge("hi", "pmix", dst_port=2),
        ],
        ["base"],
        "pmix",
    )

    for mode_name in ("Normal", "Softlight", "Overlay"):
        mode_val = LAYER_COMPOSITE_MODES[mode_name]
        extra_metas = (
            ((META_LAYER_COMPOSITE_MODE, _msg_field(2, [_varint_field(2, mode_val)])),)
            if mode_val is not None
            else ()
        )
        specs[f"t2_{mode_name.lower()}"] = (
            [
                SynthNode("base", NODE_TYPE_CORRECTOR, "BASE", 160, 220),
                SynthNode(
                    "bot",
                    NODE_TYPE_CORRECTOR,
                    "COLOR_BASE",
                    380,
                    140,
                    params=(param_f32(100663325, 1.15), param_f32(100663327, 0.85)),
                ),
                SynthNode(
                    "top",
                    NODE_TYPE_CORRECTOR,
                    "CONTRAST_TOP",
                    380,
                    300,
                    params=(
                        param_varint(2248147110, 4),
                        param_f32(204472349, 0.55),
                        param_varint(2248147131, 2),
                        param_spline(
                            2248148233,
                            build_cubic_bezier_spline(
                                [(0.0, 0.0), (260.0, 170.0), (760.0, 860.0), (1023.0, 1023.0)],
                                prepend_sentinel=True,
                            ),
                        ),
                    ),
                ),
                SynthNode("lmix", NODE_TYPE_LAYER_MIXER, f"LAYER_{mode_name.upper()}", 620, 220, extra_metas=extra_metas),
            ],
            [
                SynthEdge("base", "bot"),
                SynthEdge("base", "top"),
                SynthEdge("bot", "lmix", dst_port=None),
                SynthEdge("top", "lmix", dst_port=1),
            ],
            ["base"],
            "lmix",
        )

    specs["t3_split_comb"] = (
        [
            SynthNode("base", NODE_TYPE_CORRECTOR, "BASE", 120, 220),
            SynthNode("split", NODE_TYPE_SPLITTER, "SPLITTER", 300, 220),
            SynthNode("r", NODE_TYPE_CORRECTOR, "CH_R", 500, 100, params=(param_f32(100663328, 1.25), param_f32(100663323, 0.04))),
            SynthNode("g", NODE_TYPE_CORRECTOR, "CH_G", 500, 220),
            SynthNode("b", NODE_TYPE_CORRECTOR, "CH_B", 500, 340, params=(param_f32(100663328, 0.80), param_f32(100663323, -0.04))),
            SynthNode("comb", NODE_TYPE_COMBINER, "COMBINER", 700, 220),
        ],
        [
            SynthEdge("base", "split"),
            SynthEdge("split", "r", src_port=None, dst_port=None),
            SynthEdge("split", "g", src_port=1, dst_port=None),
            SynthEdge("split", "b", src_port=2, dst_port=None),
            SynthEdge("r", "comb", src_port=None, dst_port=None),
            SynthEdge("g", "comb", src_port=None, dst_port=1),
            SynthEdge("b", "comb", src_port=None, dst_port=2),
        ],
        ["base"],
        "comb",
    )

    specs["t4_key_mixer"] = (
        [
            SynthNode("base", NODE_TYPE_CORRECTOR, "BASE", 120, 180),
            SynthNode(
                "qhsl",
                NODE_TYPE_CORRECTOR,
                "Q_HSL",
                320,
                300,
                params=(
                    param_varint(2284847105, 0),
                    param_f32(137363471, 0.54),
                    param_f32(137363493, 0.54),
                    param_f32(137363473, 0.0),
                    param_f32(137363474, 0.90),
                    param_f32(137363475, 0.12),
                    param_f32(2248147025, 0.06),
                ),
            ),
            SynthNode(
                "qlum",
                NODE_TYPE_CORRECTOR,
                "Q_LUM",
                320,
                460,
                params=(
                    param_varint(2284847105, 4),
                    param_f32(137363478, 0.92),
                    param_f32(137363479, 0.28),
                    param_f32(137363481, 0.05),
                    param_varint(137363567, 4),
                    param_f32(2248147025, 0.05),
                ),
            ),
            SynthNode("kmix", NODE_TYPE_KEY_MIXER, "KEY MIX", 540, 380),
            SynthNode(
                "target",
                NODE_TYPE_CORRECTOR,
                "TARGET",
                740,
                180,
                params=(
                    param_varint(204472347, 0),
                    param_f32(100663325, 1.38),
                    param_f32(100663327, 0.72),
                ),
            ),
        ],
        [
            SynthEdge("base", "qhsl"),
            SynthEdge("base", "qlum"),
            SynthEdge("base", "target"),
            SynthEdge("qhsl", "kmix", src_port=1, dst_port=None, src_pipe=PIPE_KEY, dst_pipe=PIPE_KEY),
            SynthEdge("qlum", "kmix", src_port=1, dst_port=1, src_pipe=PIPE_KEY, dst_pipe=PIPE_KEY),
            SynthEdge("kmix", "target", src_port=None, dst_port=1, src_pipe=PIPE_KEY, dst_pipe=PIPE_KEY),
        ],
        ["base"],
        "target",
    )

    for inv_val in (1, 0):
        specs[f"t4_inv_{inv_val}"] = (
            [
                SynthNode(
                    "src_q",
                    NODE_TYPE_CORRECTOR,
                    "Q_IN",
                    190,
                    180,
                    params=(
                        param_varint(2284847105, 0),
                        param_f32(137363471, 0.54),
                        param_f32(137363493, 0.54),
                        param_f32(137363474, 0.90),
                        param_f32(137363475, 0.12),
                    ),
                ),
                SynthNode(
                    "dst_n",
                    NODE_TYPE_CORRECTOR,
                    "OUTSIDE_INV",
                    480,
                    180,
                    params=(
                        param_varint(204472347, inv_val),
                        param_f32(100663325, 1.40),
                        param_f32(100663326, 0.75),
                    ),
                ),
            ],
            [
                SynthEdge("src_q", "dst_n"),
                SynthEdge("src_q", "dst_n", src_port=1, dst_port=1, src_pipe=PIPE_KEY, dst_pipe=PIPE_KEY),
            ],
            ["src_q"],
            "dst_n",
        )

    specs["t5a_yrgb"] = (
        [
            SynthNode(
                "curves",
                NODE_TYPE_CORRECTOR,
                "YRGB_CURVES",
                190,
                180,
                params=(
                    param_varint(2248147131, 2),
                    param_varint(2248147133, 2),
                    param_varint(2248147134, 2),
                    param_varint(2248147135, 2),
                    param_spline(
                        2248148230,
                        build_cubic_bezier_spline([(0.0, 0.0), (512.0, 620.0), (1023.0, 1023.0)], prepend_sentinel=True),
                    ),
                    param_spline(
                        2248148231,
                        build_cubic_bezier_spline([(0.0, 0.0), (512.0, 480.0), (1023.0, 1023.0)], prepend_sentinel=True),
                    ),
                    param_spline(
                        2248148232,
                        build_cubic_bezier_spline([(0.0, 0.0), (512.0, 440.0), (1023.0, 1023.0)], prepend_sentinel=True),
                    ),
                    param_spline(
                        2248148233,
                        build_cubic_bezier_spline(
                            [(0.0, 0.0), (256.0, 190.0), (768.0, 840.0), (1023.0, 1023.0)],
                            prepend_sentinel=True,
                        ),
                    ),
                ),
            )
        ],
        [],
        ["curves"],
        "curves",
    )

    for y_val in (0.20, 0.80):
        specs[f"t5b_lvs_{int(y_val * 100)}"] = (
            [
                SynthNode(
                    "lvs",
                    NODE_TYPE_CORRECTOR,
                    "LUM_VS_SAT",
                    190,
                    180,
                    params=(
                        param_varint(2248147130, 4),
                        param_varint(2248147151, 2),
                        param_spline(
                            2248147971,
                            build_cubic_bezier_spline([(0.0, y_val), (0.5, y_val), (1.0, y_val)], prepend_sentinel=False),
                        ),
                    ),
                )
            ],
            [],
            ["lvs"],
            "lvs",
        )

    specs["t5c_hvh_mono"] = (
        [
            SynthNode(
                "hvh",
                NODE_TYPE_CORRECTOR,
                "HUE_VS_HUE",
                190,
                180,
                params=(
                    param_varint(2248147127, 2),
                    param_varint(2248147151, 2),
                    param_spline(
                        2248147968,
                        build_cubic_bezier_spline(
                            [
                                (-0.75, 0.35),
                                (-0.25, 0.65),
                                (0.25, 0.35),
                                (0.75, 0.65),
                                (1.25, 0.35),
                                (1.75, 0.65),
                            ],
                            prepend_sentinel=False,
                        ),
                    ),
                ),
            ),
            SynthNode(
                "mono",
                NODE_TYPE_CORRECTOR,
                "RGB_MIX_MONO",
                450,
                180,
                params=(
                    param_varint(2248147110, 4),
                    param_varint(2248147132, 0),
                    param_f32(2248147120, 0.85),
                    param_f32(2248147121, -0.15),
                    param_f32(2248147122, 0.30),
                ),
            ),
        ],
        [SynthEdge("hvh", "mono")],
        ["hvh"],
        "mono",
    )

    specs["t6_user_only"] = (
        [
            SynthNode(
                "user",
                NODE_TYPE_CORRECTOR,
                "USER_MANUAL",
                190,
                180,
                params=(param_f32(100663325, 1.03),),
            )
        ],
        [],
        ["user"],
        "user",
    )
    return specs


def _assert_wire_invariants(drx_xml: str, expected_nodes: list[SynthNode], expected_edge_count: int) -> dict[str, Any]:
    """Verify Resolve Protobuf wire invariants offline before touching live Resolve."""
    decoded = decode_protobuf_wire(decode_clip_body(drx_xml))
    by_top = {f["field"]: f for f in decoded}
    assert 1 in by_top and 3 in by_top and 4 in by_top, f"Missing top fields in {[f['field'] for f in decoded]}"
    assert by_top[3].get("len") == 36, f"Unexpected top field 3 length: {by_top[3]}"

    gf = by_top[1]["msg"]
    field_seq = [item["field"] for item in gf]
    f1 = next(item["varint"] for item in gf if item["field"] == 1)
    f2 = next(item["varint"] for item in gf if item["field"] == 2)
    f3 = next(item for item in gf if item["field"] == 3)
    f11 = next(item["varint"] for item in gf if item["field"] == 11)
    f12 = next(item["varint"] for item in gf if item["field"] == 12)
    assert f2 == 1 and f3.get("len") == 34 and f11 == 1, "Graph template fields (f2/f3/f11) drifted"
    assert by_top[4]["varint"] == f12, f"Top f4 ({by_top[4]['varint']}) != Graph f12 ({f12})"

    node_msgs = [item["msg"] for item in gf if item["field"] == 7]
    edge_msgs = [item["msg"] for item in gf if item["field"] == 8]
    in_msg = next(item["msg"] for item in gf if item["field"] == 9)
    out_msg = next(item["msg"] for item in gf if item["field"] == 10)

    node_ids = [next(m["varint"] for m in nm if m["field"] == 1) for nm in node_msgs]
    edge_ids = [next(m["varint"] for m in em if m["field"] == 7) for em in edge_msgs]
    in_id = next(m["varint"] for m in in_msg if m["field"] == 1)
    out_id = next(m["varint"] for m in out_msg if m["field"] == 1)
    conn_ids = [
        next(c["varint"] for c in m["msg"] if c["field"] == 1)
        for m in (*in_msg, *out_msg)
        if m["field"] == 3
    ]
    assert f1 in node_ids, f"Graph.f1 ({f1}) not in node_ids ({node_ids})"
    assert in_id < out_id < min(conn_ids), "Broken IO id monotonicity"
    assert max(node_ids) < in_id, "node_ids >= in_id"
    if edge_ids:
        assert max(node_ids) < min(edge_ids) and max(edge_ids) < in_id, "Broken edge_id monotonicity"

    # Strict Graph field ordering check: f1 -> (f2,f3) -> f7* -> f8* -> f9 -> f10 -> f11 -> f12
    assert field_seq[0] == 1 and field_seq[-1] == 12
    assert field_seq.index(9) < field_seq.index(10) < field_seq.index(11)

    for nm in node_msgs:
        f9 = next((m for m in nm if m["field"] == 9), None)
        assert f9 is not None
        for grp in f9.get("msg", []):
            if grp["field"] == 1:
                gm = grp["msg"]
                gid = next((x["varint"] for x in gm if x["field"] == 1), None)
                gf3 = next((x["varint"] for x in gm if x["field"] == 3), None)
                assert gid in (1, 2, 9), f"Unexpected tool group id: {gid}"
                assert gf3 == 1, f"Unexpected tool group f3: {gf3}"
                f6 = next(x for x in gm if x["field"] == 6)
                f2 = next(x for x in f6["msg"] if x["field"] == 2)
                kids = f2["msg"]
                assert kids and kids[0]["field"] == 1 and kids[0].get("varint") == 1, (
                    f"f9.f1.f6.f2 missing leading field 1 == 1: {kids[:2]}"
                )
                for ent in kids:
                    if ent["field"] != 3:
                        continue
                    pid = next(z["varint"] for z in ent["msg"] if z["field"] == 1)
                    if pid in (
                        2248148230,
                        2248148231,
                        2248148232,
                        2248148233,
                        2248147968,
                        2248147969,
                        2248147970,
                        2248147971,
                        2248147972,
                    ):
                        val_msg = next(z["msg"] for z in ent["msg"] if z["field"] == 2)
                        f8 = next(z["msg"] for z in val_msg if z["field"] == 8)
                        pts = f8
                        if pid >= 2248148230:
                            p0 = pts[0].get("msg", [])
                            x0 = next((z["f32"] for z in p0 if z["field"] == 1), 0.0)
                            y0 = next((z["f32"] for z in p0 if z["field"] == 2), 0.0)
                            assert x0 == -1024.0 and y0 == -1024.0, f"Custom curve {pid} missing (-1024,-1024) sentinel"
                            eff = len(pts) - 1
                        else:
                            eff = len(pts)
                        assert eff >= 4 and eff % 3 == 1, (
                            f"Spline {pid} point count violates 3k+1 cubic Bezier invariant (eff={eff})"
                        )

    with tempfile.TemporaryDirectory(prefix="nc_v13_off_") as tmp:
        p = Path(tmp) / "check.drx"
        p.write_text(drx_xml, encoding="utf-8")
        analysis = inspect_drx_graph(p)

    assert len(analysis["nodes"]) == len(expected_nodes)
    assert len(analysis["edges"]) == expected_edge_count
    assert [n["label"] for n in analysis["nodes"]] == [s.label for s in expected_nodes]
    assert [n["node_type"] for n in analysis["nodes"]] == [s.node_type for s in expected_nodes]
    for node_info in analysis["nodes"]:
        meta_ids = [int(m["meta_id"]) for m in node_info["metas"]]
        assert META_NODE_ENABLED in meta_ids, f"META_NODE_ENABLED missing under Node.f10.f1 for {node_info}"
    return analysis


def validate_offline() -> None:
    """Validate every v1.3 scenario offline against Resolve Protobuf wire invariants."""
    if not BASELINE_DRX.is_file():
        raise FileNotFoundError(f"Missing baseline DRX: {BASELINE_DRX}")
    baseline_xml = BASELINE_DRX.read_text(encoding="utf-8")
    specs = _build_scenario_specs()

    all_xmls: dict[str, tuple[str, list[SynthNode], int]] = {}
    for name, (nodes, edges, in_targets, out_src) in specs.items():
        all_xmls[name] = (
            synthesize_graph_drx(baseline_xml, nodes, edges, in_targets, out_src),
            nodes,
            len(edges),
        )

    showcase_expected = [
        SynthNode("user", NODE_TYPE_CORRECTOR, "USER_MANUAL"),
        SynthNode("base", NODE_TYPE_CORRECTOR, "BASE"),
        SynthNode("par_warm", NODE_TYPE_CORRECTOR, "PAR_WARM"),
        SynthNode("par_cool", NODE_TYPE_CORRECTOR, "PAR_COOL"),
        SynthNode("par_mix", NODE_TYPE_PARALLEL_MIXER, "PAR MIX"),
        SynthNode("qual_key", NODE_TYPE_CORRECTOR, "SKIN_QUAL"),
        SynthNode("top_grade", NODE_TYPE_CORRECTOR, "TOP_LOOK"),
        SynthNode("layer_mix", NODE_TYPE_LAYER_MIXER, "LAYER MIX"),
    ]
    all_xmls["t6_showcase"] = (_build_showcase_drx(baseline_xml), showcase_expected, 10)

    for name, (xml_text, exp_nodes, exp_edges) in all_xmls.items():
        ana = _assert_wire_invariants(xml_text, exp_nodes, exp_edges)
        print(f"[OFFLINE OK] {name:<14} nodes={len(ana['nodes'])} edges={len(ana['edges'])}")

    print(f"[OFFLINE PASS] All {len(all_xmls)} synthesized graphs passed structural wire & inspector checks.")


def restore_baseline(bridge: ResolveBridge) -> None:
    """Restore clean 1-node `00_v13_baseline.drx` on active clip and verify."""
    _p, _t, _i, graph = bridge.get_active_handles()
    ok = bool(graph.ApplyGradeFromDRX(str(BASELINE_DRX.resolve()), 0))
    if not ok:
        raise RuntimeError("Failed to restore 00_v13_baseline.drx!")
    time.sleep(0.25)
    snap = bridge.inspect_clip()
    if len(snap.nodes) != 1:
        raise RuntimeError(f"Expected 1 node after restore, got {len(snap.nodes)}: {snap.strip_text}")


def run_all_tests(*, showcase_hold: bool = False) -> None:
    if not BASELINE_DRX.is_file():
        raise FileNotFoundError(f"Missing baseline DRX: {BASELINE_DRX}")

    bridge = ResolveBridge()
    bridge.connect()
    snap0 = bridge.inspect_clip()
    print(f"Connected: project={snap0.project_name!r}, timeline={snap0.timeline_name!r}, clip={snap0.clip_name!r}")
    if snap0.project_name != REQUIRED_PROJECT:
        raise RuntimeError(
            f"SAFETY ABORT: active project is {snap0.project_name!r}, expected {REQUIRED_PROJECT!r}."
        )

    baseline_xml = BASELINE_DRX.read_text(encoding="utf-8")
    specs = _build_scenario_specs()

    def build_named(name: str) -> str:
        nodes, edges, in_targets, out_src = specs[name]
        return synthesize_graph_drx(baseline_xml, nodes, edges, in_targets, out_src)

    try:
        with tempfile.TemporaryDirectory(prefix="nc_v13_rt_") as tmp:
            tmp_dir = Path(tmp)

            # Capture clean baseline frame
            restore_baseline(bridge)
            _sb, base_img = bridge.capture_current_frame_image()
            base_chroma = _mean_oklch_chroma(base_img)
            print(f"[Baseline] 1 node, mean OkLCh chroma = {base_chroma:.5f}")

            # -----------------------------------------------------------------
            # Test 1: 3-Way Parallel Mixer (68) + Primary/Log Wheels
            # -----------------------------------------------------------------
            t1_ana, t1_img, t1_snap = _apply_export_capture(bridge, build_named("t1_par3way"), tmp_dir, "t1_par3way")
            t1_diff = frame_mean_abs_diff(base_img, t1_img)
            assert [n["label"] for n in t1_ana["nodes"]] == ["BASE", "SHADOW", "MID", "HIGH", "PAR MIX"]
            assert [n["node_type"] for n in t1_ana["nodes"]] == [44, 44, 44, 44, 68]
            assert len(t1_ana["edges"]) == 6
            assert t1_diff > 0.001, f"T1 pixel diff too small: {t1_diff}"
            print(f"[PASS Test 1] 3-Way Parallel Mixer (68) + Primary/Log | nodes={len(t1_snap.nodes)} edges=6 delta={t1_diff:.5f}")

            # -----------------------------------------------------------------
            # Test 2: Layer Mixer (90) Composite Modes + Key Output Gain
            # -----------------------------------------------------------------
            layer_imgs: dict[str, Image.Image] = {}
            for mode_name in ("Normal", "Softlight", "Overlay"):
                mode_val = LAYER_COMPOSITE_MODES[mode_name]
                t2_ana, t2_img, _ = _apply_export_capture(
                    bridge,
                    build_named(f"t2_{mode_name.lower()}"),
                    tmp_dir,
                    f"t2_{mode_name.lower()}",
                )
                lmix_node = [n for n in t2_ana["nodes"] if n["node_type"] == 90][0]
                mode_metas = [m for m in lmix_node["metas"] if m["meta_id"] == META_LAYER_COMPOSITE_MODE]
                if mode_val is None:
                    assert len(mode_metas) == 0
                else:
                    assert mode_metas and f"varint={mode_val}" in mode_metas[0]["summary"]
                top_params = _node_param_map(t2_ana, "CONTRAST_TOP")
                assert 204472349 in top_params and "0.55" in top_params[204472349]
                layer_imgs[mode_name] = t2_img

            d_ns = frame_mean_abs_diff(layer_imgs["Normal"], layer_imgs["Softlight"])
            d_so = frame_mean_abs_diff(layer_imgs["Softlight"], layer_imgs["Overlay"])
            assert d_ns > 0.001 and d_so > 0.001, f"T2 blend deltas too small: {d_ns}, {d_so}"
            print(
                f"[PASS Test 2] Layer Mixer (90) + Key Gain 0.55 | Normal vs Softlight={d_ns:.5f}, Softlight vs Overlay={d_so:.5f}"
            )

            # -----------------------------------------------------------------
            # Test 3: RGB Splitter (117) -> CH_R / CH_G / CH_B -> RGB Combiner (116)
            # -----------------------------------------------------------------
            t3_ana, t3_img, _ = _apply_export_capture(bridge, build_named("t3_split_comb"), tmp_dir, "t3_split_comb")
            t3_diff = frame_mean_abs_diff(base_img, t3_img)
            assert [n["node_type"] for n in t3_ana["nodes"]] == [44, 117, 44, 44, 44, 116]
            assert len(t3_ana["edges"]) == 7
            assert t3_diff > 0.001, f"T3 pixel diff too small: {t3_diff}"
            print(f"[PASS Test 3] RGB Splitter (117) -> Combiner (116) | 7 port edges intact, delta={t3_diff:.5f}")

            # -----------------------------------------------------------------
            # Test 4: Qualifiers + Blue Key Pipe + Key Mixer (91) + Key Invert (204472347)
            # -----------------------------------------------------------------
            t4_ana, t4_img, _ = _apply_export_capture(bridge, build_named("t4_key_mixer"), tmp_dir, "t4_key_mixer")
            t4_diff = frame_mean_abs_diff(base_img, t4_img)
            key_edges = [e for e in t4_ana["edges"] if e["f5"] == PIPE_KEY and e["f6"] == PIPE_KEY]
            assert len(key_edges) == 3, f"Expected 3 blue key edges, got {key_edges}"
            assert t4_diff > 0.001, f"T4 pixel diff too small: {t4_diff}"

            inv_imgs: list[Image.Image] = []
            for inv_val in (1, 0):
                ti_ana, ti_img, _ = _apply_export_capture(
                    bridge,
                    build_named(f"t4_inv_{inv_val}"),
                    tmp_dir,
                    f"t4_inv_{inv_val}",
                )
                inv_params = _node_param_map(ti_ana, "OUTSIDE_INV")
                assert 204472347 in inv_params and f"varint={inv_val}" in inv_params[204472347]
                inv_imgs.append(ti_img)
            inv_diff = frame_mean_abs_diff(inv_imgs[0], inv_imgs[1])
            assert inv_diff > 0.001, f"Key Invert toggle had too little effect: {inv_diff}"
            print(
                f"[PASS Test 4] Key Mixer (91) + Blue Key Pipes (delta={t4_diff:.5f}) + Key Input Invert 204472347 (Inside=0 vs Outside=1 delta={inv_diff:.5f})"
            )

            # -----------------------------------------------------------------
            # Test 5: Custom YRGB Curves + Lum vs Sat Sign Check + Hue vs Hue + RGB Mixer Mono
            # -----------------------------------------------------------------
            t5a_ana, t5a_img, _ = _apply_export_capture(bridge, build_named("t5a_yrgb"), tmp_dir, "t5a_yrgb")
            t5a_diff = frame_mean_abs_diff(base_img, t5a_img)
            yrgb_params = _node_param_map(t5a_ana, "YRGB_CURVES")
            for pid in (2248148230, 2248148231, 2248148232, 2248148233):
                assert pid in yrgb_params
            assert t5a_diff > 0.001

            lvs_chromas: dict[float, float] = {}
            for y_val in (0.20, 0.80):
                _ana, lvs_img, _ = _apply_export_capture(
                    bridge,
                    build_named(f"t5b_lvs_{int(y_val * 100)}"),
                    tmp_dir,
                    f"t5b_lvs_{int(y_val * 100)}",
                )
                lvs_chromas[y_val] = _mean_oklch_chroma(lvs_img)
            assert abs(lvs_chromas[0.20] - lvs_chromas[0.80]) > 0.005, (
                f"Expected sharp chroma split between y=0.20 and y=0.80, got {lvs_chromas}"
            )
            sign_label = (
                "y<0.5 = BOOST sat, y>0.5 = REDUCE sat"
                if lvs_chromas[0.20] > lvs_chromas[0.80]
                else "y<0.5 = REDUCE sat, y>0.5 = BOOST sat"
            )

            t5c_ana, t5c_img, _ = _apply_export_capture(bridge, build_named("t5c_hvh_mono"), tmp_dir, "t5c_hvh_mono")
            mono_params = _node_param_map(t5c_ana, "RGB_MIX_MONO")
            for pid in (2248147110, 2248147120, 2248147121, 2248147122, 2248147132):
                assert pid in mono_params, f"Missing RGB Mixer param {pid}: {mono_params}"
            t5c_diff = frame_mean_abs_diff(base_img, t5c_img)
            assert t5c_diff > 0.001
            print(
                f"[PASS Test 5] Custom YRGB (delta={t5a_diff:.5f}) | Lum vs Sat empirical sign: "
                f"base={base_chroma:.5f}, y=0.20->{lvs_chromas[0.20]:.5f}, y=0.80->{lvs_chromas[0.80]:.5f} ({sign_label}) | "
                f"HueVsHue+RGBMix (delta={t5c_diff:.5f})"
            )

            # -----------------------------------------------------------------
            # Test 6: Combined Showcase + User Node Preservation
            # -----------------------------------------------------------------
            t6_xml = _build_showcase_drx(baseline_xml)
            t6_ana, t6_img, t6_snap = _apply_export_capture(bridge, t6_xml, tmp_dir, "t6_showcase")
            t6_diff = frame_mean_abs_diff(base_img, t6_img)
            assert [n["label"] for n in t6_ana["nodes"]] == [
                "USER_MANUAL",
                "BASE",
                "PAR_WARM",
                "PAR_COOL",
                "PAR MIX",
                "SKIN_QUAL",
                "TOP_LOOK",
                "LAYER MIX",
            ]
            assert len(t6_ana["edges"]) == 10
            assert t6_diff > 0.001
            print(
                f"[PASS Test 6] Combined Showcase ({len(t6_snap.nodes)} nodes: Parallel+Layer+BlueKey+USER_MANUAL) delta={t6_diff:.5f}"
            )

            if showcase_hold:
                print("[HOLD] Leaving Test 6 Showcase loaded on Nodecraft_Lab_Test as requested (`--showcase-hold`).")
                return

            uo_ana, _uo_img, uo_snap = _apply_export_capture(bridge, build_named("t6_user_only"), tmp_dir, "t6_user_only")
            assert len(uo_snap.nodes) == 1 and [n["label"] for n in uo_ana["nodes"]] == ["USER_MANUAL"]
            print("[PASS User-Only Reset] USER_MANUAL cleanly preserved at 1 node.")
    finally:
        if not showcase_hold:
            restore_baseline(bridge)
            print("[Cleanup] Restored clean 00_v13_baseline.drx (Node 1).")


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify v1.3 complex graph synthesis round-trip in Resolve.")
    parser.add_argument(
        "--offline-validate",
        action="store_true",
        help="Synthesize all test scenarios from 00_v13_baseline.drx and assert Protobuf wire invariants offline.",
    )
    parser.add_argument(
        "--showcase-hold",
        action="store_true",
        help="Leave Test 6 Showcase loaded at the end for visual screenshot inspection (follow with --restore-baseline).",
    )
    parser.add_argument(
        "--restore-baseline",
        action="store_true",
        help="Immediately restore 00_v13_baseline.drx on Nodecraft_Lab_Test and verify 1 node.",
    )
    args = parser.parse_args()

    if args.offline_validate:
        validate_offline()
        return 0

    if args.restore_baseline:
        bridge = ResolveBridge()
        bridge.connect()
        snap = bridge.inspect_clip()
        if snap.project_name != REQUIRED_PROJECT:
            raise RuntimeError(f"SAFETY ABORT: active project is {snap.project_name!r}")
        restore_baseline(bridge)
        print("[Restored] Active clip cleanly reset to 1 node (00_v13_baseline.drx).")
        return 0

    run_all_tests(showcase_hold=args.showcase_hold)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

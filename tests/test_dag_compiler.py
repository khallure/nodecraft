"""Unit tests for Fase 2: General DAG `.drx` compiler, 2D auto-layout, and ResolveBridge DAG API."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from typing import Any

import _bootstrap  # noqa: F401
from nodecraft.engine.dag_compiler import (
    CUSTOM_CURVE_SENTINEL,
    DAG_SPACING_X,
    DAG_SPACING_Y,
    LAYER_COMPOSITE_MODES,
    MIN_SPACING_X,
    MIN_SPACING_Y,
    PARAM_CURVE_B,
    PARAM_CURVE_G,
    PARAM_CURVE_GANG,
    PARAM_CURVE_R,
    PARAM_CURVE_Y,
    PARAM_FLAG_HSL_CURVES_ACTIVE,
    PARAM_FLAG_HUE_VS_HUE,
    PARAM_FLAG_HUE_VS_LUM,
    PARAM_FLAG_HUE_VS_LUM_B,
    PARAM_FLAG_HUE_VS_SAT,
    PARAM_FLAG_LUM_VS_SAT,
    PARAM_FLAG_SAT_VS_SAT,
    PARAM_GAIN_B,
    PARAM_GAIN_R,
    PARAM_GAIN_Y,
    PARAM_GAMMA_B,
    PARAM_GAMMA_R,
    PARAM_HUE_VS_HUE,
    PARAM_HUE_VS_LUM,
    PARAM_HUE_VS_SAT,
    PARAM_KEY_INPUT_INVERT,
    PARAM_KEY_INPUT_TOGGLE_B,
    PARAM_KEY_OUTPUT_GAIN,
    PARAM_LIFT_B,
    PARAM_LIFT_R,
    PARAM_LIFT_Y,
    PARAM_LOG_HIGH_R,
    PARAM_LOG_HIGH_RANGE,
    PARAM_LOG_LOW_RANGE,
    PARAM_LOG_MID_R,
    PARAM_LOG_SHADOW_B,
    PARAM_LOG_SHADOW_R,
    PARAM_LUM_VS_SAT,
    PARAM_MATTE_BLUR_RADIUS,
    PARAM_PRIMARY_OFFSET_R,
    PARAM_QUAL_HUE_CENTER,
    PARAM_QUAL_HUE_SOFT,
    PARAM_QUAL_HUE_WIDTH,
    PARAM_QUAL_LUM_FLAG,
    PARAM_QUAL_LUM_HIGH,
    PARAM_QUAL_LUM_LOW,
    PARAM_QUAL_LUM_LOW_SOFT,
    PARAM_QUAL_MODE,
    PARAM_QUAL_SAT_HIGH,
    PARAM_QUAL_SAT_LOW,
    PARAM_RGB_MIXER_PRESERVE_LUM,
    PARAM_RGB_MIXER_WEIGHT_B,
    PARAM_RGB_MIXER_WEIGHT_G,
    PARAM_RGB_MIXER_WEIGHT_R,
    PARAM_SAT_VS_SAT,
    PIPE_KEY,
    PIPE_RGB,
    TOOL_GROUP_KEY,
    TOOL_GROUP_PRIMARY,
    TOOL_GROUP_QUALIFIER,
    DagEdge,
    DagNode,
    DagSpec,
    DagValidationError,
    build_cubic_bezier_spline,
    build_custom_yrgb_curve,
    build_lum_vs_sat_curve,
    build_periodic_hue_curve,
    compile_dag_to_drx,
    compute_dag_layout,
    inspect_compiled_drx,
    key_edge,
    lum_vs_sat_delta_to_wire_y,
    make_key_mixer_node,
    make_layer_mixer_node,
    make_parallel_mixer_node,
    make_rgb_combiner_node,
    make_rgb_splitter_node,
    merge_dag_into_drx,
    rgb_edge,
    validate_compiled_drx,
    wire_y_to_lum_vs_sat_delta,
)
from nodecraft.engine.drx_engine import (
    MANAGED_DAG_PREFIX,
    MANAGED_LABELS,
    META_LAYER_COMPOSITE_MODE,
    META_NODE_ENABLED,
    NODE_TYPE_COMBINER,
    NODE_TYPE_CORRECTOR,
    NODE_TYPE_KEY_MIXER,
    NODE_TYPE_LAYER_MIXER,
    NODE_TYPE_PARALLEL_MIXER,
    NODE_TYPE_SPLITTER,
    OFX_PLUGIN_CST,
    OFX_PLUGIN_FILM_GRAIN,
    OFX_PLUGIN_FILM_LOOK,
    PARAM_COLOR_SLICE_SAT,
    PARAM_RGB_MIXER_MODE,
    PARAM_SATURATION,
    PARAM_TEMP,
    ColorSliceBandValues,
    RawField,
    _bytes_field,
    _get_first,
    _msg_field,
    _set_or_replace,
    _varint_field,
    decode_clip_body,
    is_managed_label,
    make_cst_spec,
    make_film_grain_spec,
    make_film_look_spec,
    parse_fields,
    read_node_params,
    rename_node_in_drx,
    replace_clip_body,
    reset_nodecraft_nodes,
    serialize_fields,
)
from nodecraft.engine.resolve_bridge import CST_LABELS, ResolveBridge

REPO_ROOT = Path(__file__).resolve().parents[1]
LAB_DIR = REPO_ROOT / "lab"
if str(LAB_DIR) not in sys.path:
    sys.path.insert(0, str(LAB_DIR))
from drx_diff import decode_protobuf_wire  # noqa: E402

BASELINE_V13_DRX = REPO_ROOT / "lab" / "exports" / "v13_schemas" / "00_v13_baseline.drx"
CDL_FIXTURE_DRX = REPO_ROOT / "lab" / "exports" / "01_cdl.drx"
TWO_USER_FIXTURE_DRX = REPO_ROOT / "lab" / "exports" / "03_two_nodes_labeled.drx"
RT_35B_FIXTURE_DRX = REPO_ROOT / "lab" / "exports" / "rt_02_readback.drx"


class _MockAlbum:
    def __init__(self, drx_text: str) -> None:
        self._drx_text = drx_text

    def ExportStills(self, _stills: list[Any], folder: str, prefix: str, fmt: str) -> bool:
        out = Path(folder) / f"{prefix}.0000.{fmt}"
        out.write_text(self._drx_text, encoding="utf-8")
        return True

    def DeleteStills(self, _stills: list[Any]) -> bool:
        return True


class _MockGallery:
    def __init__(self, album: _MockAlbum) -> None:
        self._album = album

    def GetCurrentStillAlbum(self) -> _MockAlbum:
        return self._album


class _MockGraph:
    def __init__(self, album: _MockAlbum) -> None:
        self.album = album
        self.enabled_calls: list[tuple[int, str, bool]] = []
        self.applied_paths: list[str] = []
        self.labels: list[str] = []
        self._sync_from_xml(album._drx_text)

    def _sync_from_xml(self, xml: str) -> None:
        decoded = read_node_params(xml)
        self.labels = [str(n.get("label") or "") for n in decoded]

    def GetNumNodes(self) -> int:
        return len(self.labels)

    def GetNodeLabel(self, idx: int) -> str:
        return self.labels[idx - 1]

    def GetToolsInNode(self, _idx: int) -> list[str]:
        return []

    def SetNodeEnabled(self, idx: int, enabled: bool) -> bool:
        self.enabled_calls.append((idx, self.labels[idx - 1], bool(enabled)))
        return True

    def ApplyGradeFromDRX(self, path: str, _mode: int) -> bool:
        p = Path(path)
        assert p.is_absolute(), f"ApplyGradeFromDRX requires absolute path, got {path}"
        xml = p.read_text(encoding="utf-8")
        validate_compiled_drx(xml, check_layout_spacing=False)
        self.applied_paths.append(path)
        self.album._drx_text = xml
        self._sync_from_xml(xml)
        return True


class _MockItem:
    def __init__(self, graph: _MockGraph) -> None:
        self._graph = graph

    def GetName(self) -> str:
        return "test_chart.mp4"

    def GetNodeGraph(self) -> _MockGraph:
        return self._graph


class _MockTimeline:
    def __init__(self, item: _MockItem) -> None:
        self._item = item

    def GetName(self) -> str:
        return "Lab_Timeline"

    def GetCurrentVideoItem(self) -> _MockItem:
        return self._item

    def GrabStill(self) -> object:
        return object()


class _MockProject:
    def __init__(self, tl: _MockTimeline, gallery: _MockGallery) -> None:
        self._tl = tl
        self._gallery = gallery

    def GetName(self) -> str:
        return "Nodecraft_Lab_Test"

    def GetCurrentTimeline(self) -> _MockTimeline:
        return self._tl

    def GetGallery(self) -> _MockGallery:
        return self._gallery


class _MockPM:
    def __init__(self, proj: _MockProject) -> None:
        self._proj = proj

    def GetCurrentProject(self) -> _MockProject:
        return self._proj


class _MockResolve:
    def __init__(self, proj: _MockProject) -> None:
        self._pm = _MockPM(proj)

    def GetProjectManager(self) -> _MockPM:
        return self._pm


def _build_showcase_dag() -> DagSpec:
    """Build full multi-branch DAG covering CST IN, BASE, Parallel, Layer(Softlight), Qualifier Key, Curves, CST OUT."""
    cst_in = DagNode.from_node_spec(
        "cst_in",
        make_cst_spec(
            label="CST IN",
            input_cs="VLOG_COLORSPACE",
            input_gamma="PANASONIC_VLOG_GAMMA",
            output_cs="DWG_COLORSPACE",
            output_gamma="DAV_INTER_OETF_GAMMA",
        ),
    )
    base = DagNode(
        key="base",
        label="BASE",
        float_params={
            PARAM_PRIMARY_OFFSET_R: 0.01,
            PARAM_TEMP: 120.0,
        },
    )
    par_warm = DagNode(
        key="par_warm",
        label="PAR_WARM",
        float_params={
            PARAM_GAIN_R: 1.12,
            PARAM_GAIN_B: 0.90,
            PARAM_LOG_HIGH_R: 0.04,
        },
    )
    par_cool = DagNode(
        key="par_cool",
        label="PAR_COOL",
        float_params={
            PARAM_LIFT_R: -0.02,
            PARAM_LIFT_B: 0.03,
            PARAM_LOG_SHADOW_R: -0.04,
            PARAM_LOG_SHADOW_B: 0.05,
            PARAM_LOG_LOW_RANGE: 0.25,
            PARAM_LOG_HIGH_RANGE: 0.45,
        },
    )
    par_mix = make_parallel_mixer_node("par_mix", "PAR MIX")
    skin_qual = DagNode(
        key="skin_qual",
        label="SKIN_QUAL",
        int_params={PARAM_QUAL_MODE: 0},
        float_params={
            PARAM_QUAL_HUE_CENTER: 0.54,
            PARAM_QUAL_HUE_WIDTH: 0.54,
            PARAM_QUAL_HUE_SOFT: 0.0,
            PARAM_QUAL_SAT_HIGH: 0.90,
            PARAM_QUAL_SAT_LOW: 0.12,
            PARAM_MATTE_BLUR_RADIUS: 0.06,
        },
    )
    top_look = DagNode(
        key="top_look",
        label="TOP_LOOK",
        float_params={
            PARAM_GAMMA_R: 0.06,
            PARAM_GAMMA_B: -0.04,
            PARAM_KEY_OUTPUT_GAIN: 0.65,
        },
        # key_input_invert intentionally left None to exercise explicit auto-default 0 (Inside)
    )
    layer_mix = make_layer_mixer_node("layer_mix", "LAYER MIX", composite_mode="Softlight")
    curves = DagNode(
        key="curves",
        label="CURVES",
        spline_params={
            PARAM_CURVE_R: build_custom_yrgb_curve([(0.0, 0.0), (512.0, 560.0), (1023.0, 1023.0)]),
            PARAM_CURVE_Y: build_custom_yrgb_curve([(0.0, 0.0), (256.0, 210.0), (768.0, 820.0), (1023.0, 1023.0)]),
            PARAM_LUM_VS_SAT: build_lum_vs_sat_curve([(0.0, -0.20), (0.5, 0.15), (1.0, -0.15)]),
        },
    )
    cst_out = DagNode.from_node_spec(
        "cst_out",
        make_cst_spec(
            label="CST OUT",
            input_cs="DWG_COLORSPACE",
            input_gamma="DAV_INTER_OETF_GAMMA",
            output_cs="REC709_COLORSPACE",
            output_gamma="TWOPOINTFOUR_GAMMA",
            fwd_ootf=1,
        ),
    )

    edges = (
        rgb_edge("cst_in", "base"),
        rgb_edge("base", "par_warm"),
        rgb_edge("base", "par_cool"),
        rgb_edge("base", "skin_qual"),
        rgb_edge("par_warm", "par_mix", dst_port=0),
        rgb_edge("par_cool", "par_mix", dst_port=1),
        rgb_edge("par_mix", "top_look"),
        key_edge("skin_qual", "top_look", src_port=1, dst_port=1),
        rgb_edge("par_mix", "layer_mix", dst_port=0),
        rgb_edge("top_look", "layer_mix", dst_port=1),
        rgb_edge("layer_mix", "curves"),
        rgb_edge("curves", "cst_out"),
    )
    return DagSpec(
        nodes=(cst_in, base, par_warm, par_cool, par_mix, skin_qual, top_look, layer_mix, curves, cst_out),
        edges=edges,
    )


class DagCompilerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.assertTrue(BASELINE_V13_DRX.is_file(), f"Missing baseline fixture: {BASELINE_V13_DRX}")
        self.baseline_xml = BASELINE_V13_DRX.read_text(encoding="utf-8")

    def test_all_six_node_types_and_layer_composite_modes(self) -> None:
        # 1. Layer Mixer all 6 composite modes (Normal omitted, others encoded in Node.f10.f1 meta 3221225539)
        for mode_name, expected_val in LAYER_COMPOSITE_MODES.items():
            with self.subTest(mode=mode_name):
                dag = DagSpec(
                    nodes=(
                        DagNode("bot", "BOT", float_params={PARAM_GAIN_R: 1.10}),
                        DagNode("top", "TOP", float_params={PARAM_GAIN_B: 1.10}),
                        make_layer_mixer_node("lmix", "LMIX", composite_mode=mode_name),
                    ),
                    edges=(
                        rgb_edge("bot", "lmix", dst_port=None),
                        rgb_edge("top", "lmix", dst_port=1),
                    ),
                    # Multi-branch direct from source input Graph.f9!
                    input_targets=("bot", "top"),
                    output_source="lmix",
                )
                compiled = compile_dag_to_drx(self.baseline_xml, dag)
                info = validate_compiled_drx(compiled.drx_xml)

                # Multi-branch Graph.f9 must have 2 explicit f3 link structs
                self.assertEqual(len(info["in_links"]), 2)
                self.assertEqual(len(info["out_links"]), 1)

                lmix = [n for n in info["nodes"] if n["node_type"] == NODE_TYPE_LAYER_MIXER][0]
                self.assertEqual(lmix["f9_len"], 0)
                self.assertEqual(lmix["composite_mode"], mode_name)
                if expected_val is None:
                    self.assertNotIn(META_LAYER_COMPOSITE_MODE, lmix["metas"])
                else:
                    self.assertEqual(lmix["metas"][META_LAYER_COMPOSITE_MODE]["varint"], expected_val)

        # 2. Parallel Mixer (68), Key Mixer (91), RGB Splitter (117), RGB Combiner (116)
        dag_all = DagSpec(
            nodes=(
                DagNode("base", "BASE"),
                make_rgb_splitter_node("split", "SPLITTER"),
                DagNode("ch_r", "CH_R", float_params={PARAM_GAIN_Y: 1.15, PARAM_LIFT_Y: 0.02}),
                DagNode("ch_g", "CH_G"),
                DagNode("ch_b", "CH_B", float_params={PARAM_GAIN_Y: 0.88}),
                make_rgb_combiner_node("comb", "COMBINER"),
                DagNode("q1", "Q_HSL", int_params={PARAM_QUAL_MODE: 0}, float_params={PARAM_QUAL_HUE_CENTER: 0.50}),
                DagNode(
                    "q2",
                    "Q_LUM",
                    int_params={PARAM_QUAL_MODE: 4, PARAM_QUAL_LUM_FLAG: 4},
                    float_params={PARAM_QUAL_LUM_HIGH: 0.90, PARAM_QUAL_LUM_LOW: 0.25, PARAM_QUAL_LUM_LOW_SOFT: 0.05},
                ),
                make_key_mixer_node("kmix", "KEY MIX"),
                DagNode("par_a", "PAR_A", float_params={PARAM_LOG_MID_R: 0.04}),
                DagNode("par_b", "PAR_B", float_params={PARAM_GAMMA_R: 0.05}),
                make_parallel_mixer_node("pmix", "PAR MIX"),
            ),
            edges=(
                rgb_edge("base", "split"),
                rgb_edge("split", "ch_r", src_port=0, dst_port=0),
                rgb_edge("split", "ch_g", src_port=1, dst_port=0),
                rgb_edge("split", "ch_b", src_port=2, dst_port=0),
                rgb_edge("ch_r", "comb", dst_port=0),
                rgb_edge("ch_g", "comb", dst_port=1),
                rgb_edge("ch_b", "comb", dst_port=2),
                rgb_edge("base", "q1"),
                rgb_edge("base", "q2"),
                key_edge("q1", "kmix", src_port=1, dst_port=0),
                key_edge("q2", "kmix", src_port=1, dst_port=1),
                rgb_edge("comb", "par_a"),
                rgb_edge("comb", "par_b"),
                key_edge("kmix", "par_b", src_port=None, dst_port=1),
                rgb_edge("par_a", "pmix", dst_port=0),
                rgb_edge("par_b", "pmix", dst_port=1),
            ),
        )
        compiled = compile_dag_to_drx(self.baseline_xml, dag_all)
        info = validate_compiled_drx(compiled.drx_xml)

        node_types = {n["node_type"] for n in info["nodes"]}
        self.assertEqual(
            node_types,
            {
                NODE_TYPE_CORRECTOR,
                NODE_TYPE_PARALLEL_MIXER,
                NODE_TYPE_KEY_MIXER,
                NODE_TYPE_SPLITTER,
                NODE_TYPE_COMBINER,
            },
        )
        # Verify port-0 omission on wire & port-1/2 preservation
        split_id = compiled.node_ids["split"]
        comb_id = compiled.node_ids["comb"]
        split_out_ports = sorted(
            [e["src_port"] for e in info["edges"] if e["src"] == split_id],
            key=lambda p: -1 if p is None else p,
        )
        comb_in_ports = sorted(
            [e["dst_port"] for e in info["edges"] if e["dst"] == comb_id],
            key=lambda p: -1 if p is None else p,
        )
        self.assertEqual(split_out_ports, [None, 1, 2])
        self.assertEqual(comb_in_ports, [None, 1, 2])

        key_edges = [e for e in info["edges"] if e["src_pipe"] == PIPE_KEY and e["dst_pipe"] == PIPE_KEY]
        self.assertEqual(len(key_edges), 3)

        # Verify wire decode via lab/drx_diff.decode_protobuf_wire as cross-check
        wire_tree = decode_protobuf_wire(decode_clip_body(compiled.drx_xml))
        self.assertIsNotNone(wire_tree)

    def test_tool_groups_1_2_9_ofx_splines_lvs_sign_and_key_invert(self) -> None:
        # 1. Lum vs Sat empirical sign helper (+ boosts -> y < 0.5, - reduces -> y > 0.5)
        self.assertAlmostEqual(lum_vs_sat_delta_to_wire_y(0.0), 0.50, places=6)
        self.assertAlmostEqual(lum_vs_sat_delta_to_wire_y(+0.30), 0.20, places=6)
        self.assertAlmostEqual(lum_vs_sat_delta_to_wire_y(-0.30), 0.80, places=6)
        self.assertAlmostEqual(wire_y_to_lum_vs_sat_delta(0.20), +0.30, places=6)
        self.assertAlmostEqual(wire_y_to_lum_vs_sat_delta(0.80), -0.30, places=6)

        lvs_pts = build_lum_vs_sat_curve([(0.0, -0.25), (0.5, +0.30), (1.0, 0.0)])
        self.assertEqual(len(lvs_pts), 7)  # 2 segments -> 3*2 + 1 = 7
        self.assertAlmostEqual(lvs_pts[0][1], 0.75, places=5)   # reduce sat -> y > 0.5
        self.assertAlmostEqual(lvs_pts[3][1], 0.20, places=5)   # boost sat  -> y < 0.5

        # 2. Periodic Hue vs * wrapping (3x tiled across [-1, 2], strictly increasing x, 3k+1 points)
        hvh_pts = build_periodic_hue_curve([(0.25, 0.35), (0.75, 0.65)], period=1.0)
        self.assertEqual(len(hvh_pts) % 3, 1)
        self.assertGreaterEqual(len(hvh_pts), 16)  # 6 tiled knots -> 5 segments -> 16 points
        self.assertLess(hvh_pts[0][0], 0.0)
        self.assertGreater(hvh_pts[-1][0], 1.0)

        # 3. Custom YRGB spline (3k+2 with (-1024,-1024) pre-sentinel)
        yrgb_pts = build_custom_yrgb_curve([(0.0, 0.0), (512.0, 620.0), (1023.0, 1023.0)])
        self.assertEqual(yrgb_pts[0], CUSTOM_CURVE_SENTINEL)
        self.assertEqual(len(yrgb_pts), 8)  # 1 sentinel + (3*2 + 1)

        # 4. Build a DAG combining Groups 1/2/9, Color Slice, RGB Mixer Mono, ResolveFX (CST/LOOK/GRAIN),
        #    and Key Invert default vs explicit overrides
        dag = DagSpec(
            nodes=(
                DagNode.from_node_spec(
                    "cst_in",
                    make_cst_spec(
                        "CST IN",
                        "SGAMUT3CINE_COLORSPACE",
                        "SONY_SLOG3_GAMMA",
                        "DWG_COLORSPACE",
                        "DAV_INTER_OETF_GAMMA",
                    ),
                ),
                DagNode(
                    "qual_multi",
                    "QUAL_MULTI",
                    int_params={
                        PARAM_QUAL_MODE: 0,
                        PARAM_RGB_MIXER_MODE: 4,
                        PARAM_RGB_MIXER_PRESERVE_LUM: 0,
                        PARAM_KEY_INPUT_TOGGLE_B: 0,
                    },
                    float_params={
                        PARAM_QUAL_HUE_CENTER: 0.54,
                        PARAM_QUAL_SAT_HIGH: 0.88,
                        PARAM_MATTE_BLUR_RADIUS: 0.07,
                        PARAM_RGB_MIXER_WEIGHT_R: 0.85,
                        PARAM_RGB_MIXER_WEIGHT_G: -0.15,
                        PARAM_RGB_MIXER_WEIGHT_B: 0.30,
                        PARAM_KEY_OUTPUT_GAIN: 0.72,
                    },
                    spline_params={
                        PARAM_CURVE_R: yrgb_pts,
                        PARAM_CURVE_G: build_custom_yrgb_curve([(0.0, 0.0), (1023.0, 1023.0)]),
                        PARAM_CURVE_B: build_custom_yrgb_curve([(0.0, 0.0), (1023.0, 1023.0)]),
                        PARAM_CURVE_Y: yrgb_pts,
                        PARAM_HUE_VS_HUE: hvh_pts,
                        PARAM_HUE_VS_SAT: build_periodic_hue_curve([(0.1, 0.4), (0.6, 0.6)]),
                        PARAM_HUE_VS_LUM: build_periodic_hue_curve([(0.2, 0.55), (0.7, 0.45)]),
                        PARAM_LUM_VS_SAT: lvs_pts,
                        PARAM_SAT_VS_SAT: build_cubic_bezier_spline([(0.0, 0.5), (0.5, 0.4), (1.0, 0.6)]),
                    },
                    slice_params={
                        PARAM_COLOR_SLICE_SAT: (
                            ColorSliceBandValues(sat=1.20, density=0.15, hue=0.05, center=0.10),
                            ColorSliceBandValues(),
                            ColorSliceBandValues(),
                            ColorSliceBandValues(),
                            ColorSliceBandValues(),
                            ColorSliceBandValues(),
                            ColorSliceBandValues(),
                        )
                    },
                    color_slice_active=True,
                ),
                # Default key_input_invert=None with incoming Key pipe -> MUST emit 204472347=0 (Inside)
                DagNode("key_default_inside", "KEY_DEF", float_params={PARAM_GAIN_R: 1.20}),
                # Explicit key_input_invert=True -> MUST emit 204472347=1 (Outside)
                DagNode("key_explicit_outside", "KEY_OUT", float_params={PARAM_GAIN_B: 1.20}, key_input_invert=True),
                DagNode.from_node_spec("look", make_film_look_spec(enabled=True, core_look="rochester", look_blend=0.55)),
                DagNode.from_node_spec(
                    "cst_out",
                    make_cst_spec(
                        "CST OUT",
                        "DWG_COLORSPACE",
                        "DAV_INTER_OETF_GAMMA",
                        "REC709_COLORSPACE",
                        "TWOPOINTFOUR_GAMMA",
                        fwd_ootf=1,
                    ),
                ),
                DagNode.from_node_spec("grain", make_film_grain_spec(enabled=True, preset="GRAIN_PRE_35MM_400T")),
            ),
            edges=(
                rgb_edge("cst_in", "qual_multi"),
                rgb_edge("qual_multi", "key_default_inside"),
                key_edge("qual_multi", "key_default_inside", src_port=1, dst_port=1),
                rgb_edge("key_default_inside", "key_explicit_outside"),
                key_edge("qual_multi", "key_explicit_outside", src_port=1, dst_port=1),
                rgb_edge("key_explicit_outside", "look"),
                rgb_edge("look", "cst_out"),
                rgb_edge("cst_out", "grain"),
            ),
        )
        compiled = compile_dag_to_drx(self.baseline_xml, dag)
        info = validate_compiled_drx(compiled.drx_xml)
        by_label = {n["label"]: n for n in info["nodes"]}

        # Check all 3 tool groups (1, 2, 9) populated cleanly on NC:QUAL_MULTI
        qm = by_label["NC:QUAL_MULTI"]
        self.assertEqual(sorted(qm["groups"].keys()), [TOOL_GROUP_PRIMARY, TOOL_GROUP_QUALIFIER, TOOL_GROUP_KEY])
        g1, g2, g9 = qm["groups"][1], qm["groups"][2], qm["groups"][9]
        self.assertIn(PARAM_MATTE_BLUR_RADIUS, g1)
        self.assertIn(PARAM_RGB_MIXER_MODE, g1)
        self.assertIn(PARAM_RGB_MIXER_WEIGHT_R, g1)
        self.assertIn(PARAM_CURVE_GANG, g1)
        self.assertEqual(g1[PARAM_FLAG_HUE_VS_HUE]["varint"], 2)
        self.assertEqual(g1[PARAM_FLAG_HUE_VS_SAT]["varint"], 2)
        self.assertEqual(g1[PARAM_FLAG_HUE_VS_LUM]["varint"], 2)
        self.assertEqual(g1[PARAM_FLAG_HUE_VS_LUM_B]["varint"], 2)
        self.assertEqual(g1[PARAM_FLAG_LUM_VS_SAT]["varint"], 4)
        self.assertEqual(g1[PARAM_FLAG_SAT_VS_SAT]["varint"], 4)
        self.assertEqual(g1[PARAM_FLAG_HSL_CURVES_ACTIVE]["varint"], 2)
        self.assertEqual(g2[PARAM_QUAL_MODE]["varint"], 0)
        self.assertAlmostEqual(g2[PARAM_QUAL_HUE_CENTER]["f32"], 0.54, places=4)
        self.assertAlmostEqual(g9[PARAM_KEY_OUTPUT_GAIN]["f32"], 0.72, places=4)

        # Check Key Input Invert explicit default (0) vs override (1)
        self.assertEqual(by_label["NC:KEY_DEF"]["groups"][9][PARAM_KEY_INPUT_INVERT]["varint"], 0)
        self.assertEqual(by_label["NC:KEY_OUT"]["groups"][9][PARAM_KEY_INPUT_INVERT]["varint"], 1)

        # Check ResolveFX attachment & canonical labels
        self.assertEqual(by_label["CST IN"]["ofx_plugin_id"], OFX_PLUGIN_CST)
        self.assertEqual(by_label["LOOK"]["ofx_plugin_id"], OFX_PLUGIN_FILM_LOOK)
        self.assertEqual(by_label["CST OUT"]["ofx_plugin_id"], OFX_PLUGIN_CST)
        self.assertEqual(by_label["GRAIN"]["ofx_plugin_id"], OFX_PLUGIN_FILM_GRAIN)

    def test_validator_rejects_each_of_six_crash_invariants(self) -> None:
        dag = _build_showcase_dag()
        valid_xml = compile_dag_to_drx(self.baseline_xml, dag).drx_xml
        validate_compiled_drx(valid_xml)

        base_pb = decode_clip_body(valid_xml)
        base_top = parse_fields(base_pb)

        # Invariant #1a: top_fields[4] != Graph.f12
        bad1 = _set_or_replace(list(base_top), _varint_field(4, 99999998))
        bad1_xml = replace_clip_body(valid_xml, serialize_fields(bad1))
        with self.assertRaisesRegex(DagValidationError, "Invariant #1"):
            validate_compiled_drx(bad1_xml)

        # Invariant #1b: dropping top_fields[3] from source .drx that carried 36B f3
        bad1b = [f for f in base_top if f.field_no != 3]
        bad1b_xml = replace_clip_body(valid_xml, serialize_fields(bad1b))
        with self.assertRaisesRegex(DagValidationError, "Invariant #1"):
            validate_compiled_drx(bad1b_xml, source_drx_xml=self.baseline_xml)

        # Invariant #2: break edge_id monotonicity (set edge_id = 1 < node_ids)
        gf = parse_fields(_get_first(base_top, 1).value)  # type: ignore[union-attr, arg-type]
        bad2_gf: list[RawField] = []
        mutated = False
        for f in gf:
            if f.field_no == 8 and not mutated and isinstance(f.value, bytes):
                ef = _set_or_replace(parse_fields(f.value), _varint_field(7, 1))
                bad2_gf.append(_msg_field(8, ef))
                mutated = True
            else:
                bad2_gf.append(f)
        bad2_top = _set_or_replace(list(base_top), _bytes_field(1, serialize_fields(bad2_gf)))
        with self.assertRaisesRegex(DagValidationError, "Invariant #2"):
            validate_compiled_drx(replace_clip_body(valid_xml, serialize_fields(bad2_top)))

        # Invariant #3: Graph field order broken (place f10 before f9)
        bad3_gf = list(gf)
        idx9 = next(i for i, f in enumerate(bad3_gf) if f.field_no == 9)
        idx10 = next(i for i, f in enumerate(bad3_gf) if f.field_no == 10)
        bad3_gf[idx9], bad3_gf[idx10] = bad3_gf[idx10], bad3_gf[idx9]
        bad3_top = _set_or_replace(list(base_top), _bytes_field(1, serialize_fields(bad3_gf)))
        with self.assertRaisesRegex(DagValidationError, "Invariant #3"):
            validate_compiled_drx(replace_clip_body(valid_xml, serialize_fields(bad3_top)))

        # Invariant #4: Node.f10 wraps metadata entry in field 3 instead of field 1
        bad4_gf: list[RawField] = []
        mutated = False
        for f in gf:
            if f.field_no == 7 and not mutated and isinstance(f.value, bytes):
                nf = parse_fields(f.value)
                bad_f10 = _msg_field(
                    10,
                    [_msg_field(3, [_varint_field(1, META_NODE_ENABLED), _msg_field(2, [_varint_field(2, 2)])])],
                )
                nf = _set_or_replace(nf, bad_f10)
                bad4_gf.append(_msg_field(7, nf))
                mutated = True
            else:
                bad4_gf.append(f)
        bad4_top = _set_or_replace(list(base_top), _bytes_field(1, serialize_fields(bad4_gf)))
        with self.assertRaisesRegex(DagValidationError, "Invariant #4"):
            validate_compiled_drx(replace_clip_body(valid_xml, serialize_fields(bad4_top)))

        # Invariant #5: Node.f9.f1.f6.f2 missing leading field=1, varint=1
        bad5_gf: list[RawField] = []
        mutated = False
        for f in gf:
            if f.field_no == 7 and not mutated and isinstance(f.value, bytes):
                nf = parse_fields(f.value)
                f9 = _get_first(nf, 9)
                if f9 and isinstance(f9.value, bytes) and len(f9.value) > 10:
                    f9_kids = parse_fields(f9.value)
                    new_f9_kids: list[RawField] = []
                    for g in f9_kids:
                        if g.field_no == 1 and not mutated and isinstance(g.value, bytes):
                            gm = parse_fields(g.value)
                            f6 = _get_first(gm, 6)
                            f2 = _get_first(parse_fields(f6.value), 2)  # type: ignore[union-attr, arg-type]
                            stripped = [k for k in parse_fields(f2.value) if k.field_no != 1]  # type: ignore[union-attr, arg-type]
                            new_f6 = _msg_field(6, [_msg_field(2, stripped)])
                            gm = _set_or_replace(gm, new_f6)
                            new_f9_kids.append(_msg_field(1, gm))
                            mutated = True
                        else:
                            new_f9_kids.append(g)
                    nf = _set_or_replace(nf, _msg_field(9, new_f9_kids))
                    bad5_gf.append(_msg_field(7, nf))
                    continue
            bad5_gf.append(f)
        self.assertTrue(mutated)
        bad5_top = _set_or_replace(list(base_top), _bytes_field(1, serialize_fields(bad5_gf)))
        with self.assertRaisesRegex(DagValidationError, "Invariant #5"):
            validate_compiled_drx(replace_clip_body(valid_xml, serialize_fields(bad5_top)))

        # Invariant #6: Compiler & spline encoder reject non-(3k+1) spline or missing (-1024,-1024) sentinel
        with self.assertRaises(DagValidationError):
            compile_dag_to_drx(
                self.baseline_xml,
                DagSpec(nodes=(DagNode("c", "C", spline_params={PARAM_LUM_VS_SAT: [(0.0, 0.5), (0.5, 0.5), (1.0, 0.5)]}),)),
            )
        with self.assertRaises(DagValidationError):
            compile_dag_to_drx(
                self.baseline_xml,
                DagSpec(
                    nodes=(
                        DagNode(
                            "c",
                            "C",
                            spline_params={
                                PARAM_CURVE_Y: build_cubic_bezier_spline(
                                    [(0.0, 0.0), (1023.0, 1023.0)],
                                    prepend_sentinel=False,
                                )
                            },
                        ),
                    )
                ),
            )

    def test_deterministic_2d_auto_layout_spacing_and_bypass_avoidance(self) -> None:
        dag = _build_showcase_dag()
        pos1 = compute_dag_layout(dag, origin_x=470, target_center_y=180)
        pos2 = compute_dag_layout(dag, origin_x=470, target_center_y=180)
        self.assertEqual(pos1, pos2)  # 100% deterministic

        # Pairwise separation >= MIN_SPACING_X (260) or >= MIN_SPACING_Y (220), all strictly positive
        items = list(pos1.items())
        for k, (x, y) in items:
            self.assertGreaterEqual(x, 80, f"Node {k} x={x} too small")
            self.assertGreaterEqual(y, 80, f"Node {k} y={y} too small")
        for i in range(len(items)):
            k1, (x1, y1) = items[i]
            for j in range(i + 1, len(items)):
                k2, (x2, y2) = items[j]
                self.assertTrue(
                    abs(x1 - x2) >= MIN_SPACING_X or abs(y1 - y2) >= MIN_SPACING_Y,
                    f"Collision between {k1} {(x1, y1)} and {k2} {(x2, y2)}",
                )

        # Every directed edge flows strictly left-to-right (x_src < x_dst)
        for e in dag.edges:
            self.assertLess(pos1[e.src][0], pos1[e.dst][0], f"Edge {e} is not left-to-right")

        # Bypass avoidance: TOP_LOOK must NOT sit directly on the horizontal PAR MIX -> LAYER MIX line
        self.assertEqual(pos1["par_mix"][1], pos1["layer_mix"][1])
        self.assertGreaterEqual(abs(pos1["top_look"][1] - pos1["par_mix"][1]), MIN_SPACING_Y)

        # Cycle and non-Corrector param validation
        with self.assertRaisesRegex(DagValidationError, "Cycle"):
            compute_dag_layout(
                DagSpec(
                    nodes=(DagNode("a", "A"), DagNode("b", "B")),
                    edges=(rgb_edge("a", "b"), rgb_edge("b", "a")),
                    input_targets=("a",),
                    output_source="b",
                )
            )
        with self.assertRaises(DagValidationError):
            compile_dag_to_drx(
                self.baseline_xml,
                DagSpec(nodes=(DagNode("p", "P", node_type=NODE_TYPE_PARALLEL_MIXER, float_params={PARAM_GAIN_R: 1.1}),)),
            )

    def test_user_node_preservation_merge_remerge_reset_and_bridge_bypass_parity(self) -> None:
        self.assertTrue(CDL_FIXTURE_DRX.is_file(), f"Missing fixture: {CDL_FIXTURE_DRX}")
        self.assertTrue(TWO_USER_FIXTURE_DRX.is_file(), f"Missing fixture: {TWO_USER_FIXTURE_DRX}")

        # 1. Preserve a 2-node manual user subgraph + internal edge through DAG merge -> re-merge -> reset
        two_user_xml = TWO_USER_FIXTURE_DRX.read_text(encoding="utf-8")
        two_user_xml = rename_node_in_drx(two_user_xml, 1, "USER_PRIMARY")
        two_user_xml = rename_node_in_drx(two_user_xml, 2, "USER_LOOK")
        pre_nodes = read_node_params(two_user_xml)
        max_user_x = max(n["x"] for n in pre_nodes)

        dag = _build_showcase_dag()
        merged = merge_dag_into_drx(two_user_xml, dag, preserve_user_nodes=True)
        self.assertEqual(merged.user_nodes_preserved, 2)
        self.assertEqual(merged.user_node_labels, ("USER_PRIMARY", "USER_LOOK"))
        self.assertEqual(merged.total_nodes, 12)
        # All DAG nodes placed strictly to the right of manual user nodes by >= MIN_SPACING_X
        for key, (px, _py) in merged.positions.items():
            self.assertGreaterEqual(px - max_user_x, MIN_SPACING_X, f"DAG node {key} overlaps user nodes")

        info = validate_compiled_drx(merged.drx_xml, check_layout_spacing=False)
        labels = [n["label"] for n in info["nodes"]]
        self.assertEqual(labels[:2], ["USER_PRIMARY", "USER_LOOK"])
        self.assertIn("CST IN", labels)
        self.assertIn("BASE", labels)
        self.assertIn("NC:PAR MIX", labels)
        self.assertIn("NC:LAYER MIX", labels)
        self.assertIn("CST OUT", labels)

        # Managed label detection parity
        self.assertFalse(is_managed_label("USER_PRIMARY"))
        self.assertFalse(is_managed_label("USER_LOOK"))
        self.assertTrue(is_managed_label("CST IN"))
        self.assertTrue(is_managed_label("NC:PAR MIX"))
        self.assertTrue(all(lbl in MANAGED_LABELS or lbl.startswith(MANAGED_DAG_PREFIX) for lbl in labels[2:]))

        # Re-merging a new smaller DAG replaces all prior Nodecraft DAG nodes cleanly without touching user nodes
        dag2 = DagSpec(
            nodes=(
                DagNode("base", "BASE", float_params={PARAM_TEMP: 250.0}),
                DagNode("par_a", "BRANCH_A"),
                DagNode("par_b", "BRANCH_B"),
                make_parallel_mixer_node("pmix", "PAR MIX"),
            ),
            edges=(
                rgb_edge("base", "par_a"),
                rgb_edge("base", "par_b"),
                rgb_edge("par_a", "pmix", dst_port=0),
                rgb_edge("par_b", "pmix", dst_port=1),
            ),
        )
        remerged = merge_dag_into_drx(merged.drx_xml, dag2, preserve_user_nodes=True)
        self.assertEqual(remerged.user_nodes_preserved, 2)
        self.assertEqual(remerged.total_nodes, 6)
        remerged_info = validate_compiled_drx(remerged.drx_xml, check_layout_spacing=False)
        self.assertEqual(
            [n["label"] for n in remerged_info["nodes"]],
            ["USER_PRIMARY", "USER_LOOK", "BASE", "NC:BRANCH_A", "NC:BRANCH_B", "NC:PAR MIX"],
        )

        # Reset Nodecraft removes ALL classic + NC:* DAG nodes and preserves BOTH user nodes + their internal edge
        reset_xml, reset_summary = reset_nodecraft_nodes(merged.drx_xml)
        self.assertEqual(reset_summary["user_nodes_preserved"], 2)
        self.assertEqual(reset_summary["nodecraft_nodes"], [])
        self.assertEqual(reset_summary["total_nodes"], 2)
        self.assertEqual(reset_summary["edges_count"], 1)
        reset_info = validate_compiled_drx(reset_xml, check_layout_spacing=False)
        self.assertEqual([n["label"] for n in reset_info["nodes"]], ["USER_PRIMARY", "USER_LOOK"])
        self.assertEqual(len(reset_info["edges"]), 1)

        # 2. ResolveBridge.apply_dag + set_nodecraft_bypass(exclude_labels=CST_LABELS) + reset_nodecraft parity
        user_cdl_xml = rename_node_in_drx(CDL_FIXTURE_DRX.read_text(encoding="utf-8"), 1, "USER_MANUAL")
        album = _MockAlbum(user_cdl_xml)
        graph = _MockGraph(album)
        proj = _MockProject(_MockTimeline(_MockItem(graph)), _MockGallery(album))
        bridge = ResolveBridge(
            resolve_provider=lambda: _MockResolve(proj),
            grab_settle_s=0.0,
            grab_retry_s=0.0,
            apply_settle_s=0.0,
        )

        snap = bridge.apply_dag(dag, preserve_user_nodes=True)
        self.assertIsNotNone(bridge.last_compiled_dag)
        self.assertEqual(snap.user_labels, ["USER_MANUAL"])
        self.assertEqual(len(snap.managed_labels), 10)
        self.assertIn("CST IN", snap.managed_labels)
        self.assertIn("CST OUT", snap.managed_labels)
        self.assertIn("NC:PAR MIX", snap.managed_labels)
        self.assertIn("NC:LAYER MIX", snap.managed_labels)

        # Bypass excluding CST_LABELS must skip USER_MANUAL, CST IN, and CST OUT, and disable all 8 creative DAG nodes
        _snap2, affected = bridge.set_nodecraft_bypass(True, exclude_labels=CST_LABELS)
        self.assertNotIn("USER_MANUAL", affected)
        self.assertNotIn("CST IN", affected)
        self.assertNotIn("CST OUT", affected)
        self.assertEqual(len(affected), 8)
        self.assertIn("BASE", affected)
        self.assertIn("NC:PAR MIX", affected)
        self.assertIn("NC:LAYER MIX", affected)
        self.assertIn("NC:CURVES", affected)

        # Bridge reset_nodecraft restores USER_MANUAL only with its original CDL saturation intact
        reset_snap = bridge.reset_nodecraft()
        self.assertEqual(len(reset_snap.nodes), 1)
        self.assertEqual(reset_snap.user_labels, ["USER_MANUAL"])
        self.assertEqual(reset_snap.managed_labels, [])
        restored_params = read_node_params(album._drx_text)
        self.assertAlmostEqual(restored_params[0]["float_params"][PARAM_SATURATION], 1.15, places=3)

    def test_edge_cases_multibranch_fanout_wide_layout_and_label_modes(self) -> None:
        # 1. Multi-branch DAG input_targets fanning out from a preserved USER_MANUAL node
        user_xml = rename_node_in_drx(self.baseline_xml, 1, "USER_MANUAL")
        par_direct = DagSpec(
            nodes=(
                DagNode("br_a", "", managed=True),  # empty label -> NC:BR_A
                DagNode("br_b", "NC:ALREADY_PREFIXED", managed=True),
                DagNode("br_c", "RAW_UNMANAGED", managed=False),
                make_parallel_mixer_node("pmix", "PAR MIX"),
            ),
            edges=(
                rgb_edge("br_a", "pmix", dst_port=0),
                rgb_edge("br_b", "pmix", dst_port=1),
                rgb_edge("br_c", "pmix", dst_port=2),
            ),
            input_targets=("br_a", "br_b", "br_c"),
            output_source="pmix",
        )
        merged = merge_dag_into_drx(user_xml, par_direct, preserve_user_nodes=True)
        info = validate_compiled_drx(merged.drx_xml, check_layout_spacing=False)
        self.assertEqual(merged.resolved_labels["br_a"], "NC:BR_A")
        self.assertEqual(merged.resolved_labels["br_b"], "NC:ALREADY_PREFIXED")
        self.assertEqual(merged.resolved_labels["br_c"], "RAW_UNMANAGED")

        # USER_MANUAL fans out to all 3 parallel DAG input heads (3 connecting edges + 3 mixer edges = 6 edges)
        self.assertEqual(len(info["edges"]), 6)
        self.assertEqual(len(info["in_links"]), 1)

        # 2. Wide 5-branch parallel column stays strictly positive (y >= 80) with dy >= 220
        wide_nodes = [DagNode("root", "BASE")]
        wide_edges = []
        for i in range(5):
            k = f"b{i}"
            wide_nodes.append(DagNode(k, f"B{i}"))
            wide_edges.append(rgb_edge("root", k))
            wide_edges.append(rgb_edge(k, "mix", dst_port=i))
        wide_nodes.append(make_parallel_mixer_node("mix", "PAR MIX"))
        wide_dag = DagSpec(nodes=tuple(wide_nodes), edges=tuple(wide_edges))
        wide_pos = compute_dag_layout(wide_dag, target_center_y=180)
        branch_ys = sorted(wide_pos[f"b{i}"][1] for i in range(5))
        self.assertGreaterEqual(branch_ys[0], 80)
        for a, b in zip(branch_ys, branch_ys[1:]):
            self.assertGreaterEqual(b - a, MIN_SPACING_Y)
        self.assertGreaterEqual(wide_pos["b0"][0] - wide_pos["root"][0], MIN_SPACING_X)
        self.assertGreaterEqual(wide_pos["mix"][0] - wide_pos["b0"][0], MIN_SPACING_X)

        # 3. Ambiguous multi-sink DAG without explicit output_source is rejected
        with self.assertRaisesRegex(DagValidationError, "Ambiguous DAG output sink"):
            compile_dag_to_drx(
                self.baseline_xml,
                DagSpec(
                    nodes=(DagNode("r", "BASE"), DagNode("s1", "S1"), DagNode("s2", "S2")),
                    edges=(rgb_edge("r", "s1"), rgb_edge("r", "s2")),
                ),
            )

    def test_variable_length_top_f3_and_graph_f3_validation(self) -> None:
        dag = DagSpec(
            nodes=(
                DagNode("base", "BASE", float_params={PARAM_TEMP: 120.0}),
                DagNode("par_a", "PAR_A"),
                DagNode("par_b", "PAR_B"),
                make_parallel_mixer_node("pmix", "PAR MIX"),
            ),
            edges=(
                rgb_edge("base", "par_a"),
                rgb_edge("base", "par_b"),
                rgb_edge("par_a", "pmix", dst_port=0),
                rgb_edge("par_b", "pmix", dst_port=1),
            ),
        )

        # 1. Real 35-byte top_fields[3] Resolve fixture (varint f12 < 2^35) merges & validates cleanly
        if RT_35B_FIXTURE_DRX.is_file():
            rt_xml = RT_35B_FIXTURE_DRX.read_text(encoding="utf-8")
            rt_top = {f.field_no: f for f in parse_fields(decode_clip_body(rt_xml))}
            self.assertEqual(len(rt_top[3].value), 35)  # type: ignore[arg-type]
            merged_rt = merge_dag_into_drx(rt_xml, dag, preserve_user_nodes=True)
            validate_compiled_drx(merged_rt.drx_xml, source_drx_xml=rt_xml, check_layout_spacing=False)

        # 2. Synthetic 35-byte top_fields[3] and non-34-byte Graph.f3 derived from baseline_xml
        base_top = parse_fields(decode_clip_body(self.baseline_xml))
        f3_fields = _set_or_replace(
            parse_fields(_get_first(base_top, 3).value),  # type: ignore[union-attr, arg-type]
            _varint_field(12, 4387589123),
        )
        f3_35b = serialize_fields(f3_fields)
        self.assertEqual(len(f3_35b), 35)

        gf_fields = parse_fields(_get_first(base_top, 1).value)  # type: ignore[union-attr, arg-type]
        gf3_var = serialize_fields(
            [*parse_fields(_get_first(gf_fields, 3).value), _varint_field(99, 1)]  # type: ignore[union-attr, arg-type]
        )
        self.assertNotEqual(len(gf3_var), 34)
        mod_gf = _set_or_replace(gf_fields, _bytes_field(3, gf3_var))
        mod_top = _set_or_replace(base_top, _bytes_field(3, f3_35b))
        mod_top = _set_or_replace(mod_top, _bytes_field(1, serialize_fields(mod_gf)))
        var_source_xml = replace_clip_body(self.baseline_xml, serialize_fields(mod_top))

        merged_var = merge_dag_into_drx(var_source_xml, dag, preserve_user_nodes=True)
        validate_compiled_drx(merged_var.drx_xml, source_drx_xml=var_source_xml, check_layout_spacing=False)

        # 3. Empty top_fields[3], empty Graph.f3, or mutated top_fields[3]/Graph.f3 vs source must still fail
        compiled_top = parse_fields(decode_clip_body(merged_var.drx_xml))
        empty_f3_top = _set_or_replace(compiled_top, _bytes_field(3, b""))
        with self.assertRaisesRegex(DagValidationError, "Invariant #1"):
            validate_compiled_drx(replace_clip_body(merged_var.drx_xml, serialize_fields(empty_f3_top)))

        altered_f3_top = _set_or_replace(compiled_top, _bytes_field(3, f3_35b[:-1] + b"\x01"))
        with self.assertRaisesRegex(DagValidationError, "Invariant #1"):
            validate_compiled_drx(
                replace_clip_body(merged_var.drx_xml, serialize_fields(altered_f3_top)),
                source_drx_xml=var_source_xml,
            )

        compiled_gf = parse_fields(_get_first(compiled_top, 1).value)  # type: ignore[union-attr, arg-type]
        empty_gf3 = _set_or_replace(compiled_gf, _bytes_field(3, b""))
        bad_gf_top = _set_or_replace(compiled_top, _bytes_field(1, serialize_fields(empty_gf3)))
        with self.assertRaisesRegex(DagValidationError, "Invariant #3"):
            validate_compiled_drx(replace_clip_body(merged_var.drx_xml, serialize_fields(bad_gf_top)))

        altered_gf3 = _set_or_replace(compiled_gf, _bytes_field(3, gf3_var + b"\x08\x01"))
        bad_gf2_top = _set_or_replace(compiled_top, _bytes_field(1, serialize_fields(altered_gf3)))
        with self.assertRaisesRegex(DagValidationError, "Invariant #3"):
            validate_compiled_drx(
                replace_clip_body(merged_var.drx_xml, serialize_fields(bad_gf2_top)),
                source_drx_xml=var_source_xml,
            )


if __name__ == "__main__":
    unittest.main()

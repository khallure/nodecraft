"""Unit tests for Fase 3: Multi-Scale Reference DNA, Adaptive DAG Matcher, Live 2-Pass Refine & UI."""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

import _bootstrap  # noqa: F401
from nodecraft.engine.dag_compiler import (
    MIN_SPACING_X,
    MIN_SPACING_Y,
    PARAM_CURVE_Y,
    PARAM_KEY_INPUT_INVERT,
    PARAM_KEY_OUTPUT_GAIN,
    PARAM_LUM_VS_SAT,
    PARAM_RGB_MIXER_WEIGHT_B,
    PARAM_RGB_MIXER_WEIGHT_G,
    PARAM_RGB_MIXER_WEIGHT_R,
    PIPE_KEY,
    merge_dag_into_drx,
    validate_compiled_drx,
)
from nodecraft.engine.dag_matcher import (
    DagMatchResult,
    compute_damped_residual_match,
    oklab_ab_to_rgb_balance,
    refine_dag_match_live,
    rescale_dag_match,
    synthesize_dag_match,
)
from nodecraft.engine.drx_engine import (
    NODE_TYPE_LAYER_MIXER,
    NODE_TYPE_PARALLEL_MIXER,
    PARAM_RGB_MIXER_MODE,
    read_node_params,
    rename_node_in_drx,
)
from nodecraft.engine.matcher import MatchResult
from nodecraft.engine.presets import PresetStore
from nodecraft.engine.reference_dna import (
    TONAL_QUANTILE_PCTS,
    compute_dna_distance,
    extract_reference_dna,
)
from nodecraft.engine.resolve_bridge import CST_LABELS, ResolveBridge
from nodecraft.engine.state import ColorManagementState
from test_matcher_palette import (
    _make_golden_hour_ref,
    _make_high_contrast_bw_ref,
    _make_neutral_scene,
    _make_teal_orange_ref,
    _make_vignetted_ref,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
BASELINE_V13_DRX = REPO_ROOT / "lab" / "exports" / "v13_schemas" / "00_v13_baseline.drx"
REFS_DIR = REPO_ROOT / "GRADING TEST" / "REFS"


def _make_split_tone_pastel_ref(w: int = 160, h: int = 90) -> np.ndarray:
    """Synthetic high-sheen pastel rose highlights + cool olive shadows + lifted blacks."""
    base = _make_neutral_scene(w, h)
    luma = 0.2126 * base[..., 0] + 0.7152 * base[..., 1] + 0.0722 * base[..., 2]
    ref = np.empty_like(base)
    # Soft pastel desaturation + rose highlights + cool-olive shadows + lifted toe
    soft = 0.45 * base + 0.55 * luma[..., None]
    hi_w = np.clip((luma - 0.55) / 0.35, 0.0, 1.0)
    sh_w = np.clip((0.42 - luma) / 0.35, 0.0, 1.0)
    ref[..., 0] = np.clip(soft[..., 0] * 0.88 + 0.09 + 0.10 * hi_w - 0.05 * sh_w, 0.08, 0.96)
    ref[..., 1] = np.clip(soft[..., 1] * 0.86 + 0.08 + 0.02 * hi_w + 0.03 * sh_w, 0.08, 0.94)
    ref[..., 2] = np.clip(soft[..., 2] * 0.85 + 0.09 + 0.08 * hi_w - 0.02 * sh_w, 0.08, 0.95)
    return ref


def _make_cyan_meadow_split_ref(w: int = 160, h: int = 90) -> np.ndarray:
    """Synthetic cyan-highlight / warm-olive-mid / cool-deep-shadow filmic split-tone reference."""
    base = _make_neutral_scene(w, h)
    yy, xx = np.mgrid[0:h, 0:w]
    grad = 0.04 + 0.90 * (xx / max(1.0, w - 1.0))
    ref = base.copy()
    # Full dynamic-range tonal ramp with deep shadows (<0.33) and bright highlights (>0.68)
    ref[..., 0] = 0.55 * base[..., 0] + 0.45 * grad
    ref[..., 1] = 0.55 * base[..., 1] + 0.45 * grad
    ref[..., 2] = 0.55 * base[..., 2] + 0.45 * grad
    luma = 0.2126 * ref[..., 0] + 0.7152 * ref[..., 1] + 0.0722 * ref[..., 2]
    sh_w = np.clip((0.36 - luma) / 0.30, 0.0, 1.0)
    mid_w = np.exp(-(((luma - 0.50) / 0.20) ** 2))
    hi_w = np.clip((luma - 0.64) / 0.28, 0.0, 1.0)
    # Deep warm-amber shadows, olive-warm midtones, cool cyan sky highlights
    ref[..., 0] = np.clip(ref[..., 0] + 0.12 * sh_w + 0.06 * mid_w - 0.16 * hi_w, 0.02, 0.96)
    ref[..., 1] = np.clip(ref[..., 1] + 0.03 * sh_w + 0.08 * mid_w + 0.05 * hi_w, 0.02, 0.96)
    ref[..., 2] = np.clip(ref[..., 2] - 0.08 * sh_w - 0.10 * mid_w + 0.18 * hi_w, 0.02, 0.98)
    return ref


def _arr_to_pil(arr: np.ndarray) -> Image.Image:
    return Image.fromarray(np.clip(np.round(arr * 255.0), 0, 255).astype(np.uint8), mode="RGB")


class _LiveRefineMockAlbum:
    def __init__(self, drx_text: str) -> None:
        self._drx_text = drx_text

    def ExportStills(self, _stills: list[Any], folder: str, prefix: str, fmt: str) -> bool:
        out = Path(folder) / f"{prefix}.0000.{fmt}"
        out.write_text(self._drx_text, encoding="utf-8")
        return True

    def DeleteStills(self, _stills: list[Any]) -> bool:
        return True


class _LiveRefineMockGallery:
    def __init__(self, album: _LiveRefineMockAlbum) -> None:
        self._album = album

    def GetCurrentStillAlbum(self) -> _LiveRefineMockAlbum:
        return self._album


class _LiveRefineMockGraph:
    def __init__(self, album: _LiveRefineMockAlbum, on_apply: Any) -> None:
        self.album = album
        self._on_apply = on_apply
        self.apply_count = 0
        self.applied_xmls: list[str] = []
        self.enabled_calls: list[tuple[int, str, bool]] = []
        self.labels: list[str] = []
        self._sync(album._drx_text)

    def _sync(self, xml: str) -> None:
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
        assert p.is_absolute()
        xml = p.read_text(encoding="utf-8")
        validate_compiled_drx(xml, check_layout_spacing=False)
        self.apply_count += 1
        self.applied_xmls.append(xml)
        self.album._drx_text = xml
        self._sync(xml)
        self._on_apply(self.apply_count, xml)
        return True


class _LiveRefineMockItem:
    def __init__(self, graph: _LiveRefineMockGraph) -> None:
        self._graph = graph

    def GetName(self) -> str:
        return "portrait_vlog.mov"

    def GetNodeGraph(self) -> _LiveRefineMockGraph:
        return self._graph


class _LiveRefineMockTimeline:
    def __init__(self, item: _LiveRefineMockItem) -> None:
        self._item = item

    def GetName(self) -> str:
        return "Lab_Timeline"

    def GetCurrentVideoItem(self) -> _LiveRefineMockItem:
        return self._item

    def GrabStill(self) -> object:
        return object()


class _LiveRefineMockProject:
    def __init__(
        self,
        tl: _LiveRefineMockTimeline,
        gallery: _LiveRefineMockGallery,
        frame_fn: Any,
    ) -> None:
        self._tl = tl
        self._gallery = gallery
        self._frame_fn = frame_fn

    def GetName(self) -> str:
        return "Nodecraft_Lab_Test"

    def GetCurrentTimeline(self) -> _LiveRefineMockTimeline:
        return self._tl

    def GetGallery(self) -> _LiveRefineMockGallery:
        return self._gallery

    def ExportCurrentFrameAsStill(self, file_path: str) -> bool:
        img = self._frame_fn()
        img.save(file_path, format="JPEG", quality=94)
        return True


class _LiveRefineMockPM:
    def __init__(self, proj: _LiveRefineMockProject) -> None:
        self._proj = proj

    def GetCurrentProject(self) -> _LiveRefineMockProject:
        return self._proj


class _LiveRefineMockResolve:
    def __init__(self, proj: _LiveRefineMockProject) -> None:
        self._pm = _LiveRefineMockPM(proj)

    def GetProjectManager(self) -> _LiveRefineMockPM:
        return self._pm


def _build_mock_live_bridge(
    baseline_xml: str,
    frames_by_apply_count: dict[int, Image.Image],
) -> tuple[ResolveBridge, _LiveRefineMockGraph]:
    state = {"apply_n": 0}

    def _on_apply(count: int, _xml: str) -> None:
        state["apply_n"] = count

    def _frame_fn() -> Image.Image:
        n = state["apply_n"]
        if n in frames_by_apply_count:
            return frames_by_apply_count[n]
        return frames_by_apply_count[max(k for k in frames_by_apply_count if k <= n)]

    album = _LiveRefineMockAlbum(baseline_xml)
    graph = _LiveRefineMockGraph(album, _on_apply)
    proj = _LiveRefineMockProject(
        _LiveRefineMockTimeline(_LiveRefineMockItem(graph)),
        _LiveRefineMockGallery(album),
        _frame_fn,
    )
    bridge = ResolveBridge(
        resolve_provider=lambda: _LiveRefineMockResolve(proj),
        grab_settle_s=0.0,
        grab_retry_s=0.0,
        apply_settle_s=0.0,
    )
    return bridge, graph


class ReferenceDnaAndDagMatcherTests(unittest.TestCase):
    def setUp(self) -> None:
        self.assertTrue(BASELINE_V13_DRX.is_file(), f"Missing baseline fixture: {BASELINE_V13_DRX}")
        self.baseline_xml = BASELINE_V13_DRX.read_text(encoding="utf-8")

    def test_reference_dna_extraction_and_distance_properties(self) -> None:
        src = _make_neutral_scene()
        split_ref = _make_cyan_meadow_split_ref()
        bw_ref = _make_high_contrast_bw_ref()

        src_dna = extract_reference_dna(src)
        src_dna_2 = extract_reference_dna(src)
        split_dna = extract_reference_dna(split_ref)
        bw_dna = extract_reference_dna(bw_ref)

        # 100% deterministic
        self.assertEqual(src_dna.to_dict(), src_dna_2.to_dict())

        # 16-point monotonic OkLab L and sRGB Y profiles
        self.assertEqual(len(src_dna.tone.quantiles_pct), 16)
        self.assertEqual(src_dna.tone.quantiles_pct, TONAL_QUANTILE_PCTS)
        self.assertEqual(len(src_dna.tone.oklab_L_profile), 16)
        self.assertEqual(len(src_dna.tone.srgb_Y_profile), 16)
        self.assertEqual(list(src_dna.tone.oklab_L_profile), sorted(src_dna.tone.oklab_L_profile))
        self.assertEqual(list(src_dna.tone.srgb_Y_profile), sorted(src_dna.tone.srgb_Y_profile))

        # 12 hue sectors, 5 Lum vs Sat bins, 7 Color Slice bands
        self.assertEqual(len(src_dna.hue_sectors), 12)
        self.assertEqual(len(src_dna.luma_sat_bins), 5)
        self.assertEqual(len(src_dna.color_slice_bands), 7)

        # Split-tone separation clearly higher on split-tone ref than neutral source
        self.assertGreater(split_dna.split_tone_separation, src_dna.split_tone_separation)
        self.assertGreater(src_dna.skin_coverage_pct, 10.0)

        # Monochrome detection & RGB weights summing to 1.0
        self.assertFalse(src_dna.is_monochrome)
        self.assertTrue(bw_dna.is_monochrome)
        self.assertAlmostEqual(sum(bw_dna.mono_rgb_weights), 1.0, places=3)

        # Distance invariants
        d_zero = compute_dna_distance(src_dna, src_dna)
        self.assertEqual(d_zero.total_score, 0.0)
        self.assertEqual(d_zero.tone_err, 0.0)
        self.assertEqual(d_zero.wb_split_err, 0.0)
        self.assertEqual(d_zero.chroma_err, 0.0)
        self.assertEqual(d_zero.hue_err, 0.0)

        d_split = compute_dna_distance(src_dna, split_dna)
        self.assertGreater(d_split.total_score, 0.04)
        self.assertGreater(d_split.wb_split_err, 0.02)

        d_bw = compute_dna_distance(src_dna, bw_dna)
        self.assertEqual(d_bw.hue_err, 0.0)
        self.assertGreater(d_bw.chroma_err, 0.05)

        # OkLab -> RGB wheel Jacobian signs (warm +b raises R & lowers B; magenta +a raises R & lowers G)
        wr, wg, wb = oklab_ab_to_rgb_balance(0.0, 0.05)
        self.assertGreater(wr, 0.0)
        self.assertLess(wb, 0.0)
        mr, mg, mb = oklab_ab_to_rgb_balance(0.05, 0.0)
        self.assertGreater(mr, 0.0)
        self.assertLess(mg, 0.0)

    def test_adaptive_topology_synthesis_archetypes_and_strength(self) -> None:
        src = _make_neutral_scene()
        cm_rec = ColorManagementState(input_profile="rec709", output_cst_enabled=False)
        cm_log = ColorManagementState(input_profile="panasonic_vlog", output_cst_enabled=True)

        # 1. Identical source == reference -> minimal BASE only (zero bloat!)
        same = synthesize_dag_match(src, src, base_color_management=cm_rec)
        self.assertEqual(same.diagnostics.planned_nodes, ("BASE",))
        self.assertEqual(same.diagnostics.active_modules, ())
        comp_same = merge_dag_into_drx(self.baseline_xml, same.dag, preserve_user_nodes=True)
        validate_compiled_drx(comp_same.drx_xml, source_drx_xml=self.baseline_xml, check_layout_spacing=False)

        # 2. Monochrome target -> BASE -> NC:CURVES -> BW with RGB Mixer weights, NO split/skin/color
        bw_res = synthesize_dag_match(
            src,
            _make_high_contrast_bw_ref(),
            base_color_management=cm_rec,
            include_adaptive_fx=False,
        )
        self.assertEqual(bw_res.diagnostics.planned_nodes, ("BASE", "NC:CURVES", "BW"))
        self.assertTrue(bw_res.plan.is_monochrome)
        self.assertFalse(bw_res.plan.use_split_tone_parallel)
        self.assertFalse(bw_res.plan.use_skin_key_branch)
        comp_bw = merge_dag_into_drx(self.baseline_xml, bw_res.dag, preserve_user_nodes=False)
        info_bw = validate_compiled_drx(comp_bw.drx_xml, source_drx_xml=self.baseline_xml)
        by_lbl_bw = {n["label"]: n for n in info_bw["nodes"]}
        self.assertEqual(by_lbl_bw["BW"]["groups"][1][PARAM_RGB_MIXER_MODE]["varint"], 4)
        self.assertIn(PARAM_RGB_MIXER_WEIGHT_R, by_lbl_bw["BW"]["groups"][1])
        self.assertIn(PARAM_RGB_MIXER_WEIGHT_G, by_lbl_bw["BW"]["groups"][1])
        self.assertIn(PARAM_RGB_MIXER_WEIGHT_B, by_lbl_bw["BW"]["groups"][1])
        self.assertIn(PARAM_CURVE_Y, by_lbl_bw["NC:CURVES"]["groups"][1])

        # 3. Split-tone cyan-meadow + LOG camera -> CST IN, Parallel Mixer, Skin Blue-Key (Inside=0), CST OUT
        split_res = synthesize_dag_match(
            src,
            _make_cyan_meadow_split_ref(),
            base_color_management=cm_log,
            strength=0.80,
            skin_protect=0.70,
        )
        self.assertEqual(split_res.diagnostics.planned_nodes[0], "CST IN")
        self.assertIn("CST OUT", split_res.diagnostics.planned_nodes)
        self.assertTrue(split_res.plan.use_split_tone_parallel)
        self.assertTrue(split_res.plan.use_skin_key_branch)

        comp_split = merge_dag_into_drx(self.baseline_xml, split_res.dag, preserve_user_nodes=False)
        info_split = validate_compiled_drx(comp_split.drx_xml, source_drx_xml=self.baseline_xml)
        node_types = {n["node_type"] for n in info_split["nodes"]}
        self.assertIn(NODE_TYPE_PARALLEL_MIXER, node_types)
        key_edges = [e for e in info_split["edges"] if e["src_pipe"] == PIPE_KEY and e["dst_pipe"] == PIPE_KEY]
        self.assertEqual(len(key_edges), 1)
        by_lbl = {n["label"]: n for n in info_split["nodes"]}
        # Explicit 204472347 = 0 (Inside mask) on NC:SKIN_GUARD
        self.assertEqual(by_lbl["NC:SKIN_GUARD"]["groups"][9][PARAM_KEY_INPUT_INVERT]["varint"], 0)
        self.assertGreater(by_lbl["NC:SKIN_GUARD"]["groups"][9][PARAM_KEY_OUTPUT_GAIN]["f32"], 0.1)

        # 4. Strength scaling: 0.0 -> neutral backbone; 0.35 -> smaller deviations than 0.85
        zero_res = rescale_dag_match(split_res, 0.0)
        self.assertEqual(zero_res.diagnostics.planned_nodes, ("CST IN", "BASE", "CST OUT"))
        self.assertEqual(zero_res.plan.exposure_ev, 0.0)
        self.assertEqual(zero_res.plan.temp, 0.0)

        low_res = rescale_dag_match(split_res, 0.35)
        high_res = rescale_dag_match(split_res, 0.85)
        self.assertLess(low_res.plan.skin_key_gain, high_res.plan.skin_key_gain)

        # 5. Minimal topology mode suppresses Parallel/Layer/Skin Key branches cleanly
        min_res = synthesize_dag_match(
            src,
            _make_cyan_meadow_split_ref(),
            base_color_management=cm_rec,
            topology_mode="minimal",
        )
        self.assertFalse(min_res.plan.use_split_tone_parallel)
        self.assertFalse(min_res.plan.use_contrast_layer)
        self.assertFalse(min_res.plan.use_skin_key_branch)

    def test_five_benchmark_references_compile_validate_and_stay_fast(self) -> None:
        src = _make_neutral_scene()
        cm = ColorManagementState(input_profile="rec709", output_cst_enabled=False)

        # Always benchmark 5 distinct synthetic archetypes (portable on CI without gitignored REFS)
        synth_cases: list[tuple[str, Any]] = [
            ("golden", _make_golden_hour_ref()),
            ("teal_orange", _make_teal_orange_ref()),
            ("pastel_sheen", _make_split_tone_pastel_ref()),
            ("cyan_meadow", _make_cyan_meadow_split_ref()),
            ("bw_contrast", _make_high_contrast_bw_ref()),
        ]
        synth_topologies: set[tuple[str, ...]] = set()
        for name, ref_arr in synth_cases:
            t0 = time.perf_counter()
            res = synthesize_dag_match(src, ref_arr, base_color_management=cm, strength=0.75, skin_protect=0.65)
            compiled = merge_dag_into_drx(self.baseline_xml, res.dag, preserve_user_nodes=False)
            validate_compiled_drx(
                compiled.drx_xml,
                source_drx_xml=self.baseline_xml,
                min_dx=MIN_SPACING_X,
                min_dy=MIN_SPACING_Y,
                check_layout_spacing=True,
            )
            dt = time.perf_counter() - t0
            self.assertLess(dt, 1.0, f"Synthetic ref {name} exceeded 1.0s budget: {dt:.3f}s")
            synth_topologies.add(res.diagnostics.planned_nodes)
        self.assertGreaterEqual(len(synth_topologies), 3)

        # Also benchmark all 5 real stills in GRADING TEST/REFS/ when present locally
        real_refs = sorted(REFS_DIR.glob("ref_*.jpg")) if REFS_DIR.is_dir() else []
        if len(real_refs) == 5:
            real_topologies: set[tuple[str, ...]] = set()
            real_tags: set[str] = set()
            for ref_path in real_refs:
                with self.subTest(ref=ref_path.name):
                    t0 = time.perf_counter()
                    res = synthesize_dag_match(
                        src,
                        ref_path,
                        base_color_management=cm,
                        strength=0.75,
                        skin_protect=0.65,
                        include_adaptive_fx=True,
                    )
                    compiled = merge_dag_into_drx(self.baseline_xml, res.dag, preserve_user_nodes=False)
                    info = validate_compiled_drx(
                        compiled.drx_xml,
                        source_drx_xml=self.baseline_xml,
                        min_dx=MIN_SPACING_X,
                        min_dy=MIN_SPACING_Y,
                        check_layout_spacing=True,
                    )
                    dt = time.perf_counter() - t0
                    self.assertLess(dt, 1.0, f"{ref_path.name} exceeded 1.0s: {dt:.3f}s")
                    self.assertGreaterEqual(len(info["nodes"]), 2)
                    real_topologies.add(res.diagnostics.planned_nodes)
                    real_tags.add(res.diagnostics.topology_tag)
            # Confirm distinct adaptive topologies across the 5 real benchmark stills
            self.assertGreaterEqual(len(real_topologies), 4)
            self.assertGreaterEqual(len(real_tags), 3)

    def test_live_two_pass_closed_loop_convergence_and_safety_guard(self) -> None:
        src_arr = _make_neutral_scene()
        ref_arr = _make_golden_hour_ref()
        src_pil = _arr_to_pil(src_arr)
        ref_pil = _arr_to_pil(ref_arr)

        # User-node baseline `.drx`
        user_xml = rename_node_in_drx(self.baseline_xml, 1, "USER_MANUAL")

        # Simulated Pass 1 (60% of the way to ref) and Pass 2 (88% of the way to ref)
        pass1_pil = _arr_to_pil(0.40 * src_arr + 0.60 * ref_arr)
        pass2_good_pil = _arr_to_pil(0.12 * src_arr + 0.88 * ref_arr)
        pass2_bad_pil = _arr_to_pil(np.clip(src_arr * 0.45, 0.0, 1.0))  # Severe overshoot regression

        # --- Case A: Clean 2-Pass Convergence (kept_pass == 2) ---
        bridge_ok, graph_ok = _build_mock_live_bridge(
            user_xml,
            {0: src_pil, 1: pass1_pil, 2: pass2_good_pil},
        )
        res_ok = refine_dag_match_live(
            bridge_ok,
            ref_pil,
            source_image=src_pil,
            strength=0.80,
            skin_protect=0.60,
            damping=0.55,
            preserve_user_nodes=True,
            capture_settle_s=0.0,
        )
        self.assertEqual(res_ok.kept_pass, 2)
        self.assertEqual(graph_ok.apply_count, 2)
        self.assertLess(res_ok.pass1_distance.total_score, res_ok.initial_distance.total_score)
        self.assertLess(res_ok.pass2_distance.total_score, res_ok.pass1_distance.total_score)
        self.assertEqual(res_ok.snapshot.user_labels, ["USER_MANUAL"])
        self.assertIn("kept Pass 2", res_ok.summary_text())

        # Verify residual solver actually moved parameters smoothly without NaN or clipping violation
        p1_dna = extract_reference_dna(pass1_pil)
        ref_dna = extract_reference_dna(ref_pil)
        p1_match = synthesize_dag_match(src_pil, ref_pil, strength=0.80, skin_protect=0.60)
        p2_match = compute_damped_residual_match(p1_match, p1_dna, ref_dna, damping=0.55)
        self.assertGreater(p2_match.plan.temp, p1_match.plan.temp)

        # --- Case B: Regression Safety Guard (Pass 2 worse -> auto-reverts to Pass 1) ---
        bridge_guard, graph_guard = _build_mock_live_bridge(
            user_xml,
            {0: src_pil, 1: pass1_pil, 2: pass2_bad_pil, 3: pass1_pil},
        )
        res_guard = refine_dag_match_live(
            bridge_guard,
            ref_pil,
            source_image=src_pil,
            strength=0.80,
            skin_protect=0.60,
            damping=0.55,
            preserve_user_nodes=True,
            capture_settle_s=0.0,
        )
        self.assertEqual(res_guard.kept_pass, 1)
        self.assertEqual(graph_guard.apply_count, 3)  # Pass 1 + Pass 2 + Revert to Pass 1
        self.assertGreater(res_guard.pass2_distance.total_score, res_guard.pass1_distance.total_score)
        self.assertEqual(res_guard.final_distance, res_guard.pass1_distance)
        self.assertIn("kept Pass 1", res_guard.summary_text())
        self.assertEqual(res_guard.snapshot.user_labels, ["USER_MANUAL"])

        # --- Case C: Auto source capture with LOG camera preserves CST IN / CST OUT ---
        cm_log = ColorManagementState(input_profile="panasonic_vlog", output_cst_enabled=True)
        bridge_log, graph_log = _build_mock_live_bridge(
            user_xml,
            {0: src_pil, 1: src_pil, 2: pass1_pil, 3: pass2_good_pil},
        )
        res_log = refine_dag_match_live(
            bridge_log,
            ref_pil,
            source_image=None,
            base_color_management=cm_log,
            strength=0.75,
            capture_settle_s=0.0,
        )
        self.assertIn("CST IN", res_log.snapshot.managed_labels)
        self.assertIn("CST OUT", res_log.snapshot.managed_labels)
        self.assertEqual(res_log.snapshot.user_labels, ["USER_MANUAL"])
        # Confirm CST nodes were never disabled during source capture
        disabled_labels = [lbl for _idx, lbl, en in graph_log.enabled_calls if not en]
        self.assertNotIn("CST IN", disabled_labels)
        self.assertNotIn("CST OUT", disabled_labels)

    def test_pyside6_v13_pro_dag_and_classic_serial_ui_flows(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6 import QtWidgets

        from nodecraft.ui.main_window import NodecraftMainWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        self.assertIsNotNone(app)

        src_arr = _make_neutral_scene()
        ref_arr = _make_cyan_meadow_split_ref()
        src_pil = _arr_to_pil(src_arr)
        ref_pil = _arr_to_pil(ref_arr)
        pass1_pil = _arr_to_pil(0.45 * src_arr + 0.55 * ref_arr)
        pass2_pil = _arr_to_pil(0.15 * src_arr + 0.85 * ref_arr)

        user_xml = rename_node_in_drx(self.baseline_xml, 1, "USER_MANUAL")
        bridge, graph = _build_mock_live_bridge(
            user_xml,
            {0: src_pil, 1: pass1_pil, 2: pass2_pil},
        )

        with tempfile.TemporaryDirectory(prefix="nc_ui_v13_test_") as tmp:
            store = PresetStore(Path(tmp))
            win = NodecraftMainWindow(bridge=bridge, preset_store=store, connect_on_start=True)
            win.set_active_tab(1)

            # Default mode is Pro Adaptive DAG with 2-Pass Live Refine enabled
            self.assertEqual(win.match_panel.match_mode(), "dag")
            self.assertTrue(win.match_panel.live_refine_check.isEnabled())
            self.assertTrue(win.match_panel.live_refine_check.isChecked())
            self.assertEqual(win.match_panel.apply_match_btn.text(), "Apply && 2-Pass Refine")

            # Feed Source + Reference -> Analyze produces DagMatchResult
            win.match_panel.set_source_image(src_pil, "clip_src.mov")
            win.match_panel.set_reference_image(ref_pil, "ref_cyan.jpg")
            res = win.match_panel.run_analysis()
            self.assertIsInstance(res, DagMatchResult)
            self.assertIn("DAG (", win.match_panel.diag_nodes_lbl.text())
            self.assertTrue(win.match_panel.apply_match_btn.isEnabled())

            # Drag strength slider -> live DAG diagnostics update
            win.match_panel.strength_slider.slider.setValue(40)
            self.assertIn("40%", win.match_panel.diag_nodes_lbl.text())
            win.match_panel.strength_slider.slider.setValue(75)

            # 1-Pass Pro DAG Apply (uncheck 2-Pass Refine)
            win.match_panel.live_refine_check.setChecked(False)
            self.assertEqual(win.match_panel.apply_match_btn.text(), "Apply Native Nodes")
            win.match_panel.apply_current_match()
            self.assertEqual(graph.apply_count, 1)
            self.assertIn("USER_MANUAL", graph.labels)
            self.assertTrue(any(lbl.startswith("NC:") for lbl in graph.labels))

            # 2-Pass Live Refine Apply
            win.match_panel.live_refine_check.setChecked(True)
            graph.apply_count = 0
            win.match_panel.apply_current_match()
            self.assertEqual(graph.apply_count, 2)
            self.assertIn("2-Pass Refine", win.status_label.text())
            self.assertTrue(win.match_panel.split_widget.has_frames())

            # B/A Bypass toggles only creative managed nodes (preserves USER_MANUAL and CST_LABELS)
            graph.enabled_calls.clear()
            win.bypass_btn.setChecked(True)
            bypassed_labels = [lbl for _idx, lbl, en in graph.enabled_calls if not en]
            self.assertNotIn("USER_MANUAL", bypassed_labels)
            for cst_lbl in CST_LABELS:
                self.assertNotIn(cst_lbl, bypassed_labels)
            self.assertTrue(any(lbl.startswith("NC:") for lbl in bypassed_labels))
            win.bypass_btn.setChecked(False)

            # Switch to Classic Serial mode -> 2-Pass checkbox disabled & classic MatchResult runs
            win.match_panel.set_match_mode("serial")
            self.assertEqual(win.match_panel.match_mode(), "serial")
            self.assertFalse(win.match_panel.live_refine_check.isEnabled())
            self.assertEqual(win.match_panel.apply_match_btn.text(), "Apply Native Nodes")
            serial_res = win.match_panel.run_analysis()
            self.assertIsInstance(serial_res, MatchResult)
            win.match_panel.apply_current_match()
            self.assertFalse(any(lbl.startswith("NC:") for lbl in graph.labels))

            # Reset removes all Nodecraft nodes cleanly while preserving USER_MANUAL
            win.reset_nodecraft()
            self.assertEqual(graph.labels, ["USER_MANUAL"])
            win.close()


if __name__ == "__main__":
    unittest.main()

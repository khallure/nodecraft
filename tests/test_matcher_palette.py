"""Unit tests for Tahap 3: OkLab color math, Reference Matcher, 8-Color Palette & B/A Split."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

import _bootstrap  # noqa: F401
from nodecraft.engine.drx_engine import MANAGED_ORDER, merge_nodecraft_nodes
from nodecraft.engine.matcher import (
    analyze_image,
    blend_grade_state,
    match_reference_to_grade,
)
from nodecraft.engine.palette import (
    export_before_after_side_by_side,
    export_before_after_wipe_gif,
    export_palette_card,
    extract_palette,
    linear_to_srgb,
    oklab_to_oklch,
    oklab_to_srgb,
    oklch_to_oklab,
    srgb_to_linear,
    srgb_to_oklab,
)
from nodecraft.engine.planner import plan_node_specs, state_from_drx
from nodecraft.engine.presets import PresetStore
from nodecraft.engine.resolve_bridge import ResolveBridge
from nodecraft.engine.state import (
    BaseState,
    BwState,
    ColorManagementState,
    ColorSliceState,
    GradeState,
    SkinState,
    ToneState,
)

EXPORTS_DIR = Path(__file__).resolve().parents[1] / "lab" / "exports"


def _make_neutral_scene(w: int = 160, h: int = 90) -> np.ndarray:
    """Create a deterministic balanced color test frame with sky, foliage, grays, and skin."""
    yy, xx = np.mgrid[0:h, 0:w]
    img = np.zeros((h, w, 3), dtype=np.float64)
    # Neutral gradient background (0.20 .. 0.80)
    grad = 0.20 + 0.60 * (xx / max(1.0, w - 1.0))
    img[..., 0] = grad
    img[..., 1] = grad
    img[..., 2] = grad
    # Upper-left neutral blue sky patch
    img[0:32, 0:60] = [0.24, 0.42, 0.72]
    # Upper-right green foliage patch
    img[0:32, 100:160] = [0.24, 0.56, 0.30]
    # Lower-left warm red accent patch
    img[58:90, 0:48] = [0.74, 0.22, 0.20]
    # Center-left Fitzpatrick III portrait skin region (~16% area)
    img[22:68, 56:106] = [0.80, 0.58, 0.44]
    return np.clip(img, 0.0, 1.0)


def _make_golden_hour_ref(w: int = 160, h: int = 90) -> np.ndarray:
    """Create a warm golden-hour reference frame."""
    base = _make_neutral_scene(w, h)
    # Warm amber push + gentle exposure lift + richer contrast
    ref = base.copy()
    ref[..., 0] = np.clip(ref[..., 0] * 1.18 + 0.06, 0.0, 1.0)
    ref[..., 1] = np.clip(ref[..., 1] * 1.04 + 0.02, 0.0, 1.0)
    ref[..., 2] = np.clip(ref[..., 2] * 0.72, 0.0, 1.0)
    return ref


def _make_teal_orange_ref(w: int = 160, h: int = 90) -> np.ndarray:
    """Create a stylized cool-teal shadows / warm-orange accents reference frame."""
    base = _make_neutral_scene(w, h)
    ref = base.copy()
    # Cool teal tint globally & push blue sky strongly toward cyan-teal
    ref[..., 0] = np.clip(ref[..., 0] * 0.84, 0.0, 1.0)
    ref[..., 1] = np.clip(ref[..., 1] * 1.04, 0.0, 1.0)
    ref[..., 2] = np.clip(ref[..., 2] * 1.16 + 0.04, 0.0, 1.0)
    # Teal sky
    ref[0:32, 0:60] = [0.12, 0.54, 0.62]
    # Warm orange highlight accent
    ref[58:90, 0:48] = [0.88, 0.46, 0.14]
    return ref


def _make_high_contrast_bw_ref(w: int = 160, h: int = 90) -> np.ndarray:
    """Create a punchy high-contrast monochrome B&W reference frame."""
    base = _make_neutral_scene(w, h)
    luma = 0.2126 * base[..., 0] + 0.7152 * base[..., 1] + 0.0722 * base[..., 2]
    # Strong S-curve contrast stretching shadows & highlights
    stretched = np.clip((luma - 0.5) * 1.85 + 0.5, 0.02, 0.98)
    return np.stack([stretched, stretched, stretched], axis=-1)


def _make_vignetted_ref(w: int = 160, h: int = 90) -> np.ndarray:
    """Create a reference with pronounced radial corner vignette falloff."""
    base = _make_neutral_scene(w, h)
    yy, xx = np.mgrid[0:h, 0:w]
    nx = (xx - (w - 1) * 0.5) / max(1.0, w * 0.5)
    ny = (yy - (h - 1) * 0.5) / max(1.0, h * 0.5)
    r = np.hypot(nx, ny)
    falloff = np.clip(1.0 - 0.72 * np.clip((r - 0.45) / 0.85, 0.0, 1.0) ** 1.4, 0.12, 1.0)
    return np.clip(base * falloff[..., None], 0.0, 1.0)


class _BypassFakeGraph:
    def __init__(self, labels: list[str]) -> None:
        self.labels = labels
        self.enabled_calls: list[tuple[int, bool]] = []

    def GetNumNodes(self) -> int:
        return len(self.labels)

    def GetNodeLabel(self, idx: int) -> str:
        return self.labels[idx - 1]

    def GetToolsInNode(self, idx: int) -> list[str]:
        return []

    def SetNodeEnabled(self, idx: int, enabled: bool) -> bool:
        self.enabled_calls.append((idx, enabled))
        return True


class _BypassFakeItem:
    def __init__(self, graph: _BypassFakeGraph) -> None:
        self._graph = graph

    def GetName(self) -> str:
        return "portrait_01.mov"

    def GetNodeGraph(self) -> _BypassFakeGraph:
        return self._graph


class _BypassFakeTimeline:
    def __init__(self, item: _BypassFakeItem) -> None:
        self._item = item

    def GetName(self) -> str:
        return "Main"

    def GetCurrentVideoItem(self) -> _BypassFakeItem:
        return self._item


class _BypassFakeProject:
    def __init__(self, tl: _BypassFakeTimeline, frame_provider: Any) -> None:
        self._tl = tl
        self._frame_provider = frame_provider

    def GetName(self) -> str:
        return "MockProj"

    def GetCurrentTimeline(self) -> _BypassFakeTimeline:
        return self._tl

    def ExportCurrentFrameAsStill(self, file_path: str) -> bool:
        img = self._frame_provider()
        img.save(file_path, format="JPEG", quality=92)
        return True


class _BypassFakePM:
    def __init__(self, proj: _BypassFakeProject) -> None:
        self._proj = proj

    def GetCurrentProject(self) -> _BypassFakeProject:
        return self._proj


class _BypassFakeResolve:
    def __init__(self, proj: _BypassFakeProject) -> None:
        self._pm = _BypassFakePM(proj)

    def GetProjectManager(self) -> _BypassFakePM:
        return self._pm


class MatcherAndPaletteTests(unittest.TestCase):
    def test_oklab_and_oklch_exact_roundtrip_accuracy(self) -> None:
        grid = np.linspace(0.0, 1.0, 17, dtype=np.float64)
        R, G, B = np.meshgrid(grid, grid, grid)
        pts = np.stack([R, G, B], axis=-1).reshape(-1, 3)

        # sRGB <-> Linear RGB
        lin_rt = linear_to_srgb(srgb_to_linear(pts))
        self.assertLess(float(np.max(np.abs(pts - lin_rt))), 1e-12)

        # sRGB <-> OkLab
        lab = srgb_to_oklab(pts)
        srgb_rt = oklab_to_srgb(lab, clip=False)
        self.assertLess(float(np.max(np.abs(pts - srgb_rt))), 1e-5)
        self.assertLess(float(np.max(np.abs(pts - srgb_rt))), 1e-11)

        # OkLab <-> OkLCh
        lch = oklab_to_oklch(lab)
        lab_rt = oklch_to_oklab(lch)
        self.assertLess(float(np.max(np.abs(lab - lab_rt))), 1e-12)

    def test_match_golden_hour_is_warm_and_deterministic(self) -> None:
        src = _make_neutral_scene()
        ref = _make_golden_hour_ref()

        res1 = match_reference_to_grade(src, ref, strength=0.80, skin_protect=0.50)
        res2 = match_reference_to_grade(src, ref, strength=0.80, skin_protect=0.50)

        self.assertEqual(res1.grade_state.to_dict(), res2.grade_state.to_dict())
        self.assertGreater(res1.grade_state.base.temp, 80.0)
        self.assertFalse(res1.grade_state.bw.enabled)
        self.assertFalse(res1.diagnostics.reference_is_monochrome)

    def test_match_teal_orange_activates_cool_wb_and_color_slice(self) -> None:
        src = _make_neutral_scene()
        ref = _make_teal_orange_ref()

        res = match_reference_to_grade(src, ref, strength=0.85, skin_protect=0.40)
        self.assertLess(res.grade_state.base.temp, -40.0)
        self.assertTrue(res.grade_state.color_slice.enabled)
        self.assertFalse(res.grade_state.bw.enabled)
        self.assertIn("COLOR", res.diagnostics.planned_nodes)

    def test_match_monochrome_bw_enables_bw_node_and_skips_color_slice(self) -> None:
        src = _make_neutral_scene()
        ref = _make_high_contrast_bw_ref()

        res = match_reference_to_grade(src, ref, strength=0.80, skin_protect=0.65)
        self.assertTrue(res.diagnostics.reference_is_monochrome)
        self.assertTrue(res.grade_state.bw.enabled)
        self.assertFalse(res.grade_state.color_slice.enabled)
        self.assertFalse(res.grade_state.skin.enabled)
        self.assertGreater(res.grade_state.tone.contrast, 1.05)
        self.assertIn("BW", res.diagnostics.planned_nodes)
        self.assertNotIn("COLOR", res.diagnostics.planned_nodes)

    def test_skin_protection_dampens_shifts_and_creates_ordered_native_skin_node(self) -> None:
        src = _make_neutral_scene()
        ref = _make_teal_orange_ref()

        stats = analyze_image(src)
        self.assertGreater(stats.skin_coverage_pct, 10.0)

        unprotected = match_reference_to_grade(src, ref, strength=0.85, skin_protect=0.0)
        protected = match_reference_to_grade(src, ref, strength=0.85, skin_protect=1.0)

        self.assertFalse(unprotected.grade_state.skin.enabled)
        self.assertTrue(protected.grade_state.skin.enabled)
        self.assertTrue(protected.diagnostics.skin_protect_applied)

        # Protected grade dampens aggressive WB shift relative to unprotected match
        self.assertLess(abs(protected.grade_state.base.temp), abs(unprotected.grade_state.base.temp))
        self.assertLessEqual(
            abs(protected.grade_state.color_slice.bands["Skin"].hue),
            abs(unprotected.grade_state.color_slice.bands["Skin"].hue) + 1e-6,
        )

        # Native SKIN node respects sacred MANAGED_ORDER and round-trips through .drx cleanly
        specs = plan_node_specs(protected.grade_state)
        labels = [sp.label for sp in specs]
        self.assertIn("SKIN", labels)
        order_positions = [MANAGED_ORDER.index(lbl) for lbl in labels]
        self.assertEqual(order_positions, sorted(order_positions))

        base_drx = EXPORTS_DIR / "00_baseline.drx"
        if base_drx.is_file():
            merged_xml, _summary = merge_nodecraft_nodes(base_drx.read_text(encoding="utf-8"), specs)
            decoded = state_from_drx(merged_xml)
            self.assertTrue(decoded.skin.enabled)
            self.assertAlmostEqual(decoded.skin.hue, protected.grade_state.skin.hue, places=2)
            self.assertAlmostEqual(decoded.skin.sat, protected.grade_state.skin.sat, places=2)
            self.assertAlmostEqual(decoded.skin.density, protected.grade_state.skin.density, places=2)

    def test_strength_blending_and_adaptive_vignette(self) -> None:
        src = _make_neutral_scene()
        ref = _make_vignetted_ref()
        cm = ColorManagementState(input_profile="sony_slog3_cine", output_cst_enabled=True)

        res_fx = match_reference_to_grade(
            src, ref, strength=0.85, include_adaptive_fx=True, base_color_management=cm
        )
        res_nofx = match_reference_to_grade(
            src, ref, strength=0.85, include_adaptive_fx=False, base_color_management=cm
        )
        self.assertTrue(res_fx.grade_state.film.vignette.enabled)
        self.assertFalse(res_nofx.grade_state.film.vignette.enabled)
        self.assertEqual(res_fx.grade_state.color_management.input_profile, "sony_slog3_cine")

        zero_strength = blend_grade_state(res_fx.full_state, 0.0, base_color_management=cm)
        self.assertEqual(zero_strength.base.exposure_ev, 0.0)
        self.assertEqual(zero_strength.base.temp, 0.0)
        self.assertFalse(zero_strength.film.vignette.enabled)
        self.assertEqual(zero_strength.color_management.input_profile, "sony_slog3_cine")

    def test_palette_extraction_deterministic_and_visual_exports(self) -> None:
        src = _make_neutral_scene()
        p1 = extract_palette(src, num_colors=8, sort_by="luminance", source_label="scene_01")
        p2 = extract_palette(src, num_colors=8, sort_by="luminance", source_label="scene_01")

        self.assertEqual(len(p1.swatches), 8)
        self.assertEqual(p1.hex_codes, p2.hex_codes)
        self.assertAlmostEqual(sum(s.coverage_pct for s in p1.swatches), 100.0, delta=0.5)
        # Sorted by luminance (non-decreasing L)
        lumas = [s.oklab[0] for s in p1.swatches]
        self.assertEqual(lumas, sorted(lumas))

        # Dominance sort puts largest area first
        p_dom = extract_palette(src, num_colors=8, sort_by="dominance")
        areas = [s.coverage_pct for s in p_dom.swatches]
        self.assertEqual(areas, sorted(areas, reverse=True))

        # Flat solid image handles cleanly without NaN
        flat = np.full((32, 32, 3), 0.5, dtype=np.float64)
        p_flat = extract_palette(flat, num_colors=8)
        self.assertEqual(len(p_flat.swatches), 8)

        # PNG Palette Card, Side-by-Side PNG, and Animated Wipe GIF exports
        with tempfile.TemporaryDirectory(prefix="nc_exports_test_") as tmp:
            tdir = Path(tmp)
            card_path = export_palette_card(src, p1, tdir / "palette_card.png", title="Test Frame")
            self.assertTrue(card_path.is_file() and card_path.stat().st_size > 2000)
            with Image.open(card_path) as card_img:
                self.assertEqual(card_img.size[0], 1600)

            sbs_path = export_before_after_side_by_side(src, _make_golden_hour_ref(), tdir / "sbs.png")
            self.assertTrue(sbs_path.is_file() and sbs_path.stat().st_size > 2000)

            gif_path = export_before_after_wipe_gif(
                src, _make_golden_hour_ref(), tdir / "wipe.gif", width=320, frames=10, fps=15
            )
            self.assertTrue(gif_path.is_file() and gif_path.stat().st_size > 1000)
            with Image.open(gif_path) as gif_img:
                self.assertTrue(getattr(gif_img, "is_animated", False))
                self.assertEqual(getattr(gif_img, "n_frames", 0), 10)

    def test_before_after_bypass_preserves_user_nodes_and_restores_exact_states(self) -> None:
        graph = _BypassFakeGraph(["USER_MANUAL", "BASE", "TONE", "COLOR", "SKIN", "BW"])
        item = _BypassFakeItem(graph)
        bypassed_flag = {"on": False}

        def _fake_frame() -> Image.Image:
            arr = _make_neutral_scene() if bypassed_flag["on"] else _make_golden_hour_ref()
            return Image.fromarray((arr * 255).astype(np.uint8), mode="RGB")

        proj = _BypassFakeProject(_BypassFakeTimeline(item), _fake_frame)
        bridge = ResolveBridge(resolve_provider=lambda: _BypassFakeResolve(proj))

        state = GradeState(
            base=BaseState(exposure_ev=0.25),
            tone=ToneState(contrast=1.15),
            color_slice=ColorSliceState(enabled=True),
            skin=SkinState(enabled=True, sat=0.95),
            bw=BwState(enabled=False),
        )

        # Bypass ON -> ONLY Nodecraft nodes (indices 2..6) disabled; index 1 (USER_MANUAL) untouched!
        _snap, affected = bridge.set_nodecraft_bypass(True)
        self.assertEqual(affected, ["BASE", "TONE", "COLOR", "SKIN", "BW"])
        self.assertEqual(graph.enabled_calls, [(2, False), (3, False), (4, False), (5, False), (6, False)])
        self.assertNotIn(1, [idx for idx, _ in graph.enabled_calls])

        # Bypass OFF -> restores exact state (BW stays False, others True; USER_MANUAL untouched!)
        graph.enabled_calls.clear()
        bridge.set_nodecraft_bypass(False, restore_enabled_map=state.managed_enabled_map())
        self.assertEqual(graph.enabled_calls, [(2, True), (3, True), (4, True), (5, True), (6, False)])

        # Capture Before/After frames works cleanly and always restores bypass in finally
        graph.enabled_calls.clear()
        _snap2, before_img, after_img = bridge.capture_before_after_frames(
            restore_enabled_map=state.managed_enabled_map(), settle_s=0.0
        )
        self.assertEqual(before_img.size, (160, 90))
        self.assertEqual(after_img.size, (160, 90))
        self.assertEqual(graph.enabled_calls[-1], (6, False))

    def test_pyside6_v11_match_panel_and_tabs_sanity(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6 import QtWidgets
        from nodecraft.ui.main_window import NodecraftMainWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        self.assertIsNotNone(app)
        with tempfile.TemporaryDirectory(prefix="nc_ui_v11_test_") as tmp:
            store = PresetStore(Path(tmp))
            bridge = ResolveBridge(resolve_provider=lambda: None)
            win = NodecraftMainWindow(bridge=bridge, preset_store=store, connect_on_start=False)

            # Verify escaped '&' on Match & Tools tab button
            self.assertEqual(win.match_tab_btn.text(), "Match && Tools")
            win.set_active_tab(1)
            self.assertEqual(win.tab_stack.currentIndex(), 1)

            # Feed synthetic source & reference images into Match panel and run analysis
            src_pil = Image.fromarray((_make_neutral_scene() * 255).astype(np.uint8), mode="RGB")
            ref_pil = Image.fromarray((_make_teal_orange_ref() * 255).astype(np.uint8), mode="RGB")
            win.match_panel.set_source_image(src_pil, "clip_src.mov")
            win.match_panel.set_reference_image(ref_pil, "ref_teal_orange.jpg")
            res = win.match_panel.run_analysis()
            self.assertIsNotNone(res)
            self.assertTrue(win.match_panel.apply_match_btn.isEnabled())
            self.assertTrue(win.match_panel.copy_hex_btn.isEnabled())
            self.assertTrue(win.match_panel.export_pal_btn.isEnabled())

            # Applying match state syncs Grade tab sliders cleanly
            win.apply_state_to_ui(res.grade_state)
            self.assertEqual(win.skin_check.isChecked(), res.grade_state.skin.enabled)
            self.assertEqual(win.color_enable_check.isChecked(), res.grade_state.color_slice.enabled)

            # Populate split compare widget & verify ratio update
            win.match_panel.set_before_after_images(src_pil, ref_pil, "clip_src.mov")
            self.assertTrue(win.match_panel.split_widget.has_frames())
            win.match_panel.split_widget.set_ratio(0.35)
            self.assertAlmostEqual(win.match_panel.wipe_slider.value(), 0.35, places=2)
            win.close()


if __name__ == "__main__":
    unittest.main()

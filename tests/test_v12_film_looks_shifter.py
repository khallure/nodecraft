"""Unit tests for Nodecraft v1.2: Built-In Looks, LOOK Film Module, Grain Stocks, RATIO & Color Shifter."""

from __future__ import annotations

import os
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

import tests._bootstrap  # noqa: F401
from nodecraft.engine.color_picker import map_rgb_to_color_slice, pick_color_from_image
from nodecraft.engine.drx_engine import (
    ASPECT_RATIO_PRESETS,
    COLOR_SLICE_ORDER,
    FILM_GRAIN_STOCK_PRESETS,
    MANAGED_ORDER,
    OFX_PLUGIN_FILM_GRAIN,
    OFX_PLUGIN_FILM_LOOK,
    OFX_PLUGIN_TRANSFORM,
    compute_aspect_crop,
    merge_nodecraft_nodes,
    read_node_params,
)
from nodecraft.engine.looks import BUILTIN_LOOKS, apply_builtin_look, get_builtin_look
from nodecraft.engine.planner import plan_node_specs, state_from_drx
from nodecraft.engine.state import (
    BaseState,
    ColorManagementState,
    ColorSliceBandState,
    ColorSliceState,
    FilmFxState,
    GradeState,
    GrainState,
    LookState,
    RatioState,
    ToneState,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
BASELINE_DRX = REPO_ROOT / "lab" / "exports" / "00_baseline.drx"


class V12EngineAndDrxTests(unittest.TestCase):
    def setUp(self) -> None:
        self.baseline_xml = BASELINE_DRX.read_text(encoding="utf-8")

    def test_color_slice_center_roundtrip_and_neutral_omission(self) -> None:
        # Non-zero centers encode 2248148487 and round-trip cleanly through state_from_drx
        state = GradeState(
            color_slice=ColorSliceState(
                enabled=True,
                bands={
                    "Red": ColorSliceBandState(hue=0.05, sat=1.18, density=0.12, center=0.185),
                    "Blue": ColorSliceBandState(hue=-0.04, sat=1.10, density=0.20, center=-0.225),
                },
            )
        )
        specs = plan_node_specs(state)
        merged, _meta = merge_nodecraft_nodes(self.baseline_xml, specs, keep_missing_managed=False)

        decoded_nodes = read_node_params(merged)
        color_node = next(n for n in decoded_nodes if n["label"] == "COLOR")
        self.assertEqual(len(color_node["color_slice_centers"]), len(COLOR_SLICE_ORDER))
        self.assertAlmostEqual(color_node["color_slice_centers"][0], 0.185, places=3)
        self.assertAlmostEqual(color_node["color_slice_centers"][5], -0.225, places=3)

        hydrated = state_from_drx(merged)
        self.assertTrue(hydrated.color_slice.enabled)
        self.assertAlmostEqual(hydrated.color_slice.band("Red").center, 0.185, places=3)
        self.assertAlmostEqual(hydrated.color_slice.band("Blue").center, -0.225, places=3)
        self.assertAlmostEqual(hydrated.color_slice.band("Green").center, 0.0, places=4)

        # Zero centers omit 2248148487 cleanly
        neutral_center = GradeState(
            color_slice=ColorSliceState(
                enabled=True,
                bands={"Red": ColorSliceBandState(sat=1.15, center=0.0)},
            )
        )
        merged_zero, _ = merge_nodecraft_nodes(
            self.baseline_xml, plan_node_specs(neutral_center), keep_missing_managed=False
        )
        zero_node = next(n for n in read_node_params(merged_zero) if n["label"] == "COLOR")
        self.assertEqual(zero_node["color_slice_centers"], [])

    def test_look_grain_stock_and_ratio_roundtrip_and_sacred_order(self) -> None:
        state = GradeState(
            color_management=ColorManagementState(
                input_profile="sony_slog3_cine",
                output_cst_enabled=True,
                output_profile="rec709_g24",
            ),
            base=BaseState(exposure_ev=0.15, temp=120.0),
            tone=ToneState(contrast=1.15),
            look=LookState(
                enabled=True,
                core_look="vintage",
                look_blend=0.45,
                bleach_bypass=0.55,
                faded_blacks=0.30,
                highlight_rolloff=0.42,
                subtractive_sat=1.14,
                split_amount=0.28,
                split_angle=35.0,
                split_pivot=0.32,
                gate_weave=0.20,
                flicker=0.12,
            ),
            film=FilmFxState(
                grain=GrainState(enabled=True, stock_preset="16mm_500t"),
            ),
            ratio=RatioState(enabled=True, aspect="2.39", edge_softness=0.05),
        )

        specs = plan_node_specs(state)
        labels = [sp.label for sp in specs]
        self.assertEqual(labels, ["CST IN", "BASE", "TONE", "LOOK", "CST OUT", "GRAIN", "RATIO"])
        order_idx = [MANAGED_ORDER.index(lbl) for lbl in labels]
        self.assertEqual(order_idx, sorted(order_idx))

        merged, _ = merge_nodecraft_nodes(self.baseline_xml, specs, keep_missing_managed=False)
        nodes = read_node_params(merged)
        by_lbl = {n["label"]: n for n in nodes if n["label"]}
        self.assertEqual(by_lbl["LOOK"]["ofx_plugin_id"], OFX_PLUGIN_FILM_LOOK)
        self.assertEqual(by_lbl["GRAIN"]["ofx_plugin_id"], OFX_PLUGIN_FILM_GRAIN)
        self.assertEqual(by_lbl["GRAIN"]["ofx_params"]["filmGrainPresets"], "GRAIN_PRE_16MM_500T")
        self.assertEqual(by_lbl["RATIO"]["ofx_plugin_id"], OFX_PLUGIN_TRANSFORM)

        hydrated = state_from_drx(merged)
        self.assertTrue(hydrated.look.enabled)
        self.assertEqual(hydrated.look.core_look, "vintage")
        self.assertAlmostEqual(hydrated.look.look_blend, 0.45, places=3)
        self.assertAlmostEqual(hydrated.look.bleach_bypass, 0.55, places=3)
        self.assertAlmostEqual(hydrated.look.faded_blacks, 0.30, places=3)
        self.assertAlmostEqual(hydrated.look.highlight_rolloff, 0.42, places=3)
        self.assertAlmostEqual(hydrated.look.subtractive_sat, 1.14, places=3)
        self.assertAlmostEqual(hydrated.look.split_amount, 0.28, places=3)
        self.assertAlmostEqual(hydrated.look.split_angle, 35.0, places=1)
        self.assertAlmostEqual(hydrated.look.gate_weave, 0.20, places=3)
        self.assertAlmostEqual(hydrated.look.flicker, 0.12, places=3)

        self.assertTrue(hydrated.film.grain.enabled)
        self.assertEqual(hydrated.film.grain.stock_preset, "16mm_500t")

        self.assertTrue(hydrated.ratio.enabled)
        self.assertEqual(hydrated.ratio.aspect, "2.39")
        self.assertAlmostEqual(hydrated.ratio.edge_softness, 0.05, places=3)

    def test_aspect_crop_letterbox_and_pillarbox_math(self) -> None:
        ct, cb, cl, cr = compute_aspect_crop(2.39, 16.0 / 9.0)
        self.assertAlmostEqual(ct, cb, places=5)
        self.assertGreater(ct, 0.12)
        self.assertEqual((cl, cr), (0.0, 0.0))

        ct2, cb2, cl2, cr2 = compute_aspect_crop(4.0 / 3.0, 16.0 / 9.0)
        self.assertEqual((ct2, cb2), (0.0, 0.0))
        self.assertAlmostEqual(cl2, cr2, places=5)
        self.assertAlmostEqual(cl2, 0.125, places=4)

        self.assertGreaterEqual(len(ASPECT_RATIO_PRESETS), 7)
        self.assertGreaterEqual(len(FILM_GRAIN_STOCK_PRESETS), 10)

    def test_v11_legacy_json_preset_backward_compatibility(self) -> None:
        legacy_dict = {
            "color_management": {"input_profile": "rec709", "output_cst_enabled": False, "output_profile": "rec709_g24"},
            "base": {"exposure_ev": 0.25, "saturation": 1.1, "temp": 100.0, "tint": 2.0},
            "tone": {"contrast": 1.12, "pivot": 0.435, "highlights": -10.0, "shadows": 8.0},
            "color_slice": {"enabled": True, "bands": {"Red": {"hue": 0.05, "sat": 1.1, "density": 0.1}}},
            "skin": {"enabled": False, "hue": 0.0, "sat": 1.0, "density": 0.0},
            "bw": {"enabled": False},
            "film": {
                "halation": {"enabled": False, "strength": 0.5, "spread": 0.333, "threshold": 0.2},
                "glow": {"enabled": False, "gain": 0.5, "spread": 0.5, "threshold": 0.75, "opacity": 0.5},
                "grain": {"enabled": True, "strength": 0.22, "size": 0.6, "texture": 0.7},
                "vignette": {"enabled": False, "size": 0.5, "softness": 0.5, "opacity": 0.7},
            },
        }
        restored = GradeState.from_dict(legacy_dict)
        self.assertFalse(restored.look.enabled)
        self.assertFalse(restored.ratio.enabled)
        self.assertEqual(restored.film.grain.stock_preset, "custom")
        self.assertAlmostEqual(restored.film.grain.strength, 0.22, places=4)
        self.assertAlmostEqual(restored.color_slice.band("Red").center, 0.0, places=4)


class BuiltInLooksAndColorPickerTests(unittest.TestCase):
    def test_all_builtin_looks_plan_cleanly_and_preserve_camera_cst_and_ratio(self) -> None:
        self.assertGreaterEqual(len(BUILTIN_LOOKS), 8)
        cm = ColorManagementState(
            input_profile="arri_logc4",
            output_cst_enabled=True,
            output_profile="rec709_g22",
        )
        rat = RatioState(enabled=True, aspect="2.00")

        for lk in BUILTIN_LOOKS:
            # Verify lookup
            self.assertEqual(get_builtin_look(lk.id).name, lk.name)

            # 0% intensity -> neutral look while preserving Camera CST & Ratio
            zero = apply_builtin_look(lk.id, base_color_management=cm, intensity=0.0, preserve_ratio=rat)
            self.assertEqual(zero.color_management.input_profile, "arri_logc4")
            self.assertTrue(zero.color_management.output_cst_enabled)
            self.assertTrue(zero.ratio.enabled)
            self.assertEqual(zero.ratio.aspect, "2.00")
            self.assertFalse(zero.look.enabled)

            # 100% intensity -> strict MANAGED_ORDER & CST preserved
            full = apply_builtin_look(lk.id, base_color_management=cm, intensity=1.0, preserve_ratio=rat)
            self.assertEqual(full.color_management.input_profile, "arri_logc4")
            self.assertEqual(full.color_management.output_profile, "rec709_g22")
            specs = plan_node_specs(full)
            labels = [s.label for s in specs]
            idxs = [MANAGED_ORDER.index(lbl) for lbl in labels]
            self.assertEqual(idxs, sorted(idxs), f"Look {lk.id} out of order: {labels}")
            self.assertIn("CST IN", labels)
            self.assertIn("CST OUT", labels)
            self.assertIn("RATIO", labels)

    def test_color_picker_targets_all_seven_bands_and_detects_gray(self) -> None:
        samples = [
            ((220, 35, 35), "Red"),
            ((210, 152, 114), "Skin"),
            ((235, 215, 45), "Yellow"),
            ((45, 185, 65), "Green"),
            ((40, 195, 215), "Cyan"),
            ((45, 85, 225), "Blue"),
            ((210, 55, 195), "Magenta"),
        ]
        for rgb, expected_band in samples:
            res = map_rgb_to_color_slice(rgb)
            self.assertFalse(res.is_achromatic, f"Unexpected achromatic for {rgb}")
            self.assertEqual(res.band_name, expected_band, f"RGB {rgb} mapped to {res.band_name}")
            self.assertGreaterEqual(res.center_offset, -0.45)
            self.assertLessEqual(res.center_offset, 0.45)

        gray = map_rgb_to_color_slice((128, 128, 128))
        self.assertTrue(gray.is_achromatic)
        self.assertEqual(gray.center_offset, 0.0)

        # Spatial image sampling test (3 vertical stripes: Red | Green | Blue)
        arr = np.zeros((90, 150, 3), dtype=np.uint8)
        arr[:, :50] = (220, 40, 40)
        arr[:, 50:100] = (40, 185, 65)
        arr[:, 100:] = (45, 90, 225)
        img = Image.fromarray(arr, mode="RGB")

        self.assertEqual(pick_color_from_image(img, 0.16, 0.50).band_name, "Red")
        self.assertEqual(pick_color_from_image(img, 0.50, 0.50).band_name, "Green")
        self.assertEqual(pick_color_from_image(img, 0.84, 0.50).band_name, "Blue")


class _OfflineStubBridge:
    """In-memory stub bridge ensuring UI unit tests never touch a live Resolve session."""

    def __getattr__(self, _name: str):
        def _noop(*_args, **_kwargs):
            raise RuntimeError("Offline test bridge")

        return _noop


class PySide6V12UiSanityTests(unittest.TestCase):
    def test_v12_ui_builtin_looks_eyedropper_look_grain_and_ratio(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6 import QtWidgets
        from nodecraft.ui.main_window import NodecraftMainWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        win = NodecraftMainWindow(bridge=_OfflineStubBridge(), connect_on_start=False)
        try:
            self.assertEqual(win.look_combo.count(), len(BUILTIN_LOOKS))
            self.assertEqual(win.grain_stock_combo.count(), len(FILM_GRAIN_STOCK_PRESETS))
            self.assertEqual(win.ratio_combo.count(), len(ASPECT_RATIO_PRESETS))

            # Apply a built-in look offline via UI helper (keeps Camera CST untouched)
            win.state.color_management = ColorManagementState(
                input_profile="sony_slog3_cine",
                output_cst_enabled=True,
                output_profile="rec709_g24",
            )
            amber_idx = win.look_combo.findData("amber_coast")
            self.assertGreaterEqual(amber_idx, 0)
            win.look_combo.setCurrentIndex(amber_idx)
            win._on_apply_builtin_look()
            self.assertTrue(win.state.look.enabled)
            self.assertTrue(win.state.film.grain.enabled)
            self.assertEqual(win.state.film.grain.stock_preset, "35mm_200t")
            self.assertEqual(win.state.color_management.input_profile, "sony_slog3_cine")

            # Test Eyedropper ColorShifterWidget picking a Teal/Cyan swatch -> selects Cyan + sets Center
            arr = np.zeros((80, 120, 3), dtype=np.uint8)
            arr[:, :] = (32, 165, 205)  # Teal-Cyan slightly shifted toward Blue
            win.color_shifter.set_frame(Image.fromarray(arr, mode="RGB"))
            picked = win.color_shifter.canvas.pick_at(0.5, 0.5)
            self.assertIsNotNone(picked)
            self.assertEqual(win._active_slice, "Cyan")
            self.assertTrue(win.state.color_slice.enabled)
            self.assertTrue(win.slice_buttons["Cyan"].isChecked())
        finally:
            win.close()
            app.processEvents()


if __name__ == "__main__":
    unittest.main()

"""Unit tests for GradeState clamping/defaults and Adaptive Node Planner."""

from __future__ import annotations

import unittest
from pathlib import Path

import _bootstrap  # noqa: F401
from nodecraft.engine.drx_engine import (
    COLOR_SLICE_ORDER,
    MANAGED_ORDER,
    merge_nodecraft_nodes,
)
from nodecraft.engine.planner import plan_node_specs, state_from_drx
from nodecraft.engine.presets import CAMERA_PROFILES, OUTPUT_PROFILES
from nodecraft.engine.state import (
    DEFAULT_PIVOT,
    BaseState,
    BwState,
    ColorManagementState,
    ColorSliceBandState,
    ColorSliceState,
    FilmFxState,
    GlowState,
    GradeState,
    GrainState,
    HalationState,
    ToneState,
    VignetteState,
)

EXPORTS_DIR = Path(__file__).resolve().parents[1] / "lab" / "exports"


class StateAndPlannerTests(unittest.TestCase):
    def test_neutral_defaults_and_clamping(self) -> None:
        s = GradeState()
        self.assertTrue(s.is_neutral())
        self.assertEqual(plan_node_specs(s), [])

        extreme = GradeState(
            base=BaseState(exposure_ev=9.5, saturation=-2.0, temp=5000.0, tint=-999.0),
            tone=ToneState(contrast=10.0, pivot=-0.5, highlights=250.0, shadows=-250.0),
            color_slice=ColorSliceState(
                enabled=True,
                bands={
                    "Red": ColorSliceBandState(hue=2.0, sat=9.9, density=5.0),
                    "Blue": ColorSliceBandState(hue=-2.0, sat=-1.0, density=-5.0),
                },
            ),
            film=FilmFxState(
                halation=HalationState(enabled=True, strength=4.0, spread=-1.0, threshold=2.0),
                glow=GlowState(enabled=True, gain=8.0, spread=-1.0, threshold=3.0, opacity=-2.0),
                grain=GrainState(enabled=True, strength=5.0, size=-2.0, texture=9.0),
                vignette=VignetteState(enabled=True, size=0.0, softness=4.0, opacity=5.0),
            ),
        ).clamped()
        self.assertEqual(extreme.base.exposure_ev, 3.0)
        self.assertEqual(extreme.base.saturation, 0.0)
        self.assertEqual(extreme.base.temp, 1000.0)
        self.assertEqual(extreme.base.tint, -100.0)
        self.assertEqual(extreme.tone.contrast, 2.0)
        self.assertEqual(extreme.tone.pivot, 0.0)
        self.assertEqual(extreme.tone.highlights, 100.0)
        self.assertEqual(extreme.tone.shadows, -100.0)

        self.assertEqual(extreme.color_slice.bands["Red"].hue, 0.5)
        self.assertEqual(extreme.color_slice.bands["Red"].sat, 2.0)
        self.assertEqual(extreme.color_slice.bands["Red"].density, 1.0)
        self.assertEqual(extreme.color_slice.bands["Blue"].hue, -0.5)
        self.assertEqual(extreme.color_slice.bands["Blue"].sat, 0.0)
        self.assertEqual(extreme.color_slice.bands["Blue"].density, -1.0)
        self.assertEqual(extreme.color_slice.bands["Skin"].sat, 1.0)
        self.assertEqual(len(extreme.color_slice.bands), len(COLOR_SLICE_ORDER))

        self.assertEqual(extreme.film.halation.strength, 1.0)
        self.assertEqual(extreme.film.halation.spread, 0.0)
        self.assertEqual(extreme.film.glow.gain, 2.0)
        self.assertEqual(extreme.film.grain.strength, 1.0)
        self.assertEqual(extreme.film.vignette.size, 0.125)
        self.assertEqual(extreme.film.vignette.opacity, 1.0)
        self.assertEqual(extreme.film.vignette.transparency, 0.0)

    def test_rec709_skips_cst_in_and_only_creates_active_modules(self) -> None:
        s = GradeState(
            color_management=ColorManagementState(input_profile="rec709", output_cst_enabled=False),
            base=BaseState(exposure_ev=0.5),
            bw=BwState(enabled=True),
        )
        specs = plan_node_specs(s)
        labels = [sp.label for sp in specs]
        self.assertEqual(labels, ["BASE", "BW"])
        self.assertNotIn("CST IN", labels)
        self.assertNotIn("CST OUT", labels)

    def test_log_profile_creates_full_dwg_backbone_in_sacred_order(self) -> None:
        s = GradeState(
            color_management=ColorManagementState(
                input_profile="sony_slog3_cine",
                output_cst_enabled=True,
                output_profile="rec709_a",
            ),
            color_slice=ColorSliceState(
                enabled=True,
                bands={"Red": ColorSliceBandState(sat=1.25, density=0.15, hue=0.05)},
            ),
            film=FilmFxState(
                halation=HalationState(enabled=True),
                glow=GlowState(enabled=True),
                grain=GrainState(enabled=True),
                vignette=VignetteState(enabled=True),
            ),
        )
        specs = plan_node_specs(s)
        labels = [sp.label for sp in specs]
        self.assertEqual(
            labels,
            ["CST IN", "BASE", "TONE", "COLOR", "HALATION", "GLOW", "CST OUT", "GRAIN", "VIGNETTE"],
        )
        order_positions = [MANAGED_ORDER.index(lbl) for lbl in labels]
        self.assertEqual(order_positions, sorted(order_positions))

    def test_all_camera_and_output_profiles_plan_cleanly(self) -> None:
        self.assertEqual(len(CAMERA_PROFILES), 16)
        self.assertEqual(len(OUTPUT_PROFILES), 3)
        for prof in CAMERA_PROFILES:
            for oprof in OUTPUT_PROFILES:
                s = GradeState(
                    color_management=ColorManagementState(
                        input_profile=prof.id,
                        output_cst_enabled=not prof.skips_cst_in,
                        output_profile=oprof.id,
                    )
                )
                specs = plan_node_specs(s)
                labels = [sp.label for sp in specs]
                if prof.skips_cst_in:
                    self.assertNotIn("CST IN", labels)
                else:
                    self.assertEqual(labels[0], "CST IN")
                    self.assertIn("CST OUT", labels)

    def test_full_state_roundtrip_through_drx_xml(self) -> None:
        base_path = EXPORTS_DIR / "00_baseline.drx"
        if not base_path.is_file():
            self.skipTest("00_baseline.drx not present.")

        original = GradeState(
            color_management=ColorManagementState(
                input_profile="arri_logc4",
                output_cst_enabled=True,
                output_profile="rec709_g22",
            ),
            base=BaseState(exposure_ev=0.75, saturation=1.12, temp=-240.0, tint=9.0),
            tone=ToneState(contrast=1.22, pivot=0.41, highlights=-18.0, shadows=24.0),
            color_slice=ColorSliceState(
                enabled=True,
                bands={
                    "Red": ColorSliceBandState(hue=0.12, sat=1.15, density=0.22),
                    "Skin": ColorSliceBandState(hue=-0.03, sat=0.95, density=0.05),
                    "Yellow": ColorSliceBandState(hue=-0.08, sat=1.05, density=-0.10),
                    "Green": ColorSliceBandState(hue=0.04, sat=0.90, density=0.12),
                    "Cyan": ColorSliceBandState(hue=0.0, sat=1.0, density=0.0),
                    "Blue": ColorSliceBandState(hue=-0.06, sat=1.20, density=0.28),
                    "Magenta": ColorSliceBandState(hue=0.09, sat=0.85, density=-0.14),
                },
            ),
            bw=BwState(enabled=False),
            film=FilmFxState(
                halation=HalationState(enabled=True, strength=0.68, spread=0.44, threshold=0.31),
                glow=GlowState(enabled=True, gain=0.74, spread=0.88, threshold=0.61, opacity=0.63),
                grain=GrainState(enabled=True, strength=0.36, size=0.42, texture=0.58),
                vignette=VignetteState(enabled=True, size=0.64, softness=0.72, opacity=0.65),
            ),
        )
        specs = plan_node_specs(original, preserve_disabled_labels={"BW"})
        merged_xml, _summary = merge_nodecraft_nodes(base_path.read_text(encoding="utf-8"), specs)
        decoded = state_from_drx(merged_xml)

        self.assertEqual(decoded.color_management.input_profile, "arri_logc4")
        self.assertTrue(decoded.color_management.output_cst_enabled)
        self.assertEqual(decoded.color_management.output_profile, "rec709_g22")
        self.assertAlmostEqual(decoded.base.exposure_ev, 0.75, places=2)
        self.assertAlmostEqual(decoded.base.saturation, 1.12, places=2)
        self.assertAlmostEqual(decoded.base.temp, -240.0, places=1)
        self.assertAlmostEqual(decoded.base.tint, 9.0, places=1)
        self.assertAlmostEqual(decoded.tone.contrast, 1.22, places=2)
        self.assertAlmostEqual(decoded.tone.pivot, 0.41, places=2)
        self.assertAlmostEqual(decoded.tone.highlights, -18.0, places=1)
        self.assertAlmostEqual(decoded.tone.shadows, 24.0, places=1)

        self.assertTrue(decoded.color_slice.enabled)
        self.assertAlmostEqual(decoded.color_slice.bands["Red"].hue, 0.12, places=2)
        self.assertAlmostEqual(decoded.color_slice.bands["Red"].sat, 1.15, places=2)
        self.assertAlmostEqual(decoded.color_slice.bands["Red"].density, 0.22, places=2)
        self.assertAlmostEqual(decoded.color_slice.bands["Blue"].hue, -0.06, places=2)
        self.assertAlmostEqual(decoded.color_slice.bands["Blue"].density, 0.28, places=2)

        self.assertFalse(decoded.bw.enabled)
        self.assertTrue(decoded.film.halation.enabled)
        self.assertAlmostEqual(decoded.film.halation.strength, 0.68, places=2)
        self.assertAlmostEqual(decoded.film.halation.spread, 0.44, places=2)
        self.assertAlmostEqual(decoded.film.halation.threshold, 0.31, places=2)

        self.assertTrue(decoded.film.glow.enabled)
        self.assertAlmostEqual(decoded.film.glow.gain, 0.74, places=2)
        self.assertAlmostEqual(decoded.film.glow.spread, 0.88, places=2)
        self.assertAlmostEqual(decoded.film.glow.threshold, 0.61, places=2)
        self.assertAlmostEqual(decoded.film.glow.opacity, 0.63, places=2)

        self.assertTrue(decoded.film.grain.enabled)
        self.assertAlmostEqual(decoded.film.grain.strength, 0.36, places=2)
        self.assertAlmostEqual(decoded.film.grain.size, 0.42, places=2)
        self.assertAlmostEqual(decoded.film.grain.texture, 0.58, places=2)

        self.assertTrue(decoded.film.vignette.enabled)
        self.assertAlmostEqual(decoded.film.vignette.size, 0.64, places=2)
        self.assertAlmostEqual(decoded.film.vignette.softness, 0.72, places=2)
        self.assertAlmostEqual(decoded.film.vignette.opacity, 0.65, places=2)
        self.assertAlmostEqual(ToneState().pivot, DEFAULT_PIVOT, places=3)


if __name__ == "__main__":
    unittest.main()

"""Unit tests for lossless `.drx` Protobuf codec, Color Slice, OFX f64, and user-node merge."""

from __future__ import annotations

import unittest
from pathlib import Path

import _bootstrap  # noqa: F401
from nodecraft.engine.drx_engine import (
    COLOR_SLICE_ORDER,
    MANAGED_ORDER,
    OFX_PLUGIN_CST,
    OFX_PLUGIN_FILM_GRAIN,
    OFX_PLUGIN_GLOW,
    OFX_PLUGIN_HALATION,
    OFX_PLUGIN_VIGNETTE,
    PARAM_COLOR_SLICE_SAT,
    PARAM_CONTRAST,
    PARAM_HIGHLIGHTS,
    PARAM_PIVOT,
    PARAM_RGB_MIXER_MODE,
    PARAM_SATURATION,
    PARAM_SHADOWS,
    PARAM_TEMP,
    PARAM_TINT,
    ColorSliceBandValues,
    NodeSpec,
    decode_clip_body,
    decode_varint,
    encode_varint,
    make_cst_spec,
    make_film_grain_spec,
    make_glow_spec,
    make_halation_spec,
    make_vignette_spec,
    merge_nodecraft_nodes,
    parse_fields,
    read_node_params,
    rename_node_in_drx,
    reset_nodecraft_nodes,
    serialize_fields,
    verify_lossless_roundtrip,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
EXPORTS_DIR = REPO_ROOT / "lab" / "exports"
BASELINE_FIXTURES = (
    "00_baseline.drx",
    "01_cdl.drx",
    "02_node_disabled.drx",
    "03_two_nodes_labeled.drx",
    "04a_wb_temp250_tint15.drx",
    "04b_wb_temp500_tint15.drx",
    "05a_tone_v1.drx",
    "05b_tone_contrast150.drx",
    "06_bw_rgb_mixer_mono.drx",
    "07_color_slice.drx",
    "08a_cst_slog3_to_dwg.drx",
    "08b_cst_dwg_to_rec709.drx",
    "09a_fx_film_grain.drx",
    "10_fx_halation.drx",
    "11_fx_glow.drx",
    "12_fx_vignette.drx",
)


class DrxEngineTests(unittest.TestCase):
    def test_varint_roundtrip(self) -> None:
        for val in (0, 1, 127, 128, 300, 100663301, 2248148486, 3221225692, 4294967295):
            encoded = encode_varint(val)
            decoded, next_pos = decode_varint(encoded, 0)
            self.assertEqual(decoded, val)
            self.assertEqual(next_pos, len(encoded))

    def test_lossless_roundtrip_all_16_fixtures(self) -> None:
        found = [EXPORTS_DIR / name for name in BASELINE_FIXTURES if (EXPORTS_DIR / name).is_file()]
        if not found:
            self.skipTest("Local lab/exports fixtures not present.")
        self.assertEqual(len(found), 16)
        for path in found:
            with self.subTest(fixture=path.name):
                self.assertTrue(verify_lossless_roundtrip(path))

    def test_decode_real_color_slice_fixture(self) -> None:
        cs_path = EXPORTS_DIR / "07_color_slice.drx"
        if not cs_path.is_file():
            self.skipTest("07_color_slice.drx not present.")
        nodes = read_node_params(cs_path.read_text(encoding="utf-8"))
        self.assertEqual(len(nodes), 1)
        self.assertTrue(nodes[0]["color_slice_active"])
        sat = nodes[0]["slice_params"].get(PARAM_COLOR_SLICE_SAT)
        self.assertEqual(sat, [1.25, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0])

    def test_decode_real_modified_fx_and_color_slice_fixture(self) -> None:
        mod_path = EXPORTS_DIR / "t2_fx_modified.drx"
        if not mod_path.is_file():
            self.skipTest("t2_fx_modified.drx not present.")
        self.assertTrue(verify_lossless_roundtrip(mod_path))
        nodes = read_node_params(mod_path.read_text(encoding="utf-8"))
        by_lbl = {n["label"]: n for n in nodes}
        # Verified against Resolve 20.3.2.9 UI input: Red Hue +0.15, Density 0.25, Sat 1.20; Yellow Hue -0.10
        bands = by_lbl["COLOR"]["color_slice_bands"]
        self.assertAlmostEqual(bands[0]["hue"], 0.15, places=3)
        self.assertAlmostEqual(bands[0]["density"], 0.25, places=3)
        self.assertAlmostEqual(bands[0]["sat"], 1.20, places=3)
        self.assertAlmostEqual(bands[2]["hue"], -0.10, places=3)
        self.assertAlmostEqual(by_lbl["HALATION"]["ofx_params"]["isolationSharp"], 0.35, places=3)

    def test_merge_preserves_user_nodes_and_orders_managed_nodes(self) -> None:
        cdl_path = EXPORTS_DIR / "01_cdl.drx"
        if not cdl_path.is_file():
            self.skipTest("01_cdl.drx not present.")

        user_xml = rename_node_in_drx(cdl_path.read_text(encoding="utf-8"), 1, "USER_MANUAL")
        specs = [
            make_vignette_spec(enabled=True, size=0.62, softness=0.74, transparency=0.35),
            make_cst_spec(
                "CST OUT",
                "DWG_COLORSPACE",
                "DAV_INTER_OETF_GAMMA",
                "REC709_COLORSPACE",
                "TWOPOINTFOUR_GAMMA",
                fwd_ootf=1,
            ),
            NodeSpec(
                label="COLOR",
                slice_params={
                    PARAM_COLOR_SLICE_SAT: (
                        ColorSliceBandValues(sat=1.20, density=0.25, hue=0.14),
                        ColorSliceBandValues(sat=1.00, density=0.0, hue=0.0),
                        ColorSliceBandValues(sat=0.90, density=-0.10, hue=-0.08),
                        ColorSliceBandValues(sat=1.10, density=0.0, hue=0.0),
                        ColorSliceBandValues(sat=1.00, density=0.0, hue=0.0),
                        ColorSliceBandValues(sat=1.15, density=0.20, hue=-0.05),
                        ColorSliceBandValues(sat=0.95, density=0.0, hue=0.0),
                    )
                },
                color_slice_active=True,
            ),
            make_film_grain_spec(
                enabled=True,
                preset="GRAIN_PRE_CUSTOM",
                strength=0.32,
                size=0.45,
                texture=0.60,
            ),
            NodeSpec(label="BW", int_params={PARAM_RGB_MIXER_MODE: 4}, enabled=False),
            NodeSpec(label="BASE", float_params={PARAM_TEMP: 320.0, PARAM_TINT: -8.0}),
            make_cst_spec(
                "CST IN",
                "SGAMUT3CINE_COLORSPACE",
                "SONY_SLOG3_GAMMA",
                "DWG_COLORSPACE",
                "DAV_INTER_OETF_GAMMA",
            ),
            make_glow_spec(enabled=True, threshold=0.62, spread=0.85, gain=0.72, opacity=0.65),
            make_halation_spec(enabled=True, strength=0.68, spread=0.45, threshold=0.32),
            NodeSpec(
                label="TONE",
                float_params={
                    PARAM_CONTRAST: 1.18,
                    PARAM_PIVOT: 0.41,
                    PARAM_HIGHLIGHTS: -15.0,
                    PARAM_SHADOWS: 12.0,
                },
            ),
        ]

        merged_xml, summary = merge_nodecraft_nodes(user_xml, specs, keep_missing_managed=False)
        expected_nc = [
            "CST IN",
            "BASE",
            "TONE",
            "COLOR",
            "BW",
            "HALATION",
            "GLOW",
            "CST OUT",
            "GRAIN",
            "VIGNETTE",
        ]
        self.assertEqual(summary["user_nodes_preserved"], 1)
        self.assertEqual(summary["user_node_labels"], ["USER_MANUAL"])
        self.assertEqual(summary["nodecraft_nodes"], expected_nc)
        self.assertEqual(summary["total_nodes"], 11)
        self.assertEqual(summary["edges_count"], 10)

        pb = decode_clip_body(merged_xml)
        self.assertEqual(pb, serialize_fields(parse_fields(pb)))

        nodes = read_node_params(merged_xml)
        labels = [n["label"] for n in nodes]
        self.assertEqual(labels, ["USER_MANUAL"] + expected_nc)

        # User node CDL saturation (1.15 in 01_cdl.drx) must be untouched.
        self.assertAlmostEqual(nodes[0]["float_params"][PARAM_SATURATION], 1.15, places=3)

        by_lbl = {n["label"]: n for n in nodes}
        self.assertEqual(by_lbl["CST IN"]["ofx_plugin_id"], OFX_PLUGIN_CST)
        self.assertAlmostEqual(by_lbl["BASE"]["float_params"][PARAM_TEMP], 320.0, places=2)
        self.assertAlmostEqual(by_lbl["BASE"]["float_params"][PARAM_TINT], -8.0, places=2)
        self.assertAlmostEqual(by_lbl["TONE"]["float_params"][PARAM_CONTRAST], 1.18, places=3)
        self.assertAlmostEqual(by_lbl["TONE"]["float_params"][PARAM_PIVOT], 0.41, places=3)
        self.assertAlmostEqual(by_lbl["TONE"]["float_params"][PARAM_HIGHLIGHTS], -15.0, places=2)
        self.assertAlmostEqual(by_lbl["TONE"]["float_params"][PARAM_SHADOWS], 12.0, places=2)

        self.assertTrue(by_lbl["COLOR"]["color_slice_active"])
        self.assertAlmostEqual(by_lbl["COLOR"]["color_slice_bands"][0]["hue"], 0.14, places=3)
        self.assertAlmostEqual(by_lbl["COLOR"]["color_slice_bands"][0]["density"], 0.25, places=3)
        self.assertAlmostEqual(by_lbl["COLOR"]["color_slice_bands"][0]["sat"], 1.20, places=3)
        self.assertAlmostEqual(by_lbl["COLOR"]["color_slice_bands"][2]["hue"], -0.08, places=3)

        self.assertFalse(by_lbl["BW"]["enabled"])
        self.assertEqual(by_lbl["BW"]["int_params"][PARAM_RGB_MIXER_MODE], 4)

        self.assertEqual(by_lbl["HALATION"]["ofx_plugin_id"], OFX_PLUGIN_HALATION)
        self.assertAlmostEqual(by_lbl["HALATION"]["ofx_params"]["dyeReflStrength"], 0.68, places=3)
        self.assertEqual(by_lbl["GLOW"]["ofx_plugin_id"], OFX_PLUGIN_GLOW)
        self.assertAlmostEqual(by_lbl["GLOW"]["ofx_params"]["brightness"], 0.72, places=3)
        self.assertEqual(by_lbl["GRAIN"]["ofx_plugin_id"], OFX_PLUGIN_FILM_GRAIN)
        self.assertAlmostEqual(by_lbl["GRAIN"]["ofx_params"]["GrainStrength"], 0.32, places=3)
        self.assertEqual(by_lbl["VIGNETTE"]["ofx_plugin_id"], OFX_PLUGIN_VIGNETTE)
        self.assertAlmostEqual(by_lbl["VIGNETTE"]["ofx_params"]["transparency"], 0.35, places=3)

        # Reset Nodecraft must remove all 10 managed nodes and keep USER_MANUAL intact.
        reset_xml, reset_summary = reset_nodecraft_nodes(merged_xml)
        self.assertEqual(reset_summary["user_nodes_preserved"], 1)
        self.assertEqual(reset_summary["nodecraft_nodes"], [])
        self.assertEqual(reset_summary["total_nodes"], 1)
        reset_nodes = read_node_params(reset_xml)
        self.assertEqual(len(reset_nodes), 1)
        self.assertEqual(reset_nodes[0]["label"], "USER_MANUAL")
        self.assertAlmostEqual(reset_nodes[0]["float_params"][PARAM_SATURATION], 1.15, places=3)

    def test_reset_when_only_managed_nodes_exist_creates_fallback_node(self) -> None:
        base_path = EXPORTS_DIR / "00_baseline.drx"
        if not base_path.is_file():
            self.skipTest("00_baseline.drx not present.")
        only_managed = rename_node_in_drx(base_path.read_text(encoding="utf-8"), 1, "BASE")
        reset_xml, summary = reset_nodecraft_nodes(only_managed)
        self.assertEqual(summary["total_nodes"], 1)
        self.assertEqual(summary["nodecraft_nodes"], [])
        nodes = read_node_params(reset_xml)
        self.assertEqual(len(nodes), 1)
        self.assertEqual(nodes[0]["label"], "")

    def test_slice_band_validation(self) -> None:
        base_path = EXPORTS_DIR / "00_baseline.drx"
        if not base_path.is_file():
            self.skipTest("00_baseline.drx not present.")
        bad_spec = NodeSpec(label="COLOR", slice_params={PARAM_COLOR_SLICE_SAT: (1.0, 1.0)})
        with self.assertRaises(ValueError):
            merge_nodecraft_nodes(base_path.read_text(encoding="utf-8"), [bad_spec])

    def test_managed_order_is_sacred(self) -> None:
        self.assertEqual(
            MANAGED_ORDER,
            (
                "NR",
                "CST IN",
                "BASE",
                "TONE",
                "COLOR",
                "SKIN",
                "BW",
                "LOOK",
                "HALATION",
                "GLOW",
                "CST OUT",
                "GRAIN",
                "VIGNETTE",
                "RATIO",
                "SPLIT",
            ),
        )
        self.assertEqual(len(COLOR_SLICE_ORDER), 7)


if __name__ == "__main__":
    unittest.main()

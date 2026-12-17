"""Phase 5A Lab: Empirically verify v1.2 native Resolve 20.3.2 .drx schemas.

Strictly isolated to `Nodecraft_Lab_Test` -> `Lab_Timeline` -> `test_chart.mp4`,
and ALWAYS restores the clip cleanly back to untouched single `Node 1`.

Verifies:
  1. `ColorSlice` per-band `Center` Protobuf field tag, sign, and live pixel effect
     (by clicking Red Center in Resolve UI + exporting `.drx` diff, then round-trip testing).
  2. `Film Grain 3.2` native stock presets (`filmGrainPresets` enum round-trip).
  3. `Film Look Creator` (`com.blackmagicdesign.resolvefx.filmlook`) exact `resolvefxVersion`,
     `ofx_flags`, parameter wire types (`varint` vs `f64` vs `str`), and live frame delta for:
     - Bleach Bypass (`colorBleachBypass`)
     - Faded Blacks (`colorFade`)
     - Highlight Roll-Off (`colorHighlights`)
     - Subtractive Sat / Richness (`colorPostSat`, `colorRichness`)
     - Split Tone (`splitIsEnable`, `splitAmount`, `splitAngle`, `splitPivot`)
     - Analog Flicker (`flickerIsEnable`, `flickerAmount`, `flickerRate`)
     - Analog Gate Weave (`gateWeaveIsEnable`, `gateWeaveAmount`, `gateWeaveRate`)
  4. `Transform` (`com.blackmagicdesign.resolvefx.transform`) exact `resolvefxVersion`,
     `ofx_flags`, and `isCrop`/`cropT`/`cropB`/`cropL`/`cropR` for native `RATIO` aspect matte.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import struct
import sys
import tempfile
import time
from pathlib import Path

import numpy as np
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from nodecraft.engine.drx_engine import (
    META_OFX_FLAG_A,
    META_OFX_FLAG_B,
    META_OFX_PARAMS,
    META_OFX_PLUGIN_ID,
    OFX_PLUGIN_FILM_GRAIN,
    PARAM_COLOR_SLICE_SAT,
    NodeSpec,
    decode_clip_body,
    merge_nodecraft_nodes,
    parse_fields,
    read_node_params,
)
from nodecraft.engine.resolve_bridge import ResolveBridge


def dump_raw_node_meta_and_slices(drx_xml: str) -> None:
    """Print raw node metadata (flags, OFX param wire types) and raw ColorSlice fields."""
    top = parse_fields(decode_clip_body(drx_xml))
    graph = parse_fields([f for f in top if f.field_no == 1][0].value)
    for gf in graph:
        if gf.field_no != 7:
            continue
        nf = parse_fields(gf.value)
        label = ""
        f9_raw = None
        f10_raw = None
        for x in nf:
            if x.field_no == 6 and x.wire_type == 2:
                label = x.value.decode("utf-8", errors="ignore")
            elif x.field_no == 9 and x.wire_type == 2:
                f9_raw = x.value
            elif x.field_no == 10 and x.wire_type == 2:
                f10_raw = x.value

        print(f"  [Node {label!r}]")
        if f9_raw:
            try:
                f9 = parse_fields(f9_raw)
                f9_1 = parse_fields([x for x in f9 if x.field_no == 1][0].value)
                f9_1_6 = parse_fields([x for x in f9_1 if x.field_no == 6][0].value)
                f9_1_6_2 = parse_fields([x for x in f9_1_6 if x.field_no == 2][0].value)
                for entry in f9_1_6_2:
                    if entry.field_no != 3:
                        continue
                    ef = parse_fields(entry.value)
                    pid = [x.value for x in ef if x.field_no == 1][0]
                    if pid == PARAM_COLOR_SLICE_SAT:
                        val_bag = parse_fields([x for x in ef if x.field_no == 2][0].value)
                        f24 = parse_fields([x for x in val_bag if x.field_no == 24][0].value)
                        bands_out = []
                        for bi, bf in enumerate(f24):
                            if bf.field_no != 1:
                                continue
                            b_items = []
                            for sf in parse_fields(bf.value):
                                if sf.wire_type == 0:
                                    b_items.append(f"f{sf.field_no}:i={sf.value}")
                                elif sf.wire_type == 5:
                                    v = struct.unpack("<f", sf.value)[0]
                                    b_items.append(f"f{sf.field_no}:f32={v:.5f}")
                                elif sf.wire_type == 1:
                                    v = struct.unpack("<d", sf.value)[0]
                                    b_items.append(f"f{sf.field_no}:f64={v:.5f}")
                                else:
                                    b_items.append(f"f{sf.field_no}:w{sf.wire_type}={sf.value!r}")
                            bands_out.append(f"b{bi}({', '.join(b_items)})")
                        print("    ColorSlice RAW:", " | ".join(bands_out))
            except Exception as exc:
                print(f"    (f9 parse note: {exc})")

        if f10_raw:
            f10 = parse_fields(f10_raw)
            flags = {}
            plugin_id = None
            ofx_bag = []
            for m in f10:
                if m.field_no != 1:
                    continue
                mf = parse_fields(m.value)
                mid = [x.value for x in mf if x.field_no == 1][0]
                vbag = parse_fields([x for x in mf if x.field_no == 2][0].value)
                if mid == META_OFX_PLUGIN_ID:
                    plugin_id = vbag[0].value.decode("utf-8", errors="ignore")
                elif mid in (META_OFX_FLAG_A, META_OFX_FLAG_B):
                    flags[mid] = vbag[0].value
                elif mid == META_OFX_PARAMS:
                    pbag = parse_fields(vbag[0].value)
                    for pf in pbag:
                        if pf.field_no == 5:
                            kv = parse_fields(pf.value)
                            pname = [x.value.decode("utf-8", errors="ignore") for x in kv if x.field_no == 1][0]
                            pv = parse_fields([x for x in kv if x.field_no == 2][0].value)
                            p0 = pv[0]
                            if p0.field_no == 2 and p0.wire_type == 1:
                                pval = f"f64({struct.unpack('<d', p0.value)[0]:.4f})"
                            elif p0.field_no == 3 and p0.wire_type == 0:
                                pval = f"varint({p0.value})"
                            elif p0.field_no == 5 and p0.wire_type == 2:
                                pval = f"str({p0.value.decode('utf-8', errors='ignore')!r})"
                            else:
                                pval = f"f{p0.field_no}/w{p0.wire_type}={p0.value!r}"
                            ofx_bag.append(f"{pname}={pval}")
            if plugin_id:
                print(f"    OFX plugin={plugin_id!r} flags=({flags.get(META_OFX_FLAG_A)}, {flags.get(META_OFX_FLAG_B)})")
                print(f"    OFX params ({len(ofx_bag)}): " + ", ".join(ofx_bag))


def frame_mean_abs_diff(img_a: Image.Image, img_b: Image.Image) -> float:
    a = np.asarray(img_a.convert("RGB"), dtype=np.float32) / 255.0
    b = np.asarray(img_b.convert("RGB"), dtype=np.float32) / 255.0
    return float(np.mean(np.abs(a - b)))


def main() -> int:
    bridge = ResolveBridge()
    snap0 = bridge.inspect_clip()
    print(f"Connected: {snap0.project_name} / {snap0.timeline_name} / {snap0.clip_name}")
    if snap0.project_name != "Nodecraft_Lab_Test":
        raise RuntimeError(f"SAFETY ABORT: expected Nodecraft_Lab_Test, got {snap0.project_name!r}")

    orig_drx = bridge.export_clip_drx()
    _, baseline_frame = bridge.capture_current_frame_image()

    with tempfile.TemporaryDirectory(prefix="nc_v12_lab_") as tmp:
        tmp_dir = Path(tmp)
        backup_drx = tmp_dir / "backup.drx"
        backup_drx.write_text(orig_drx, encoding="utf-8")

        try:
            # ------------------------------------------------------------------
            # PROBE 1: Film Look Creator (`com.blackmagicdesign.resolvefx.filmlook`)
            # ------------------------------------------------------------------
            print("\n=== PROBE 1: Film Look Creator (clean defaults + Bleach/Fade/Highlights) ===")
            # Test inserting Film Look Creator with GlobalPresetCleanSlate + Bleach Bypass=0.75, Fade=0.35
            fl_spec = NodeSpec(
                label="LOOK",
                enabled=True,
                ofx_plugin_id="com.blackmagicdesign.resolvefx.filmlook",
                ofx_params=[
                    ("globalPreset", "GlobalPresetCustom"),
                    ("filmLookBlend", 0.0),
                    ("colorBleachBypass", 0.75),
                    ("colorFade", 0.35),
                    ("colorHighlights", 0.65),
                    ("colorContrast2", 1.0),
                    ("colorPostSat", 1.0),
                    ("colorRichness", 1.0),
                    ("colorSourceTint", 0.0),
                    ("vignetteIsEnable", 0),
                    ("halationIsEnable", 0),
                    ("bloomIsEnable", 0),
                    ("grainIsEnable", 0),
                    ("flickerIsEnable", 0),
                    ("gateWeaveIsEnable", 0),
                    ("filmGateIsEnable", 0),
                ],
                ofx_flags=(0, 0),
            )
            snap_fl = bridge.apply_specs([fl_spec], keep_missing_managed=False)
            print("  Tools reported by Resolve:", [(n.index, n.label, n.tools) for n in snap_fl.nodes])
            fl_readback = bridge.export_clip_drx()
            dump_raw_node_meta_and_slices(fl_readback)
            _, fl_frame = bridge.capture_current_frame_image()
            print(f"  Live frame delta vs baseline: {frame_mean_abs_diff(baseline_frame, fl_frame):.5f}")

            # Also test Film Look Creator with CleanSlate (all effects off, neutral color) to verify 0-delta!
            fl_neutral = NodeSpec(
                label="LOOK",
                enabled=True,
                ofx_plugin_id="com.blackmagicdesign.resolvefx.filmlook",
                ofx_params=[
                    ("globalPreset", "GlobalPresetCleanSlate"),
                    ("filmLookBlend", 0.0),
                    ("colorBleachBypass", 0.0),
                    ("colorFade", 0.0),
                    ("colorHighlights", 0.0),
                    ("colorContrast2", 1.0),
                    ("colorPostSat", 1.0),
                    ("colorRichness", 1.0),
                    ("colorSourceTint", 0.0),
                    ("vignetteIsEnable", 0),
                    ("halationIsEnable", 0),
                    ("bloomIsEnable", 0),
                    ("grainIsEnable", 0),
                    ("flickerIsEnable", 0),
                    ("gateWeaveIsEnable", 0),
                    ("filmGateIsEnable", 0),
                ],
                ofx_flags=(0, 0),
            )
            bridge.apply_specs([fl_neutral], keep_missing_managed=False)
            _, fl_neutral_frame = bridge.capture_current_frame_image()
            print(f"  Film Look CleanSlate neutral delta vs baseline: {frame_mean_abs_diff(baseline_frame, fl_neutral_frame):.5f}")

            # Test Gate Weave + Flicker on Film Look Creator
            fl_motion = NodeSpec(
                label="LOOK",
                enabled=True,
                ofx_plugin_id="com.blackmagicdesign.resolvefx.filmlook",
                ofx_params=[
                    ("globalPreset", "GlobalPresetCleanSlate"),
                    ("filmLookBlend", 0.0),
                    ("colorContrast2", 1.0),
                    ("colorFade", 0.0),
                    ("colorHighlights", 0.0),
                    ("colorPostSat", 1.0),
                    ("colorRichness", 1.0),
                    ("colorSourceTint", 0.0),
                    ("vignetteIsEnable", 0),
                    ("halationIsEnable", 0),
                    ("bloomIsEnable", 0),
                    ("grainIsEnable", 0),
                    ("flickerIsEnable", 1),
                    ("flickerAmount", 0.35),
                    ("flickerRate", 0.60),
                    ("gateWeaveIsEnable", 1),
                    ("gateWeaveAmount", 0.45),
                    ("gateWeaveRate", 0.50),
                    ("filmGateIsEnable", 0),
                ],
                ofx_flags=(0, 0),
            )
            bridge.apply_specs([fl_motion], keep_missing_managed=False)
            fl_motion_rb = bridge.export_clip_drx()
            dump_raw_node_meta_and_slices(fl_motion_rb)

            # ------------------------------------------------------------------
            # PROBE 2: Film Grain 3.2 stock preset (`GRAIN_PRE_16MM_500T`)
            # ------------------------------------------------------------------
            print("\n=== PROBE 2: Film Grain 3.2 Stock Preset (GRAIN_PRE_16MM_500T) ===")
            grain_spec = NodeSpec(
                label="GRAIN",
                enabled=True,
                ofx_plugin_id=OFX_PLUGIN_FILM_GRAIN,
                ofx_params=[
                    ("filmGrainPresets", "GRAIN_PRE_16MM_500T"),
                    ("resolvefxVersion", "3.2"),
                ],
                ofx_flags=(0, 0),
            )
            snap_gr = bridge.apply_specs([grain_spec], keep_missing_managed=False)
            print("  Tools:", [(n.index, n.label, n.tools) for n in snap_gr.nodes])
            gr_rb = bridge.export_clip_drx()
            dump_raw_node_meta_and_slices(gr_rb)
            _, gr_frame = bridge.capture_current_frame_image()
            print(f"  Live frame delta vs baseline: {frame_mean_abs_diff(baseline_frame, gr_frame):.5f}")

            # ------------------------------------------------------------------
            # PROBE 3: Transform (`com.blackmagicdesign.resolvefx.transform`) for `RATIO` (2.39:1 crop)
            # ------------------------------------------------------------------
            print("\n=== PROBE 3: Transform OFX for native RATIO (2.39:1 letterbox) ===")
            # On 16:9 (1.7778) frame, 2.39:1 needs top & bottom crop = (1 - 1.7778/2.39) / 2 = 0.1281
            ratio_spec = NodeSpec(
                label="RATIO",
                enabled=True,
                ofx_plugin_id="com.blackmagicdesign.resolvefx.transform",
                ofx_params=[
                    ("isCrop", 1),
                    ("cropT", 0.1281),
                    ("cropB", 0.1281),
                    ("cropL", 0.0),
                    ("cropR", 0.0),
                    ("edgeSoftness", 0.0),
                ],
                ofx_flags=(0, 0),
            )
            snap_rat = bridge.apply_specs([ratio_spec], keep_missing_managed=False)
            print("  Tools:", [(n.index, n.label, n.tools) for n in snap_rat.nodes])
            rat_rb = bridge.export_clip_drx()
            dump_raw_node_meta_and_slices(rat_rb)
            _, rat_frame = bridge.capture_current_frame_image()
            arr_rat = np.asarray(rat_frame)
            top_bar_mean = float(arr_rat[:60, :, :].mean())
            mid_mean = float(arr_rat[400:600, :, :].mean())
            bot_bar_mean = float(arr_rat[-60:, :, :].mean())
            print(f"  Top bar mean={top_bar_mean:.2f}, Mid mean={mid_mean:.2f}, Bot bar mean={bot_bar_mean:.2f}")

            # ------------------------------------------------------------------
            # PROBE 4: ColorSlice `Center` via live Resolve ColorSlice UI click & export
            # ------------------------------------------------------------------
            print("\n=== PROBE 4: ColorSlice Band Center field tag discovery ===")
            # Reset to clean Node 1 first
            _, _, _, g = bridge.get_active_handles()
            g.ApplyGradeFromDRX(str(backup_drx), 0)
            time.sleep(0.35)

            # Locate Resolve window and type `0.250` into Red `Center` field!
            # From our 1920x1020 screenshot, Red Center numeric box is at (x=100, y=755)
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
            user32 = ctypes.windll.user32
            found = []

            @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)
            def _cb(hwnd, _lp):
                if user32.IsWindowVisible(hwnd):
                    n = user32.GetWindowTextLengthW(hwnd)
                    if n > 0:
                        b = ctypes.create_unicode_buffer(n + 1)
                        user32.GetWindowTextW(hwnd, b, n + 1)
                        if "DaVinci Resolve" in b.value and "Nodecraft_Lab_Test" in b.value:
                            found.append(hwnd)
                return True

            user32.EnumWindows(_cb, 0)
            if found:
                hwnd = found[0]
                rect = ctypes.wintypes.RECT()
                user32.GetWindowRect(hwnd, ctypes.byref(rect))
                wx, wy = rect.left, rect.top
                user32.SetForegroundWindow(hwnd)
                time.sleep(0.3)
                # Double-click Red Center numeric value box (x=100, y=755 in 1920x1020 window)
                cx, cy = wx + 100, wy + 755
                user32.SetCursorPos(cx, cy)
                time.sleep(0.1)
                for _ in range(2):
                    user32.mouse_event(0x0002, 0, 0, 0, 0)
                    time.sleep(0.03)
                    user32.mouse_event(0x0004, 0, 0, 0, 0)
                    time.sleep(0.05)
                time.sleep(0.15)
                # Drag slider right instead? Or type "0.25" + Enter
                for vk in (0x30, 0xBE, 0x32, 0x35, 0x0D):  # '0', '.', '2', '5', Enter
                    user32.keybd_event(vk, 0, 0, 0)
                    time.sleep(0.03)
                    user32.keybd_event(vk, 0, 2, 0)
                    time.sleep(0.03)
                time.sleep(0.4)
                cs_center_drx = bridge.export_clip_drx()
                dump_raw_node_meta_and_slices(cs_center_drx)

        finally:
            print("\n=== RESTORING SANDBOX TO CLEAN NODE 1 ===")
            _, _, _, g = bridge.get_active_handles()
            ok = g.ApplyGradeFromDRX(str(backup_drx), 0)
            time.sleep(0.35)
            restored = bridge.inspect_clip()
            print(f"Restore ok={ok} -> nodes={restored.strip_text} (count={len(restored.nodes)})")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

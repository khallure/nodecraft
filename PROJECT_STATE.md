# Nodecraft — Project State

> Single source of truth across conversations. Keep concise and under 15 KB.

## 1. Project Identity
- **Name:** Nodecraft (`nodecraft`)
- **Version / Status:** `v1.2.0` (**Tahap 0–5 COMPLETE** — Native Film Lab `LOOK`, 8 Built-In Looks, Grain Stock Presets, `RATIO` Matte & Eyedropper Color Shifter verified live; remote `origin`: `https://github.com/khallure/nodecraft`)
- **Target Host:** DaVinci Resolve Studio `20.3.2+` (Windows & macOS; Free edition and Mac App Store sandboxed builds unsupported due to Resolve Scripting API restrictions)
- **Goal:** Personal daily color-grading accelerator + clean open-source GitHub release for fellow colorists.

## 2. Hard Architectural Locks
- **Output Constraint (STRICT):** **100% Native DaVinci Resolve Color Page Nodes.** Strictly **ZERO `.dctl`**, **ZERO `.dctle`**, and **ZERO `.cube` LUT** generation or dependency. Every node remains natively editable inside Resolve's wheels, curves, ColorSlice, and native ResolveFX inspector.
- **UI Stack:** Floating **PySide6** panel (`nodecraft` / `python -m nodecraft` / `Workspace ▸ Scripts ▸ Nodecraft`) with dark-neutral native Resolve aesthetic, `Grade` | `Match & Tools` tabs, inline Eyedropper sampler, and instant `B/A` bypass.
- **Adaptive Node Tree (DWG Pipeline):**
  - **Mandatory Backbone:** `CST IN` (skipped if input is Rec.709) -> `BASE` (Exposure / Sat / WB) -> `TONE` (Contrast / Pivot / Highlights / Shadows) -> `CST OUT` (DWG -> Rec.709).
  - **Adaptive Modules (instantiated only when active):**
    - Pre-CST: `NR`
    - Mid-pipeline: `COLOR` (7-band Color Slice + `Center` Eyedropper), `SKIN` (dedicated Skin-band protection), `BW` (RGB Mixer Monochrome), `LOOK` (`Film Look Creator`: Print Core, Bleach Bypass, Faded Blacks, Highlight Roll-Off, Split Tone, Gate Weave, Flicker), `HALATION`, `GLOW`
    - Post-CST OUT: `GRAIN` (Custom + 10 verified `8mm`/`16mm`/`35mm` stocks), `VIGNETTE`, `RATIO` (`Transform` letterbox/pillarbox aspect matte)
  - **User Node Preservation:** Existing manual user nodes on a clip (and their internal edges) are always retained intact; Nodecraft nodes wire serially to their right, and `B/A` bypass + `Reset` never touch user nodes.
- **Offline Matcher & Eyedropper:** Deterministic local `numpy` + `Pillow` in Björn Ottosson **OkLab / OkLCh** space (`max_err < 1e-13`) — zero cloud APIs, zero ML weights.

## 3. Verified Resolve 20.3.2 SDK & `.drx` Facts
- **Live Flicker-Free APIs:** `SetCDL` (all 5 keys required), `SetNodeEnabled` (`~0.15–0.18s` settle for `ExportCurrentFrameAsStill`), `GetNumNodes`, `GetNodeLabel`, `GetToolsInNode`.
- **Node-Graph Read / Write APIs:** `GrabStill()` -> `ExportStills("drx")` (requires open Color Page **Gallery**; cleans temp stills in `finally`), `ApplyGradeFromDRX(path, 0)` requires an **absolute file path** (`DbId` fresh UUIDs, `<ClipThumbnails/>`, `<HasCorrection>true</HasCorrection>`, `top_fields[3]` intact, `top_fields[4] == Graph.f12 == rev * 2`, exact `Graph` sequence `f1->f2,f3->f7*->f8*->f9->f10->f11->f12`, monotonic `node_ids < edge_ids < in_id < out_id < conn_ids`, `Node.f10` repeated `f1` entries, `Node.f9.f1.f6.f2` leading `f1 = 1` across groups `1/2/9`, cubic Bezier `3*k + 1` spline packing, `~0.30s` settle).
- **Verified `.drx` Schema (`lab/SCHEMA_MAP.md` & `engine/drx_engine.py`):**
  - Container: `<Gallery::GyStill>` XML + `<Body>` hex (`0x81` + Zstd via stdlib `compression.zstd` + Protobuf).
  - Non-Serial Node Types (`Node.f8`): `44` Corrector, `68` Parallel Mixer, `90` Layer Mixer (`meta 3221225539` Blend: Normal/Multiply=8/Screen=10/Overlay=12/Softlight=16/Saturation=30), `91` Key Mixer, `116` RGB Combiner, `117` RGB Splitter (`Node.f9 = b""` on non-Correctors; canvas spacing `dx >= 260, dy >= 220`).
  - Corrector Tools (`group 1/2/9`): Saturation (`100663301`), Primary Lift/Gamma/Offset (`100663320..323` / `330..333` / `421..423`, neutral `0.0`) & Gain (`325..328`, neutral `1.0`), Log Wheels (`2248147138..146` + Ranges `147..148`), Custom YRGB Bezier (`2248148230..233` w/ `(-1024,-1024)` sentinel), HSL/Luma Bezier (`2248147968..7972`, `Lum vs Sat` `y<0.5 = BOOST`), Qualifiers (`2284847105`, `137363xxx`, Blur `2248147025`), Key (`204472347` Key Input Invert `0=Inside / 1=Outside`, `204472349` Output Gain), RGB Mixer Mono (`2248147110=4`, `2248147132=0`, weights `7120..122`), Pivot/Contrast/HL/SH/Temp/Tint.
  - **Color Slice 7-band (`2248148486` + meta `3221225692 = 1`) + `Center` (`2248148487`, `f2.f12.f1` packed `<7f`):** `Red, Skin, Yellow, Green, Cyan, Blue, Magenta` (`f1=1`, `f2=Density`, `f3=Sat`, `f4=-Hue`; `Center` omitted when all `0.0`).
  - **Verified Camera CSTs (15 LOG + Rec.709 skip) & 3 Output CST gammas (`2.4`, `2.2`, `Rec.709-A`).**
  - **Verified ResolveFX Sliders (`OfxParamBag` `f64`/`varint`/`str`):** `Film Look Creator 1.4` (`com.blackmagicdesign.resolvefx.filmlook`, flags `(0, 0)`), `Halation 1.1`, `Glow 1.8`, `Film Grain 3.2` (with 10 verified stock preset enums), `Vignette 1.2`, `Transform 1.4` (`com.blackmagicdesign.resolvefx.transform`, flags `(0, 0)`, `isCrop=1` + `cropT/B/L/R` for `RATIO`).
- **Verified Resolve Utility Scripts Paths (Zero Admin/Sudo):**
  - Windows: `%APPDATA%\Blackmagic Design\DaVinci Resolve\Support\Fusion\Scripts\Utility\Nodecraft.py`
  - macOS: `~/Library/Application Support/Blackmagic Design/DaVinci Resolve/Fusion/Scripts/Utility/Nodecraft.py`
  - Linux: `~/.local/share/DaVinciResolve/Fusion/Scripts/Utility/Nodecraft.py`

## 4. Local Environment & Production Layout
- **Python Runtime (LOCKED):** Official system **CPython `3.14.8`** `.venv` + `PySide6 6.12.1` + `numpy 2.5.5` + `Pillow 13.0.0` + stdlib `compression.zstd` + editable `nodecraft 1.2.0`. Never use standalone `uv` `cpython-3.12` (segfaults `0xC0000005` on `fusionscript.dll`).
- **Production Package (`src/nodecraft/`):**
  - `engine/{drx_engine.py,state.py,presets.py,looks.py,color_picker.py,camera_detect.py,planner.py,palette.py,matcher.py,resolve_bridge.py}`
  - `ui/{theme.py,widgets.py,color_shifter_widget.py,match_panel.py,main_window.py}`
  - `app.py`, `__main__.py`, `__init__.py` (`__version__ = "1.2.0"`)
- **Tests (`tests/`):** `test_drx_engine.py`, `test_state_planner.py`, `test_presets_bridge.py`, `test_matcher_palette.py`, `test_packaging_installer.py`, `test_v12_film_looks_shifter.py`, `test_log_detection_bridge.py` (`47` unit tests passing).

## 5. Roadmap & Verification Summary
- **Tahap 0–5 (`v1.0.0` -> `v1.2.0`)** (`✅ DONE & PUSHED` to `https://github.com/khallure/nodecraft`, tags `v1.1.0`, `v1.2.0`)
- **Tahap 6 (`v1.3` — Adaptive Pro Graph Engine & Reference Matcher v2):**
  - [x] **Fase 0 — LOG-Safe CST Capture & Camera Auto-Detection** (`✅ DONE`):
    - Added `engine/camera_detect.py` (O(1) QuickTime/MP4/MXF atom scanner + Resolve `GetClipProperty()` inspection + `detect_flat_log_frame` heuristic; verified ~23 ms detection on Panasonic DC-GH7 `V-Log/V-Gamut` `P1055548.MOV`).
    - Fixed `ResolveBridge.capture_source_frame_for_matching(preserve_cst=True)` & `set_nodecraft_bypass(..., exclude_labels=CST_LABELS)` so `CST IN` & `CST OUT` remain active (and auto-insert when missing) during source frame capture.
    - Wired auto-detection in `ui/main_window.py`, flat-LOG warning in `engine/matcher.py`, and `47/47` passing unit tests.
  - [x] **Fase 1 — Empirical `.drx` Complex Graph & Deep Corrector Schema Lab** (`✅ DONE`):
    - Archived 5 benchmark reference stills in `GRADING TEST/REFS/` (gitignored via `GRADING TEST/`).
    - Built `lab/capture_v13_graph_schemas.py` (`--analyze`, `--analyze-dir`, `--probe-live`) + captured 36 empirical `.drx` fixtures in `lab/exports/v13_schemas/` covering Parallel Mixer (`68`), Layer Mixer (`90` + Composite Modes), Key Mixer (`91`), RGB Splitter/Combiner (`117`/`116`), Key pipes (`16`/`64`), Primary/Log Wheels, Custom YRGB & HSL/Luma Curves, Qualifiers + Matte Blur + Key Gain/Invert, and RGB Mixer Monochrome Weights.
    - Built & verified `lab/verify_v13_roundtrip.py`: `--offline-validate` passed all 14 synthetic DAGs, live Resolve `20.3.2.9` verification passed all 6 suites (`T1 delta=0.04512`, `T2 Norm/Soft=0.07530 / Soft/Ovl=0.02411`, `T3 delta=0.06705`, `T4 KeyMix=0.08419 / KeyInv=0.07887`, `T5 YRGB=0.04301 / LvsS y=0.20->0.10897 vs y=0.80->0.05102 / HvH+Mix=0.17881`, `T6 8-node Showcase=0.03343`, plus `USER_MANUAL`-only reset) with live Node Graph visual QA (`dx >= 260, dy >= 220` layout verified) and documented full specs in `lab/SCHEMA_MAP.md` Section 10.
  - [ ] **Fase 2 — General DAG `.drx` Compiler & Auto-Layout 2D** (`🚀 Pisah ke chat baru (1-Klik Auto-Spawn)`)
  - [ ] **Fase 3 — Multi-Scale Reference DNA, Dynamic Topology Synthesizer & Live 2-Pass Closed-Loop Calibration** (`🚀 Pisah ke chat baru (1-Klik Auto-Spawn)`)

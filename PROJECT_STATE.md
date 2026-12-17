# Nodecraft — Project State

> Single source of truth across conversations. Keep concise and under 15 KB.

## 1. Project Identity
- **Name:** Nodecraft (`nodecraft`)
- **Version / Status:** `v1.1.0-dev` (Tahap 3 Offline Reference Color Matcher & Utilities **COMPLETE** -> Ready for Tahap 4 Packaging, Cross-Platform QA & GitHub Release)
- **Target Host:** DaVinci Resolve Studio `20.3.2+` (Windows & macOS; Free edition and Mac App Store sandboxed builds unsupported due to Resolve Scripting API restrictions)
- **Goal:** Personal daily color-grading accelerator + clean open-source GitHub release for fellow colorists.

## 2. Hard Architectural Locks
- **Output Constraint (STRICT):** **100% Native DaVinci Resolve Color Page Nodes.** Strictly **ZERO `.dctl`**, **ZERO `.dctle`**, and **ZERO `.cube` LUT** generation or dependency. Every node must remain natively editable inside Resolve's wheels, curves, ColorSlice, and native ResolveFX inspector.
- **UI Stack:** Floating **PySide6** panel (`python -m nodecraft`, ready for `Workspace ▸ Scripts ▸ Nodecraft`) + dark-neutral native Resolve aesthetic with `Grade` | `Match & Tools` tabs and instant `B/A` bypass.
- **Adaptive Node Tree (DWG Pipeline):**
  - **Mandatory Backbone:** `CST IN` (skipped if input is Rec.709) -> `BASE` (Exposure / Sat / WB) -> `TONE` (Contrast / Pivot / Highlights / Shadows) -> `CST OUT` (DWG -> Rec.709).
  - **Adaptive Modules (instantiated only when active or requested by Reference Color Matcher):**
    - Pre-CST: `NR`
    - Mid-pipeline: `COLOR` (7-band Color Slice), `SKIN` (dedicated native Color Slice Skin-band protection), `BW` (RGB Mixer Monochrome), `LOOK`, `HALATION`, `GLOW`
    - Post-CST OUT: `GRAIN`, `VIGNETTE`, `RATIO`, `SPLIT`
  - **User Node Preservation:** Existing manual user nodes on a clip (and their internal edges) are always retained intact; Nodecraft nodes wire serially to their right, and `B/A` bypass never touches user nodes.
- **Offline Reference Matcher (v1.1):** Deterministic local `numpy` + `Pillow` analyzer in exact Björn Ottosson **OkLab / OkLCh** space (`max_err < 1e-13`) — zero cloud APIs, zero ML weights.

## 3. Verified Resolve 20.3.2 SDK & `.drx` Facts
- **Live Flicker-Free APIs:**
  - `TimelineItem.SetCDL({"NodeIndex": "1", "Slope": ..., "Offset": ..., "Power": ..., "Saturation": ...})` (all 5 keys required)
  - `Graph.SetNodeEnabled(nodeIndex, isEnabled)` (instant module toggle + instant Before/After bypass across Nodecraft nodes only; settles in `~0.15–0.18s` for `ExportCurrentFrameAsStill` B/A capture with `0.00000` residual)
  - `Graph.GetNumNodes()`, `Graph.GetNodeLabel(nodeIndex)`, `Graph.GetToolsInNode(nodeIndex)`
- **Node-Graph Read / Write APIs:**
  - `Timeline.GrabStill()` -> `GalleryStillAlbum.ExportStills([still], folderPath, prefix, "drx")` (requires open Color Page **Gallery** panel; surfaces `GalleryClosedError`; cleans up temp stills in `finally`)
  - `Graph.ApplyGradeFromDRX(path, 0)` (fresh XML `DbId` UUIDs, `<ClipThumbnails/>`, `<HasCorrection>true</HasCorrection>`, monotonic `node_ids < in_id < out_id < conn_ids`, unique `edge_id` in `Graph.f8[*].f7`, `explicit_io_links=True`, `~0.30s` settle)
  - **Debounce:** `.drx`-backed sliders debounce `150 ms` + apply on `sliderReleased`; `SetCDL` and `SetNodeEnabled` run live.
- **Frame Capture:** `Project.ExportCurrentFrameAsStill(filePath)` is primary (full-HD RGB JPEG; `GetCurrentClipThumbnailImage()` can return `None` in single-clip Color Page states).
- **Verified `.drx` Schema (`lab/SCHEMA_MAP.md` & `engine/drx_engine.py`):**
  - Container: `<Gallery::GyStill>` XML + `<Body>` hex (`0x81` + Zstandard via stdlib `compression.zstd` + Protobuf).
  - Corrector scalars: Saturation (`100663301`), Offset/Slope/Power (`100663320..332`), RGB Mixer Mono (`2248147110 = 4`), Pivot/Contrast (`2248147136..137`), Highlights/Shadows/Temp/Tint (`2248147216..222`).
  - **Color Slice 7-band (`2248148486`, `f2.f24.f1[0..6]` + meta `3221225692 = 1`):** `Red, Skin, Yellow, Green, Cyan, Blue, Magenta` (`f1=1`, `f2=Density`, `f3=Sat`, `f4=-Hue`). Empirically verified directions: `+Temp` = `+OkLab b`, `+Tint` = `+OkLab a`, `+UI Hue` = `-OkLCh angle`, `+Density` = `-OkLab L`.
  - **Native `SKIN` Node:** Reuses verified Color Slice payload on band index `1` (`Skin`), placed right after `COLOR` in `MANAGED_ORDER`.
  - **Verified Camera CSTs (15 LOG + Rec.709 skip) & 3 Output CST gammas (`2.4`, `2.2`, `Rec.709-A`):** Sony, ARRI, Canon, Panasonic, Apple, BMD, Fujifilm, RED, DJI, Nikon.
  - **Verified ResolveFX Sliders (`OfxParamBag` `f64`/`varint`/`str`):** Halation `1.1`, Glow `1.8`, Film Grain `3.2`, Vignette `1.2`.

## 4. Local Environment & Production Layout
- **Python Runtime (LOCKED):** Official system **CPython `3.14.8`** `.venv` + `PySide6 6.12.1` (`Qt 6.12.1`) + `numpy 2.5.5` + `Pillow 13.0.0` + stdlib `compression.zstd`. Do **not** use standalone `uv` `cpython-3.12` (segfaults `0xC0000005` on `fusionscript.dll`).
- **Production Package (`src/nodecraft/`):**
  - `engine/{drx_engine.py,state.py,presets.py,planner.py,palette.py,matcher.py,resolve_bridge.py}`
  - `ui/{theme.py,widgets.py,match_panel.py,main_window.py}`
  - `app.py`, `__main__.py`
- **Tests (`tests/`):** `test_drx_engine.py`, `test_state_planner.py`, `test_presets_bridge.py`, `test_matcher_palette.py` (`26` unit tests passing).

## 5. Roadmap & Room Split Tags
- **Tahap 0 — Blueprint Lock & Project Scaffolding** (`✅ DONE`)
- **Tahap 1 — Fase 1 Prototype (Pure Native `.drx` Lab)** (`✅ DONE`)
- **Tahap 2 — Core Panel & Adaptive Node Builder (v1.0)** (`✅ DONE`)
- **Tahap 3 — Offline Reference Color Matcher & Utilities (v1.1)** (`✅ DONE`)
  - Built deterministic OkLab/OkLCh Reference Color Matcher (`engine/matcher.py`) with `Match Strength`, `Skin Protection` + native `SKIN` node, monochrome `BW` detection, and adaptive Film FX heuristics; deterministic 8-Color Palette extractor & Studio PNG Card export (`engine/palette.py`); instant `B/A` Resolve bypass + interactive/animated Before/After Split Preview with Side-by-Side PNG & Wipe GIF export (`ui/match_panel.py`); passed Gates A–E.
- **Tahap 4 — Packaging, Cross-Platform QA & GitHub Release** (`🚀 Pisah ke chat baru (1-Klik Auto-Spawn)` — **NEXT**)
  - Build 1-click installers (`installer/install.bat` for Windows, `installer/install.sh` for macOS) + Resolve `Workspace ▸ Scripts` launcher shim, clean `pyproject.toml` / `requirements.txt`, polished `README.md` with release screenshots, strict zero-leak audit, and v1.1 release tag.

## 6. Tahap 3 Verification Gate Summary
- [x] **Gate A (Runtime & Deps):** Installed `numpy 2.5.5` & `Pillow 13.0.0` into locked CPython `3.14.8` `.venv`; `lab/runtime_check.py` connects cleanly to Resolve `20.3.2.9` with zero ABI issues.
- [x] **Gate B (Unit Tests):** `26/26` tests passing (`17` Tahap 2 + `9` Tahap 3), verifying exact OkLab round-trip (`< 1e-11`), Golden Hour / Teal-Orange / Monochrome B&W / Skin Protection / Adaptive Vignette matching, deterministic 8-Color Palette + PNG/GIF exports, `SetNodeEnabled` B/A bypass safety, and PySide6 UI tabs.
- [x] **Gate C (Live Resolve QA):** Verified on `Nodecraft_Lab_Test` (`test_chart.mp4`): `USER_MANUAL` preserved across Color Film Match (`USER_MANUAL -> BASE -> TONE -> COLOR -> SKIN`), live `.drx` readback, B/A bypass (`0.1366` live delta), live 8-Color Palette extraction & PNG/GIF exports, Monochrome B&W Match (`0.00000` live chroma spread), Reset Nodecraft, and clean sandbox restore.
- [x] **Gate D (Visual QA):** Inspected PySide6 `Grade`, `Match & Tools` (top/bottom), `B/A` bypass active, exported 8-Color Palette Card PNG, Side-by-Side Before/After PNG (caught & fixed slash-title truncation bug), and live DaVinci Resolve Studio 20 Color Page node graph (`01 USER_MANUAL -> 02 BASE -> 03 TONE -> 04 COLOR -> 05 SKIN`).
- [x] **Gate E (Compile & Hygiene):** `py_compile` clean, `0` `.dctl`/`.dctle`/`.cube` files, `0` personal path leaks, `PROJECT_STATE.md` `< 15 KB`.

# Nodecraft — Project State

> Single source of truth across conversations. Keep concise and under 15 KB.

## 1. Project Identity
- **Name:** Nodecraft (`nodecraft`)
- **Version / Status:** `v1.0.0-dev` (Tahap 2 Core Panel & Adaptive Node Builder **COMPLETE** -> Ready for Tahap 3 Offline Reference Matcher & Utilities)
- **Target Host:** DaVinci Resolve Studio `20.3.2+` (Windows & macOS; Free edition and Mac App Store sandboxed builds unsupported due to Resolve Scripting API restrictions)
- **Goal:** Personal daily color-grading accelerator + clean open-source GitHub release for fellow colorists.

## 2. Hard Architectural Locks
- **Output Constraint (STRICT):** **100% Native DaVinci Resolve Color Page Nodes.** Strictly **ZERO `.dctl`**, **ZERO `.dctle`**, and **ZERO `.cube` LUT** generation or dependency. Every node must remain natively editable inside Resolve's wheels, curves, and native ResolveFX inspector.
- **UI Stack:** Floating **PySide6** panel (`python -m nodecraft`, ready for `Workspace ▸ Scripts ▸ Nodecraft`) + dark-neutral native Resolve aesthetic.
- **Adaptive Node Tree (DWG Pipeline):**
  - **Mandatory Backbone:** `CST IN` (skipped if input is Rec.709) -> `BASE` (Exposure / Sat / WB) -> `TONE` (Contrast / Pivot / Highlights / Shadows) -> `CST OUT` (DWG -> Rec.709).
  - **Adaptive Modules (instantiated only when active or requested by Reference Color Matcher):**
    - Pre-CST: `NR`
    - Mid-pipeline: `COLOR` (7-band Color Slice Hue/Sat/Density), `SKIN`, `BW` (RGB Mixer Monochrome), `LOOK` (Bleach / Faded Black / Film Curve), `HALATION`, `GLOW`
    - Post-CST OUT: `GRAIN`, `VIGNETTE`, `RATIO`, `SPLIT`
  - **User Node Preservation:** Existing manual user nodes on a clip (and their internal edges) are always retained intact; Nodecraft nodes wire serially to their right.
- **Offline Reference Matcher (Tahap 3 / v1.1):** Deterministic local image analyzer using `numpy` + `Pillow` in perceptual **OkLab / CIELAB** space that chooses adaptive node modules and writes editable native node parameters.

## 3. Verified Resolve 20.3.2 SDK & `.drx` Facts
- **Live Flicker-Free APIs:**
  - `TimelineItem.SetCDL({"NodeIndex": "1", "Slope": ..., "Offset": ..., "Power": ..., "Saturation": ...})` (1-based `NodeIndex`; **all 5 keys required** or Resolve returns `False`)
  - `Graph.SetNodeEnabled(nodeIndex, isEnabled)` (instant node bypass/toggle)
  - `Graph.GetNumNodes()`, `Graph.GetNodeLabel(nodeIndex)`, `Graph.GetToolsInNode(nodeIndex)`
- **Node-Graph Read / Write APIs:**
  - `Timeline.GrabStill()` -> `GalleryStillAlbum.ExportStills([still], folderPath, prefix, "drx")` (silently returns `False` when Resolve's **Gallery** panel is collapsed; surfaces actionable `GalleryClosedError`; cleans up temporary stills & sidecars in `finally`)
  - `Graph.ApplyGradeFromDRX(path, 0)` (fresh XML `DbId` UUIDs, cleared `<ClipThumbnails/>`, `<HasCorrection>true</HasCorrection>`, monotonic `node_ids < in_id < out_id < conn_ids`, unique `edge_id` in `Graph.f8[*].f7`, `explicit_io_links=True`, `~0.30s` settle before re-fetching graph)
  - **Debounce Requirement:** `.drx`-backed sliders debounce `150 ms` + apply on `sliderReleased`; `SetCDL` and `SetNodeEnabled` run live.
- **Frame Capture APIs:**
  - `Project.ExportCurrentFrameAsStill(filePath)` (verified writing non-empty JPEG stills)
  - `Timeline.GetCurrentClipThumbnailImage()` (RGB 8-bit base64 thumbnail for current Color Page clip)
- **Verified `.drx` Schema Expansion (`lab/SCHEMA_MAP.md` & `src/nodecraft/engine/drx_engine.py`):**
  - Container: `<Gallery::GyStill>` XML + `<Body>` hex (`0x81` prefix + Zstandard + Protobuf).
  - Corrector scalars: Saturation (`100663301`), Offset/Slope/Power (`100663320..332`), RGB Mixer Mono (`2248147110 = 4`), Pivot/Contrast (`2248147136..137`), Highlights/Shadows/Temp/Tint (`2248147216..222`).
  - **Color Slice 7-band (`2248148486`, `f2.f24.f1[0..6]` + meta `3221225692 = 1`):** `Red, Skin, Yellow, Green, Cyan, Blue, Magenta` with `f1=1`, `f2=Density` (`f32`), `f3=Sat` (`f32`), `f4=-Hue` (`f32`, sign-inverted relative to Resolve UI).
  - **ResolveFX `OfxParamBag.f5[*].f2` wire types:** `f2` = `f64` (`<d`, wire 1) for float sliders, `f3` = `varint` for bool/int, `f5` = UTF-8 `str` for enums.
  - **Verified Camera CSTs (15 LOG profiles + Rec.709 skip) & 3 Output CST gammas (`Rec.709 2.4`, `2.2`, `Rec.709-A`):** Sony S-Log3 (Cine & Standard), ARRI LogC3/LogC4, Canon Log 2/3, Panasonic V-Log, Apple Log, BMD Film Gen 5, Fujifilm F-Log/F-Log2/F-Gamut C, RED Log3G10, DJI D-Log, Nikon N-Log.
  - **Verified ResolveFX Sliders:** Halation `1.1` (`dyeReflStrength`, `dyeReflspread`, `isolationSharp`), Glow `1.8` (`threshold`, `spread`, `brightness`, `opacity`), Film Grain `3.2` (`filmGrainPresets="GRAIN_PRE_CUSTOM"`, `GrainStrength`, `GrainSize`, `Textureness`), Vignette `1.2` (`size`, `softness`, `transparency` mapped from UI `opacity = 1 - transparency`).

## 4. Local Environment & Production Layout
- **Python Runtime (LOCKED):** Official system **CPython `3.14.8`** `.venv` + `PySide6 6.12.1` (`Qt 6.12.1`) + stdlib `compression.zstd`. Do **not** use standalone `uv` `cpython-3.12` (segfaults `0xC0000005` on `fusionscript.dll`).
- **Production Package (`src/nodecraft/`):**
  - `engine/drx_engine.py`, `engine/state.py`, `engine/presets.py`, `engine/planner.py`, `engine/resolve_bridge.py`
  - `ui/theme.py`, `ui/widgets.py`, `ui/main_window.py`
  - `app.py`, `__main__.py`
- **Tests (`tests/`):** `test_drx_engine.py`, `test_state_planner.py`, `test_presets_bridge.py` (`17` tests covering 16+ `.drx` fixtures, Color Slice, OFX `f64`, planner, JSON presets, ResolveBridge error paths, and PySide6 UI sanity).

## 5. Roadmap & Room Split Tags
- **Tahap 0 — Blueprint Lock & Project Scaffolding** (`✅ DONE`)
- **Tahap 1 — Fase 1 Prototype (Pure Native `.drx` Lab)** (`✅ DONE`)
- **Tahap 2 — Core Panel & Adaptive Node Builder (v1.0)** (`✅ DONE`)
  - Diff-verified 15 LOG CST pairs, 3 Output CST gammas, Color Slice 7-band Hue/Sat/Density, and ResolveFX `f64` sliders; built full `src/nodecraft/` engine + PySide6 floating panel + JSON presets + JPEG export; passed Gates A–E.
- **Tahap 3 — Offline Reference Color Matcher & Utilities (v1.1)** (`🚀 Pisah ke chat baru (1-Klik Auto-Spawn)` — **NEXT**)
  - Build `engine/matcher.py` (OkLab/CIELAB reference analyzer + adaptive node selector + skin protection), 8-Color Dominant Palette strip/preview, and Animated Before/After Split (`SPLIT` / `SKIN` / `LOOK` native nodes).
- **Tahap 4 — Packaging, Cross-Platform QA & GitHub Release** (`🚀 Pisah ke chat baru (1-Klik Auto-Spawn)`)
  - Build 1-click installers (`installer/install.bat` for Windows, `installer/install.sh` for macOS), polished `README.md` with screenshots, strict zero-leak audit, and release tag.

## 6. Tahap 2 Verification Gate Summary
- [x] **Gate A (Unit Tests):** `17/17` tests passing (`unittest discover -s tests -v`), including lossless round-trip on all 16 baseline `.drx` fixtures.
- [x] **Gate B (`.drx` Schema Expansion):** Real Resolve `20.3.2.9` diffs verified via `lab/drx_diff.py` and documented in `lab/SCHEMA_MAP.md`.
- [x] **Gate C (Live Resolve QA):** Verified `USER_MANUAL` preservation, Rec.709 `CST IN` skip, full 11-node DWG adaptive stack, live `SetCDL`, instant `SetNodeEnabled`, live `.drx` readback, `ExportCurrentFrameAsStill` JPEG (`414.5 KB`), live `GalleryClosedError`, Reset Nodecraft, and clean sandbox reset.
- [x] **Gate D (Visual QA):** Inspected PySide6 panel screenshots (top/mid/bottom + chevron polish) and Resolve Color Page live native ColorSlice inspector & wired node pipes.
- [x] **Gate E (Compile & Hygiene):** `py_compile` clean, `0` `.dctl`/`.dctle`/`.cube` files, `0` personal path leaks, `PROJECT_STATE.md` `< 15 KB`.

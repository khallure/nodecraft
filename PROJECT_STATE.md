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
- **Node-Graph Read / Write APIs:** `GrabStill()` -> `ExportStills("drx")` (requires open Color Page **Gallery**; cleans temp stills in `finally`), `ApplyGradeFromDRX(path, 0)` (fresh XML `DbId` UUIDs, `<ClipThumbnails/>`, `<HasCorrection>true</HasCorrection>`, monotonic `node_ids < in_id < out_id < conn_ids`, unique `edge_id` in `Graph.f8[*].f7`, `explicit_io_links=True`, `~0.30s` settle).
- **Verified `.drx` Schema (`lab/SCHEMA_MAP.md` & `engine/drx_engine.py`):**
  - Container: `<Gallery::GyStill>` XML + `<Body>` hex (`0x81` + Zstd via stdlib `compression.zstd` + Protobuf).
  - Corrector scalars: Saturation (`100663301`), Offset/Slope/Power (`100663320..332`), RGB Mixer Mono (`2248147110 = 4`), Pivot/Contrast (`2248147136..137`), Highlights/Shadows/Temp/Tint (`2248147216..222`).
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
  - `engine/{drx_engine.py,state.py,presets.py,looks.py,color_picker.py,planner.py,palette.py,matcher.py,resolve_bridge.py}`
  - `ui/{theme.py,widgets.py,color_shifter_widget.py,match_panel.py,main_window.py}`
  - `app.py`, `__main__.py`, `__init__.py` (`__version__ = "1.2.0"`)
- **Tests (`tests/`):** `test_drx_engine.py`, `test_state_planner.py`, `test_presets_bridge.py`, `test_matcher_palette.py`, `test_packaging_installer.py`, `test_v12_film_looks_shifter.py` (`42` unit tests passing).

## 5. Roadmap & Verification Summary
- **Tahap 0–4 (`v1.0.0` -> `v1.1.0`)** (`✅ DONE & PUSHED` to `https://github.com/khallure/nodecraft`, tag `v1.1.0`)
- **Tahap 5 — Analog Film Lab, Built-In Looks & Eyedropper Color Shifter (`v1.2.0`)** (`✅ DONE`)
  - [x] **5A (`.drx` Schema Lab):** Verified `PARAM_COLOR_SLICE_CENTER = 2248148487` (`<7f`), `Film Look Creator 1.4` (`filmlook`), `Film Grain 3.2` stock enums, and `Transform 1.4` (`RATIO` crop) on Resolve `20.3.2.9`; documented in `lab/SCHEMA_MAP.md`.
  - [x] **5B (Engine):** Wired `ColorSlice.center`, `LookState`, `RatioState`, `GrainState.stock_preset`, 8 original Built-In Looks (`engine/looks.py`), and OkLCh Eyedropper (`engine/color_picker.py`), with 100% backward compatibility for `v1.0`/`v1.1` JSON presets.
  - [x] **5C (UI):** Added Built-In Looks + Intensity blender, inline `ColorShifterWidget` (`Pick`) + `Center` slider, `Film Character (LOOK Node)`, `Film Grain` stock dropdown, and `Aspect Matte (RATIO Node)`.
  - [x] **5D (Tests & Live QA):** `42/42` unit tests passing; live 11-node Resolve `20.3.2.9` verification (`USER_MANUAL -> CST IN -> BASE -> TONE -> COLOR -> SKIN -> LOOK -> HALATION -> CST OUT -> GRAIN -> RATIO`), live Sync-from-Clip hydration, live 2.39:1 `B/A` bypass (`110.29` vs `0.00`), Reset preserving `USER_MANUAL`, visual UI inspection, and clean restore to `Node 1`.

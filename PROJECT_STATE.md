# Nodecraft — Project State

> Single source of truth across conversations. Keep concise and under 15 KB.

## 1. Project Identity
- **Name:** Nodecraft (`nodecraft`)
- **Version / Status:** `v0.1.0-dev` (Tahap 1 Prototype Lab Complete -> Ready for Tahap 2 Core Panel)
- **Target Host:** DaVinci Resolve Studio `20.3.2+` (Windows & macOS; Free edition and Mac App Store sandboxed builds unsupported due to Resolve Scripting API restrictions)
- **Goal:** Personal daily color-grading accelerator + clean open-source GitHub release for fellow colorists.

## 2. Hard Architectural Locks
- **Output Constraint (STRICT):** **100% Native DaVinci Resolve Color Page Nodes.** Strictly **ZERO `.dctl`**, **ZERO `.dctle`**, and **ZERO `.cube` LUT** generation or dependency. Every node must remain natively editable inside Resolve's wheels, curves, and native ResolveFX inspector.
- **UI Stack:** Floating **PySide6** panel (`Workspace ▸ Scripts ▸ Nodecraft`) + dark-neutral native Resolve aesthetic.
- **Adaptive Node Tree (DWG Pipeline):**
  - **Mandatory Backbone:** `CST IN` (skipped if input is already Rec.709) -> `BASE` (Exposure / WB) -> `TONE` (Contrast / Pivot / Highlights / Shadows) -> `CST OUT` (DWG -> Rec.709).
  - **Adaptive Modules (instantiated only when active or requested by Reference Color Matcher):**
    - Pre-CST: `NR`
    - Mid-pipeline: `COLOR` (6-Vector / Color Slice), `SKIN`, `BW` (RGB Mixer Monochrome), `LOOK` (Bleach / Faded Black / Film Curve), `HALATION`, `GLOW`
    - Post-CST OUT: `GRAIN`, `VIGNETTE`, `RATIO`, `SPLIT`
  - **User Node Preservation:** Existing user nodes on a clip must always be retained when applying or updating Nodecraft nodes.
- **Offline Reference Matcher (v1.1):** Deterministic local image analyzer using `numpy` + `Pillow` in perceptual **OkLab / CIELAB** space that chooses adaptive node modules and writes editable native node parameters.

## 3. Verified Resolve 20.3.2 SDK Facts
Verified directly against `%PROGRAMDATA%\Blackmagic Design\DaVinci Resolve\Support\Developer\Scripting\README.txt` and `%PROGRAMDATA%\Blackmagic Design\DaVinci Resolve\Support\Developer\Workflow Integrations\README.txt`:
- **Live Flicker-Free APIs:**
  - `TimelineItem.SetCDL({"NodeIndex": "1", "Slope": ..., "Offset": ..., "Power": ..., "Saturation": ...})` (1-based `NodeIndex`; **all 5 keys required** or Resolve returns `False`)
  - `Graph.SetNodeEnabled(nodeIndex, isEnabled)` (instant node bypass/toggle)
  - `Graph.GetNumNodes()`, `Graph.GetNodeLabel(nodeIndex)`, `Graph.GetToolsInNode(nodeIndex)`
- **Node-Graph Read / Write APIs:**
  - `Timeline.GrabStill()` -> `GalleryStillAlbum.ExportStills([still], folderPath, prefix, "drx")` (silently returns `False` when Resolve's **Gallery** panel is collapsed; needs `~0.25-0.5s` settle after `GrabStill`)
  - `Graph.ApplyGradeFromDRX(path, gradeMode)` (`0` = No keyframes, `1` = Source TC aligned, `2` = Start frames aligned; requires fresh XML `DbId` UUIDs, cleared `<ClipThumbnails/>`, monotonic node/port/edge IDs + unique edge `f7`, and `~0.25-0.35s` settle before re-fetching `item.GetNodeGraph()`)
  - **Debounce Requirement:** Rapid consecutive calls to `ApplyGradeFromDRX` can flicker or trigger instability in Resolve 19/20; `.drx`-backed sliders debounce (~150 ms) or apply on slider release, while `SetCDL` and `SetNodeEnabled` run live.
- **Frame Capture APIs:**
  - `Project.ExportCurrentFrameAsStill(filePath)` (JPEG/PNG/etc. still export)
  - `Timeline.GetCurrentClipThumbnailImage()` (RGB 8-bit base64 thumbnail for current Color Page clip)
- **Format Research Reference (for Resolve XML/blob serialization patterns):** `theRealAi/drpEditor` (GitHub).

## 4. Local Environment & Known Pitfalls
- **Verified Host Tools:** DaVinci Resolve Studio `20.3.2.9`, Git, Node.js, FFmpeg `8.0.1`, NVIDIA CUDA Toolkit `12.9`.
- **Python Runtime (LOCKED):** Official system **CPython `3.14.8`** `.venv` + `PySide6 6.12.1` (`Qt 6.12.1`) + stdlib `compression.zstd` loads `fusionscript.dll` and connects live with zero errors (`lab/runtime_check.py`). Avoid standalone `uv` `cpython-3.12` (segfaults `0xC0000005` on `fusionscript.dll` import).
- **Verified `.drx` Wire Format (`lab/SCHEMA_MAP.md` & `lab/drx_proto.py`):** `<Gallery::GyStill>` XML (`Namespace::Tag`) with `<Body>` hex payload (`0x81` prefix byte + standard Zstandard frame + Protobuf graph wire message). Corrector param IDs (`100663301` Sat, `100663320..332` Offset/Slope/Power, `2248147110` RGB Mixer Mono `4`, `2248147136..137` Pivot/Contrast, `2248147216..222` Highlights/Shadows/Temp/Tint, `2248148486` Color Slice 7-slice) and ResolveFX plugins (`colorspacetransformv2` `1.4`, `filmgrain` `3.2`, `halationplugin` `1.1`, `glow` `1.8`, `vignette` `1.2`) captured directly from Resolve `20.3.2.9`.

## 5. Roadmap & Room Split Tags
- **Tahap 0 — Blueprint Lock & Project Scaffolding** (`✅ Kerjakan di chat ini` — **DONE**)
  - Created `AGENTS.md`, `PROJECT_STATE.md`, `README.md`, `.gitignore`, package skeleton, and initialized Git repo.
- **Tahap 1 — Fase 1 Prototype (Pure Native `.drx` Lab)** (`✅ DONE`)
  - Locked official CPython `3.14.8` `.venv` + `PySide6 6.12.1`; captured & diffed 16 real `.drx` exports (`lab/drx_diff.py`, `lab/SCHEMA_MAP.md`); verified lossless Protobuf merge preserving `USER_MANUAL` (`lab/drx_proto.py`, `lab/test_roundtrip_merge.py`); verified 3-control PySide6 prototype (`lab/prototype_panel.py`).
- **Tahap 2 — Core Panel & Adaptive Node Builder (v1.0)** (`🚀 Pisah ke chat baru (1-Klik Auto-Spawn)` — **NEXT**)
  - Build production `engine/resolve_bridge.py`, `engine/drx_engine.py`, Adaptive Node Planner, Camera CST library, Primary/Tone/6-Vector/BW/Film FX controls, JSON preset save/load, JPEG still export, and live Resolve visual QA.
- **Tahap 3 — Offline Reference Color Matcher & Utilities (v1.1)** (`🚀 Pisah ke chat baru (1-Klik Auto-Spawn)`)
  - Build `engine/matcher.py` (OkLab/CIELAB reference analyzer + adaptive node selector + skin protection), 8-Color Dominant Palette strip/preview, and Animated Before/After Split.
- **Tahap 4 — Packaging, Cross-Platform QA & GitHub Release** (`🚀 Pisah ke chat baru (1-Klik Auto-Spawn)`)
  - Build 1-click installers (`installer/install.bat` for Windows, `installer/install.sh` for macOS), polished `README.md` with screenshots, strict zero-leak audit, and release tag.

## 6. Tahap 1 Gate Results & Tahap 2 Next Backlog
- [x] **Gate 1 (Runtime Check):** Verified CPython `3.14.8` `.venv` + `PySide6 6.12.1` + `fusionscript.dll` (`lab/runtime_check.py`).
- [x] **Gate 2 (`.drx` Schema Diff Lab):** Captured 16 real `.drx` baselines and mapped `CST`, `Primary/CDL`, `WB`, `Tone`, `Color Slice`, `BW RGB Mixer`, and ResolveFX `Film Grain` / `Halation` / `Glow` / `Vignette` (`lab/drx_diff.py`, `lab/SCHEMA_MAP.md`).
- [x] **Gate 3 (Safe Round-Trip Merge):** Verified 16 lossless `.drx` round-trips, user-node preservation (`USER_MANUAL`), multi-node injection/update, and live Resolve UI graph wiring (`lab/test_roundtrip_merge.py`).
- [x] **Gate 4 (3-Control PySide6 Live Prototype):** Verified live `Exposure (EV)`, 150 ms debounced `WB Temp`, and instant `BW` node toggle in Resolve `20.3.2.9` + inspected rendered widget & Color Page node tree (`lab/prototype_panel.py`).
- [ ] **Tahap 2 Kickoff:** Port proven `lab/drx_proto.py` codec into `src/nodecraft/engine/`, build Adaptive Node Planner + Camera CST presets + full PySide6 UI + JSON preset save/load + JPEG still export.

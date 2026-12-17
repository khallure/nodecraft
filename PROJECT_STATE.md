# Nodecraft — Project State

> Single source of truth across conversations. Keep concise and under 15 KB.

## 1. Project Identity
- **Name:** Nodecraft (`nodecraft`)
- **Version / Status:** `v1.1.0` (**Tahap 0–4 COMPLETE** — Live on GitHub: `https://github.com/khallure/nodecraft`, tag `v1.1.0`)
- **Target Host:** DaVinci Resolve Studio `20.3.2+` (Windows & macOS; Free edition and Mac App Store sandboxed builds unsupported due to Resolve Scripting API restrictions)
- **Goal:** Personal daily color-grading accelerator + clean open-source GitHub release for fellow colorists.

## 2. Hard Architectural Locks
- **Output Constraint (STRICT):** **100% Native DaVinci Resolve Color Page Nodes.** Strictly **ZERO `.dctl`**, **ZERO `.dctle`**, and **ZERO `.cube` LUT** generation or dependency. Every node must remain natively editable inside Resolve's wheels, curves, ColorSlice, and native ResolveFX inspector.
- **UI Stack:** Floating **PySide6** panel (`nodecraft` / `python -m nodecraft` / `Workspace ▸ Scripts ▸ Nodecraft`) with dark-neutral native Resolve aesthetic, `Grade` | `Match & Tools` tabs, and instant `B/A` bypass.
- **Adaptive Node Tree (DWG Pipeline):**
  - **Mandatory Backbone:** `CST IN` (skipped if input is Rec.709) -> `BASE` (Exposure / Sat / WB) -> `TONE` (Contrast / Pivot / Highlights / Shadows) -> `CST OUT` (DWG -> Rec.709).
  - **Adaptive Modules (instantiated only when active or requested by Reference Color Matcher):**
    - Pre-CST: `NR`
    - Mid-pipeline: `COLOR` (7-band Color Slice), `SKIN` (dedicated native Color Slice Skin-band protection), `BW` (RGB Mixer Monochrome), `LOOK`, `HALATION`, `GLOW`
    - Post-CST OUT: `GRAIN`, `VIGNETTE`, `RATIO`, `SPLIT`
  - **User Node Preservation:** Existing manual user nodes on a clip (and their internal edges) are always retained intact; Nodecraft nodes wire serially to their right, and `B/A` bypass + `Reset` never touch user nodes.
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
- **Verified Resolve Utility Scripts Paths (Zero Admin/Sudo Required):**
  - Windows (user-scoped): `%APPDATA%\Blackmagic Design\DaVinci Resolve\Support\Fusion\Scripts\Utility\Nodecraft.py` (all-users optional: `%PROGRAMDATA%\Blackmagic Design\DaVinci Resolve\Fusion\Scripts\Utility\`)
  - macOS (user-scoped): `~/Library/Application Support/Blackmagic Design/DaVinci Resolve/Fusion/Scripts/Utility/Nodecraft.py` (all-users optional: `/Library/Application Support/Blackmagic Design/DaVinci Resolve/Fusion/Scripts/Utility/`)
  - Linux (user-scoped): `~/.local/share/DaVinciResolve/Fusion/Scripts/Utility/Nodecraft.py`

## 4. Local Environment & Production Layout
- **Python Runtime (LOCKED):** Official system **CPython `3.14.8`** `.venv` + `PySide6 6.12.1` (`Qt 6.12.1`) + `numpy 2.5.5` + `Pillow 13.0.0` + stdlib `compression.zstd` + editable `nodecraft 1.1.0`. Do **not** use standalone `uv` `cpython-3.12` (segfaults `0xC0000005` on `fusionscript.dll`).
- **Packaging & Installers:** `pyproject.toml`, `requirements.txt`, `LICENSE` (MIT), `CHANGELOG.md`, `.gitattributes`, `installer/{Nodecraft.py,install.bat,install.sh,uninstall.bat,uninstall.sh}`.
- **Production Package (`src/nodecraft/`):**
  - `engine/{drx_engine.py,state.py,presets.py,planner.py,palette.py,matcher.py,resolve_bridge.py}`
  - `ui/{theme.py,widgets.py,match_panel.py,main_window.py}`
  - `app.py`, `__main__.py`, `__init__.py` (`__version__ = "1.1.0"`)
- **Docs & Release Media (`docs/screenshots/`):** `panel_grade.png`, `panel_match_tools.png`, `palette_card_sample.png`, `resolve_native_nodes.png` (all visually inspected, zero leaks).
- **Tests (`tests/`):** `test_drx_engine.py`, `test_state_planner.py`, `test_presets_bridge.py`, `test_matcher_palette.py`, `test_packaging_installer.py` (`35` unit tests passing).

## 5. Roadmap & Room Split Tags
- **Tahap 0 — Blueprint Lock & Project Scaffolding** (`✅ DONE`)
- **Tahap 1 — Fase 1 Prototype (Pure Native `.drx` Lab)** (`✅ DONE`)
- **Tahap 2 — Core Panel & Adaptive Node Builder (v1.0)** (`✅ DONE`)
- **Tahap 3 — Offline Reference Color Matcher & Utilities (v1.1)** (`✅ DONE`)
- **Tahap 4 — Packaging, Cross-Platform Installers & GitHub Release (`v1.1.0`)** (`✅ DONE`)
  - Built PEP 621 `pyproject.toml`, `requirements.txt`, MIT `LICENSE`, `CHANGELOG.md`, `.gitattributes`, thin detached `installer/Nodecraft.py` Resolve shim (Python 3.6+ compatible, strips conflicting Resolve `PYTHONHOME`/`QT_PLUGIN_PATH`, spawns windowless `pythonw.exe` on Windows / `python3` on POSIX), 1-click Windows/macOS/Linux installers & preset-preserving uninstallers, 4 studio release screenshots in `docs/screenshots/`, polished `README.md`, and `9` packaging/launcher unit tests (`35/35` passing).
- **GitHub Release (`v1.1.0`)** (`✅ PUSHED` — `origin/main` & tag `v1.1.0` live at `https://github.com/khallure/nodecraft`)

## 6. Tahap 4 Verification Gate Summary
- [x] **Gate A (Packaging & Entrypoints):** Editable install (`pip install --no-deps -e .`) succeeded cleanly in locked CPython `3.14.8` `.venv` without modifying `PySide6`/`numpy`/`Pillow`; `nodecraft.exe --help`, `nodecraft.exe --version`, and `python -m nodecraft --help` all exit `0` reporting `v1.1.0`; `lab/runtime_check.py` connects cleanly to Resolve `20.3.2.9`.
- [x] **Gate B (Real Windows Installer & Launcher):** Ran `installer\install.bat --no-pause` end-to-end on Windows; verified `%APPDATA%\Nodecraft\install.json` and `%APPDATA%\Blackmagic Design\DaVinci Resolve\Support\Fusion\Scripts\Utility\Nodecraft.py`; verified real `pythonw.exe` launch via shim (`--wait --offline --auto-close-ms 800`, exit `0`, clean `launcher.log`); verified isolated `uninstall.bat` & `uninstall.sh` remove shim/metadata while preserving `presets/`.
- [x] **Gate C (Full Unit Test Suite):** `35/35` unit tests passing (`26` Tahap 2/3 + `9` Tahap 4 packaging/shim/line-ending/bash-syntax tests).
- [x] **Gate D (Release Screenshot Visual QA):** Visually inspected `panel_grade.png`, `panel_match_tools.png`, `palette_card_sample.png`, and `resolve_native_nodes.png` (showing full 7-node chain `01 USER_MANUAL -> 07 CST OUT` + live ColorSlice inspector on `05 COLOR`, zero taskbar/overlays/leaks); verified `Nodecraft_Lab_Test` restored cleanly to single `Node 1` with Gallery open.
- [x] **Gate E (Zero-Leak Release Audit):** `py_compile` clean across `src/`, `tests/`, `installer/Nodecraft.py`; `0` `.dctl`/`.dctle`/`.cube` files; `0` personal path/username leaks across all repo text files; strict LF on `*.sh` & CRLF on `*.bat`; `PROJECT_STATE.md` `< 15 KB`.

# Nodecraft — Project State

> Single source of truth across conversations. Keep concise and under 15 KB.

## Active work · v1.4.0b1 portrait lighting beta

- **Ready for user testing.** Match & Tools → Pro Adaptive DAG → Adaptive portrait lighting (default on). Open Gallery on the Color page. Start with Match Strength 75% and Skin Protection 65%. No AI tracking. Older matching paths remain available.
- **Scope.** Bright outdoor sources with camera and display transforms matched to warm, low-key portraits. Source skin, foliage, sky and reference lighting select the graph. Five-column layout after manual nodes. The golden variant applies three live CDL trims by managed label after import. Pass two adjusts background density. See `portrait_match.py` and `tests/test_portrait_match.py`.
- **Verification.** Windows, Resolve Studio 20.3.2.9, 66 tests. Two live reference grades on the isolated Match QA - Compact timeline. Gallery export failed, so the integration harness supplied a verified initial graph on that duplicate only. The panel still needs Gallery open. Five frames of the golden grade differed from the earlier study by 0.96–1.18 mean absolute RGB levels out of 255. Check the jawline and arms in motion. No macOS or cross-camera visual validation yet.
- **Continuity.** Preserve R3, R4 and the one-node source. The earlier R4 01 - Compact timeline is a comparison baseline. Local study materials remain ignored. Future work includes scene correction, grouped camera confirmation, intensity modes and batch recovery. Never infer Log from flatness or model alone.

## 1. Project Identity
- **Name:** Nodecraft (`nodecraft`)
- **Version / Status:** `v1.4.0b1` testing, `v1.3.0` stable (**Tahap 0–7 COMPLETE & RELEASED** — General DAG `.drx` Compiler, Multi-Scale Reference DNA, Pro Adaptive DAG Matcher, Live 2-Pass Closed-Loop Calibration & LOG-Safe Camera Auto-Detection verified live on DaVinci Resolve Studio `20.3.2.9`; remote `origin`: `https://github.com/khallure/nodecraft`)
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
- **Python Runtime (LOCKED):** Official system **CPython `3.14.8`** `.venv` + `PySide6 6.12.1` + `numpy 2.5.5` + `Pillow 13.0.0` + stdlib `compression.zstd` + editable `nodecraft 1.4.0b1`. Never use standalone `uv` `cpython-3.12` (segfaults `0xC0000005` on `fusionscript.dll`).
- **Production Package (`src/nodecraft/`):**
  - `engine/{drx_engine.py,dag_compiler.py,reference_dna.py,dag_matcher.py,portrait_match.py,state.py,presets.py,looks.py,color_picker.py,camera_detect.py,planner.py,palette.py,matcher.py,resolve_bridge.py}`
  - `ui/{theme.py,widgets.py,color_shifter_widget.py,match_panel.py,main_window.py}`
  - `app.py`, `__main__.py`, `__init__.py` (`__version__ = "1.4.0b1"`)
- **Tests (`tests/`):** `test_drx_engine.py`, `test_dag_compiler.py`, `test_dag_matcher.py`, `test_portrait_match.py`, `test_state_planner.py`, `test_presets_bridge.py`, `test_matcher_palette.py`, `test_packaging_installer.py`, `test_v12_film_looks_shifter.py`, `test_log_detection_bridge.py` (`66` unit tests passing, `0` skips).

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
  - [x] **Fase 2 — General DAG `.drx` Compiler & Auto-Layout 2D** (`✅ DONE`):
    - Built production `engine/dag_compiler.py`: declarative `DagNode` / `DagEdge` / `DagSpec` / `CompiledDag`, all 6 Resolve node types (`44`, `68`, `90` w/ 6 composite modes, `91`, `117`, `116`), RGB (`64`) & Key (`16`) pipes, multi-branch `Graph.f9`, tool-group routing (`1`/`2`/`9`), ResolveFX attachment (`DagNode.from_node_spec`), `build_cubic_bezier_spline` (`3k+1` & Custom YRGB `3k+2`), periodic `Hue vs *` wrapping, empirical `Lum vs Sat` sign helper, explicit `204472347` Key Input Invert default (`0=Inside`) & override, deterministic port-aware 2D auto-layout (`dx >= 260, dy >= 220`, zero wire crossings), and strict 6-invariant `validate_compiled_drx`.
    - Integrated `MANAGED_DAG_PREFIX = "NC:"` + `is_managed_label` + multi-branch `Graph.f9` scan + monotonic user-edge ID refresh in `engine/drx_engine.py`, and added `ResolveBridge.apply_dag(...)` with `set_nodecraft_bypass(..., exclude_labels=CST_LABELS)` & `reset_nodecraft()` parity.
    - Verified `53/53` offline unit tests (`tests/test_dag_compiler.py`) + live Resolve `20.3.2.9` 11-node DAG smoke & visual Node Graph QA (`USER_MANUAL -> CST IN -> BASE -> Parallel Mixer -> Layer Mixer(Softlight) + Blue Key -> Curves -> CST OUT`, graded delta `0.13229`, CST-safe bypass delta `0.11597`, zero overlaps/crossings, clean `USER_MANUAL`-only reset & baseline restore).
  - [x] **Fase 3 — Multi-Scale Reference DNA, Dynamic Topology Synthesizer & Live 2-Pass Closed-Loop Calibration** (`✅ DONE`):
    - Built `engine/reference_dna.py`: deterministic local OkLab/OkLCh DNA extractor (`16`-pt monotonic luma/sRGB Y profiles, black floor/white ceiling/slopes/roll-off/faded-black/sheen scores, 3-zone split-tone separation, 12-sector HSV-aligned circular hue profile, 5-zone `Lum vs Sat` bins, 7-band Color Slice stats, skin coverage/cast stability, monochrome RGB Mixer weights, FX heuristics) + `compute_dna_distance` breakdown (`total_score`, `tone_err`, `wb_split_err`, `chroma_err`, `hue_err`).
    - Built `engine/dag_matcher.py`: adaptive `DagGradePlan` -> native `DagSpec` synthesizer (`CST IN? -> BASE -> [3-Zone Split Parallel | Contrast Sheen Layer(Softlight/Overlay) | Skin Blue-Key Guard (204472347=0 Inside) | NC:CURVES (Custom Y, empirical Lum vs Sat, periodic Hue vs Hue/Sat) | COLOR | LOOK/HALATION/GLOW] -> CST OUT? -> GRAIN/VIGNETTE?`), monochrome minimal path (`BASE -> NC:CURVES -> BW` w/ RGB Mixer weights), exact `strength` rescaling (`0..1`), damped Pass 2 residual solver (`damping=0.55`), and `refine_dag_match_live(...)` with automatic no-regression safety guard (`d2 > d1 + 1e-4` -> revert to Pass 1).
    - Integrated `Match Mode` (`Pro Adaptive DAG` default vs `Classic Serial`) + `2-Pass Live Refine (closed-loop)` into `ui/match_panel.py` & `ui/main_window.py`, plus CST-safe `B/A` bypass (`exclude_labels=CST_LABELS`) and `Reset` across both modes.
    - Verified `58/58` offline unit tests (`tests/test_dag_matcher.py`, `0` failures, `0` skips), 5-reference offline benchmark (`73–122 ms/ref`, distinct adaptive topologies, all 6 Resolve invariants + `dx >= 260, dy >= 220`), live Resolve `20.3.2.9` 2-Pass Closed-Loop convergence (`ref_01`: `0.1797 -> 0.1312 -> 0.1045`, `-41.8%`; `ref_05`: `0.1572 -> 0.1044 -> 0.0908`, `-42.2%`; `USER_MANUAL` preserved, CST excluded on bypass, clean reset & baseline restore), and visual QA of live Resolve Node Graph + Viewer + crisp PySide6 Match panel.
  - [x] **Tahap 7 (`v1.3.0` Release Packaging & Docs)** (`✅ DONE & PUSHED`): Bumped `__init__.py` & `pyproject.toml` to `1.3.0`, updated `CHANGELOG.md` & `README.md`, verified `58/58` unit tests + CLI `--version`, tagged `v1.3.0`, and pushed `main` + tag to `origin`.

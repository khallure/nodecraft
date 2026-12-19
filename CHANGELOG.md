# Changelog

All notable changes to **Nodecraft** are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.4.0b1] - 2026-12-19

### Added
- Adaptive portrait lighting in Pro Adaptive DAG. Bright outdoor sources and warm low-key references can use separate skin, subject light and background paths, with optional foliage and sky keys.
- Compact five-column node positions relative to existing manual nodes. The golden variant applies three native CDL adjustments by managed label after import. If an adjustment fails, Nodecraft attempts to restore the exported grade.
- Portrait refinement adjusts scene density on the background path. The original subject controls survive the second pass. Skin selection uses color and brightness without tracking.

## [1.3.0] - 2026-12-18

### Added
- **General Non-Serial DAG `.drx` Compiler & 2D Auto-Layout (`engine/dag_compiler.py`):** Declarative multi-branch native DaVinci Resolve graph compiler supporting all 6 verified Resolve node types (`Corrector 44`, `Parallel Mixer 68`, `Layer Mixer 90` with `Normal`/`Multiply`/`Screen`/`Overlay`/`Softlight`/`Saturation` composite modes, `Key Mixer 91`, `RGB Splitter 117`, `RGB Combiner 116`), RGB green (`64`) & Key/Alpha blue (`16`) pipes, tool-group routing (`1`/`2`/`9`), Primary & Log Wheels, Custom YRGB & periodic HSL/Luma cubic Bezier curves (`3k+1` packing, empirical `Lum vs Sat` sign), Qualifiers + Matte Blur + Key I/O (`204472347=0` explicit Inside mask), deterministic 2D auto-layout (`dx >= 260, dy >= 220`, zero wire crossings), and strict 6-invariant `.drx` wire validation.
- **Multi-Scale Perceptual Reference DNA (`engine/reference_dna.py`):** Local deterministic OkLab/OkLCh extractor capturing 16-point monotonic tonal curves, black floor/white ceiling/roll-off/faded-black/contrast-sheen metrics, 3-zone split-tone separation (`Shadow`/`Mid`/`Highlight`), 12-sector HSV-aligned circular hue profiles, 5-zone `Lum vs Sat` profiles, 7-band Color Slice stats, skin isolation stability, monochrome RGB Mixer weights, and perceptual distance scoring (`compute_dna_distance`).
- **Pro Adaptive DAG Reference Matcher & Live 2-Pass Closed-Loop Calibration (`engine/dag_matcher.py`):** Reference-adaptive topology synthesizer that instantiates only the native DAG branches warranted by DNA deltas (3-Zone Split Parallel Mixer, Contrast Sheen Layer Mixer, Skin Protection Blue-Key Guard, Curves, Color Slice, Monochrome RGB Mixer, and optional native ResolveFX) with live `0–100%` strength scaling and 2-Pass Closed-Loop residual refinement (`damping = 0.55`) with an automatic no-regression safety guard.
- **LOG-Safe CST Capture & Camera Auto-Detection (`engine/camera_detect.py`):** O(1) QuickTime/MP4/MXF atom metadata scanner + Resolve clip-property inspection + flat-LOG detection heuristic so `CST IN` and `CST OUT` stay active (and auto-insert when missing) during source frame capture and `B/A` bypass.
- **Match & Tools UI Upgrade (`ui/match_panel.py`, `ui/main_window.py`):** Added **Match Mode** selector (`Pro Adaptive DAG` default vs `Classic Serial`), **2-Pass Live Refine (closed-loop)** toggle, live convergence diagnostics, automatic Before/After compare refresh, and CST-preserving `B/A` bypass across both modes.
- **Expanded Verification Suite:** Added `tests/test_log_detection_bridge.py`, `tests/test_dag_compiler.py`, and `tests/test_dag_matcher.py` (`58` automated unit tests, `0` skips).

## [1.2.0] - 2026-12-17

### Added
- **Built-In Curated Cinematic Looks (8 Native Node Recipes):** Added `src/nodecraft/engine/looks.py` with 8 original editable looks (*Clean Cinema*, *Amber Coast*, *Tungsten Noir*, *Bleach Print*, *Faded Matte*, *Soft Portrait*, *Nordic Cool*, *Silver Mono*) plus a live **Look Intensity (`0–100%`)** blender that strictly preserves the clip's Camera `CST IN` / `CST OUT` and `RATIO` framing.
- **Interactive Eyedropper Color Shifter & ColorSlice `Center`:** Added `src/nodecraft/engine/color_picker.py` and inline `ColorShifterWidget` (`Pick` toggle inside `COLOR SLICE`) to grab a live Resolve frame, sample any pixel via noise-resistant 5x5 median OkLCh math, auto-select the matching Resolve 7-Band ColorSlice band, and write the verified ColorSlice **`Center`** parameter (`param 2248148487`, packed `<7f`) directly to the native `COLOR` node.
- **Native `LOOK` Film Character Module (`Film Look Creator 1.4`):** Wired the reserved `LOOK` slot in `MANAGED_ORDER` (between `BW` and `HALATION`) with verified ResolveFX controls for Print Core profiles, Print Blend, **Bleach Bypass**, **Faded Blacks**, **Highlight Roll-Off**, Subtractive Saturation, **Split Tone** (amount/angle), **Analog Gate Weave**, and **Analog Flicker**.
- **Native Film Grain Stock Presets (`Film Grain 3.2`):** Added 10 verified native Resolve film stock presets (`8mm 50D/250D/500T`, `16mm 50D/250D/500T/Reversal`, `35mm 200T/400T/Reversal B&W`) alongside `Custom Sliders`.
- **Native `RATIO` Aspect Matte (`Transform 1.4`):** Wired the reserved `RATIO` slot (post-`VIGNETTE`) with one-click letterbox/pillarbox framing presets (`2.39:1 Scope`, `2.00:1 Univisium`, `1.85:1 Theatrical`, `1.66:1 European`, `4:3 Classic`, `1:1 Square`, `9:16 Vertical`) and `Edge Softness`, safely toggleable per clip without changing Timeline Project Settings.
- **Unit & Live QA Coverage:** Added `tests/test_v12_film_looks_shifter.py` (7 test suites covering `Center` round-trips, `LOOK`/`GRAIN`/`RATIO` hydration, v1.0/v1.1 JSON preset backward compatibility, all 8 built-in looks, OkLCh eyedropper mapping, and PySide6 UI controls).

## [1.1.0] - 2026-12-17

### Added
- **Offline Reference Color Matcher (OkLab / OkLCh):** Deterministic local reference still matcher (`numpy` + `Pillow`, zero cloud APIs or ML weights) that analyzes exposure, contrast/pivot/highlights/shadows, white balance (Temp/Tint), saturation, 7-band Color Slice hue/saturation/density vectors, monochrome B&W detection, and optional film FX heuristics, writing 100% native editable Color Page nodes.
- **Skin-Tone Protection & Native `SKIN` Node:** Perceptual OkLCh Fitzpatrick I–VI skin-region detection that dampens global color casts on skin and inserts a dedicated native **`SKIN`** Color Slice node right after `COLOR` in DaVinci Wide Gamut (DWG) order.
- **8-Color Perceptual Palette & Studio Card Export:** Seeded deterministic OkLab K-Means++ palette extraction from either the live Resolve frame or a loaded reference still, sortable by Luminance, Dominance, or Hue, with one-click `#HEX` clipboard copy and `1600px` dark-neutral PNG Palette Card export.
- **Before / After Bypass & Interactive Split Comparison:** Instant flicker-free `B/A` toggle (`SetNodeEnabled` on Nodecraft nodes only, preserving manual user nodes), interactive draggable & animated split-wipe preview, plus Side-by-Side PNG and animated Wipe GIF export.
- **Standard Packaging & Cross-Platform 1-Click Installers:** PEP 621 `pyproject.toml`, `requirements.txt`, MIT `LICENSE`, detached `Workspace ▸ Scripts ▸ Nodecraft` launcher shim (`installer/Nodecraft.py`), and Windows (`install.bat` / `uninstall.bat`) + macOS/Linux (`install.sh` / `uninstall.sh`) setup scripts with strict Python 3.14+ pre-flight checks.
- **Documentation & Visual Showcase:** Publication-grade `README.md` with release screenshots in `docs/screenshots/`.

### Changed
- Added `v1.1.0` version banner to CLI `--help` output and `--version` flag to `nodecraft` / `python -m nodecraft`.

## [1.0.0] - 2026-12-16

### Added
- **100% Native Node Engine (Zero DCTL, Zero `.cube` LUT):** Lossless DaVinci Resolve 20.3+ `.drx` XML/Zstd/Protobuf codec and adaptive node graph planner that preserves all pre-existing manual user nodes and their internal wiring.
- **Adaptive DaVinci Wide Gamut (DWG) Pipeline:** Strict color-science ordering (`CST IN -> BASE -> TONE -> COLOR -> BW -> HALATION -> GLOW -> CST OUT -> GRAIN -> VIGNETTE`), dynamically instantiating only active modules.
- **16 Verified Camera Input & 3 Output CST Profiles:** Rec.709 skip + 15 round-trip verified LOG profiles (Sony S-Log3, ARRI LogC3/LogC4, Canon Log 2/3, Panasonic V-Log, Apple Log, BMD Film Gen 5, Fujifilm F-Log/F-Log2/F-Gamut C, RED Log3G10, DJI D-Log, Nikon N-Log) and Rec.709 Gamma 2.4 / Gamma 2.2 / Rec.709-A outputs.
- **Floating Dark-Neutral PySide6 Panel:** Collapsible sections, always-on-top pin toggle, active clip node strip, one-click Sync from Clip, non-destructive Nodecraft Reset, portable cross-platform JSON user presets, and direct JPEG still export via `ExportCurrentFrameAsStill`.
- **Hybrid Flicker-Free Bridge:** Live `SetCDL` for Exposure & Saturation, instant `SetNodeEnabled` for module bypasses, and `150 ms` debounced `.drx` merging for Tone, White Balance, 7-band Color Slice, CST, and native ResolveFX.

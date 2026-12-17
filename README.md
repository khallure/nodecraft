# Nodecraft

**Slider-driven color grading for DaVinci Resolve Studio that builds 100% native, editable Color Page node trees.**

> **Zero DCTL. Zero `.cube` LUTs.** Every adjustment Nodecraft makes creates and updates real DaVinci Resolve nodes—so you can click any node in the Color Page and inspect or tweak native wheels, curves, ColorSlice, and native ResolveFX anytime.

![Status](https://img.shields.io/badge/status-v1.1.0--dev-neutral)
![Target](https://img.shields.io/badge/DaVinci%20Resolve%20Studio-20.3%2B-neutral)
![UI](https://img.shields.io/badge/UI-PySide6-neutral)

---

## Core Philosophy

Most slider panels wrap baked LUTs or custom shaders that hide your grade inside black-box plugins. **Nodecraft** flips that around:

1. **100% Native Nodes:** Exposure, Saturation, White Balance, Contrast/Pivot/Highlights/Shadows, 7-band Color Slice, Monochrome RGB Mixer, Camera & Output CSTs, and Film ResolveFX are all native DaVinci Resolve nodes.
2. **Adaptive Node Tree:** Every shot doesn't need the exact same 12-node stack. Nodecraft maintains a scientifically ordered **DaVinci Wide Gamut (DWG)** backbone and dynamically inserts only the modules active for your look—while preserving any manual nodes you already built on the clip.
3. **Cross-Platform Parity:** Built in Python + **PySide6** using the official DaVinci Resolve Studio Scripting API for identical behavior on **Windows** and **macOS**.

---

## Adaptive Node Tree Architecture

### Mandatory Backbone (Color-Science Order)
1. **`CST IN`** — Camera LOG to DaVinci Wide Gamut / Intermediate *(auto-skipped for Rec.709 footage; 15 verified LOG camera profiles included)*
2. **`BASE`** — Live CDL Exposure & Saturation + White Balance (Temp / Tint)
3. **`TONE`** — Contrast, Pivot, Highlights & Shadows
4. **`CST OUT`** — DaVinci Wide Gamut to Rec.709 *(Gamma 2.4, Gamma 2.2, or Rec.709-A)*

### Adaptive Modular Nodes *(inserted only when needed)*
- **Pre-CST:** `NR` *(Noise Reduction)*
- **Mid-Pipeline (`TONE` -> `CST OUT`):** `COLOR` *(7-Band Color Slice: Hue, Saturation, Density)*, `SKIN` *(Skin Protection)*, `BW` *(Monochrome / RGB Mixer)*, `LOOK` *(Bleach / Faded Black / Film Curve)*, `HALATION` *(Strength / Spread / Threshold)*, `GLOW` *(Gain / Spread / Threshold / Opacity)*
- **Post-Output (after `CST OUT`):** `GRAIN` *(Film Grain: Strength / Size / Texture)*, `VIGNETTE` *(Size / Softness / Opacity)*, `RATIO` *(aspect matte)*, `SPLIT` *(Before/After comparison)*

---

## Features in v1.0 (Tahap 2)

- **Floating Dark-Neutral PySide6 Panel:** Collapsible sections, always-on-top pin toggle, active clip node strip (`USER -> CST IN -> BASE -> ...`), one-click **Sync from Clip**, and **Reset** (removes only Nodecraft nodes while keeping manual user nodes intact).
- **16 Verified Input Profiles:** Rec.709 (skip `CST IN`) + Sony S-Log3 (S-Gamut3.Cine & S-Gamut3), ARRI LogC3 & LogC4, Canon Log 2 & 3, Panasonic V-Log, Apple Log, Blackmagic Film Gen 5, Fujifilm F-Log / F-Log2 / F-Gamut C, RED Log3G10, DJI D-Log, and Nikon N-Log.
- **Hybrid Live + Debounced Sync:** Instant flicker-free `SetCDL` for Exposure & Saturation, instant `SetNodeEnabled` for module bypass toggles, and `150 ms` debounced lossless `.drx` merging for Tone, WB, Color Slice, CST, and Film ResolveFX.
- **JSON User Presets & JPEG Still Export:** Save/load/delete portable `.json` looks in your OS user config directory and export the current Color Page frame directly as a JPEG still via `ExportCurrentFrameAsStill`.

## Features in v1.1 (Tahap 3)

- **Offline Reference Color Matcher (OkLab):** Load any local reference still (`.jpg`, `.png`, `.tif`, `.webp`) and match the active Resolve clip deterministically in perceptual **OkLab / OkLCh** space (`numpy` + `Pillow`, zero cloud APIs or ML weights). Automatically adapts exposure, contrast/pivot/highlights/shadows, WB Temp/Tint, saturation, 7-band Color Slice vectors, monochrome `BW` detection, and optional film FX heuristics—writing 100% native editable nodes.
- **Skin-Tone Protection & Native `SKIN` Node:** Detects Fitzpatrick I–VI skin-tone regions in OkLCh, dampens aggressive global casts on skin, and can insert a dedicated native **`SKIN`** Color Slice node right after `COLOR` in DWG order so colorists can tweak or bypass skin protection independently.
- **8-Color Dominant Palette & Studio Card Export:** Deterministic seeded OkLab K-Means++ palette extraction from either the live Resolve frame or a reference still, sortable by Luminance, Dominance, or Hue, with one-click single/all `#HEX` clipboard copy and clean `1600px` dark-neutral PNG Palette Card export.
- **Before / After Bypass & Interactive Split Comparison:** One-click flicker-free **`B/A`** bypass toggle (`SetNodeEnabled` on Nodecraft nodes only, leaving manual user nodes intact), plus an interactive draggable & animated Before/After split-wipe preview with Side-by-Side PNG and animated Wipe GIF export.

---

## Requirements & Running Locally

- **DaVinci Resolve Studio 20.3+** downloaded directly from Blackmagic Design *(Free edition and sandboxed Mac App Store builds do not allow external/workspace scripting)*.
- Enable **Preferences ▸ System ▸ General ▸ External scripting using ▸ Local**, and keep the Color Page **Gallery** panel open for `.drx` node syncing.
- **Windows** or **macOS** with **Python 3.14+**, **PySide6**, **numpy**, and **Pillow**.

```bash
# Run the floating panel from repository root
PYTHONPATH=src python -m nodecraft

# Run unit tests
python -m unittest discover -s tests -v
```

---

## Development Roadmap

- [x] **Tahap 0 — Blueprint Lock & Scaffolding** (`AGENTS.md`, `PROJECT_STATE.md`, repository structure)
- [x] **Tahap 1 — Native `.drx` Prototype Lab** (Python/PySide6 compatibility, real Resolve 20.3 `.drx` diff mapping, safe user-node merge round-trip, 3-control live prototype)
- [x] **Tahap 2 — Core Panel & Adaptive Node Builder (v1.0)** (Full PySide6 panel, 15 LOG camera CST presets + 3 output gammas, primary/tone/7-band Color Slice/B&W/Film ResolveFX sliders, JSON presets, JPEG still export)
- [x] **Tahap 3 — Offline Reference Matcher & Utilities (v1.1)** (Local OkLab/CIELAB still matcher with adaptive node selection + skin protect & native `SKIN` node, 8-color palette generator & PNG card export, instant B/A bypass & animated split comparison)
- [ ] **Tahap 4 — Installers & Release** (One-click Windows/macOS setup scripts, documentation, v1.1 release)

---

*Active development (`v1.1.0-dev`).*

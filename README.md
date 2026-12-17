# Nodecraft

**Slider-driven color grading for DaVinci Resolve Studio that builds 100% native, editable Color Page node trees.**

> **Zero DCTL. Zero `.cube` LUTs.** Every adjustment Nodecraft makes creates and updates real DaVinci Resolve nodes—so you can click any node in the Color Page and inspect or tweak native wheels, curves, and native ResolveFX anytime.

![Status](https://img.shields.io/badge/status-v0.1.0--dev-neutral)
![Target](https://img.shields.io/badge/DaVinci%20Resolve%20Studio-20.3%2B-neutral)
![UI](https://img.shields.io/badge/UI-PySide6-neutral)

---

## Core Philosophy

Most slider panels wrap baked LUTs or custom shaders that hide your grade inside black-box plugins. **Nodecraft** flips that around:

1. **100% Native Nodes:** Exposure, White Balance, Contrast, Highlights/Shadows, 6-Vector color shifts, Monochrome B&W, Camera CSTs, and Film effects are all native Resolve nodes.
2. **Adaptive Node Tree:** Every shot doesn't need the exact same 12-node stack. Nodecraft maintains a scientifically ordered **DaVinci Wide Gamut (DWG)** backbone and dynamically inserts only the modules active for your look—while preserving any manual nodes you already built on the clip.
3. **Cross-Platform Parity:** Built in Python + **PySide6** using the official DaVinci Resolve Studio Scripting API for identical behavior on **Windows** and **macOS**.

---

## Adaptive Node Tree Architecture

### Mandatory Backbone (Color-Science Order)
1. **`CST IN`** — Camera LOG to DaVinci Wide Gamut / Intermediate *(auto-skipped for Rec.709 footage)*
2. **`BASE`** — Exposure & White Balance (Temp / Tint)
3. **`TONE`** — Contrast, Pivot, Highlights & Shadows
4. **`CST OUT`** — DaVinci Wide Gamut to Rec.709

### Adaptive Modular Nodes *(inserted only when needed)*
- **Pre-CST:** `NR` *(Noise Reduction)*
- **Mid-Pipeline (`TONE` -> `CST OUT`):** `COLOR` *(6-Vector / Color Slice)*, `SKIN` *(Skin Protection)*, `BW` *(Monochrome / RGB Mixer)*, `LOOK` *(Bleach / Faded Black / Film Curve)*, `HALATION`, `GLOW`
- **Post-Output (after `CST OUT`):** `GRAIN`, `VIGNETTE`, `RATIO` *(aspect matte)*, `SPLIT` *(Before/After comparison)*

---

## Requirements

- **DaVinci Resolve Studio 20.3+** downloaded directly from Blackmagic Design *(Free edition and sandboxed Mac App Store builds do not allow external/workspace scripting)*.
- **Windows** or **macOS**.
- **Python** + **PySide6** *(installer script planned for v1.0)*.

---

## Development Roadmap

- [x] **Tahap 0 — Blueprint Lock & Scaffolding** (`AGENTS.md`, `PROJECT_STATE.md`, repository structure)
- [x] **Tahap 1 — Native `.drx` Prototype Lab** (Python/PySide6 compatibility, real Resolve 20.3 `.drx` diff mapping, safe user-node merge round-trip, 3-control live prototype)
- [ ] **Tahap 2 — Core Panel & Adaptive Node Builder (v1.0)** (Full PySide6 panel, camera CST presets, primary/tone/6-vector/B&W/film modules, JSON presets, JPEG still export)
- [ ] **Tahap 3 — Offline Reference Matcher & Utilities (v1.1)** (Local OkLab/CIELAB still matcher with adaptive node selection + skin protect, 8-color palette generator, animated before/after split)
- [ ] **Tahap 4 — Installers & Release** (One-click Windows/macOS setup scripts, documentation, v1.0 release)

---

*Currently in active prototyping (`v0.1.0-dev`).*

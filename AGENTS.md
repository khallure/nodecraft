# Nodecraft — Project Agent Contract

Always read `@PROJECT_STATE.md` at session start. Update `PROJECT_STATE.md` after every completed milestone, architectural decision, or before `/compact` or chat handoff.

## Non-Negotiable Rules

### 1. 100% Native Nodes Only (STRICT BAN on DCTL & LUT)
- Output must **NEVER** generate, write, or rely on `.dctl`, `.dctle`, or `.cube` LUT files.
- Every color and film adjustment must live inside real, editable native DaVinci Resolve Color Page nodes so colorists can click any node and inspect or tweak Resolve's native wheels, curves, and native ResolveFX directly.

### 2. Adaptive Node Tree Architecture (DWG Color Science)
- **Mandatory Backbone (order is sacred):**
  `CST IN` (when source is LOG) -> `BASE` (Exposure & White Balance) -> `TONE` (Contrast, Pivot, Highlights, Shadows) -> `CST OUT` (DaVinci Wide Gamut -> Rec.709).
- **Adaptive Modular Nodes (created ONLY when needed by slider activation or Reference Color Matcher, placed in strict color-science order):**
  - Pre-CST: `NR` (Noise Reduction)
  - Mid-pipeline (between `TONE` and `CST OUT`): `COLOR` (6-Vector Hue/Sat or Color Slice), `SKIN` (Skin Tone Protection), `BW` (Monochrome / RGB Mixer), `LOOK` (Bleach Bypass / Faded Black / Film Curve), `HALATION`, `GLOW`
  - Post-`CST OUT`: `GRAIN`, `VIGNETTE`, `RATIO`, `SPLIT` (Before/After)
- **User Node Safety:** Never wipe pre-existing manual user nodes on a clip; merge/preserve them cleanly.

### 3. Stack & Cross-Platform OS Parity
- **UI:** Floating **PySide6** panel launched via `Workspace ▸ Scripts ▸ Nodecraft`.
- **Bridge:** Official DaVinci Resolve Studio 20+ Scripting API (`SetCDL`, `SetNodeEnabled`, `ExportStills("drx")`, `ApplyGradeFromDRX`, `ExportCurrentFrameAsStill`), plus debounced `.drx` updates to prevent flicker/crashes.
- **Offline Matcher:** Deterministic local Python (`numpy` + `Pillow` in OkLab/CIELAB). Zero cloud APIs or multi-GB ML weights.
- **OS Parity:** Identical Windows and macOS behavior; zero OS-specific hacks.

### 4. Zero Leaks & Open-Source Hygiene
- Zero external reference names, third-party product copy, personal local paths, telemetry, or paid lockouts anywhere in repository files or exports.
- All UI copy, code, comments, and documentation in clean English; chat with the user in concise everyday Indonesian.

### 5. No Guessing `.drx` Schemas & Roadmap Split Gate
- Never hardcode undocumented `.drx` XML or binary/hex structures without diff-verifying real `.drx` exports from DaVinci Resolve 20.3.2 first.
- Keep roadmap milestones tagged with `✅ Kerjakan di chat ini` vs `🚀 Pisah ke chat baru (1-Klik Auto-Spawn)`.

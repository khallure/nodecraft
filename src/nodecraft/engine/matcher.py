"""Deterministic offline OkLab Reference Color Matcher for Nodecraft.

Analyzes a Source Frame and a Reference Still purely locally using `numpy` and
`Pillow` in Björn Ottosson's perceptual OkLab / OkLCh space — zero cloud APIs,
zero ML weight downloads, and 100% reproducible native Resolve node outputs.

Every Resolve parameter transfer sign (`Temp`, `Tint`, `Color Slice Hue`,
`Color Slice Density`, `Contrast`, `Highlights`, `Shadows`) is aligned with
verified live DaVinci Resolve Studio 20.3.2.9 behavior.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from nodecraft.engine.camera_detect import detect_flat_log_frame
from nodecraft.engine.drx_engine import COLOR_SLICE_ORDER
from nodecraft.engine.palette import (
    ColorPalette,
    ImageInput,
    extract_palette,
    load_rgb_array,
    oklab_to_oklch,
    srgb_to_linear,
    srgb_to_oklab,
)
from nodecraft.engine.planner import plan_node_specs
from nodecraft.engine.state import (
    DEFAULT_PIVOT,
    BaseState,
    BwState,
    ColorManagementState,
    ColorSliceBandState,
    ColorSliceState,
    FilmFxState,
    GlowState,
    GradeState,
    GrainState,
    HalationState,
    LookState,
    RatioState,
    SkinState,
    ToneState,
    VignetteState,
)

# Verified OkLCh 7-band hue partitions covering the full 360-degree hue circle.
# Centers match sRGB primaries/secondaries and Fitzpatrick I-VI skin tones.
_BAND_SECTORS: dict[str, tuple[float, float, float]] = {
    # name: (start_deg, end_deg, center_deg) — start > end wraps across 360->0.
    "Red": (352.0, 42.0, 22.0),
    "Skin": (42.0, 78.0, 56.0),
    "Yellow": (78.0, 126.0, 102.0),
    "Green": (126.0, 174.0, 148.0),
    "Cyan": (174.0, 234.0, 204.0),
    "Blue": (234.0, 298.0, 266.0),
    "Magenta": (298.0, 352.0, 326.0),
}

_BAND_NEIGHBORS: dict[str, tuple[str, str]] = {
    "Red": ("Magenta", "Skin"),
    "Skin": ("Red", "Yellow"),
    "Yellow": ("Skin", "Green"),
    "Green": ("Yellow", "Cyan"),
    "Cyan": ("Green", "Blue"),
    "Blue": ("Cyan", "Magenta"),
    "Magenta": ("Blue", "Red"),
}


def _clamp(val: float, lo: float, hi: float) -> float:
    if not math.isfinite(val):
        return lo
    return max(lo, min(hi, float(val)))


def _lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def _wrap_angle_deg(delta_deg: float) -> float:
    """Wrap an angular difference in degrees cleanly into `[-180, +180]`."""
    return ((delta_deg + 180.0) % 360.0) - 180.0


def _in_sector_mask(h_deg: np.ndarray, start: float, end: float) -> np.ndarray:
    if start < end:
        return (h_deg >= start) & (h_deg < end)
    return (h_deg >= start) | (h_deg < end)


def _box_blur_3x3(plane: np.ndarray) -> np.ndarray:
    """Fast deterministic 3x3 mean filter using numpy edge padding."""
    p = np.pad(plane, 1, mode="edge")
    return (
        p[:-2, :-2] + p[:-2, 1:-1] + p[:-2, 2:]
        + p[1:-1, :-2] + p[1:-1, 1:-1] + p[1:-1, 2:]
        + p[2:, :-2] + p[2:, 1:-1] + p[2:, 2:]
    ) / 9.0


def _box_blur_multi(plane: np.ndarray, passes: int = 3) -> np.ndarray:
    out = plane
    for _ in range(max(1, passes)):
        out = _box_blur_3x3(out)
    return out


# ---------------------------------------------------------------------------
# Typed Analysis & Match Result Dataclasses
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class BandStats:
    """Per-band perceptual OkLCh color distribution for one Resolve Color Slice sector."""

    name: str
    coverage: float       # fraction of total pixels [0..1]
    mean_L: float         # OkLab lightness [0..1]
    mean_C: float         # OkLCh chroma
    mean_hue_deg: float   # circular chroma-weighted hue [0..360)


@dataclass(frozen=True)
class ImageStats:
    """Comprehensive local perceptual OkLab/OkLCh statistics of an image."""

    width: int
    height: int
    mean_L: float
    std_L: float
    p05_L: float
    p10_L: float
    p25_L: float
    p50_L: float
    p75_L: float
    p90_L: float
    p95_L: float
    mid_linear_luma: float
    mean_C: float
    p75_C: float
    p90_C: float
    is_monochrome: bool
    wb_a: float
    wb_b: float
    global_a: float
    global_b: float
    skin_coverage_pct: float
    skin_mean_L: float
    skin_mean_C: float
    skin_mean_hue_deg: float
    bands: dict[str, BandStats]
    vignette_falloff: float
    glow_score: float
    halation_score: float
    grain_score: float


@dataclass(frozen=True)
class MatchDiagnostics:
    """Human-readable summary and metrics explaining how a match was constructed."""

    source_luma_p50: float
    reference_luma_p50: float
    source_chroma_p75: float
    reference_chroma_p75: float
    source_skin_pct: float
    reference_skin_pct: float
    reference_is_monochrome: bool
    skin_protect_applied: bool
    strength: float
    skin_protect: float
    planned_nodes: tuple[str, ...]
    summary_lines: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_luma_p50": round(self.source_luma_p50, 4),
            "reference_luma_p50": round(self.reference_luma_p50, 4),
            "source_chroma_p75": round(self.source_chroma_p75, 4),
            "reference_chroma_p75": round(self.reference_chroma_p75, 4),
            "source_skin_pct": round(self.source_skin_pct, 2),
            "reference_skin_pct": round(self.reference_skin_pct, 2),
            "reference_is_monochrome": self.reference_is_monochrome,
            "skin_protect_applied": self.skin_protect_applied,
            "strength": round(self.strength, 3),
            "skin_protect": round(self.skin_protect, 3),
            "planned_nodes": list(self.planned_nodes),
            "summary_lines": list(self.summary_lines),
        }


@dataclass(frozen=True)
class MatchResult:
    """Complete output of an offline Reference Color Match."""

    grade_state: GradeState       # Ready to apply at requested `strength`
    full_state: GradeState        # Unblended 100% match for instant Strength rescaling
    diagnostics: MatchDiagnostics
    source_stats: ImageStats
    reference_stats: ImageStats
    source_palette: ColorPalette
    reference_palette: ColorPalette


# ---------------------------------------------------------------------------
# Perceptual Image Analyzer
# ---------------------------------------------------------------------------


def analyze_image(source: ImageInput, *, max_dim: int = 256) -> ImageStats:
    """Compute deterministic OkLab/OkLCh tonal, chromatic, skin, and FX statistics."""
    pil_full, rgb = load_rgb_array(source, max_dim=max_dim)
    h, w, _ = rgb.shape
    total_px = float(max(1, h * w))

    lin = srgb_to_linear(rgb)
    lin_y = 0.2126 * lin[..., 0] + 0.7152 * lin[..., 1] + 0.0722 * lin[..., 2]
    lab = srgb_to_oklab(rgb)
    lch = oklab_to_oklch(lab)

    L = lab[..., 0]
    a = lab[..., 1]
    b = lab[..., 2]
    C = lch[..., 1]
    H = lch[..., 2]

    L_flat = L.ravel()
    C_flat = C.ravel()
    p05, p10, p25, p50, p75, p90, p95 = (
        float(v) for v in np.percentile(L_flat, [5, 10, 25, 50, 75, 90, 95])
    )
    mean_L = float(np.mean(L_flat))
    std_L = float(np.std(L_flat))
    mid_lin = float(np.clip(np.median(lin_y), 0.008, 0.98))

    mean_C = float(np.mean(C_flat))
    p75_C, p90_C = (float(v) for v in np.percentile(C_flat, [75, 90]))
    is_mono = (p90_C < 0.018) and (mean_C < 0.012)

    # Global + neutral-weighted chromaticity for robust White Balance estimation.
    mid_mask = (L >= 0.14) & (L <= 0.88)
    if np.any(mid_mask):
        global_a = float(np.mean(a[mid_mask]))
        global_b = float(np.mean(b[mid_mask]))
    else:
        global_a = float(np.mean(a))
        global_b = float(np.mean(b))

    neutral_w = np.exp(-((C / 0.095) ** 2)) * mid_mask.astype(np.float64)
    w_sum = float(np.sum(neutral_w))
    if w_sum > 1e-6:
        neutral_a = float(np.sum(a * neutral_w) / w_sum)
        neutral_b = float(np.sum(b * neutral_w) / w_sum)
    else:
        neutral_a, neutral_b = global_a, global_b

    # Blend neutral-weighted and global midtone chromaticity so strong stylizations
    # are still captured while single saturated props do not distort WB wildly.
    wb_a = 0.55 * neutral_a + 0.45 * global_a
    wb_b = 0.55 * neutral_b + 0.45 * global_b

    # Perceptual Fitzpatrick I-VI skin-tone envelope in OkLCh.
    skin_mask = (L >= 0.25) & (L <= 0.92) & (C >= 0.025) & (C <= 0.145) & (H >= 36.0) & (H <= 72.0)
    skin_count = int(np.sum(skin_mask))
    skin_pct = 100.0 * float(skin_count) / total_px
    if skin_count > 0:
        sL = float(np.mean(L[skin_mask]))
        sC = float(np.mean(C[skin_mask]))
        sw = C[skin_mask]
        rad = np.radians(H[skin_mask])
        sh = float(math.degrees(math.atan2(float(np.sum(sw * np.sin(rad))), float(np.sum(sw * np.cos(rad))))) % 360.0)
    else:
        sL, sC, sh = 0.62, 0.065, 54.0

    # 7-Band Color Slice sector statistics (chromatic pixels only).
    chroma_mask = (C >= 0.030) & (L >= 0.08) & (L <= 0.96)
    bands: dict[str, BandStats] = {}
    for name in COLOR_SLICE_ORDER:
        start, end, center = _BAND_SECTORS[name]
        bmask = chroma_mask & _in_sector_mask(H, start, end)
        cnt = int(np.sum(bmask))
        cov = float(cnt) / total_px
        if cnt >= 4:
            bL = float(np.mean(L[bmask]))
            bC = float(np.mean(C[bmask]))
            bw = C[bmask]
            rad = np.radians(H[bmask])
            bh = float(
                math.degrees(
                    math.atan2(float(np.sum(bw * np.sin(rad))), float(np.sum(bw * np.cos(rad))))
                )
                % 360.0
            )
        else:
            bL, bC, bh = 0.5, 0.0, center
        bands[name] = BandStats(name=name, coverage=cov, mean_L=bL, mean_C=bC, mean_hue_deg=bh)

    # --- Atmospheric / Film FX Heuristics (purely local & deterministic) ---
    # 1. Radial vignette falloff (center core vs outer corners)
    yy, xx = np.mgrid[0:h, 0:w]
    nx = (xx - (w - 1) * 0.5) / max(1.0, w * 0.5)
    ny = (yy - (h - 1) * 0.5) / max(1.0, h * 0.5)
    radius = np.hypot(nx, ny)
    core_mask = radius <= 0.48
    corner_mask = radius >= 0.88
    if np.any(core_mask) and np.any(corner_mask):
        vignette_falloff = max(0.0, float(np.mean(L[core_mask]) - np.mean(L[corner_mask])))
    else:
        vignette_falloff = 0.0

    # 2. Highlight bloom / glow heuristic: soft glowing halo around bright peaks
    bright = np.clip((L - 0.82) / 0.18, 0.0, 1.0)
    bright_frac = float(np.mean(bright > 0.20))
    if bright_frac > 0.004 and bright_frac < 0.65:
        halo_band = _box_blur_multi(bright, passes=4) - bright
        halo_region = (halo_band > 0.04) & (L > 0.55) & (L < 0.90)
        glow_score = float(np.mean(L[halo_region]) * min(1.0, float(np.mean(halo_region)) * 18.0)) if np.any(halo_region) else 0.0
    else:
        glow_score = 0.0

    # 3. Warm highlight halation fringe: red-orange chromatic halo bordering bright edges
    gx = np.abs(np.diff(L, axis=1, prepend=L[:, :1]))
    gy = np.abs(np.diff(L, axis=0, prepend=L[:1, :]))
    grad = np.hypot(gx, gy)
    bright_edge = _box_blur_3x3(((L > 0.78) & (grad > 0.05)).astype(np.float64)) > 0.08
    warm_fringe = bright_edge & (L < 0.84) & (a > 0.045) & (b > 0.012)
    if np.any(bright_edge):
        halation_score = float(np.sum(warm_fringe)) / float(max(1, int(np.sum(bright_edge))))
    else:
        halation_score = 0.0

    # 4. Midtone film grain / high-frequency micro-texture in low-gradient flat regions
    smooth_L = _box_blur_3x3(L)
    residual = np.abs(L - smooth_L)
    flat_mid = (L >= 0.18) & (L <= 0.82) & (grad < 0.035)
    if int(np.sum(flat_mid)) >= 64:
        grain_score = float(np.mean(residual[flat_mid]))
    else:
        grain_score = 0.0

    return ImageStats(
        width=pil_full.size[0],
        height=pil_full.size[1],
        mean_L=mean_L,
        std_L=std_L,
        p05_L=p05,
        p10_L=p10,
        p25_L=p25,
        p50_L=p50,
        p75_L=p75,
        p90_L=p90,
        p95_L=p95,
        mid_linear_luma=mid_lin,
        mean_C=mean_C,
        p75_C=p75_C,
        p90_C=p90_C,
        is_monochrome=is_mono,
        wb_a=wb_a,
        wb_b=wb_b,
        global_a=global_a,
        global_b=global_b,
        skin_coverage_pct=skin_pct,
        skin_mean_L=sL,
        skin_mean_C=sC,
        skin_mean_hue_deg=sh,
        bands=bands,
        vignette_falloff=vignette_falloff,
        glow_score=glow_score,
        halation_score=halation_score,
        grain_score=grain_score,
    )


# ---------------------------------------------------------------------------
# Strength Blending Helper
# ---------------------------------------------------------------------------


def blend_grade_state(
    full_state: GradeState,
    strength: float,
    *,
    base_color_management: ColorManagementState | None = None,
) -> GradeState:
    """Smoothly blend a 100%-matched `GradeState` against neutral defaults by `strength`."""
    t = _clamp(strength, 0.0, 1.0)
    cm = (
        base_color_management.clamped()
        if base_color_management is not None
        else full_state.color_management.clamped()
    )
    if t <= 0.005:
        return GradeState(color_management=cm).clamped()

    fs = full_state.clamped()

    base = BaseState(
        exposure_ev=_lerp(0.0, fs.base.exposure_ev, t),
        saturation=_lerp(1.0, fs.base.saturation, t),
        temp=_lerp(0.0, fs.base.temp, t),
        tint=_lerp(0.0, fs.base.tint, t),
    )

    tone = ToneState(
        contrast=_lerp(1.0, fs.tone.contrast, t),
        pivot=_lerp(DEFAULT_PIVOT, fs.tone.pivot, t),
        highlights=_lerp(0.0, fs.tone.highlights, t),
        shadows=_lerp(0.0, fs.tone.shadows, t),
    )

    cs_bands: dict[str, ColorSliceBandState] = {}
    any_slice = False
    for name in COLOR_SLICE_ORDER:
        b = fs.color_slice.band(name)
        bh = _lerp(0.0, b.hue, t)
        bs = _lerp(1.0, b.sat, t)
        bd = _lerp(0.0, b.density, t)
        bc = b.center
        band_state = ColorSliceBandState(hue=bh, sat=bs, density=bd, center=bc).clamped()
        if (
            abs(band_state.hue) >= 0.008
            or abs(band_state.sat - 1.0) >= 0.02
            or abs(band_state.density) >= 0.015
            or abs(band_state.center) >= 0.01
        ):
            any_slice = True
        cs_bands[name] = band_state
    color_slice = ColorSliceState(
        enabled=bool(fs.color_slice.enabled and any_slice),
        bands=cs_bands,
    )

    skin_h = _lerp(0.0, fs.skin.hue, t)
    skin_s = _lerp(1.0, fs.skin.sat, t)
    skin_d = _lerp(0.0, fs.skin.density, t)
    skin_active = bool(
        fs.skin.enabled
        and (abs(skin_h) >= 0.008 or abs(skin_s - 1.0) >= 0.02 or abs(skin_d) >= 0.015)
    )
    skin = SkinState(enabled=skin_active, hue=skin_h, sat=skin_s, density=skin_d)

    bw = BwState(enabled=bool(fs.bw.enabled and t >= 0.25))

    look = LookState(
        enabled=bool(fs.look.enabled and t >= 0.15),
        core_look=fs.look.core_look,
        look_blend=_lerp(0.0, fs.look.look_blend, t),
        bleach_bypass=_lerp(0.0, fs.look.bleach_bypass, t),
        faded_blacks=_lerp(0.0, fs.look.faded_blacks, t),
        highlight_rolloff=_lerp(0.0, fs.look.highlight_rolloff, t),
        subtractive_sat=_lerp(1.0, fs.look.subtractive_sat, t),
        split_amount=_lerp(0.0, fs.look.split_amount, t),
        split_angle=fs.look.split_angle,
        split_pivot=fs.look.split_pivot,
        gate_weave=_lerp(0.0, fs.look.gate_weave, t),
        flicker=_lerp(0.0, fs.look.flicker, t),
    )

    hal = HalationState(
        enabled=bool(fs.film.halation.enabled and t >= 0.20),
        strength=_lerp(0.0, fs.film.halation.strength, t),
        spread=fs.film.halation.spread,
        threshold=fs.film.halation.threshold,
    )
    glow = GlowState(
        enabled=bool(fs.film.glow.enabled and t >= 0.20),
        gain=_lerp(0.0, fs.film.glow.gain, t),
        spread=fs.film.glow.spread,
        threshold=fs.film.glow.threshold,
        opacity=_lerp(0.0, fs.film.glow.opacity, t),
    )
    grain = GrainState(
        enabled=bool(fs.film.grain.enabled and t >= 0.20),
        stock_preset=fs.film.grain.stock_preset,
        strength=_lerp(0.0, fs.film.grain.strength, t),
        size=fs.film.grain.size,
        texture=fs.film.grain.texture,
    )
    vig = VignetteState(
        enabled=bool(fs.film.vignette.enabled and t >= 0.20),
        size=fs.film.vignette.size,
        softness=fs.film.vignette.softness,
        opacity=_lerp(0.0, fs.film.vignette.opacity, t),
    )
    ratio = RatioState(
        enabled=bool(fs.ratio.enabled and t >= 0.25),
        aspect=fs.ratio.aspect,
        edge_softness=fs.ratio.edge_softness,
    )

    return GradeState(
        color_management=cm,
        base=base,
        tone=tone,
        color_slice=color_slice,
        skin=skin,
        bw=bw,
        look=look,
        film=FilmFxState(halation=hal, glow=glow, grain=grain, vignette=vig),
        ratio=ratio,
    ).clamped()


# ---------------------------------------------------------------------------
# Reference Color Matcher Core
# ---------------------------------------------------------------------------


def _compute_full_match_state(
    src: ImageStats,
    ref: ImageStats,
    *,
    skin_protect: float,
    include_adaptive_fx: bool,
    cm: ColorManagementState,
) -> tuple[GradeState, bool]:
    """Compute the unblended (100% strength) native Resolve `GradeState` from stats."""
    sp = _clamp(skin_protect, 0.0, 1.0)
    has_src_skin = src.skin_coverage_pct >= 1.5
    skin_weight = _clamp((src.skin_coverage_pct - 1.0) / 14.0, 0.0, 1.0) if has_src_skin else 0.0
    skin_protect_applied = False

    # 1. Exposure (BASE CDL Slope = 2^EV)
    raw_ev = math.log2(max(0.008, ref.mid_linear_luma) / max(0.008, src.mid_linear_luma))
    exposure_ev = _clamp(raw_ev * 0.72, -1.50, 1.50)
    if abs(exposure_ev) < 0.03:
        exposure_ev = 0.0

    # 2. Tone (Contrast, Pivot, Highlights, Shadows)
    src_span = max(0.08, src.p90_L - src.p10_L)
    ref_span = max(0.08, ref.p90_L - ref.p10_L)
    contrast_ratio = ref_span / src_span
    contrast = _clamp(1.0 + 0.58 * (contrast_ratio - 1.0), 0.72, 1.55)
    if abs(contrast - 1.0) < 0.02:
        contrast = 1.0

    pivot = _clamp(DEFAULT_PIVOT + 0.30 * (ref.p50_L - 0.50), 0.32, 0.58)
    if abs(pivot - DEFAULT_PIVOT) < 0.01 and contrast == 1.0:
        pivot = DEFAULT_PIVOT

    src_hi_rel = src.p95_L - src.p50_L
    ref_hi_rel = ref.p95_L - ref.p50_L
    highlights = _clamp((ref_hi_rel - src_hi_rel) * 165.0, -45.0, 45.0)
    if abs(highlights) < 2.0:
        highlights = 0.0

    src_sh_rel = src.p50_L - src.p05_L
    ref_sh_rel = ref.p50_L - ref.p05_L
    # Larger `ref.p05_L` relative to midtone -> lifted shadows (+Shadows)
    shadows = _clamp((src_sh_rel - ref_sh_rel) * 145.0 + (ref.p05_L - src.p05_L) * 75.0, -45.0, 45.0)
    if abs(shadows) < 2.0:
        shadows = 0.0

    tone = ToneState(contrast=contrast, pivot=pivot, highlights=highlights, shadows=shadows)

    # 3. Monochrome vs Chromatic Pipeline
    if ref.is_monochrome:
        base = BaseState(exposure_ev=exposure_ev, saturation=1.0, temp=0.0, tint=0.0)
        color_slice = ColorSliceState(enabled=False)
        skin_state = SkinState(enabled=False)
        bw = BwState(enabled=True)
    else:
        bw = BwState(enabled=False)

        # White Balance: +OkLab b -> +Temp (warmer), +OkLab a -> +Tint (more magenta)
        delta_b = ref.wb_b - src.wb_b
        delta_a = ref.wb_a - src.wb_a
        raw_temp = _clamp(delta_b * 3600.0, -650.0, 650.0)
        raw_tint = _clamp(delta_a * 280.0, -45.0, 45.0)

        # Global Saturation from perceptual chroma ratio
        src_chroma_ref = max(0.025, 0.6 * src.p75_C + 0.4 * src.mean_C)
        ref_chroma_ref = max(0.015, 0.6 * ref.p75_C + 0.4 * ref.mean_C)
        sat_ratio = ref_chroma_ref / src_chroma_ref
        raw_sat = _clamp(1.0 + 0.58 * (sat_ratio - 1.0), 0.45, 1.55)

        # Dampen WB & global saturation when protecting detected skin tones
        wb_damp = 1.0 - (0.35 * sp * (0.45 + 0.55 * skin_weight)) if (has_src_skin and sp > 0.0) else 1.0
        temp = raw_temp * wb_damp
        tint = raw_tint * wb_damp
        if has_src_skin and sp > 0.0:
            sat_damp = 1.0 - 0.30 * sp * (0.45 + 0.55 * skin_weight)
            saturation = 1.0 + (raw_sat - 1.0) * sat_damp
        else:
            saturation = raw_sat

        if abs(temp) < 12.0:
            temp = 0.0
        if abs(tint) < 1.0:
            tint = 0.0
        if abs(saturation - 1.0) < 0.02:
            saturation = 1.0

        base = BaseState(
            exposure_ev=exposure_ev,
            saturation=saturation,
            temp=temp,
            tint=tint,
        )

        # 4. 7-Band Color Slice (`COLOR` node)
        # Empirically verified Resolve 20.3.2 signs:
        #   - Resolve UI `+hue` rotates DECREASING OkLCh angle -> `hue = -delta_h_deg / 120.0`
        #   - Resolve UI `+density` deepens/darkens -> `density = -(ref_L - src_L) * 1.4`
        slice_bands: dict[str, ColorSliceBandState] = {}
        any_slice_shift = False
        for name in COLOR_SLICE_ORDER:
            sb = src.bands[name]
            rb = ref.bands[name]

            if sb.coverage < 0.008:
                slice_bands[name] = ColorSliceBandState()
                continue

            # Find matching reference hue/chroma/L — with gentle neighbor fallback
            # (handles stylistic shifts like Blue -> Cyan in Teal/Orange grades).
            target_h = rb.mean_hue_deg
            target_C = rb.mean_C
            target_L = rb.mean_L
            conf = _clamp(min(sb.coverage, rb.coverage) / 0.03, 0.0, 1.0)

            if rb.coverage < 0.008:
                n_prev, n_next = _BAND_NEIGHBORS[name]
                cand = max(
                    (ref.bands[n_prev], ref.bands[n_next]),
                    key=lambda b_stat: b_stat.coverage,
                )
                if cand.coverage >= 0.035:
                    target_h = cand.mean_hue_deg
                    target_C = cand.mean_C
                    target_L = cand.mean_L
                    conf = _clamp(cand.coverage / 0.12, 0.0, 0.55)
                else:
                    slice_bands[name] = ColorSliceBandState()
                    continue

            delta_h_deg = _clamp(_wrap_angle_deg(target_h - sb.mean_hue_deg), -38.0, 38.0)
            ui_hue = _clamp((-delta_h_deg / 125.0) * conf, -0.28, 0.28)

            # Residual chroma beyond global saturation adjustment
            expected_src_C = max(0.025, sb.mean_C * saturation)
            band_sat_ratio = target_C / expected_src_C
            ui_sat = _clamp(1.0 + 0.45 * (band_sat_ratio - 1.0) * conf, 0.58, 1.42)

            # Residual lightness beyond global exposure/luma difference
            expected_src_L = _clamp(sb.mean_L + (ref.p50_L - src.p50_L) * 0.6, 0.08, 0.95)
            delta_band_L = target_L - expected_src_L
            ui_density = _clamp(-delta_band_L * 1.35 * conf, -0.38, 0.38)

            # Skin-band protection inside COLOR node
            if name == "Skin" and sp > 0.0:
                damp = 1.0 - 0.85 * sp
                ui_hue *= damp
                ui_sat = 1.0 + (ui_sat - 1.0) * damp
                ui_density *= damp
                if has_src_skin:
                    skin_protect_applied = True

            if abs(ui_hue) < 0.012:
                ui_hue = 0.0
            if abs(ui_sat - 1.0) < 0.035:
                ui_sat = 1.0
            if abs(ui_density) < 0.025:
                ui_density = 0.0

            b_state = ColorSliceBandState(hue=ui_hue, sat=ui_sat, density=ui_density).clamped()
            if b_state.is_non_neutral():
                any_slice_shift = True
            slice_bands[name] = b_state

        color_slice = ColorSliceState(enabled=any_slice_shift, bands=slice_bands)

        # 5. Dedicated native `SKIN` Protection Node (placed after `COLOR` in MANAGED_ORDER)
        # Counter-balances global WB/Sat cast specifically on Resolve's Skin Color Slice band
        # whenever real source skin pixels are detected and protection is requested.
        cast_magnitude = (
            abs(temp) / 400.0
            + abs(tint) / 25.0
            + abs(saturation - 1.0) * 1.6
        )
        if has_src_skin and sp >= 0.20 and cast_magnitude >= 0.22:
            # Counter-rotate Skin hue gently against strong global WB push:
            # Warm +Temp pushes skin yellow (+OkLCh angle -> +UI hue shifts back warmer/redder);
            # Cool -Temp pulls skin magenta/blue (-UI hue restores golden-peach warmth).
            counter_hue = _clamp((temp / 1800.0 - tint / 180.0) * 0.45 * sp, -0.12, 0.12)
            # Counter-balance over-saturation or washed-out skin
            counter_sat = _clamp(1.0 - (saturation - 1.0) * 0.55 * sp, 0.78, 1.18)
            # Gentle skin density stabilization against harsh shadow/highlight shifts
            counter_den = _clamp(-(ref.p50_L - src.p50_L) * 0.25 * sp, -0.15, 0.15)
            skin_state = SkinState(
                enabled=True,
                hue=counter_hue,
                sat=counter_sat,
                density=counter_den,
            ).clamped()
            skin_protect_applied = True
        else:
            skin_state = SkinState(enabled=False)

    # 6. Adaptive Film FX Heuristics (optional, conservative thresholds)
    halation = HalationState(enabled=False)
    glow = GlowState(enabled=False)
    grain = GrainState(enabled=False)
    vignette = VignetteState(enabled=False)

    if include_adaptive_fx:
        vig_delta = ref.vignette_falloff - src.vignette_falloff
        if ref.vignette_falloff >= 0.14 and vig_delta >= 0.08:
            vig_opacity = _clamp(0.30 + vig_delta * 1.45, 0.30, 0.78)
            vig_size = _clamp(0.62 - vig_delta * 0.55, 0.38, 0.64)
            vignette = VignetteState(
                enabled=True,
                size=vig_size,
                softness=0.68,
                opacity=vig_opacity,
            )

        glow_delta = ref.glow_score - src.glow_score
        if ref.glow_score >= 0.14 and glow_delta >= 0.06:
            glow = GlowState(
                enabled=True,
                gain=_clamp(0.32 + glow_delta * 1.2, 0.32, 0.72),
                spread=0.62,
                threshold=0.72,
                opacity=_clamp(0.22 + glow_delta * 0.9, 0.22, 0.52),
            )

        hal_delta = ref.halation_score - src.halation_score
        if (not ref.is_monochrome) and ref.halation_score >= 0.06 and hal_delta >= 0.035:
            halation = HalationState(
                enabled=True,
                strength=_clamp(0.28 + hal_delta * 1.8, 0.28, 0.68),
                spread=0.35,
                threshold=0.24,
            )

        grain_delta = ref.grain_score - src.grain_score
        if ref.grain_score >= 0.018 and grain_delta >= 0.008:
            grain = GrainState(
                enabled=True,
                strength=_clamp(0.12 + grain_delta * 7.5, 0.12, 0.38),
                size=0.52,
                texture=0.68,
            )

    full_state = GradeState(
        color_management=cm.clamped(),
        base=base,
        tone=tone,
        color_slice=color_slice,
        skin=skin_state,
        bw=bw,
        film=FilmFxState(halation=halation, glow=glow, grain=grain, vignette=vignette),
    ).clamped()
    return full_state, skin_protect_applied


def match_reference_to_grade(
    source_image: ImageInput,
    reference_image: ImageInput,
    *,
    strength: float = 0.75,
    skin_protect: float = 0.65,
    include_adaptive_fx: bool = True,
    base_color_management: ColorManagementState | None = None,
    source_label: str = "",
    reference_label: str = "",
) -> MatchResult:
    """Analyze Source vs Reference in OkLab and generate editable native Resolve nodes."""
    src_stats = analyze_image(source_image)
    ref_stats = analyze_image(reference_image)
    cm = base_color_management.clamped() if base_color_management is not None else ColorManagementState()

    full_state, skin_protect_applied = _compute_full_match_state(
        src_stats,
        ref_stats,
        skin_protect=skin_protect,
        include_adaptive_fx=include_adaptive_fx,
        cm=cm,
    )
    blended = blend_grade_state(full_state, strength, base_color_management=cm)
    planned_labels = tuple(spec.label for spec in plan_node_specs(blended))

    src_palette = extract_palette(source_image, num_colors=8, sort_by="luminance", source_label=source_label)
    ref_palette = extract_palette(reference_image, num_colors=8, sort_by="luminance", source_label=reference_label)

    lines: list[str] = []
    if cm.input_profile == "rec709" and detect_flat_log_frame(src_stats):
        lines.append(
            "WARNING: Source frame appears to be flat LOG footage. "
            "Select your Camera Input CST on the Grade tab and re-grab the source frame."
        )
    if ref_stats.is_monochrome:
        lines.append("Monochrome reference detected — enabled native BW (RGB Mixer) node.")
    else:
        wb_desc = (
            f"WB Temp {blended.base.temp:+.0f}, Tint {blended.base.tint:+.1f}, "
            f"Sat {blended.base.saturation:.2f}"
        )
        lines.append(f"Chromatic match: {wb_desc}.")

    lines.append(
        f"Tone: Exp {blended.base.exposure_ev:+.2f} EV, Contrast {blended.tone.contrast:.2f}, "
        f"Hi {blended.tone.highlights:+.0f}, Sh {blended.tone.shadows:+.0f}."
    )

    if blended.color_slice.enabled:
        active_bands = [
            name for name in COLOR_SLICE_ORDER if blended.color_slice.band(name).is_non_neutral()
        ]
        lines.append(f"Color Slice active on: {', '.join(active_bands)}.")

    if blended.skin.enabled:
        lines.append(
            f"Skin Protection active ({src_stats.skin_coverage_pct:.1f}% skin detected) — added native SKIN node."
        )
    elif skin_protect_applied:
        lines.append(
            f"Skin Protection damped WB & Skin slice ({src_stats.skin_coverage_pct:.1f}% skin detected)."
        )

    fx_on = [
        lbl
        for lbl, on in (
            ("HALATION", blended.film.halation.enabled),
            ("GLOW", blended.film.glow.enabled),
            ("GRAIN", blended.film.grain.enabled),
            ("VIGNETTE", blended.film.vignette.enabled),
        )
        if on
    ]
    if fx_on:
        lines.append(f"Adaptive Film FX suggested: {', '.join(fx_on)}.")

    diagnostics = MatchDiagnostics(
        source_luma_p50=src_stats.p50_L,
        reference_luma_p50=ref_stats.p50_L,
        source_chroma_p75=src_stats.p75_C,
        reference_chroma_p75=ref_stats.p75_C,
        source_skin_pct=src_stats.skin_coverage_pct,
        reference_skin_pct=ref_stats.skin_coverage_pct,
        reference_is_monochrome=ref_stats.is_monochrome,
        skin_protect_applied=skin_protect_applied,
        strength=_clamp(strength, 0.0, 1.0),
        skin_protect=_clamp(skin_protect, 0.0, 1.0),
        planned_nodes=planned_labels,
        summary_lines=tuple(lines),
    )

    return MatchResult(
        grade_state=blended,
        full_state=full_state,
        diagnostics=diagnostics,
        source_stats=src_stats,
        reference_stats=ref_stats,
        source_palette=src_palette,
        reference_palette=ref_palette,
    )

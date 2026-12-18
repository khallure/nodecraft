"""Multi-scale perceptual Reference DNA extractor & OkLab/OkLCh distance metrics.

Extracts deterministic tonal, split-tone chromatic, circular hue, luma-saturation,
7-band Color Slice, skin-isolation, monochrome-weight, and micro-contrast/FX DNA
from any RGB image purely locally with `numpy` + `Pillow` — zero cloud APIs and
zero ML weights.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from nodecraft.engine.drx_engine import COLOR_SLICE_ORDER
from nodecraft.engine.matcher import (
    _BAND_SECTORS,
    BandStats,
    _box_blur_3x3,
    _box_blur_multi,
    _in_sector_mask,
    _wrap_angle_deg,
)
from nodecraft.engine.palette import (
    ImageInput,
    load_rgb_array,
    oklab_to_oklch,
    srgb_to_linear,
    srgb_to_oklab,
)

# 16 monotonic tonal percentile anchors spanning p01..p99.
TONAL_QUANTILE_PCTS: tuple[float, ...] = (
    1.0,
    2.0,
    5.0,
    10.0,
    15.0,
    22.0,
    30.0,
    40.0,
    50.0,
    60.0,
    70.0,
    78.0,
    85.0,
    92.0,
    96.0,
    99.0,
)

# 5 luma-binned zones for `Lum vs Sat` (`deep shadows`, `shadows`, `mids`, `highlights`, `speculars`).
LUMA_SAT_EDGES: tuple[tuple[float, float, float], ...] = (
    (0.00, 0.20, 0.10),
    (0.20, 0.40, 0.30),
    (0.40, 0.60, 0.50),
    (0.60, 0.80, 0.70),
    (0.80, 1.01, 0.90),
)

# Ideal neutral-lit Fitzpatrick I-VI skin anchor in OkLCh.
IDEAL_SKIN_HUE_DEG = 54.0
IDEAL_SKIN_CHROMA = 0.068


def _clamp(val: float, lo: float, hi: float) -> float:
    if not math.isfinite(val):
        return lo
    return max(lo, min(hi, float(val)))


def srgb_to_hsv_hue_deg(rgb: np.ndarray) -> np.ndarray:
    """Vectorized sRGB `[0..1]` -> HSV hue angle in `[0, 360)` matching Resolve Hue curves."""
    r = rgb[..., 0]
    g = rgb[..., 1]
    b = rgb[..., 2]
    cmax = np.maximum(np.maximum(r, g), b)
    cmin = np.minimum(np.minimum(r, g), b)
    delta = cmax - cmin

    hue = np.zeros_like(cmax, dtype=np.float64)
    nz = delta > 1e-8
    safe_delta = np.where(nz, delta, 1.0)

    r_dom = nz & (cmax == r)
    g_dom = nz & (~r_dom) & (cmax == g)
    b_dom = nz & (~r_dom) & (~g_dom)

    hue[r_dom] = (60.0 * (((g[r_dom] - b[r_dom]) / safe_delta[r_dom]) % 6.0))
    hue[g_dom] = (60.0 * (((b[g_dom] - r[g_dom]) / safe_delta[g_dom]) + 2.0))
    hue[b_dom] = (60.0 * (((r[b_dom] - g[b_dom]) / safe_delta[b_dom]) + 4.0))
    return hue % 360.0


def _circular_weighted_mean_deg(angles_deg: np.ndarray, weights: np.ndarray, fallback: float) -> float:
    w_sum = float(np.sum(weights))
    if w_sum <= 1e-8 or angles_deg.size == 0:
        return fallback % 360.0
    rad = np.radians(angles_deg)
    sin_s = float(np.sum(weights * np.sin(rad)))
    cos_s = float(np.sum(weights * np.cos(rad)))
    if abs(sin_s) < 1e-12 and abs(cos_s) < 1e-12:
        return fallback % 360.0
    return float(math.degrees(math.atan2(sin_s, cos_s)) % 360.0)


def _enforce_monotonic(values: list[float], lo: float = 0.0, hi: float = 1.0) -> tuple[float, ...]:
    out: list[float] = []
    prev = lo
    for v in values:
        cur = _clamp(v, prev, hi)
        out.append(cur)
        prev = cur
    return tuple(out)


# ---------------------------------------------------------------------------
# Typed Multi-Scale DNA Dataclasses
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TonalCurveDNA:
    """16-point monotonic tonal profile and filmic shoulder/toe metrics."""

    quantiles_pct: tuple[float, ...]
    oklab_L_profile: tuple[float, ...]
    srgb_Y_profile: tuple[float, ...]
    black_floor: float
    white_ceiling: float
    mid_linear_luma: float
    mean_L: float
    std_L: float
    shadow_slope: float
    mid_slope: float
    highlight_slope: float
    highlight_rolloff_score: float
    faded_black_score: float
    contrast_sheen_score: float

    @property
    def p05_L(self) -> float:
        return self.oklab_L_profile[2]

    @property
    def p10_L(self) -> float:
        return self.oklab_L_profile[3]

    @property
    def p50_L(self) -> float:
        return self.oklab_L_profile[8]

    @property
    def p90_L(self) -> float:
        return self.oklab_L_profile[13]

    @property
    def p96_L(self) -> float:
        return self.oklab_L_profile[14]

    def to_dict(self) -> dict[str, Any]:
        return {
            "quantiles_pct": list(self.quantiles_pct),
            "oklab_L_profile": [round(v, 5) for v in self.oklab_L_profile],
            "srgb_Y_profile": [round(v, 5) for v in self.srgb_Y_profile],
            "black_floor": round(self.black_floor, 5),
            "white_ceiling": round(self.white_ceiling, 5),
            "mid_linear_luma": round(self.mid_linear_luma, 5),
            "mean_L": round(self.mean_L, 5),
            "std_L": round(self.std_L, 5),
            "shadow_slope": round(self.shadow_slope, 4),
            "mid_slope": round(self.mid_slope, 4),
            "highlight_slope": round(self.highlight_slope, 4),
            "highlight_rolloff_score": round(self.highlight_rolloff_score, 4),
            "faded_black_score": round(self.faded_black_score, 4),
            "contrast_sheen_score": round(self.contrast_sheen_score, 4),
        }


@dataclass(frozen=True)
class ZoneChromaStats:
    """Chromatic distribution for one luma zone (`shadow`, `midtone`, `highlight`)."""

    zone: str
    coverage: float
    mean_L: float
    mean_a: float
    mean_b: float
    neutral_a: float
    neutral_b: float
    mean_C: float
    p75_C: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "zone": self.zone,
            "coverage": round(self.coverage, 4),
            "mean_L": round(self.mean_L, 5),
            "mean_a": round(self.mean_a, 5),
            "mean_b": round(self.mean_b, 5),
            "neutral_a": round(self.neutral_a, 5),
            "neutral_b": round(self.neutral_b, 5),
            "mean_C": round(self.mean_C, 5),
            "p75_C": round(self.p75_C, 5),
        }


@dataclass(frozen=True)
class HueSectorStats:
    """12-sector circular hue/chroma bin aligned to Resolve's `[0..1]` HSV curve axis."""

    sector_index: int
    hsv_center: float       # normalized [0..1) on Resolve Hue vs * X-axis
    coverage: float
    mean_L: float
    mean_C: float
    mean_oklch_hue_deg: float
    mean_hsv_hue_deg: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "sector_index": self.sector_index,
            "hsv_center": round(self.hsv_center, 4),
            "coverage": round(self.coverage, 4),
            "mean_L": round(self.mean_L, 5),
            "mean_C": round(self.mean_C, 5),
            "mean_oklch_hue_deg": round(self.mean_oklch_hue_deg, 2),
            "mean_hsv_hue_deg": round(self.mean_hsv_hue_deg, 2),
        }


@dataclass(frozen=True)
class LumaSatBin:
    """5-zone luma-binned chroma profile for Resolve `Lum vs Sat` curves."""

    luma_center: float
    coverage: float
    mean_C: float
    p75_C: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "luma_center": round(self.luma_center, 3),
            "coverage": round(self.coverage, 4),
            "mean_C": round(self.mean_C, 5),
            "p75_C": round(self.p75_C, 5),
        }


@dataclass(frozen=True)
class ReferenceDNA:
    """Complete multi-scale perceptual OkLab/OkLCh DNA of an image."""

    width: int
    height: int
    tone: TonalCurveDNA
    shadow: ZoneChromaStats
    midtone: ZoneChromaStats
    highlight: ZoneChromaStats
    split_tone_separation: float
    wb_a: float
    wb_b: float
    mean_C: float
    p75_C: float
    p90_C: float
    hue_sectors: tuple[HueSectorStats, ...]
    luma_sat_bins: tuple[LumaSatBin, ...]
    color_slice_bands: dict[str, BandStats]
    skin_coverage_pct: float
    skin_mean_L: float
    skin_mean_C: float
    skin_mean_hue_deg: float
    skin_mean_a: float
    skin_mean_b: float
    skin_cast_delta: float
    is_monochrome: bool
    mono_rgb_weights: tuple[float, float, float]
    micro_contrast_score: float
    vignette_falloff: float
    glow_score: float
    halation_score: float
    grain_score: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "width": self.width,
            "height": self.height,
            "tone": self.tone.to_dict(),
            "shadow": self.shadow.to_dict(),
            "midtone": self.midtone.to_dict(),
            "highlight": self.highlight.to_dict(),
            "split_tone_separation": round(self.split_tone_separation, 5),
            "wb_a": round(self.wb_a, 5),
            "wb_b": round(self.wb_b, 5),
            "mean_C": round(self.mean_C, 5),
            "p75_C": round(self.p75_C, 5),
            "p90_C": round(self.p90_C, 5),
            "hue_sectors": [s.to_dict() for s in self.hue_sectors],
            "luma_sat_bins": [b.to_dict() for b in self.luma_sat_bins],
            "skin_coverage_pct": round(self.skin_coverage_pct, 2),
            "skin_mean_L": round(self.skin_mean_L, 5),
            "skin_mean_C": round(self.skin_mean_C, 5),
            "skin_mean_hue_deg": round(self.skin_mean_hue_deg, 2),
            "skin_cast_delta": round(self.skin_cast_delta, 5),
            "is_monochrome": self.is_monochrome,
            "mono_rgb_weights": [round(w, 4) for w in self.mono_rgb_weights],
            "micro_contrast_score": round(self.micro_contrast_score, 4),
            "vignette_falloff": round(self.vignette_falloff, 4),
            "glow_score": round(self.glow_score, 4),
            "halation_score": round(self.halation_score, 4),
            "grain_score": round(self.grain_score, 5),
        }


@dataclass(frozen=True)
class DnaDistanceBreakdown:
    """Deterministic perceptual distance scalar and component breakdown in OkLab/OkLCh."""

    total_score: float
    tone_err: float
    wb_split_err: float
    chroma_err: float
    hue_err: float

    def to_dict(self) -> dict[str, float]:
        return {
            "total_score": round(self.total_score, 5),
            "tone_err": round(self.tone_err, 5),
            "wb_split_err": round(self.wb_split_err, 5),
            "chroma_err": round(self.chroma_err, 5),
            "hue_err": round(self.hue_err, 5),
        }


# ---------------------------------------------------------------------------
# Internal Zone & Feature Helpers
# ---------------------------------------------------------------------------


def _compute_zone_chroma(
    zone_name: str,
    mask: np.ndarray,
    L: np.ndarray,
    a: np.ndarray,
    b: np.ndarray,
    C: np.ndarray,
    total_px: float,
    fallback_L: float,
    fallback_a: float,
    fallback_b: float,
) -> ZoneChromaStats:
    cnt = int(np.sum(mask))
    cov = float(cnt) / total_px
    if cnt < 8:
        return ZoneChromaStats(
            zone=zone_name,
            coverage=cov,
            mean_L=fallback_L,
            mean_a=fallback_a,
            mean_b=fallback_b,
            neutral_a=fallback_a,
            neutral_b=fallback_b,
            mean_C=0.0,
            p75_C=0.0,
        )

    zL = L[mask]
    za = a[mask]
    zb = b[mask]
    zC = C[mask]

    # Neutral-anchored chromaticity (Gaussian weight favoring low-to-moderate chroma)
    # blended with global zone mean so split-tone washes are faithfully captured
    # while isolated neon props do not dominate.
    nw = np.exp(-((zC / 0.105) ** 2))
    nw_sum = float(np.sum(nw))
    if nw_sum > 1e-6:
        na = float(np.sum(za * nw) / nw_sum)
        nb = float(np.sum(zb * nw) / nw_sum)
    else:
        na = float(np.mean(za))
        nb = float(np.mean(zb))

    ga = float(np.mean(za))
    gb = float(np.mean(zb))

    # Weighted blend leaning neutral-anchored for shadow/highlight split tint accuracy
    mean_a = 0.58 * na + 0.42 * ga
    mean_b = 0.58 * nb + 0.42 * gb

    return ZoneChromaStats(
        zone=zone_name,
        coverage=cov,
        mean_L=float(np.mean(zL)),
        mean_a=mean_a,
        mean_b=mean_b,
        neutral_a=na,
        neutral_b=nb,
        mean_C=float(np.mean(zC)),
        p75_C=float(np.percentile(zC, 75)),
    )


def _estimate_mono_rgb_weights(
    is_mono: bool,
    tonal_mid_slope: float,
    black_floor: float,
    micro_contrast: float,
) -> tuple[float, float, float]:
    """Derive clean Resolve RGB Mixer Monochrome weights summing to 1.0."""
    # Rec.709 neutral luminance baseline
    base_r, base_g, base_b = 0.2126, 0.7152, 0.0722
    if not is_mono:
        return (base_r, base_g, base_b)

    # Classic panchromatic / red-filtered editorial filmic B&W feel when high-contrast
    # (dramatic skies, luminous skin); balanced green-weighted classic look when soft/faded.
    punch = _clamp((tonal_mid_slope - 0.85) * 0.9 + (micro_contrast - 0.20) * 0.6, 0.0, 1.0)
    soft = _clamp((black_floor - 0.04) * 5.0, 0.0, 1.0)
    red_push = 0.16 * punch - 0.04 * soft
    r = _clamp(base_r + red_push + 0.07, 0.18, 0.48)
    b = _clamp(base_b + 0.05 - 0.04 * punch, 0.04, 0.18)
    g = max(0.25, 1.0 - r - b)
    total = r + g + b
    return (round(r / total, 4), round(g / total, 4), round(b / total, 4))


# ---------------------------------------------------------------------------
# Public Multi-Scale DNA Extractor
# ---------------------------------------------------------------------------


def extract_reference_dna(source: ImageInput, *, max_dim: int = 256) -> ReferenceDNA:
    """Extract deterministic multi-scale OkLab/OkLCh color, tone, and texture DNA."""
    pil_full, rgb = load_rgb_array(source, max_dim=max_dim)
    h, w, _ = rgb.shape
    total_px = float(max(1, h * w))

    lin = srgb_to_linear(rgb)
    lin_y = 0.2126 * lin[..., 0] + 0.7152 * lin[..., 1] + 0.0722 * lin[..., 2]
    srgb_y = 0.2126 * rgb[..., 0] + 0.7152 * rgb[..., 1] + 0.0722 * rgb[..., 2]

    lab = srgb_to_oklab(rgb)
    lch = oklab_to_oklch(lab)
    hsv_h = srgb_to_hsv_hue_deg(rgb)

    L = lab[..., 0]
    a = lab[..., 1]
    b = lab[..., 2]
    C = lch[..., 1]
    H_ok = lch[..., 2]

    L_flat = L.ravel()
    Y_flat = srgb_y.ravel()
    C_flat = C.ravel()

    # 1. 16-Point Monotonic Tonal Curve DNA
    raw_L_q = [float(v) for v in np.percentile(L_flat, TONAL_QUANTILE_PCTS)]
    raw_Y_q = [float(v) for v in np.percentile(Y_flat, TONAL_QUANTILE_PCTS)]
    L_profile = _enforce_monotonic(raw_L_q, 0.0, 1.0)
    Y_profile = _enforce_monotonic(raw_Y_q, 0.0, 1.0)

    black_floor = Y_profile[1]     # p02
    white_ceiling = float(np.percentile(Y_flat, 98.0))
    mean_L = float(np.mean(L_flat))
    std_L = float(np.std(L_flat))
    mid_lin = float(np.clip(np.median(lin_y), 0.008, 0.98))

    # Slopes across shadow (p05->p30), midtone (p25->p75), highlight (p70->p96)
    p25_L, p75_L = (float(v) for v in np.percentile(L_flat, [25.0, 75.0]))
    shadow_slope = max(0.0, (L_profile[6] - L_profile[2]) / 0.25)
    mid_slope = max(0.0, (p75_L - p25_L) / 0.50)
    highlight_slope = max(0.0, (L_profile[14] - L_profile[10]) / 0.26)

    # Highlight roll-off compression: soft shoulder when top 14% compresses vs midtone slope
    shoulder_span = max(0.0, Y_profile[15] - Y_profile[12])  # p99 - p85
    rolloff_ratio = 1.0 - _clamp(shoulder_span / max(0.06, mid_slope * 0.28), 0.0, 1.0)
    ceiling_soft = _clamp((0.985 - white_ceiling) / 0.16, 0.0, 1.0)
    highlight_rolloff_score = _clamp(0.65 * rolloff_ratio + 0.35 * ceiling_soft, 0.0, 1.0)

    # Faded/lifted black floor score (vintage / filmic milky toe)
    faded_black_score = _clamp(
        0.65 * _clamp((black_floor - 0.035) / 0.14, 0.0, 1.0)
        + 0.35 * _clamp((Y_profile[2] - 0.055) / 0.16, 0.0, 1.0),
        0.0,
        1.0,
    )

    # Local micro-contrast & filmic sheen score
    smooth_L = _box_blur_3x3(L)
    blur_wide = _box_blur_multi(L, passes=3)
    local_detail = np.abs(L - blur_wide)
    mid_region = (L >= 0.12) & (L <= 0.88)
    if np.any(mid_region):
        micro_contrast = _clamp(float(np.percentile(local_detail[mid_region], 80)) * 7.5, 0.0, 1.0)
    else:
        micro_contrast = 0.0

    # Sheen score combines S-curve midtone contrast, dark-to-light dynamic span, and local detail
    dynamic_span = L_profile[14] - L_profile[2]  # p96 - p05
    contrast_sheen_score = _clamp(
        0.42 * _clamp((mid_slope - 0.45) / 0.65, 0.0, 1.0)
        + 0.33 * _clamp((dynamic_span - 0.48) / 0.38, 0.0, 1.0)
        + 0.25 * micro_contrast,
        0.0,
        1.0,
    )

    tone_dna = TonalCurveDNA(
        quantiles_pct=TONAL_QUANTILE_PCTS,
        oklab_L_profile=L_profile,
        srgb_Y_profile=Y_profile,
        black_floor=black_floor,
        white_ceiling=white_ceiling,
        mid_linear_luma=mid_lin,
        mean_L=mean_L,
        std_L=std_L,
        shadow_slope=shadow_slope,
        mid_slope=mid_slope,
        highlight_slope=highlight_slope,
        highlight_rolloff_score=highlight_rolloff_score,
        faded_black_score=faded_black_score,
        contrast_sheen_score=contrast_sheen_score,
    )

    # 2. Global Chroma & Monochrome Detection
    mean_C = float(np.mean(C_flat))
    p75_C, p90_C = (float(v) for v in np.percentile(C_flat, [75.0, 90.0]))
    is_mono = (p90_C < 0.018) and (mean_C < 0.012)

    # Midtone WB (compatible with classic matcher.py)
    wb_mask = (L >= 0.14) & (L <= 0.88)
    if np.any(wb_mask):
        g_a = float(np.mean(a[wb_mask]))
        g_b = float(np.mean(b[wb_mask]))
    else:
        g_a = float(np.mean(a))
        g_b = float(np.mean(b))

    nw_all = np.exp(-((C / 0.095) ** 2)) * wb_mask.astype(np.float64)
    nw_sum = float(np.sum(nw_all))
    if nw_sum > 1e-6:
        na_all = float(np.sum(a * nw_all) / nw_sum)
        nb_all = float(np.sum(b * nw_all) / nw_sum)
    else:
        na_all, nb_all = g_a, g_b
    wb_a = 0.55 * na_all + 0.45 * g_a
    wb_b = 0.55 * nb_all + 0.45 * g_b

    # 3. 3-Zone Split-Tone Chromatic DNA (Shadow < 0.33, Midtone 0.33..0.68, Highlight > 0.68)
    sh_mask = (L >= 0.03) & (L < 0.33)
    mid_mask = (L >= 0.33) & (L <= 0.68)
    hi_mask = (L > 0.68) & (L <= 0.985)

    shadow_z = _compute_zone_chroma("shadow", sh_mask, L, a, b, C, total_px, 0.20, wb_a, wb_b)
    midtone_z = _compute_zone_chroma("midtone", mid_mask, L, a, b, C, total_px, 0.50, wb_a, wb_b)
    highlight_z = _compute_zone_chroma("highlight", hi_mask, L, a, b, C, total_px, 0.80, wb_a, wb_b)

    # Chromatic split separation between shadows and highlights (and midtone deviation)
    sh_hi_sep = math.hypot(highlight_z.mean_a - shadow_z.mean_a, highlight_z.mean_b - shadow_z.mean_b)
    mid_dev = 0.5 * (
        math.hypot(shadow_z.mean_a - midtone_z.mean_a, shadow_z.mean_b - midtone_z.mean_b)
        + math.hypot(highlight_z.mean_a - midtone_z.mean_a, highlight_z.mean_b - midtone_z.mean_b)
    )
    # Require minimum zone coverage so empty extreme bins do not fabricate fake split-toning
    zone_cov_conf = _clamp(min(shadow_z.coverage, highlight_z.coverage) / 0.04, 0.0, 1.0)
    split_tone_separation = (0.72 * sh_hi_sep + 0.28 * mid_dev) * (0.25 + 0.75 * zone_cov_conf)

    # 4. 12-Sector Circular Hue Profile aligned to Resolve's HSV [0..1) X-Axis
    chroma_mask = (C >= 0.028) & (L >= 0.08) & (L <= 0.96)
    hue_sectors: list[HueSectorStats] = []
    for idx in range(12):
        # Center sector `idx` at `idx * 30°` (wrapping across 360->0 for sector 0: [345, 15))
        center_deg = idx * 30.0
        lo_deg = (center_deg - 15.0) % 360.0
        hi_deg = (center_deg + 15.0) % 360.0
        smask = chroma_mask & _in_sector_mask(hsv_h, lo_deg, hi_deg)
        cnt = int(np.sum(smask))
        cov = float(cnt) / total_px
        if cnt >= 4:
            sL = float(np.mean(L[smask]))
            sC = float(np.mean(C[smask]))
            sw = C[smask]
            ok_h = _circular_weighted_mean_deg(H_ok[smask], sw, center_deg)
            hs_h = _circular_weighted_mean_deg(hsv_h[smask], sw, center_deg)
        else:
            sL, sC, ok_h, hs_h = 0.5, 0.0, center_deg, center_deg
        hue_sectors.append(
            HueSectorStats(
                sector_index=idx,
                hsv_center=idx / 12.0,
                coverage=cov,
                mean_L=sL,
                mean_C=sC,
                mean_oklch_hue_deg=ok_h,
                mean_hsv_hue_deg=hs_h,
            )
        )

    # 5. 5-Zone Luma-Binned Saturation Profile (`Lum vs Sat`)
    luma_sat_bins: list[LumaSatBin] = []
    for lo_y, hi_y, ctr in LUMA_SAT_EDGES:
        bmask = (srgb_y >= lo_y) & (srgb_y < hi_y)
        cnt = int(np.sum(bmask))
        cov = float(cnt) / total_px
        if cnt >= 6:
            bc_mean = float(np.mean(C[bmask]))
            bc_p75 = float(np.percentile(C[bmask], 75.0))
        else:
            bc_mean, bc_p75 = mean_C, p75_C
        luma_sat_bins.append(LumaSatBin(luma_center=ctr, coverage=cov, mean_C=bc_mean, p75_C=bc_p75))

    # 6. 7-Band Resolve Color Slice Statistics (100% compatible with classic `matcher.py`)
    slice_chroma_mask = (C >= 0.030) & (L >= 0.08) & (L <= 0.96)
    color_slice_bands: dict[str, BandStats] = {}
    for name in COLOR_SLICE_ORDER:
        start, end, center = _BAND_SECTORS[name]
        bmask = slice_chroma_mask & _in_sector_mask(H_ok, start, end)
        cnt = int(np.sum(bmask))
        cov = float(cnt) / total_px
        if cnt >= 4:
            bL = float(np.mean(L[bmask]))
            bC = float(np.mean(C[bmask]))
            bh = _circular_weighted_mean_deg(H_ok[bmask], C[bmask], center)
        else:
            bL, bC, bh = 0.5, 0.0, center
        color_slice_bands[name] = BandStats(
            name=name,
            coverage=cov,
            mean_L=bL,
            mean_C=bC,
            mean_hue_deg=bh,
        )

    # 7. Skin Isolation & Stability Metrics (Fitzpatrick I-VI OkLCh envelope)
    skin_mask = (L >= 0.24) & (L <= 0.92) & (C >= 0.025) & (C <= 0.148) & (H_ok >= 35.0) & (H_ok <= 73.0)
    skin_count = int(np.sum(skin_mask))
    skin_pct = 100.0 * float(skin_count) / total_px
    if skin_count >= 6:
        skin_L = float(np.mean(L[skin_mask]))
        skin_C = float(np.mean(C[skin_mask]))
        skin_h = _circular_weighted_mean_deg(H_ok[skin_mask], C[skin_mask], IDEAL_SKIN_HUE_DEG)
        skin_a = float(np.mean(a[skin_mask]))
        skin_b = float(np.mean(b[skin_mask]))
        ideal_rad = math.radians(IDEAL_SKIN_HUE_DEG)
        ideal_a = IDEAL_SKIN_CHROMA * math.cos(ideal_rad)
        ideal_b = IDEAL_SKIN_CHROMA * math.sin(ideal_rad)
        skin_cast_delta = math.hypot(skin_a - ideal_a, skin_b - ideal_b)
    else:
        skin_L, skin_C, skin_h = 0.62, 0.065, IDEAL_SKIN_HUE_DEG
        rad_i = math.radians(IDEAL_SKIN_HUE_DEG)
        skin_a = skin_C * math.cos(rad_i)
        skin_b = skin_C * math.sin(rad_i)
        skin_cast_delta = 0.0

    # 8. Atmospheric / Film FX Heuristics (aligned with matcher.py)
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

    bright = np.clip((L - 0.82) / 0.18, 0.0, 1.0)
    bright_frac = float(np.mean(bright > 0.20))
    if 0.004 < bright_frac < 0.65:
        halo_band = _box_blur_multi(bright, passes=4) - bright
        halo_region = (halo_band > 0.04) & (L > 0.55) & (L < 0.90)
        glow_score = (
            float(np.mean(L[halo_region]) * min(1.0, float(np.mean(halo_region)) * 18.0))
            if np.any(halo_region)
            else 0.0
        )
    else:
        glow_score = 0.0

    gx = np.abs(np.diff(L, axis=1, prepend=L[:, :1]))
    gy = np.abs(np.diff(L, axis=0, prepend=L[:1, :]))
    grad = np.hypot(gx, gy)
    bright_edge = _box_blur_3x3(((L > 0.78) & (grad > 0.05)).astype(np.float64)) > 0.08
    warm_fringe = bright_edge & (L < 0.84) & (a > 0.045) & (b > 0.012)
    if np.any(bright_edge):
        halation_score = float(np.sum(warm_fringe)) / float(max(1, int(np.sum(bright_edge))))
    else:
        halation_score = 0.0

    residual = np.abs(L - smooth_L)
    flat_mid = (L >= 0.18) & (L <= 0.82) & (grad < 0.035)
    grain_score = float(np.mean(residual[flat_mid])) if int(np.sum(flat_mid)) >= 64 else 0.0

    mono_weights = _estimate_mono_rgb_weights(is_mono, mid_slope, black_floor, micro_contrast)

    return ReferenceDNA(
        width=pil_full.size[0],
        height=pil_full.size[1],
        tone=tone_dna,
        shadow=shadow_z,
        midtone=midtone_z,
        highlight=highlight_z,
        split_tone_separation=split_tone_separation,
        wb_a=wb_a,
        wb_b=wb_b,
        mean_C=mean_C,
        p75_C=p75_C,
        p90_C=p90_C,
        hue_sectors=tuple(hue_sectors),
        luma_sat_bins=tuple(luma_sat_bins),
        color_slice_bands=color_slice_bands,
        skin_coverage_pct=skin_pct,
        skin_mean_L=skin_L,
        skin_mean_C=skin_C,
        skin_mean_hue_deg=skin_h,
        skin_mean_a=skin_a,
        skin_mean_b=skin_b,
        skin_cast_delta=skin_cast_delta,
        is_monochrome=is_mono,
        mono_rgb_weights=mono_weights,
        micro_contrast_score=micro_contrast,
        vignette_falloff=vignette_falloff,
        glow_score=glow_score,
        halation_score=halation_score,
        grain_score=grain_score,
    )


# ---------------------------------------------------------------------------
# Perceptual Distance Metric (OkLab / OkLCh)
# ---------------------------------------------------------------------------


def compute_dna_distance(
    src_dna: ReferenceDNA,
    ref_dna: ReferenceDNA,
) -> DnaDistanceBreakdown:
    """Compute deterministic perceptual distance between two `ReferenceDNA` profiles.

    Returns a non-negative `DnaDistanceBreakdown` where `0.0` indicates identical
    multi-scale tonal, chromatic, and hue distributions.
    """
    # 1. Tonal Curve RMSE across all 16 monotonic OkLab L quantiles + floor/ceiling
    src_L = np.asarray(src_dna.tone.oklab_L_profile, dtype=np.float64)
    ref_L = np.asarray(ref_dna.tone.oklab_L_profile, dtype=np.float64)
    q_rmse = float(np.sqrt(np.mean((src_L - ref_L) ** 2)))
    end_err = 0.5 * (
        abs(src_dna.tone.black_floor - ref_dna.tone.black_floor)
        + abs(src_dna.tone.white_ceiling - ref_dna.tone.white_ceiling)
    )
    tone_err = 0.80 * q_rmse + 0.20 * end_err

    # 2. 3-Zone Split-Tone & Global WB Error (OkLab a/b scaled to match L perceptual weight)
    sh_d = math.hypot(src_dna.shadow.mean_a - ref_dna.shadow.mean_a, src_dna.shadow.mean_b - ref_dna.shadow.mean_b)
    mid_d = math.hypot(src_dna.midtone.mean_a - ref_dna.midtone.mean_a, src_dna.midtone.mean_b - ref_dna.midtone.mean_b)
    hi_d = math.hypot(src_dna.highlight.mean_a - ref_dna.highlight.mean_a, src_dna.highlight.mean_b - ref_dna.highlight.mean_b)
    wb_d = math.hypot(src_dna.wb_a - ref_dna.wb_a, src_dna.wb_b - ref_dna.wb_b)
    wb_split_err = 3.2 * (0.28 * sh_d + 0.24 * mid_d + 0.28 * hi_d + 0.20 * wb_d)

    # 3. Global & 5-Zone Luma-Saturation Chroma Error
    src_bins = np.asarray([b.mean_C for b in src_dna.luma_sat_bins], dtype=np.float64)
    ref_bins = np.asarray([b.mean_C for b in ref_dna.luma_sat_bins], dtype=np.float64)
    bin_rmse = float(np.sqrt(np.mean((src_bins - ref_bins) ** 2)))
    glob_c_err = 0.5 * (abs(src_dna.mean_C - ref_dna.mean_C) + abs(src_dna.p75_C - ref_dna.p75_C))
    chroma_err = 3.2 * (0.55 * bin_rmse + 0.45 * glob_c_err)

    # 4. Circular Hue Error (0.0 when reference is monochrome)
    if ref_dna.is_monochrome:
        hue_err = 0.0
        total_score = 0.45 * tone_err + 0.15 * wb_split_err + 0.40 * chroma_err
    else:
        num = 0.0
        den = 0.0
        for s_sec, r_sec in zip(src_dna.hue_sectors, ref_dna.hue_sectors):
            w_cov = min(s_sec.coverage, r_sec.coverage)
            if w_cov >= 0.004:
                dh = abs(_wrap_angle_deg(s_sec.mean_oklch_hue_deg - r_sec.mean_oklch_hue_deg)) / 180.0
                dc = abs(s_sec.mean_C - r_sec.mean_C) * 3.0
                num += w_cov * (0.65 * dh + 0.35 * dc)
                den += w_cov
        hue_err = (num / den) if den > 1e-6 else 0.0
        total_score = (
            0.34 * tone_err
            + 0.34 * wb_split_err
            + 0.18 * chroma_err
            + 0.14 * hue_err
        )

    return DnaDistanceBreakdown(
        total_score=float(max(0.0, total_score)),
        tone_err=float(max(0.0, tone_err)),
        wb_split_err=float(max(0.0, wb_split_err)),
        chroma_err=float(max(0.0, chroma_err)),
        hue_err=float(max(0.0, hue_err)),
    )

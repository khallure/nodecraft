"""Pro Adaptive DAG Reference Matcher & Live 2-Pass Closed-Loop Calibrator.

Synthesizes minimal, reference-adaptive native DaVinci Resolve Color Page node
graphs (`DagSpec`) from multi-scale OkLab/OkLCh `ReferenceDNA`, compiled through
`dag_compiler.py` using strictly empirically verified Resolve 20.3.2+ schemas.

Zero DCTL, zero `.cube` LUTs, zero cloud APIs, zero ML weights.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field, replace
from typing import Any

import numpy as np
from PIL import Image

from nodecraft.engine.camera_detect import detect_flat_log_frame
from nodecraft.engine.dag_compiler import (
    PARAM_CURVE_Y,
    PARAM_GAIN_B,
    PARAM_GAIN_G,
    PARAM_GAIN_R,
    PARAM_GAMMA_B,
    PARAM_GAMMA_G,
    PARAM_GAMMA_R,
    PARAM_HUE_VS_HUE,
    PARAM_HUE_VS_SAT,
    PARAM_KEY_OUTPUT_GAIN,
    PARAM_LIFT_B,
    PARAM_LIFT_G,
    PARAM_LIFT_R,
    PARAM_LOG_HIGH_B,
    PARAM_LOG_HIGH_G,
    PARAM_LOG_HIGH_R,
    PARAM_LOG_HIGH_RANGE,
    PARAM_LOG_LOW_RANGE,
    PARAM_LOG_MID_B,
    PARAM_LOG_MID_G,
    PARAM_LOG_MID_R,
    PARAM_LOG_SHADOW_B,
    PARAM_LOG_SHADOW_G,
    PARAM_LOG_SHADOW_R,
    PARAM_LUM_VS_SAT,
    PARAM_MATTE_BLUR_RADIUS,
    PARAM_PRIMARY_OFFSET_B,
    PARAM_PRIMARY_OFFSET_G,
    PARAM_PRIMARY_OFFSET_R,
    PARAM_QUAL_HUE_CENTER,
    PARAM_QUAL_HUE_SOFT,
    PARAM_QUAL_HUE_WIDTH,
    PARAM_QUAL_LUM_HIGH,
    PARAM_QUAL_LUM_LOW,
    PARAM_QUAL_MODE,
    PARAM_QUAL_SAT_HIGH,
    PARAM_QUAL_SAT_LOW,
    PARAM_RGB_MIXER_PRESERVE_LUM,
    PARAM_RGB_MIXER_WEIGHT_B,
    PARAM_RGB_MIXER_WEIGHT_G,
    PARAM_RGB_MIXER_WEIGHT_R,
    DagEdge,
    DagNode,
    DagSpec,
    build_custom_yrgb_curve,
    build_lum_vs_sat_curve,
    build_periodic_hue_curve,
    key_edge,
    make_layer_mixer_node,
    make_parallel_mixer_node,
    rgb_edge,
)
from nodecraft.engine.drx_engine import (
    COLOR_SLICE_ORDER,
    PARAM_COLOR_SLICE_SAT,
    PARAM_OFFSET_B,
    PARAM_OFFSET_G,
    PARAM_OFFSET_R,
    PARAM_POWER_B,
    PARAM_POWER_G,
    PARAM_POWER_R,
    PARAM_RGB_MIXER_MODE,
    PARAM_SATURATION,
    PARAM_SLOPE_B,
    PARAM_SLOPE_G,
    PARAM_SLOPE_R,
    PARAM_TEMP,
    PARAM_TINT,
    ColorSliceBandValues,
    make_cst_spec,
    make_film_grain_spec,
    make_film_look_spec,
    make_glow_spec,
    make_halation_spec,
    make_vignette_spec,
)
from nodecraft.engine.matcher import (
    _BAND_NEIGHBORS,
    _wrap_angle_deg,
    analyze_image,
)
from nodecraft.engine.palette import (
    ColorPalette,
    ImageInput,
    extract_palette,
    linear_to_srgb,
    load_pil_rgb,
    oklab_to_srgb,
    srgb_to_linear,
)
from nodecraft.engine.planner import DWG_COLORSPACE, DWG_GAMMA
from nodecraft.engine.portrait_match import PortraitLight, compile_portrait, detect_portrait_light
from nodecraft.engine.presets import get_camera_profile, get_output_profile
from nodecraft.engine.reference_dna import (
    DnaDistanceBreakdown,
    ReferenceDNA,
    compute_dna_distance,
    extract_reference_dna,
)
from nodecraft.engine.resolve_bridge import ClipSnapshot, ResolveBridge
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
    SkinState,
    ToneState,
    VignetteState,
)

# 5 canonical anchor indices inside the 16-point `TONAL_QUANTILE_PCTS` profile:
#   idx 1 -> p02 (black floor), idx 6 -> p30 (shadow), idx 8 -> p50 (mid),
#   idx 11 -> p78 (highlight), idx 15 -> p99 (white ceiling).
_CURVE_ANCHOR_INDICES: tuple[int, ...] = (1, 6, 8, 11, 15)
_CURVE_CANONICAL_X: tuple[float, ...] = (0.0, 256.0, 512.0, 768.0, 1023.0)

# Empirically calibrated adaptive topology thresholds
SPLIT_TONE_SEP_THRESHOLD = 0.023
SPLIT_TONE_ZONE_DELTA_THRESHOLD = 0.026
CONTRAST_LAYER_SHEEN_THRESHOLD = 0.34
CONTRAST_LAYER_DELTA_THRESHOLD = 0.14
CONTRAST_LAYER_OVERLAY_DELTA = 0.55
SKIN_KEY_MIN_PROTECT = 0.10
SKIN_KEY_MIN_COVERAGE_PCT = 1.2
SKIN_KEY_MIN_CAST = 0.14
LOOK_FADE_THRESHOLD = 0.35
LOOK_ROLLOFF_THRESHOLD = 0.48

VALID_TOPOLOGY_MODES: frozenset[str] = frozenset({"auto", "minimal", "full_pro"})


def _clamp(val: float, lo: float, hi: float) -> float:
    if not math.isfinite(val):
        return lo
    return max(lo, min(hi, float(val)))


def _lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def oklab_ab_to_rgb_balance(da: float, db: float) -> tuple[float, float, float]:
    """Convert a perceptual OkLab `(da, db)` shift to zero-luma RGB balance `(dR, dG, dB)`.

    Uses exact finite-difference linearization of Björn Ottosson's inverse OkLab
    transform at neutral mid-gray (`L = 0.55`), then removes Rec.709 luminance so
    wheel tinting stays exposure-neutral.
    """
    eps = 0.02
    base_rgb = oklab_to_srgb(np.array([[0.55, 0.0, 0.0]], dtype=np.float64), clip=False)[0]
    a_rgb = oklab_to_srgb(np.array([[0.55, eps, 0.0]], dtype=np.float64), clip=False)[0]
    b_rgb = oklab_to_srgb(np.array([[0.55, 0.0, eps]], dtype=np.float64), clip=False)[0]

    jac_a = (a_rgb - base_rgb) / eps
    jac_b = (b_rgb - base_rgb) / eps
    drgb = jac_a * float(da) + jac_b * float(db)
    # Remove Rec.709 luma component so split-toning does not shift luminance
    luma = 0.2126 * drgb[0] + 0.7152 * drgb[1] + 0.0722 * drgb[2]
    bal = drgb - luma
    return (float(bal[0]), float(bal[1]), float(bal[2]))


def _enforce_strict_curve_anchors(
    ys: list[float],
    *,
    lo: float = 0.0,
    hi: float = 1023.0,
    min_step: float = 18.0,
) -> tuple[tuple[float, float], ...]:
    """Clamp 5 canonical Custom Y curve knots to monotonic `[0..1023]` coordinates."""
    clamped = [_clamp(y, lo, hi) for y in ys]
    # Forward pass for monotonicity
    for i in range(1, len(clamped)):
        if clamped[i] < clamped[i - 1] + min_step:
            clamped[i] = min(hi, clamped[i - 1] + min_step)
    # Backward pass in case upper ceiling compressed tail
    for i in range(len(clamped) - 2, -1, -1):
        if clamped[i] > clamped[i + 1] - min_step:
            clamped[i] = max(lo, clamped[i + 1] - min_step)
    return tuple((_CURVE_CANONICAL_X[i], round(clamped[i], 2)) for i in range(len(clamped)))


# ---------------------------------------------------------------------------
# Intermediate Parameterized Plan & Result Dataclasses
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DagGradePlan:
    """Continuous, inspectable intermediate plan compiled into a native Resolve `DagSpec`.

    Supports exact strength rescaling (`scale_dag_plan`) and closed-loop Pass 2
    damped residual refinement without losing adaptive topology structure.
    """

    color_management: ColorManagementState
    topology_mode: str = "auto"
    strength: float = 0.75
    skin_protect: float = 0.65
    include_adaptive_fx: bool = True

    # BASE node
    exposure_ev: float = 0.0
    saturation: float = 1.0
    temp: float = 0.0
    tint: float = 0.0
    primary_offset_rgb: tuple[float, float, float] = (0.0, 0.0, 0.0)

    # Monochrome branch
    is_monochrome: bool = False
    mono_rgb_weights: tuple[float, float, float] = (0.2126, 0.7152, 0.0722)

    # Adaptive Module 1: 3-Zone Split-Tone Parallel Branch
    use_split_tone_parallel: bool = False
    shadow_log_rgb: tuple[float, float, float] = (0.0, 0.0, 0.0)
    shadow_lift_rgb: tuple[float, float, float] = (0.0, 0.0, 0.0)
    mid_log_rgb: tuple[float, float, float] = (0.0, 0.0, 0.0)
    mid_gamma_rgb: tuple[float, float, float] = (0.0, 0.0, 0.0)
    high_log_rgb: tuple[float, float, float] = (0.0, 0.0, 0.0)
    high_gain_rgb: tuple[float, float, float] = (1.0, 1.0, 1.0)
    log_low_range: float = 0.30
    log_high_range: float = 0.66

    # Adaptive Module 2: Filmic Contrast / Sheen Layer Mixer Branch
    use_contrast_layer: bool = False
    contrast_layer_mode: str = "Softlight"
    contrast_layer_gain: float = 0.0
    contrast_top_curve_y: tuple[tuple[float, float], ...] = (
        (0.0, 0.0),
        (256.0, 232.0),
        (512.0, 512.0),
        (768.0, 792.0),
        (1023.0, 1023.0),
    )

    # Adaptive Module 3: Skin Protection Blue-Key Branch
    use_skin_key_branch: bool = False
    skin_key_gain: float = 0.0
    skin_guard_gamma_rgb: tuple[float, float, float] = (0.0, 0.0, 0.0)
    skin_guard_gain_rgb: tuple[float, float, float] = (1.0, 1.0, 1.0)
    skin_guard_sat: float = 1.0

    # Adaptive Module 4: Curves & Color Slice Finishing
    use_curves_node: bool = False
    custom_curve_y: tuple[tuple[float, float], ...] = (
        (0.0, 0.0),
        (256.0, 256.0),
        (512.0, 512.0),
        (768.0, 768.0),
        (1023.0, 1023.0),
    )
    lum_vs_sat_deltas: tuple[tuple[float, float], ...] = (
        (0.0, 0.0),
        (0.25, 0.0),
        (0.50, 0.0),
        (0.75, 0.0),
        (1.0, 0.0),
    )
    use_lum_vs_sat: bool = False
    hue_vs_hue_anchors: tuple[tuple[float, float], ...] = ()
    use_hue_vs_hue: bool = False
    hue_vs_sat_anchors: tuple[tuple[float, float], ...] = ()
    use_hue_vs_sat: bool = False

    color_slice: ColorSliceState = field(default_factory=ColorSliceState)

    # Adaptive Module 5: Native ResolveFX
    look: LookState = field(default_factory=LookState)
    halation: HalationState = field(default_factory=HalationState)
    glow: GlowState = field(default_factory=GlowState)
    grain: GrainState = field(default_factory=GrainState)
    vignette: VignetteState = field(default_factory=VignetteState)

    # Summary Tone values for GradeState compatibility
    summary_contrast: float = 1.0
    summary_pivot: float = DEFAULT_PIVOT
    summary_highlights: float = 0.0
    summary_shadows: float = 0.0
    portrait_light: PortraitLight | None = None


@dataclass(frozen=True)
class DagMatchDiagnostics:
    """Human-readable summary and topology metrics for a v1.3 Adaptive DAG match."""

    topology_tag: str
    active_modules: tuple[str, ...]
    planned_nodes: tuple[str, ...]
    node_count: int
    edge_count: int
    source_luma_p50: float
    reference_luma_p50: float
    source_chroma_p75: float
    reference_chroma_p75: float
    source_skin_pct: float
    reference_skin_pct: float
    split_tone_separation: float
    contrast_sheen_score: float
    reference_is_monochrome: bool
    skin_protect_applied: bool
    strength: float
    skin_protect: float
    initial_distance: DnaDistanceBreakdown
    summary_lines: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "topology_tag": self.topology_tag,
            "active_modules": list(self.active_modules),
            "planned_nodes": list(self.planned_nodes),
            "node_count": self.node_count,
            "edge_count": self.edge_count,
            "source_luma_p50": round(self.source_luma_p50, 4),
            "reference_luma_p50": round(self.reference_luma_p50, 4),
            "source_chroma_p75": round(self.source_chroma_p75, 4),
            "reference_chroma_p75": round(self.reference_chroma_p75, 4),
            "source_skin_pct": round(self.source_skin_pct, 2),
            "reference_skin_pct": round(self.reference_skin_pct, 2),
            "split_tone_separation": round(self.split_tone_separation, 5),
            "contrast_sheen_score": round(self.contrast_sheen_score, 4),
            "reference_is_monochrome": self.reference_is_monochrome,
            "skin_protect_applied": self.skin_protect_applied,
            "strength": round(self.strength, 3),
            "skin_protect": round(self.skin_protect, 3),
            "initial_distance": self.initial_distance.to_dict(),
            "summary_lines": list(self.summary_lines),
        }


@dataclass(frozen=True)
class DagMatchResult:
    """Complete output of an Adaptive DAG Reference Match.

    Exposes both the compiled declarative `dag: DagSpec` and an equivalent
    `grade_state: GradeState` summary for Grade-tab slider synchronization and
    full backward compatibility with UI consumers.
    """

    dag: DagSpec
    plan: DagGradePlan
    full_plan: DagGradePlan
    grade_state: GradeState
    diagnostics: DagMatchDiagnostics
    source_dna: ReferenceDNA
    reference_dna: ReferenceDNA
    source_palette: ColorPalette | None = None
    reference_palette: ColorPalette | None = None


@dataclass(frozen=True)
class LiveRefineResult:
    """Outcome of a Live 2-Pass Closed-Loop Calibration run against DaVinci Resolve."""

    initial_distance: DnaDistanceBreakdown
    pass1_distance: DnaDistanceBreakdown
    pass2_distance: DnaDistanceBreakdown
    kept_pass: int
    final_match: DagMatchResult
    snapshot: ClipSnapshot
    source_image: Image.Image
    pass1_image: Image.Image
    pass2_image: Image.Image
    final_image: Image.Image

    @property
    def final_distance(self) -> DnaDistanceBreakdown:
        return self.pass1_distance if self.kept_pass == 1 else self.pass2_distance

    def summary_text(self) -> str:
        d0 = self.initial_distance.total_score
        d1 = self.pass1_distance.total_score
        d2 = self.pass2_distance.total_score
        if self.kept_pass == 1:
            return (
                f"2-Pass Refine kept Pass 1 (safety guard): "
                f"dist {d0:.4f} → P1 {d1:.4f} (P2 {d2:.4f} reverted)."
            )
        pct = ((d0 - d2) / max(1e-6, d0)) * 100.0
        return (
            f"2-Pass Refine converged (kept Pass 2): "
            f"dist {d0:.4f} → P1 {d1:.4f} → P2 {d2:.4f} ({pct:+.1f}% closer)."
        )


# ---------------------------------------------------------------------------
# Reference DNA -> Full DagGradePlan Solver
# ---------------------------------------------------------------------------


def _build_full_dag_plan(
    src: ReferenceDNA,
    ref: ReferenceDNA,
    *,
    cm: ColorManagementState,
    skin_protect: float,
    include_adaptive_fx: bool,
    topology_mode: str,
) -> DagGradePlan:
    """Compute the unblended (100% strength) adaptive `DagGradePlan` from DNA."""
    mode = str(topology_mode or "auto").strip().lower()
    if mode not in VALID_TOPOLOGY_MODES:
        raise ValueError(f"Unsupported topology_mode {topology_mode!r}; valid: {sorted(VALID_TOPOLOGY_MODES)}")

    sp = _clamp(skin_protect, 0.0, 1.0)
    has_src_skin = src.skin_coverage_pct >= SKIN_KEY_MIN_COVERAGE_PCT
    skin_weight = _clamp((src.skin_coverage_pct - 1.0) / 14.0, 0.0, 1.0) if has_src_skin else 0.0

    # 1. Exposure EV on BASE (damped slightly so Custom Y curve handles fine tonal shape)
    raw_ev = math.log2(max(0.008, ref.tone.mid_linear_luma) / max(0.008, src.tone.mid_linear_luma))
    exposure_ev = _clamp(raw_ev * 0.64, -1.40, 1.40)
    if abs(exposure_ev) < 0.03:
        exposure_ev = 0.0
    slope = 2.0 ** exposure_ev

    # 2. Summary tone metrics (for Grade tab readout & compatibility)
    src_span = max(0.08, src.tone.p90_L - src.tone.p10_L)
    ref_span = max(0.08, ref.tone.p90_L - ref.tone.p10_L)
    contrast_ratio = ref_span / src_span
    summary_contrast = _clamp(1.0 + 0.55 * (contrast_ratio - 1.0), 0.72, 1.55)
    if abs(summary_contrast - 1.0) < 0.02:
        summary_contrast = 1.0
    summary_pivot = _clamp(DEFAULT_PIVOT + 0.30 * (ref.tone.p50_L - 0.50), 0.32, 0.58)
    summary_hi = _clamp(((ref.tone.p96_L - ref.tone.p50_L) - (src.tone.p96_L - src.tone.p50_L)) * 150.0, -45.0, 45.0)
    summary_sh = _clamp(
        ((src.tone.p50_L - src.tone.p05_L) - (ref.tone.p50_L - ref.tone.p05_L)) * 135.0
        + (ref.tone.p05_L - src.tone.p05_L) * 70.0,
        -45.0,
        45.0,
    )

    # 3. Predict post-BASE sRGB Y profile to fit non-double-counted 5-knot Custom Y Curve
    src_y_q = np.asarray(src.tone.srgb_Y_profile, dtype=np.float64)
    ref_y_q = np.asarray(ref.tone.srgb_Y_profile, dtype=np.float64)
    exp_y_after_base = linear_to_srgb(np.clip(srgb_to_linear(src_y_q) * slope, 0.0, 1.0))

    # Map canonical input knots (0, 256, 512, 768, 1023) strictly from post-BASE residual delta
    # so identical source & reference produce an exact identity curve.
    src_exp_blk = float(exp_y_after_base[1])
    src_exp_wht = float(linear_to_srgb(np.clip(srgb_to_linear(np.array([src.tone.white_ceiling])) * slope, 0.0, 1.0))[0])
    y_targets: list[float] = []
    for k, x_can in enumerate(_CURVE_CANONICAL_X):
        q_idx = _CURVE_ANCHOR_INDICES[k]
        dy_q = float(ref_y_q[q_idx] - exp_y_after_base[q_idx])
        if k == 0:
            d_blk = ref.tone.black_floor - src_exp_blk
            if d_blk > 0.015 and ref.tone.faded_black_score >= 0.12:
                target_y = _clamp(d_blk * 1023.0 * 0.72, 0.0, 140.0)
            else:
                target_y = 0.0
        elif k == 4:
            d_wht = ref.tone.white_ceiling - src_exp_wht
            if d_wht < -0.015:
                target_y = _clamp(1023.0 + d_wht * 1023.0 * 0.55, 880.0, 1023.0)
            else:
                target_y = 1023.0
        else:
            gain_k = 0.72 if k == 2 else 0.78
            target_y = _clamp(x_can + dy_q * 1023.0 * gain_k, 24.0, 998.0)
        y_targets.append(target_y)

    custom_curve_y = _enforce_strict_curve_anchors(y_targets)
    curve_max_dev = max(abs(y - x) for x, y in custom_curve_y)

    # 4. Monochrome Reference Path (clean minimal `BASE -> NC:CURVES -> BW`)
    if ref.is_monochrome:
        grain = GrainState(enabled=False)
        vignette = VignetteState(enabled=False)
        if include_adaptive_fx:
            vig_delta = ref.vignette_falloff - src.vignette_falloff
            if ref.vignette_falloff >= 0.14 and vig_delta >= 0.08:
                vignette = VignetteState(
                    enabled=True,
                    size=_clamp(0.62 - vig_delta * 0.55, 0.38, 0.64),
                    softness=0.68,
                    opacity=_clamp(0.30 + vig_delta * 1.45, 0.30, 0.78),
                )
            grain_delta = ref.grain_score - src.grain_score
            if ref.grain_score >= 0.018 and grain_delta >= 0.008:
                grain = GrainState(
                    enabled=True,
                    strength=_clamp(0.12 + grain_delta * 7.5, 0.12, 0.38),
                    size=0.52,
                    texture=0.68,
                )

        return DagGradePlan(
            color_management=cm,
            topology_mode=mode,
            strength=1.0,
            skin_protect=sp,
            include_adaptive_fx=include_adaptive_fx,
            exposure_ev=exposure_ev,
            saturation=1.0,
            temp=0.0,
            tint=0.0,
            is_monochrome=True,
            mono_rgb_weights=ref.mono_rgb_weights,
            use_curves_node=(curve_max_dev >= 8.0),
            custom_curve_y=custom_curve_y,
            grain=grain,
            vignette=vignette,
            summary_contrast=summary_contrast,
            summary_pivot=summary_pivot,
            summary_highlights=summary_hi,
            summary_shadows=summary_sh,
        )

    # 5. Chromatic BASE: White Balance + Global Saturation + subtle Primary Offset
    delta_b = ref.wb_b - src.wb_b
    delta_a = ref.wb_a - src.wb_a
    raw_temp = _clamp(delta_b * 3400.0, -620.0, 620.0)
    raw_tint = _clamp(delta_a * 265.0, -42.0, 42.0)

    src_c_ref = max(0.024, 0.6 * src.p75_C + 0.4 * src.mean_C)
    ref_c_ref = max(0.014, 0.6 * ref.p75_C + 0.4 * ref.mean_C)
    sat_ratio = ref_c_ref / src_c_ref
    raw_sat = _clamp(1.0 + 0.56 * (sat_ratio - 1.0), 0.46, 1.52)

    wb_damp = 1.0 - (0.30 * sp * (0.45 + 0.55 * skin_weight)) if (has_src_skin and sp > 0.0) else 1.0
    temp = raw_temp * wb_damp
    tint = raw_tint * wb_damp
    if has_src_skin and sp > 0.0:
        sat_damp = 1.0 - 0.25 * sp * (0.45 + 0.55 * skin_weight)
        saturation = 1.0 + (raw_sat - 1.0) * sat_damp
    else:
        saturation = raw_sat

    if abs(temp) < 10.0:
        temp = 0.0
    if abs(tint) < 0.8:
        tint = 0.0
    if abs(saturation - 1.0) < 0.02:
        saturation = 1.0

    # Subtle midtone neutral-anchored Primary Offset assist for strong chromatic casts
    off_r, off_g, off_b = oklab_ab_to_rgb_balance(delta_a * 0.22 * wb_damp, delta_b * 0.22 * wb_damp)
    primary_offset_rgb = (
        round(_clamp(off_r, -0.04, 0.04), 5),
        round(_clamp(off_g, -0.04, 0.04), 5),
        round(_clamp(off_b, -0.04, 0.04), 5),
    )

    # 6. Adaptive Module 1: 3-Zone Split-Tone Parallel Branch (`NC:SHADOW / NC:MID / NC:HIGH -> NC:PAR MIX`)
    # Target residual chromaticity relative to global WB so WB isn't double-counted.
    res_sh_a = (ref.shadow.mean_a - ref.wb_a) - (src.shadow.mean_a - src.wb_a)
    res_sh_b = (ref.shadow.mean_b - ref.wb_b) - (src.shadow.mean_b - src.wb_b)
    res_mid_a = (ref.midtone.mean_a - ref.wb_a) - (src.midtone.mean_a - src.wb_a)
    res_mid_b = (ref.midtone.mean_b - ref.wb_b) - (src.midtone.mean_b - src.wb_b)
    res_hi_a = (ref.highlight.mean_a - ref.wb_a) - (src.highlight.mean_a - src.wb_a)
    res_hi_b = (ref.highlight.mean_b - ref.wb_b) - (src.highlight.mean_b - src.wb_b)

    zone_split_delta = max(
        math.hypot(res_sh_a - res_hi_a, res_sh_b - res_hi_b),
        math.hypot(res_sh_a, res_sh_b),
        math.hypot(res_hi_a, res_hi_b),
    )
    use_split_tone = (
        mode == "full_pro"
        or (
            mode == "auto"
            and (
                (ref.split_tone_separation >= SPLIT_TONE_SEP_THRESHOLD and zone_split_delta >= 0.018)
                or zone_split_delta >= 0.045
            )
        )
    )

    # Convert residual zone OkLab shifts to calibrated Log + Primary wheels.
    # Compensate gently for 3-way Parallel Mixer averaging (~1/3 per branch) while staying strictly bounded.
    sh_bal = oklab_ab_to_rgb_balance(res_sh_a, res_sh_b)
    mid_bal = oklab_ab_to_rgb_balance(res_mid_a, res_mid_b)
    hi_bal = oklab_ab_to_rgb_balance(res_hi_a, res_hi_b)

    shadow_log_rgb = tuple(round(_clamp(v * 0.95, -0.15, 0.15), 5) for v in sh_bal)
    shadow_lift_rgb = tuple(round(_clamp(v * 0.34, -0.055, 0.055), 5) for v in sh_bal)
    mid_log_rgb = tuple(round(_clamp(v * 0.85, -0.14, 0.14), 5) for v in mid_bal)
    mid_gamma_rgb = tuple(round(_clamp(v * 0.42, -0.065, 0.065), 5) for v in mid_bal)
    high_log_rgb = tuple(round(_clamp(v * 0.95, -0.15, 0.15), 5) for v in hi_bal)
    high_gain_rgb = tuple(round(_clamp(1.0 + v * 0.85, 0.84, 1.18), 5) for v in hi_bal)

    # 7. Adaptive Module 2: Filmic Contrast / Sheen Layer Mixer Branch (`NC:CONTRAST_TOP -> NC:LAYER MIX`)
    sheen_delta = ref.tone.contrast_sheen_score - src.tone.contrast_sheen_score
    use_contrast_layer = (
        mode == "full_pro"
        or (
            mode == "auto"
            and (
                (ref.tone.contrast_sheen_score >= CONTRAST_LAYER_SHEEN_THRESHOLD and sheen_delta >= CONTRAST_LAYER_DELTA_THRESHOLD)
                or (contrast_ratio >= 1.24 and ref.tone.mid_slope >= 0.62)
            )
        )
    )
    if use_contrast_layer:
        layer_mode = "Overlay" if sheen_delta >= CONTRAST_LAYER_OVERLAY_DELTA else "Softlight"
        layer_gain = _clamp(0.18 + 0.36 * max(0.0, sheen_delta), 0.16, 0.46)
        s_push = _clamp(28.0 + 42.0 * max(0.0, sheen_delta), 22.0, 68.0)
        top_blk = _clamp(ref.tone.black_floor * 280.0, 0.0, 48.0)
        contrast_top_curve_y = _enforce_strict_curve_anchors(
            [top_blk, 256.0 - s_push, 512.0, 768.0 + s_push * 0.85, 1023.0]
        )
        # Slightly relax NC:CURVES midtone contrast so Layer Mixer + Curves do not over-crunch
        if curve_max_dev > 10.0:
            relaxed = [
                _lerp(custom_curve_y[i][0], custom_curve_y[i][1], 0.82)
                for i in range(len(custom_curve_y))
            ]
            custom_curve_y = _enforce_strict_curve_anchors(relaxed)
    else:
        layer_mode = "Softlight"
        layer_gain = 0.0
        contrast_top_curve_y = (
            (0.0, 0.0),
            (256.0, 232.0),
            (512.0, 512.0),
            (768.0, 792.0),
            (1023.0, 1023.0),
        )

    # 8. Adaptive Module 3: Skin Protection Blue-Key Branch (`NC:SKIN_QUAL` -> `NC:SKIN_GUARD`)
    cast_magnitude = (
        abs(temp) / 400.0
        + abs(tint) / 25.0
        + abs(saturation - 1.0) * 1.5
        + (ref.split_tone_separation * 4.0 if use_split_tone else 0.0)
    )
    use_skin_key = (
        has_src_skin
        and sp > SKIN_KEY_MIN_PROTECT
        and (mode == "full_pro" or (mode == "auto" and cast_magnitude >= SKIN_KEY_MIN_CAST))
    )
    if use_skin_key:
        skin_key_gain = _clamp(0.32 + 0.52 * sp, 0.20, 0.84)
        # Counter-balance global WB cast gently inside the skin matte so skin stays healthy
        counter_a = -delta_a * 0.42 * sp
        counter_b = -delta_b * 0.42 * sp
        sk_bal = oklab_ab_to_rgb_balance(counter_a, counter_b)
        skin_guard_gamma_rgb = tuple(round(_clamp(v * 0.38, -0.055, 0.055), 5) for v in sk_bal)
        skin_guard_gain_rgb = tuple(round(_clamp(1.0 + v * 0.35, 0.90, 1.12), 5) for v in sk_bal)
        skin_guard_sat = round(_clamp(1.0 - (saturation - 1.0) * 0.42 * sp, 0.82, 1.16), 4)
    else:
        skin_key_gain = 0.0
        skin_guard_gamma_rgb = (0.0, 0.0, 0.0)
        skin_guard_gain_rgb = (1.0, 1.0, 1.0)
        skin_guard_sat = 1.0

    # 9. Adaptive Module 4a: 5-Zone `Lum vs Sat` Curve (verified empirical sign via `build_lum_vs_sat_curve`)
    lvs_x = (0.0, 0.25, 0.50, 0.75, 1.0)
    lvs_deltas: list[tuple[float, float]] = []
    max_lvs = 0.0
    for idx in range(5):
        s_bin = src.luma_sat_bins[idx]
        r_bin = ref.luma_sat_bins[idx]
        expected_c = s_bin.mean_C * saturation
        denom = max(0.032, expected_c, r_bin.mean_C)
        rel_diff = (r_bin.mean_C - expected_c) / denom
        conf = _clamp(min(s_bin.coverage, r_bin.coverage) / 0.03, 0.25, 1.0)
        delta_sat = _clamp(0.42 * rel_diff * conf, -0.32, 0.26)
        if abs(delta_sat) < 0.025:
            delta_sat = 0.0
        max_lvs = max(max_lvs, abs(delta_sat))
        lvs_deltas.append((lvs_x[idx], round(delta_sat, 4)))
    use_lum_vs_sat = max_lvs >= 0.045

    # 10. Adaptive Module 4b: Periodic 6-Knot `Hue vs Hue` & `Hue vs Sat` (aggregated from 12 HSV sectors)
    hvh_anchors: list[tuple[float, float]] = []
    hvs_anchors: list[tuple[float, float]] = []
    max_hvh_dev = 0.0
    max_hvs_dev = 0.0
    for k in range(6):
        # Aggregate paired 30-deg sectors around primary/secondary HSV anchor `k / 6.0`
        s_idx = (k * 2) % 12
        s_prev = (s_idx - 1) % 12
        s_next = (s_idx + 1) % 12
        src_sec = src.hue_sectors[s_idx]
        ref_sec = ref.hue_sectors[s_idx]
        # Allow gentle neighbor fallback when target hue migrated into adjacent 30° bin
        target_sec = ref_sec
        if ref_sec.coverage < 0.008:
            cand = max(ref.hue_sectors[s_prev], ref.hue_sectors[s_next], key=lambda sc: sc.coverage)
            if cand.coverage >= 0.025:
                target_sec = cand

        conf = _clamp(min(src_sec.coverage, target_sec.coverage) / 0.025, 0.0, 1.0)
        if src_sec.coverage >= 0.008 and target_sec.coverage >= 0.008:
            # Empirical Resolve Hue vs Hue sign: y = 0.5 + delta_h_deg / 360.0 shifts OkLCh hue by +delta_h_deg
            dh = _clamp(_wrap_angle_deg(target_sec.mean_oklch_hue_deg - src_sec.mean_oklch_hue_deg), -36.0, 36.0)
            # Protect skin sector (k=0 Red-Orange / k=1 Yellow-Orange)
            sec_damp = (1.0 - 0.65 * sp) if (k in (0, 1) and has_src_skin and sp > 0.0) else 1.0
            dy_h = _clamp((dh / 360.0) * 0.62 * conf * sec_damp, -0.10, 0.10)
            if abs(dy_h) < 0.014:
                dy_h = 0.0

            # Empirical Resolve Hue vs Sat sign: y < 0.5 BOOSTS sat, y > 0.5 REDUCES sat
            exp_c = max(0.020, src_sec.mean_C * saturation)
            sat_d = _clamp(0.28 * (target_sec.mean_C / exp_c - 1.0) * conf * sec_damp, -0.22, 0.20)
            if abs(sat_d) < 0.03:
                sat_d = 0.0
        else:
            dy_h = 0.0
            sat_d = 0.0

        max_hvh_dev = max(max_hvh_dev, abs(dy_h))
        max_hvs_dev = max(max_hvs_dev, abs(sat_d))
        hvh_anchors.append((k / 6.0, round(_clamp(0.5 + dy_h, 0.36, 0.64), 4)))
        hvs_anchors.append((k / 6.0, round(_clamp(0.5 - sat_d, 0.24, 0.76), 4)))

    use_hue_vs_hue = max_hvh_dev >= 0.018
    use_hue_vs_sat = max_hvs_dev >= 0.045
    use_curves_node = (curve_max_dev >= 8.0) or use_lum_vs_sat or use_hue_vs_hue or use_hue_vs_sat

    # 11. Adaptive Module 4c: 7-Band Color Slice (`COLOR` node — especially band Density & selective tint)
    slice_bands: dict[str, ColorSliceBandState] = {}
    any_slice = False
    # Attenuate Color Slice hue/sat slightly if Hue curves already handle part of hue migration
    hue_share = 0.62 if use_hue_vs_hue else 1.0
    sat_share = 0.62 if use_hue_vs_sat else 1.0
    for name in COLOR_SLICE_ORDER:
        sb = src.color_slice_bands[name]
        rb = ref.color_slice_bands[name]
        if sb.coverage < 0.008:
            slice_bands[name] = ColorSliceBandState()
            continue

        target_h = rb.mean_hue_deg
        target_C = rb.mean_C
        target_L = rb.mean_L
        conf = _clamp(min(sb.coverage, rb.coverage) / 0.03, 0.0, 1.0)
        if rb.coverage < 0.008:
            n_prev, n_next = _BAND_NEIGHBORS[name]
            cand = max((ref.color_slice_bands[n_prev], ref.color_slice_bands[n_next]), key=lambda b: b.coverage)
            if cand.coverage >= 0.035:
                target_h = cand.mean_hue_deg
                target_C = cand.mean_C
                target_L = cand.mean_L
                conf = _clamp(cand.coverage / 0.12, 0.0, 0.55)
            else:
                slice_bands[name] = ColorSliceBandState()
                continue

        dh_deg = _clamp(_wrap_angle_deg(target_h - sb.mean_hue_deg), -38.0, 38.0)
        ui_hue = _clamp((-dh_deg / 125.0) * conf * hue_share, -0.26, 0.26)
        exp_sc = max(0.025, sb.mean_C * saturation)
        ui_sat = _clamp(1.0 + 0.42 * (target_C / exp_sc - 1.0) * conf * sat_share, 0.60, 1.40)
        exp_sl = _clamp(sb.mean_L + (ref.tone.p50_L - src.tone.p50_L) * 0.6, 0.08, 0.95)
        ui_den = _clamp(-(target_L - exp_sl) * 1.35 * conf, -0.36, 0.36)

        if name == "Skin" and sp > 0.0:
            damp = 1.0 - 0.85 * sp
            ui_hue *= damp
            ui_sat = 1.0 + (ui_sat - 1.0) * damp
            ui_den *= damp

        if abs(ui_hue) < 0.014:
            ui_hue = 0.0
        if abs(ui_sat - 1.0) < 0.04:
            ui_sat = 1.0
        if abs(ui_den) < 0.028:
            ui_den = 0.0

        bs = ColorSliceBandState(hue=ui_hue, sat=ui_sat, density=ui_den).clamped()
        if bs.is_non_neutral():
            any_slice = True
        slice_bands[name] = bs
    color_slice = ColorSliceState(enabled=any_slice, bands=slice_bands)

    # 12. Adaptive Module 5: Native ResolveFX (`LOOK`, `HALATION`, `GLOW`, `GRAIN`, `VIGNETTE`)
    look = LookState(enabled=False)
    halation = HalationState(enabled=False)
    glow = GlowState(enabled=False)
    grain = GrainState(enabled=False)
    vignette = VignetteState(enabled=False)

    if include_adaptive_fx:
        fade_delta = ref.tone.faded_black_score - src.tone.faded_black_score
        roll_delta = ref.tone.highlight_rolloff_score - src.tone.highlight_rolloff_score
        fade_trigger = ref.tone.faded_black_score >= LOOK_FADE_THRESHOLD and fade_delta >= 0.14
        roll_trigger = ref.tone.highlight_rolloff_score >= LOOK_ROLLOFF_THRESHOLD and roll_delta >= 0.14
        if fade_trigger or roll_trigger:
            fade_amt = _clamp(fade_delta * 0.42, 0.0, 0.30) if fade_trigger else 0.0
            roll_amt = _clamp(roll_delta * 0.48, 0.0, 0.38) if roll_trigger else 0.0
            if fade_amt >= 0.06 or roll_amt >= 0.12:
                look = LookState(
                    enabled=True,
                    core_look="clean",
                    look_blend=0.0,
                    faded_blacks=round(fade_amt, 4),
                    highlight_rolloff=round(roll_amt, 4),
                    subtractive_sat=1.0,
                )

        vig_delta = ref.vignette_falloff - src.vignette_falloff
        if ref.vignette_falloff >= 0.14 and vig_delta >= 0.08:
            vignette = VignetteState(
                enabled=True,
                size=_clamp(0.62 - vig_delta * 0.55, 0.38, 0.64),
                softness=0.68,
                opacity=_clamp(0.30 + vig_delta * 1.45, 0.30, 0.78),
            )

        glow_delta = ref.glow_score - src.glow_score
        if ref.glow_score >= 0.14 and glow_delta >= 0.06:
            glow = GlowState(
                enabled=True,
                gain=_clamp(0.32 + glow_delta * 1.15, 0.32, 0.70),
                spread=0.62,
                threshold=0.72,
                opacity=_clamp(0.22 + glow_delta * 0.85, 0.22, 0.50),
            )

        hal_delta = ref.halation_score - src.halation_score
        if ref.halation_score >= 0.06 and hal_delta >= 0.035:
            halation = HalationState(
                enabled=True,
                strength=_clamp(0.28 + hal_delta * 1.75, 0.28, 0.66),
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

    return DagGradePlan(
        color_management=cm,
        topology_mode=mode,
        strength=1.0,
        skin_protect=sp,
        include_adaptive_fx=include_adaptive_fx,
        exposure_ev=round(exposure_ev, 4),
        saturation=round(saturation, 4),
        temp=round(temp, 2),
        tint=round(tint, 2),
        primary_offset_rgb=primary_offset_rgb,
        is_monochrome=False,
        mono_rgb_weights=ref.mono_rgb_weights,
        use_split_tone_parallel=use_split_tone,
        shadow_log_rgb=shadow_log_rgb,  # type: ignore[arg-type]
        shadow_lift_rgb=shadow_lift_rgb,  # type: ignore[arg-type]
        mid_log_rgb=mid_log_rgb,  # type: ignore[arg-type]
        mid_gamma_rgb=mid_gamma_rgb,  # type: ignore[arg-type]
        high_log_rgb=high_log_rgb,  # type: ignore[arg-type]
        high_gain_rgb=high_gain_rgb,  # type: ignore[arg-type]
        use_contrast_layer=use_contrast_layer,
        contrast_layer_mode=layer_mode,
        contrast_layer_gain=round(layer_gain, 4),
        contrast_top_curve_y=contrast_top_curve_y,
        use_skin_key_branch=use_skin_key,
        skin_key_gain=round(skin_key_gain, 4),
        skin_guard_gamma_rgb=skin_guard_gamma_rgb,  # type: ignore[arg-type]
        skin_guard_gain_rgb=skin_guard_gain_rgb,  # type: ignore[arg-type]
        skin_guard_sat=skin_guard_sat,
        use_curves_node=use_curves_node,
        custom_curve_y=custom_curve_y,
        lum_vs_sat_deltas=tuple(lvs_deltas),
        use_lum_vs_sat=use_lum_vs_sat,
        hue_vs_hue_anchors=tuple(hvh_anchors),
        use_hue_vs_hue=use_hue_vs_hue,
        hue_vs_sat_anchors=tuple(hvs_anchors),
        use_hue_vs_sat=use_hue_vs_sat,
        color_slice=color_slice,
        look=look,
        halation=halation,
        glow=glow,
        grain=grain,
        vignette=vignette,
        summary_contrast=round(summary_contrast, 4),
        summary_pivot=round(summary_pivot, 4),
        summary_highlights=round(summary_hi, 2),
        summary_shadows=round(summary_sh, 2),
    )


# ---------------------------------------------------------------------------
# Deterministic Strength Scaling (`0.0..1.0`)
# ---------------------------------------------------------------------------


def scale_dag_plan(
    full_plan: DagGradePlan,
    strength: float,
    *,
    base_color_management: ColorManagementState | None = None,
) -> DagGradePlan:
    """Scale every parameter, curve, wheel, and Key Gain cleanly by `strength` (`0..1`)."""
    t = _clamp(strength, 0.0, 1.0)
    cm = (
        base_color_management.clamped()
        if base_color_management is not None
        else full_plan.color_management.clamped()
    )
    if t <= 0.005:
        return DagGradePlan(
            color_management=cm,
            topology_mode=full_plan.topology_mode,
            strength=0.0,
            skin_protect=full_plan.skin_protect,
            include_adaptive_fx=full_plan.include_adaptive_fx,
        )

    portrait = full_plan.portrait_light
    if portrait is not None and cm.needs_cst_in() and cm.output_cst_enabled:
        amount = t / 0.75
        protection = full_plan.skin_protect
        gain = min(0.94, 0.73 * protection / 0.65) * min(1.0, amount)
        return DagGradePlan(
            color_management=cm, topology_mode=full_plan.topology_mode,
            strength=t, skin_protect=protection, include_adaptive_fx=full_plan.include_adaptive_fx,
            portrait_light=portrait, use_skin_key_branch=True, skin_key_gain=gain,
            saturation=1 + 0.04 * amount, temp=portrait.temperature * amount,
            tint=portrait.tint * amount, summary_contrast=1 + 0.086 * amount,
            summary_highlights=-5 * amount, summary_shadows=1.5 * amount,
            skin_guard_sat=1 + (0.022 if portrait.golden else 0.009) * amount,
        )

    def _scale_zero(vec: tuple[float, float, float]) -> tuple[float, float, float]:
        return (round(vec[0] * t, 5), round(vec[1] * t, 5), round(vec[2] * t, 5))

    def _scale_one(vec: tuple[float, float, float]) -> tuple[float, float, float]:
        return (
            round(_lerp(1.0, vec[0], t), 5),
            round(_lerp(1.0, vec[1], t), 5),
            round(_lerp(1.0, vec[2], t), 5),
        )

    scaled_y = _enforce_strict_curve_anchors(
        [_lerp(x, y, t) for x, y in full_plan.custom_curve_y]
    )
    scaled_top_y = _enforce_strict_curve_anchors(
        [_lerp(x, y, t) for x, y in full_plan.contrast_top_curve_y]
    )
    scaled_lvs = tuple((x, round(d * t, 4)) for x, d in full_plan.lum_vs_sat_deltas)
    scaled_hvh = tuple((x, round(_lerp(0.5, y, t), 4)) for x, y in full_plan.hue_vs_hue_anchors)
    scaled_hvs = tuple((x, round(_lerp(0.5, y, t), 4)) for x, y in full_plan.hue_vs_sat_anchors)

    # Scale Color Slice bands
    cs_bands: dict[str, ColorSliceBandState] = {}
    any_slice = False
    for name in COLOR_SLICE_ORDER:
        b = full_plan.color_slice.band(name)
        bs = ColorSliceBandState(
            hue=_lerp(0.0, b.hue, t),
            sat=_lerp(1.0, b.sat, t),
            density=_lerp(0.0, b.density, t),
            center=b.center,
        ).clamped()
        if abs(bs.hue) >= 0.008 or abs(bs.sat - 1.0) >= 0.02 or abs(bs.density) >= 0.015:
            any_slice = True
        cs_bands[name] = bs
    scaled_cs = ColorSliceState(enabled=bool(full_plan.color_slice.enabled and any_slice), bands=cs_bands)

    # Scale FX smoothly
    scaled_look = LookState(
        enabled=bool(full_plan.look.enabled and t >= 0.15),
        core_look=full_plan.look.core_look,
        look_blend=_lerp(0.0, full_plan.look.look_blend, t),
        bleach_bypass=_lerp(0.0, full_plan.look.bleach_bypass, t),
        faded_blacks=_lerp(0.0, full_plan.look.faded_blacks, t),
        highlight_rolloff=_lerp(0.0, full_plan.look.highlight_rolloff, t),
        subtractive_sat=_lerp(1.0, full_plan.look.subtractive_sat, t),
    ).clamped()
    scaled_hal = HalationState(
        enabled=bool(full_plan.halation.enabled and t >= 0.20),
        strength=_lerp(0.0, full_plan.halation.strength, t),
        spread=full_plan.halation.spread,
        threshold=full_plan.halation.threshold,
    ).clamped()
    scaled_glow = GlowState(
        enabled=bool(full_plan.glow.enabled and t >= 0.20),
        gain=_lerp(0.0, full_plan.glow.gain, t),
        spread=full_plan.glow.spread,
        threshold=full_plan.glow.threshold,
        opacity=_lerp(0.0, full_plan.glow.opacity, t),
    ).clamped()
    scaled_grain = GrainState(
        enabled=bool(full_plan.grain.enabled and t >= 0.20),
        stock_preset=full_plan.grain.stock_preset,
        strength=_lerp(0.0, full_plan.grain.strength, t),
        size=full_plan.grain.size,
        texture=full_plan.grain.texture,
    ).clamped()
    scaled_vig = VignetteState(
        enabled=bool(full_plan.vignette.enabled and t >= 0.20),
        size=full_plan.vignette.size,
        softness=full_plan.vignette.softness,
        opacity=_lerp(0.0, full_plan.vignette.opacity, t),
    ).clamped()

    use_lvs = bool(full_plan.use_lum_vs_sat and max((abs(d) for _, d in scaled_lvs), default=0.0) >= 0.025)
    use_hvh = bool(full_plan.use_hue_vs_hue and max((abs(y - 0.5) for _, y in scaled_hvh), default=0.0) >= 0.010)
    use_hvs = bool(full_plan.use_hue_vs_sat and max((abs(y - 0.5) for _, y in scaled_hvs), default=0.0) >= 0.025)
    y_dev = max(abs(y - x) for x, y in scaled_y)
    use_curves = bool(full_plan.use_curves_node and (y_dev >= 5.0 or use_lvs or use_hvh or use_hvs))

    return replace(
        full_plan,
        color_management=cm,
        portrait_light=None,
        strength=round(t, 4),
        exposure_ev=round(_lerp(0.0, full_plan.exposure_ev, t), 4),
        saturation=round(_lerp(1.0, full_plan.saturation, t), 4),
        temp=round(_lerp(0.0, full_plan.temp, t), 2),
        tint=round(_lerp(0.0, full_plan.tint, t), 2),
        primary_offset_rgb=_scale_zero(full_plan.primary_offset_rgb),
        is_monochrome=bool(full_plan.is_monochrome and t >= 0.20),
        use_split_tone_parallel=bool(full_plan.use_split_tone_parallel and t >= 0.12),
        shadow_log_rgb=_scale_zero(full_plan.shadow_log_rgb),
        shadow_lift_rgb=_scale_zero(full_plan.shadow_lift_rgb),
        mid_log_rgb=_scale_zero(full_plan.mid_log_rgb),
        mid_gamma_rgb=_scale_zero(full_plan.mid_gamma_rgb),
        high_log_rgb=_scale_zero(full_plan.high_log_rgb),
        high_gain_rgb=_scale_one(full_plan.high_gain_rgb),
        use_contrast_layer=bool(full_plan.use_contrast_layer and t >= 0.15),
        contrast_layer_gain=round(full_plan.contrast_layer_gain * t, 4),
        contrast_top_curve_y=scaled_top_y,
        use_skin_key_branch=bool(full_plan.use_skin_key_branch and t >= 0.15),
        skin_key_gain=round(full_plan.skin_key_gain * t, 4),
        skin_guard_gamma_rgb=_scale_zero(full_plan.skin_guard_gamma_rgb),
        skin_guard_gain_rgb=_scale_one(full_plan.skin_guard_gain_rgb),
        skin_guard_sat=round(_lerp(1.0, full_plan.skin_guard_sat, t), 4),
        use_curves_node=use_curves,
        custom_curve_y=scaled_y,
        lum_vs_sat_deltas=scaled_lvs,
        use_lum_vs_sat=use_lvs,
        hue_vs_hue_anchors=scaled_hvh,
        use_hue_vs_hue=use_hvh,
        hue_vs_sat_anchors=scaled_hvs,
        use_hue_vs_sat=use_hvs,
        color_slice=scaled_cs,
        look=scaled_look,
        halation=scaled_hal,
        glow=scaled_glow,
        grain=scaled_grain,
        vignette=scaled_vig,
        summary_contrast=round(_lerp(1.0, full_plan.summary_contrast, t), 4),
        summary_pivot=round(_lerp(DEFAULT_PIVOT, full_plan.summary_pivot, t), 4),
        summary_highlights=round(_lerp(0.0, full_plan.summary_highlights, t), 2),
        summary_shadows=round(_lerp(0.0, full_plan.summary_shadows, t), 2),
    )


# ---------------------------------------------------------------------------
# DagGradePlan -> Native Declarative `DagSpec` Compiler
# ---------------------------------------------------------------------------


def plan_to_grade_state_summary(plan: DagGradePlan) -> GradeState:
    """Build a compatible `GradeState` summary representing a `DagGradePlan`."""
    skin_state = SkinState(
        enabled=plan.use_skin_key_branch,
        hue=0.0,
        sat=plan.skin_guard_sat if plan.use_skin_key_branch else 1.0,
        density=0.0,
    ).clamped()
    return GradeState(
        color_management=plan.color_management.clamped(),
        base=BaseState(
            exposure_ev=plan.exposure_ev,
            saturation=plan.saturation,
            temp=plan.temp,
            tint=plan.tint,
        ),
        tone=ToneState(
            contrast=plan.summary_contrast,
            pivot=plan.summary_pivot,
            highlights=plan.summary_highlights,
            shadows=plan.summary_shadows,
        ),
        color_slice=plan.color_slice.clamped(),
        skin=skin_state,
        bw=BwState(enabled=plan.is_monochrome),
        look=plan.look.clamped(),
        film=FilmFxState(
            halation=plan.halation.clamped(),
            glow=plan.glow.clamped(),
            grain=plan.grain.clamped(),
            vignette=plan.vignette.clamped(),
        ),
    ).clamped()


def compile_plan_to_dag(plan: DagGradePlan) -> tuple[DagSpec, tuple[str, ...]]:
    """Compile a `DagGradePlan` into a strictly verified native Resolve `DagSpec`."""
    if plan.portrait_light is not None:
        return compile_portrait(plan.portrait_light, plan_to_grade_state_summary(plan),
                                plan.strength, plan.skin_key_gain)
    nodes: list[DagNode] = []
    edges: list[DagEdge] = []
    active_modules: list[str] = []

    cm = plan.color_management.clamped()
    cam = get_camera_profile(cm.input_profile)
    out_prof = get_output_profile(cm.output_profile)

    trunk_tail: str | None = None

    def _append_serial(node: DagNode) -> str:
        nonlocal trunk_tail
        nodes.append(node)
        if trunk_tail is not None:
            edges.append(rgb_edge(trunk_tail, node.key))
        trunk_tail = node.key
        return node.key

    # 1. Sacred CST IN (only when input camera is LOG)
    if not cam.skips_cst_in and cam.input_color_space and cam.input_gamma:
        cst_in_spec = make_cst_spec(
            label="CST IN",
            input_cs=cam.input_color_space,
            input_gamma=cam.input_gamma,
            output_cs=DWG_COLORSPACE,
            output_gamma=DWG_GAMMA,
            fwd_ootf=cam.do_fwd_ootf,
            inv_ootf=cam.do_inv_ootf,
            enabled=True,
        )
        _append_serial(DagNode.from_node_spec("cst_in", cst_in_spec, lane_hint=0))

    # 2. Sacred BASE node (Exposure CDL Slope + Global Saturation + WB Temp/Tint + subtle Primary Offset)
    gain = max(0.05, min(8.0, 2.0 ** plan.exposure_ev))
    base_floats: dict[int, float] = {
        PARAM_SATURATION: float(plan.saturation),
        PARAM_OFFSET_R: 0.0,
        PARAM_OFFSET_G: 0.0,
        PARAM_OFFSET_B: 0.0,
        PARAM_SLOPE_R: gain,
        PARAM_SLOPE_G: gain,
        PARAM_SLOPE_B: gain,
        PARAM_POWER_R: 1.0,
        PARAM_POWER_G: 1.0,
        PARAM_POWER_B: 1.0,
        PARAM_TEMP: float(plan.temp),
        PARAM_TINT: float(plan.tint),
    }
    if not plan.is_monochrome and any(abs(v) > 1e-4 for v in plan.primary_offset_rgb):
        base_floats[PARAM_PRIMARY_OFFSET_R] = float(plan.primary_offset_rgb[0])
        base_floats[PARAM_PRIMARY_OFFSET_G] = float(plan.primary_offset_rgb[1])
        base_floats[PARAM_PRIMARY_OFFSET_B] = float(plan.primary_offset_rgb[2])

    base_key = _append_serial(DagNode(key="base", label="BASE", float_params=base_floats, lane_hint=0))

    # 3. Monochrome vs Chromatic Adaptive Mid-Pipeline DAG
    if plan.is_monochrome:
        if plan.use_curves_node:
            _append_serial(
                DagNode(
                    key="curves",
                    label="CURVES",
                    spline_params={PARAM_CURVE_Y: build_custom_yrgb_curve(plan.custom_curve_y)},
                    lane_hint=0,
                )
            )
            active_modules.append("Tone Curve (Y)")

        wr, wg, wb = plan.mono_rgb_weights
        _append_serial(
            DagNode(
                key="bw",
                label="BW",
                int_params={
                    PARAM_RGB_MIXER_MODE: 4,
                    PARAM_RGB_MIXER_PRESERVE_LUM: 0,
                },
                float_params={
                    PARAM_RGB_MIXER_WEIGHT_R: float(wr),
                    PARAM_RGB_MIXER_WEIGHT_G: float(wg),
                    PARAM_RGB_MIXER_WEIGHT_B: float(wb),
                },
                lane_hint=0,
            )
        )
        active_modules.append("Monochrome RGB Mixer")
    else:
        # 3a. 3-Zone Split-Tone Parallel Mixer Branch (`NC:SHADOW`, `NC:MID`, `NC:HIGH` -> `NC:PAR MIX`)
        if plan.use_split_tone_parallel:
            assert trunk_tail is not None
            upstream = trunk_tail
            sh_node = DagNode(
                key="split_shadow",
                label="SHADOW",
                float_params={
                    PARAM_LOG_SHADOW_R: float(plan.shadow_log_rgb[0]),
                    PARAM_LOG_SHADOW_G: float(plan.shadow_log_rgb[1]),
                    PARAM_LOG_SHADOW_B: float(plan.shadow_log_rgb[2]),
                    PARAM_LOG_LOW_RANGE: float(plan.log_low_range),
                    PARAM_LOG_HIGH_RANGE: float(plan.log_high_range),
                    PARAM_LIFT_R: float(plan.shadow_lift_rgb[0]),
                    PARAM_LIFT_G: float(plan.shadow_lift_rgb[1]),
                    PARAM_LIFT_B: float(plan.shadow_lift_rgb[2]),
                },
                lane_hint=-1,
            )
            mid_node = DagNode(
                key="split_mid",
                label="MID",
                float_params={
                    PARAM_LOG_MID_R: float(plan.mid_log_rgb[0]),
                    PARAM_LOG_MID_G: float(plan.mid_log_rgb[1]),
                    PARAM_LOG_MID_B: float(plan.mid_log_rgb[2]),
                    PARAM_GAMMA_R: float(plan.mid_gamma_rgb[0]),
                    PARAM_GAMMA_G: float(plan.mid_gamma_rgb[1]),
                    PARAM_GAMMA_B: float(plan.mid_gamma_rgb[2]),
                },
                lane_hint=0,
            )
            hi_node = DagNode(
                key="split_high",
                label="HIGH",
                float_params={
                    PARAM_LOG_HIGH_R: float(plan.high_log_rgb[0]),
                    PARAM_LOG_HIGH_G: float(plan.high_log_rgb[1]),
                    PARAM_LOG_HIGH_B: float(plan.high_log_rgb[2]),
                    PARAM_GAIN_R: float(plan.high_gain_rgb[0]),
                    PARAM_GAIN_G: float(plan.high_gain_rgb[1]),
                    PARAM_GAIN_B: float(plan.high_gain_rgb[2]),
                },
                lane_hint=1,
            )
            par_mix = make_parallel_mixer_node("par_mix", "PAR MIX", lane_hint=0)
            nodes.extend([sh_node, mid_node, hi_node, par_mix])
            edges.extend(
                [
                    rgb_edge(upstream, "split_shadow"),
                    rgb_edge(upstream, "split_mid"),
                    rgb_edge(upstream, "split_high"),
                    rgb_edge("split_shadow", "par_mix", dst_port=0),
                    rgb_edge("split_mid", "par_mix", dst_port=1),
                    rgb_edge("split_high", "par_mix", dst_port=2),
                ]
            )
            trunk_tail = "par_mix"
            active_modules.append("3-Zone Split Parallel")

        # 3b. Filmic Contrast / Sheen Layer Mixer Branch (`NC:CONTRAST_TOP` -> `NC:LAYER MIX`)
        if plan.use_contrast_layer and plan.contrast_layer_gain > 0.02:
            assert trunk_tail is not None
            upstream = trunk_tail
            contrast_top = DagNode(
                key="contrast_top",
                label="CONTRAST_TOP",
                int_params={PARAM_RGB_MIXER_MODE: 4},
                float_params={PARAM_KEY_OUTPUT_GAIN: float(plan.contrast_layer_gain)},
                spline_params={PARAM_CURVE_Y: build_custom_yrgb_curve(plan.contrast_top_curve_y)},
                lane_hint=1,
            )
            layer_mix = make_layer_mixer_node(
                "layer_mix",
                "LAYER MIX",
                composite_mode=plan.contrast_layer_mode,
                lane_hint=0,
            )
            nodes.extend([contrast_top, layer_mix])
            edges.extend(
                [
                    rgb_edge(upstream, "contrast_top"),
                    rgb_edge(upstream, "layer_mix", dst_port=0),
                    rgb_edge("contrast_top", "layer_mix", dst_port=1),
                ]
            )
            trunk_tail = "layer_mix"
            active_modules.append(f"Contrast Layer ({plan.contrast_layer_mode})")

        # 3c. Skin Protection Blue-Key Branch (`BASE -> NC:SKIN_QUAL` =BlueKey=> `NC:SKIN_GUARD`)
        if plan.use_skin_key_branch and plan.skin_key_gain > 0.05:
            assert trunk_tail is not None
            upstream = trunk_tail
            skin_qual = DagNode(
                key="skin_qual",
                label="SKIN_QUAL",
                int_params={PARAM_QUAL_MODE: 0},
                float_params={
                    PARAM_QUAL_HUE_CENTER: 0.42,
                    PARAM_QUAL_HUE_WIDTH: 0.14,
                    PARAM_QUAL_HUE_SOFT: 0.06,
                    PARAM_QUAL_SAT_LOW: 0.10,
                    PARAM_QUAL_SAT_HIGH: 0.78,
                    PARAM_QUAL_LUM_LOW: 0.20,
                    PARAM_QUAL_LUM_HIGH: 0.92,
                    PARAM_MATTE_BLUR_RADIUS: 0.06,
                },
                lane_hint=2,
            )
            skin_guard = DagNode(
                key="skin_guard",
                label="SKIN_GUARD",
                float_params={
                    PARAM_GAMMA_R: float(plan.skin_guard_gamma_rgb[0]),
                    PARAM_GAMMA_G: float(plan.skin_guard_gamma_rgb[1]),
                    PARAM_GAMMA_B: float(plan.skin_guard_gamma_rgb[2]),
                    PARAM_GAIN_R: float(plan.skin_guard_gain_rgb[0]),
                    PARAM_GAIN_G: float(plan.skin_guard_gain_rgb[1]),
                    PARAM_GAIN_B: float(plan.skin_guard_gain_rgb[2]),
                    PARAM_SATURATION: float(plan.skin_guard_sat),
                    PARAM_KEY_OUTPUT_GAIN: float(plan.skin_key_gain),
                },
                key_input_invert=False,  # Explicit 204472347 = 0 (Inside skin mask)
                lane_hint=0,
            )
            nodes.extend([skin_qual, skin_guard])
            edges.extend(
                [
                    rgb_edge(base_key, "skin_qual"),
                    rgb_edge(upstream, "skin_guard"),
                    key_edge("skin_qual", "skin_guard", src_port=1, dst_port=1),
                ]
            )
            trunk_tail = "skin_guard"
            active_modules.append("Skin Blue-Key Guard")

        # 3d. Finishing Curves (`NC:CURVES`: Custom Y + Lum vs Sat + Hue vs Hue + Hue vs Sat)
        if plan.use_curves_node:
            splines: dict[int, list[tuple[float, float]]] = {}
            curve_parts: list[str] = []
            if max(abs(y - x) for x, y in plan.custom_curve_y) >= 4.0:
                splines[PARAM_CURVE_Y] = build_custom_yrgb_curve(plan.custom_curve_y)
                curve_parts.append("Y")
            if plan.use_lum_vs_sat:
                splines[PARAM_LUM_VS_SAT] = build_lum_vs_sat_curve(plan.lum_vs_sat_deltas)
                curve_parts.append("Lum/Sat")
            if plan.use_hue_vs_hue and len(plan.hue_vs_hue_anchors) >= 2:
                splines[PARAM_HUE_VS_HUE] = build_periodic_hue_curve(plan.hue_vs_hue_anchors, period=1.0)
                curve_parts.append("Hue/Hue")
            if plan.use_hue_vs_sat and len(plan.hue_vs_sat_anchors) >= 2:
                splines[PARAM_HUE_VS_SAT] = build_periodic_hue_curve(plan.hue_vs_sat_anchors, period=1.0)
                curve_parts.append("Hue/Sat")
            if splines:
                _append_serial(
                    DagNode(
                        key="curves",
                        label="CURVES",
                        spline_params=splines,
                        lane_hint=0,
                    )
                )
                active_modules.append(f"Curves ({'+'.join(curve_parts)})")

        # 3e. Selective Color Slice (`COLOR`)
        if plan.color_slice.enabled and plan.color_slice.has_non_neutral_values():
            _append_serial(
                DagNode(
                    key="color",
                    label="COLOR",
                    slice_params={PARAM_COLOR_SLICE_SAT: plan.color_slice.band_values_tuple()},
                    color_slice_active=True,
                    lane_hint=0,
                )
            )
            active_modules.append("Color Slice")

        # 3f. Pre-CST Native ResolveFX (`LOOK`, `HALATION`, `GLOW`)
        if plan.look.enabled:
            lk = plan.look.clamped()
            _append_serial(
                DagNode.from_node_spec(
                    "look",
                    make_film_look_spec(
                        enabled=True,
                        core_look=lk.core_look,
                        look_blend=lk.look_blend,
                        bleach_bypass=lk.bleach_bypass,
                        faded_blacks=lk.faded_blacks,
                        highlight_rolloff=lk.highlight_rolloff,
                        subtractive_sat=lk.subtractive_sat,
                    ),
                    lane_hint=0,
                )
            )
            active_modules.append("Film Look")

        if plan.halation.enabled:
            h = plan.halation.clamped()
            _append_serial(
                DagNode.from_node_spec(
                    "halation",
                    make_halation_spec(
                        enabled=True,
                        strength=h.strength,
                        spread=h.spread,
                        threshold=h.threshold,
                    ),
                    lane_hint=0,
                )
            )
            active_modules.append("Halation")

        if plan.glow.enabled:
            g = plan.glow.clamped()
            _append_serial(
                DagNode.from_node_spec(
                    "glow",
                    make_glow_spec(
                        enabled=True,
                        threshold=g.threshold,
                        spread=g.spread,
                        gain=g.gain,
                        opacity=g.opacity,
                    ),
                    lane_hint=0,
                )
            )
            active_modules.append("Glow")

    # 4. Sacred CST OUT (DWG -> Display Rec.709)
    if cm.output_cst_enabled:
        cst_out_spec = make_cst_spec(
            label="CST OUT",
            input_cs=DWG_COLORSPACE,
            input_gamma=DWG_GAMMA,
            output_cs=out_prof.output_color_space,
            output_gamma=out_prof.output_gamma,
            fwd_ootf=out_prof.do_fwd_ootf,
            inv_ootf=out_prof.do_inv_ootf,
            enabled=True,
        )
        _append_serial(DagNode.from_node_spec("cst_out", cst_out_spec, lane_hint=0))

    # 5. Post-CST Native ResolveFX (`GRAIN`, `VIGNETTE`)
    if plan.grain.enabled:
        gr = plan.grain.clamped()
        _append_serial(
            DagNode.from_node_spec(
                "grain",
                make_film_grain_spec(
                    enabled=True,
                    preset="GRAIN_PRE_CUSTOM",
                    strength=gr.strength,
                    size=gr.size,
                    texture=gr.texture,
                ),
                lane_hint=0,
            )
        )
        active_modules.append("Grain")

    if plan.vignette.enabled:
        v = plan.vignette.clamped()
        _append_serial(
            DagNode.from_node_spec(
                "vignette",
                make_vignette_spec(
                    enabled=True,
                    size=v.size,
                    softness=v.softness,
                    transparency=v.transparency,
                ),
                lane_hint=0,
            )
        )
        active_modules.append("Vignette")

    assert trunk_tail is not None
    dag = DagSpec(
        nodes=tuple(nodes),
        edges=tuple(edges),
        input_targets=(nodes[0].key,),
        output_source=trunk_tail,
    )
    return dag, tuple(active_modules)


def _display_label_for_dag_node(node: DagNode) -> str:
    from nodecraft.engine.dag_compiler import resolve_managed_label

    return resolve_managed_label(node.label, node.key, managed=node.managed, auto_prefix_managed=True)


def _build_dag_diagnostics(
    src_dna: ReferenceDNA,
    ref_dna: ReferenceDNA,
    plan: DagGradePlan,
    dag: DagSpec,
    active_modules: tuple[str, ...],
    initial_distance: DnaDistanceBreakdown,
    *,
    flat_log_warning: bool,
) -> DagMatchDiagnostics:
    planned_nodes = tuple(_display_label_for_dag_node(n) for n in dag.nodes)

    if plan.portrait_light is not None:
        tone = "Golden" if plan.portrait_light.golden else "Daylight"
        topo_tag = f"Compact Portrait · {tone}"
    elif plan.is_monochrome:
        topo_tag = "Monochrome Film"
    elif plan.use_split_tone_parallel and plan.use_contrast_layer and plan.use_skin_key_branch:
        topo_tag = "Full Pro Multi-Branch"
    elif plan.use_split_tone_parallel and plan.use_contrast_layer:
        topo_tag = "Split-Tone + Sheen Layer"
    elif plan.use_split_tone_parallel and plan.use_skin_key_branch:
        topo_tag = "Split-Tone + Skin Key"
    elif plan.use_contrast_layer and plan.use_skin_key_branch:
        topo_tag = "Sheen Layer + Skin Key"
    elif plan.use_split_tone_parallel:
        topo_tag = "3-Zone Split Parallel"
    elif plan.use_contrast_layer:
        topo_tag = f"Contrast Layer ({plan.contrast_layer_mode})"
    elif plan.use_skin_key_branch:
        topo_tag = "Curves + Skin Key"
    else:
        topo_tag = "Clean Serial Curves"

    lines: list[str] = []
    if flat_log_warning:
        lines.append(
            "WARNING: Source frame appears to be flat LOG footage. "
            "Select your Camera Input CST on the Grade tab and re-grab the source frame."
        )
    lines.append(
        f"Topology: {topo_tag} ({len(dag.nodes)} nodes, {len(dag.edges)} edges)  |  "
        f"DNA dist {initial_distance.total_score:.4f}"
    )
    if plan.is_monochrome:
        wr, wg, wb = plan.mono_rgb_weights
        lines.append(f"Monochrome RGB Mixer weights: R {wr:.2f} / G {wg:.2f} / B {wb:.2f}.")
    else:
        lines.append(
            f"BASE: Exp {plan.exposure_ev:+.2f} EV, WB Temp {plan.temp:+.0f}, "
            f"Tint {plan.tint:+.1f}, Sat {plan.saturation:.2f}."
        )
    if active_modules:
        lines.append(f"Active DAG modules: {', '.join(active_modules)}.")
    if plan.portrait_light is not None:
        lines.append(
            f"Skin mix {plan.skin_key_gain:.0%} · Color and brightness selections · No tracking"
        )
    elif plan.use_skin_key_branch:
        lines.append(
            f"Skin Protection: Blue Key matte ({src_dna.skin_coverage_pct:.1f}% skin) "
            f"at Key Gain {plan.skin_key_gain:.2f}."
        )

    return DagMatchDiagnostics(
        topology_tag=topo_tag,
        active_modules=active_modules,
        planned_nodes=planned_nodes,
        node_count=len(dag.nodes),
        edge_count=len(dag.edges),
        source_luma_p50=src_dna.tone.p50_L,
        reference_luma_p50=ref_dna.tone.p50_L,
        source_chroma_p75=src_dna.p75_C,
        reference_chroma_p75=ref_dna.p75_C,
        source_skin_pct=src_dna.skin_coverage_pct,
        reference_skin_pct=ref_dna.skin_coverage_pct,
        split_tone_separation=ref_dna.split_tone_separation,
        contrast_sheen_score=ref_dna.tone.contrast_sheen_score,
        reference_is_monochrome=ref_dna.is_monochrome,
        skin_protect_applied=plan.use_skin_key_branch,
        strength=plan.strength,
        skin_protect=plan.skin_protect,
        initial_distance=initial_distance,
        summary_lines=tuple(lines),
    )


# ---------------------------------------------------------------------------
# Public Dynamic Topology Synthesizer Entrypoint
# ---------------------------------------------------------------------------


def synthesize_dag_match(
    source_image: ImageInput,
    reference_image: ImageInput,
    *,
    base_color_management: ColorManagementState | None = None,
    strength: float = 0.75,
    skin_protect: float = 0.65,
    include_adaptive_fx: bool = True,
    adaptive_portrait: bool = True,
    topology_mode: str = "auto",
    source_label: str = "",
    reference_label: str = "",
    include_palettes: bool = False,
    source_dna: ReferenceDNA | None = None,
    reference_dna: ReferenceDNA | None = None,
) -> DagMatchResult:
    """Synthesize a reference-adaptive native Resolve `DagSpec` from Source vs Reference."""
    cm = base_color_management.clamped() if base_color_management is not None else ColorManagementState()
    src_dna = source_dna if source_dna is not None else extract_reference_dna(source_image)
    ref_dna = reference_dna if reference_dna is not None else extract_reference_dna(reference_image)
    initial_dist = compute_dna_distance(src_dna, ref_dna)

    full_plan = _build_full_dag_plan(
        src_dna,
        ref_dna,
        cm=cm,
        skin_protect=skin_protect,
        include_adaptive_fx=include_adaptive_fx,
        topology_mode=topology_mode,
    )
    if (adaptive_portrait and full_plan.topology_mode == "auto" and not full_plan.is_monochrome
            and full_plan.skin_protect > 0 and cm.needs_cst_in() and cm.output_cst_enabled
            and not get_camera_profile(cm.input_profile).skips_cst_in):
        profile = detect_portrait_light(source_image, reference_image)
        if profile is not None:
            full_plan = scale_dag_plan(replace(full_plan, portrait_light=profile), 1.0)
    scaled_plan = scale_dag_plan(full_plan, strength, base_color_management=cm)
    dag, active_modules = compile_plan_to_dag(scaled_plan)
    grade_state = plan_to_grade_state_summary(scaled_plan)

    flat_warn = False
    if cm.input_profile == "rec709":
        src_stats = analyze_image(source_image)
        flat_warn = detect_flat_log_frame(src_stats)

    diagnostics = _build_dag_diagnostics(
        src_dna,
        ref_dna,
        scaled_plan,
        dag,
        active_modules,
        initial_dist,
        flat_log_warning=flat_warn,
    )

    src_pal = (
        extract_palette(source_image, num_colors=8, sort_by="luminance", source_label=source_label)
        if include_palettes
        else None
    )
    ref_pal = (
        extract_palette(reference_image, num_colors=8, sort_by="luminance", source_label=reference_label)
        if include_palettes
        else None
    )

    return DagMatchResult(
        dag=dag,
        plan=scaled_plan,
        full_plan=full_plan,
        grade_state=grade_state,
        diagnostics=diagnostics,
        source_dna=src_dna,
        reference_dna=ref_dna,
        source_palette=src_pal,
        reference_palette=ref_pal,
    )


def rescale_dag_match(
    match_result: DagMatchResult,
    strength: float,
    *,
    base_color_management: ColorManagementState | None = None,
) -> DagMatchResult:
    """Instant deterministic strength rescaling (`0..1`) of an existing `DagMatchResult`."""
    cm = (
        base_color_management.clamped()
        if base_color_management is not None
        else match_result.plan.color_management.clamped()
    )
    full_plan = match_result.full_plan
    if full_plan.portrait_light is not None and (not cm.output_cst_enabled
                                                 or get_camera_profile(cm.input_profile).skips_cst_in):
        full_plan = _build_full_dag_plan(
            match_result.source_dna, match_result.reference_dna, cm=cm,
            skin_protect=full_plan.skin_protect, include_adaptive_fx=full_plan.include_adaptive_fx,
            topology_mode=full_plan.topology_mode,
        )
    scaled_plan = scale_dag_plan(full_plan, strength, base_color_management=cm)
    dag, active_modules = compile_plan_to_dag(scaled_plan)
    grade_state = plan_to_grade_state_summary(scaled_plan)
    flat_warn = any("flat LOG" in ln for ln in match_result.diagnostics.summary_lines)
    diagnostics = _build_dag_diagnostics(
        match_result.source_dna,
        match_result.reference_dna,
        scaled_plan,
        dag,
        active_modules,
        match_result.diagnostics.initial_distance,
        flat_log_warning=flat_warn,
    )
    return DagMatchResult(
        dag=dag,
        plan=scaled_plan,
        full_plan=match_result.full_plan,
        grade_state=grade_state,
        diagnostics=diagnostics,
        source_dna=match_result.source_dna,
        reference_dna=match_result.reference_dna,
        source_palette=match_result.source_palette,
        reference_palette=match_result.reference_palette,
    )


# ---------------------------------------------------------------------------
# Pass 2 Damped Residual Solver & Live 2-Pass Closed-Loop Calibrator
# ---------------------------------------------------------------------------


def compute_damped_residual_match(
    pass1_match: DagMatchResult,
    pass1_dna: ReferenceDNA,
    ref_dna: ReferenceDNA,
    *,
    damping: float = 0.55,
) -> DagMatchResult:
    """Compute a safely bounded Pass 2 `DagMatchResult` from observed Pass 1 residual error."""
    plan = pass1_match.plan
    damp = _clamp(damping, 0.10, 0.85)
    eff = damp * _clamp(plan.strength, 0.0, 1.0)
    if eff <= 0.01:
        return pass1_match

    # 1. Exposure residual on BASE
    res_ev = math.log2(max(0.008, ref_dna.tone.mid_linear_luma) / max(0.008, pass1_dna.tone.mid_linear_luma))
    delta_ev = _clamp(res_ev * 0.62 * eff, -0.45, 0.45)
    new_ev = round(_clamp(plan.exposure_ev + delta_ev, -1.80, 1.80), 4)

    # 2. 5-knot Custom Y Curve residual (corrected for remaining post-delta_ev difference)
    p1_y_q = np.asarray(pass1_dna.tone.srgb_Y_profile, dtype=np.float64)
    ref_y_q = np.asarray(ref_dna.tone.srgb_Y_profile, dtype=np.float64)
    adj_p1_y = linear_to_srgb(np.clip(srgb_to_linear(p1_y_q) * (2.0 ** delta_ev), 0.0, 1.0))

    new_y_vals: list[float] = []
    for k, (_x_can, cur_y) in enumerate(plan.custom_curve_y):
        q_idx = _CURVE_ANCHOR_INDICES[k]
        dy_res = float(ref_y_q[q_idx] - adj_p1_y[q_idx])
        if k == 0:
            step = _clamp(dy_res * 1023.0 * eff * 0.65, -45.0, 65.0)
            ny = _clamp(cur_y + step, 0.0, 155.0)
        elif k == 4:
            step = _clamp(dy_res * 1023.0 * eff * 0.50, -55.0, 55.0)
            ny = _clamp(cur_y + step, 860.0, 1023.0)
        else:
            step = _clamp(dy_res * 1023.0 * eff * 0.78, -95.0, 95.0)
            ny = _clamp(cur_y + step, 22.0, 1000.0)
        new_y_vals.append(ny)
    new_curve_y = _enforce_strict_curve_anchors(new_y_vals)
    y_dev = max(abs(y - x) for x, y in new_curve_y)

    if plan.portrait_light is not None:
        # Keep the subject path fixed when the reference has a different sky-to-face ratio.
        trim = _clamp(-res_ev * eff * 0.06, -0.08, 0.08)
        updated_plan = replace(plan, portrait_light=replace(plan.portrait_light, background_trim=trim))
    elif plan.is_monochrome:
        updated_plan = replace(
            plan,
            exposure_ev=new_ev,
            use_curves_node=(plan.use_curves_node or y_dev >= 8.0),
            custom_curve_y=new_curve_y,
        )
    else:
        sp = plan.skin_protect
        has_skin = pass1_match.source_dna.skin_coverage_pct >= SKIN_KEY_MIN_COVERAGE_PCT
        wb_damp = (1.0 - 0.25 * sp) if (has_skin and sp > 0.0) else 1.0

        # 3. Global WB Temp/Tint & Saturation residual
        d_wb_a = ref_dna.wb_a - pass1_dna.wb_a
        d_wb_b = ref_dna.wb_b - pass1_dna.wb_b
        d_temp = _clamp(d_wb_b * 2600.0 * eff * wb_damp, -260.0, 260.0)
        d_tint = _clamp(d_wb_a * 210.0 * eff * wb_damp, -22.0, 22.0)
        new_temp = round(_clamp(plan.temp + d_temp, -750.0, 750.0), 2)
        new_tint = round(_clamp(plan.tint + d_tint, -55.0, 55.0), 2)

        off_d = oklab_ab_to_rgb_balance(d_wb_a * 0.18 * eff * wb_damp, d_wb_b * 0.18 * eff * wb_damp)
        new_offset = (
            round(_clamp(plan.primary_offset_rgb[0] + off_d[0], -0.06, 0.06), 5),
            round(_clamp(plan.primary_offset_rgb[1] + off_d[1], -0.06, 0.06), 5),
            round(_clamp(plan.primary_offset_rgb[2] + off_d[2], -0.06, 0.06), 5),
        )

        p1_c = max(0.015, 0.6 * pass1_dna.p75_C + 0.4 * pass1_dna.mean_C)
        ref_c = max(0.014, 0.6 * ref_dna.p75_C + 0.4 * ref_dna.mean_C)
        sat_step = _clamp((ref_c / p1_c - 1.0) * 0.48 * eff, -0.26, 0.26)
        new_sat = round(_clamp(plan.saturation * (1.0 + sat_step), 0.35, 1.65), 4)

        # 4. 3-Zone Shadow/Mid/High Chromatic residual (if split-tone branch is active)
        new_sh_log = plan.shadow_log_rgb
        new_sh_lift = plan.shadow_lift_rgb
        new_mid_log = plan.mid_log_rgb
        new_mid_gamma = plan.mid_gamma_rgb
        new_hi_log = plan.high_log_rgb
        new_hi_gain = plan.high_gain_rgb
        if plan.use_split_tone_parallel:
            sh_bal = oklab_ab_to_rgb_balance(
                (ref_dna.shadow.mean_a - pass1_dna.shadow.mean_a) - d_wb_a * 0.5,
                (ref_dna.shadow.mean_b - pass1_dna.shadow.mean_b) - d_wb_b * 0.5,
            )
            mid_bal = oklab_ab_to_rgb_balance(
                (ref_dna.midtone.mean_a - pass1_dna.midtone.mean_a) - d_wb_a * 0.5,
                (ref_dna.midtone.mean_b - pass1_dna.midtone.mean_b) - d_wb_b * 0.5,
            )
            hi_bal = oklab_ab_to_rgb_balance(
                (ref_dna.highlight.mean_a - pass1_dna.highlight.mean_a) - d_wb_a * 0.5,
                (ref_dna.highlight.mean_b - pass1_dna.highlight.mean_b) - d_wb_b * 0.5,
            )
            new_sh_log = tuple(round(_clamp(plan.shadow_log_rgb[i] + sh_bal[i] * 0.80 * eff, -0.18, 0.18), 5) for i in range(3))  # type: ignore[assignment]
            new_sh_lift = tuple(round(_clamp(plan.shadow_lift_rgb[i] + sh_bal[i] * 0.28 * eff, -0.07, 0.07), 5) for i in range(3))  # type: ignore[assignment]
            new_mid_log = tuple(round(_clamp(plan.mid_log_rgb[i] + mid_bal[i] * 0.72 * eff, -0.16, 0.16), 5) for i in range(3))  # type: ignore[assignment]
            new_mid_gamma = tuple(round(_clamp(plan.mid_gamma_rgb[i] + mid_bal[i] * 0.34 * eff, -0.08, 0.08), 5) for i in range(3))  # type: ignore[assignment]
            new_hi_log = tuple(round(_clamp(plan.high_log_rgb[i] + hi_bal[i] * 0.80 * eff, -0.18, 0.18), 5) for i in range(3))  # type: ignore[assignment]
            new_hi_gain = tuple(round(_clamp(plan.high_gain_rgb[i] + hi_bal[i] * 0.70 * eff, 0.80, 1.24), 5) for i in range(3))  # type: ignore[assignment]

        # 5. 5-Zone `Lum vs Sat` residual
        new_lvs: list[tuple[float, float]] = []
        max_lvs = 0.0
        for idx, (lx, cur_d) in enumerate(plan.lum_vs_sat_deltas):
            p1_b = pass1_dna.luma_sat_bins[idx]
            rf_b = ref_dna.luma_sat_bins[idx]
            exp_c = p1_b.mean_C * (1.0 + sat_step)
            denom = max(0.032, exp_c, rf_b.mean_C)
            d_lvs = _clamp(0.40 * ((rf_b.mean_C - exp_c) / denom) * eff, -0.18, 0.16)
            nd = _clamp(cur_d + d_lvs, -0.36, 0.32)
            max_lvs = max(max_lvs, abs(nd))
            new_lvs.append((lx, round(nd, 4)))
        use_lvs = plan.use_lum_vs_sat or (max_lvs >= 0.05)

        updated_plan = replace(
            plan,
            exposure_ev=new_ev,
            saturation=new_sat,
            temp=new_temp,
            tint=new_tint,
            primary_offset_rgb=new_offset,
            shadow_log_rgb=new_sh_log,
            shadow_lift_rgb=new_sh_lift,
            mid_log_rgb=new_mid_log,
            mid_gamma_rgb=new_mid_gamma,
            high_log_rgb=new_hi_log,
            high_gain_rgb=new_hi_gain,
            use_curves_node=(plan.use_curves_node or y_dev >= 8.0 or use_lvs),
            custom_curve_y=new_curve_y,
            lum_vs_sat_deltas=tuple(new_lvs),
            use_lum_vs_sat=use_lvs,
        )

    dag, active_modules = compile_plan_to_dag(updated_plan)
    grade_state = plan_to_grade_state_summary(updated_plan)
    flat_warn = any("flat LOG" in ln for ln in pass1_match.diagnostics.summary_lines)
    diagnostics = _build_dag_diagnostics(
        pass1_match.source_dna,
        pass1_match.reference_dna,
        updated_plan,
        dag,
        active_modules,
        pass1_match.diagnostics.initial_distance,
        flat_log_warning=flat_warn,
    )
    return DagMatchResult(
        dag=dag,
        plan=updated_plan,
        full_plan=pass1_match.full_plan,
        grade_state=grade_state,
        diagnostics=diagnostics,
        source_dna=pass1_match.source_dna,
        reference_dna=pass1_match.reference_dna,
        source_palette=pass1_match.source_palette,
        reference_palette=pass1_match.reference_palette,
    )


def refine_dag_match_live(
    bridge: ResolveBridge,
    reference_image: ImageInput,
    *,
    source_image: ImageInput | None = None,
    base_color_management: ColorManagementState | None = None,
    strength: float = 0.75,
    skin_protect: float = 0.65,
    include_adaptive_fx: bool = True,
    adaptive_portrait: bool = True,
    topology_mode: str = "auto",
    damping: float = 0.55,
    preserve_user_nodes: bool = True,
    capture_settle_s: float = 0.08,
    source_label: str = "",
    reference_label: str = "",
) -> LiveRefineResult:
    """Run deterministic 2-Pass Closed-Loop Calibration against a live DaVinci Resolve clip.

    1. Captures LOG-safe source frame (preserving `CST IN`/`CST OUT`) if not provided.
    2. Applies Pass 1 adaptive DAG, captures live rendered frame, measures distance `d1`.
    3. Computes damped Pass 2 residual DAG (`damping=0.55`), applies, captures, measures `d2`.
    4. Safety Guard: if `d2 > d1 + 1e-4`, reverts cleanly to Pass 1 (`kept_pass = 1`).
    """
    cm = base_color_management.clamped() if base_color_management is not None else ColorManagementState()

    if source_image is None:
        _snap0, src_pil = bridge.capture_source_frame_for_matching(
            bypass_existing_nodecraft=True,
            preserve_cst=True,
            required_cm=cm,
        )
    else:
        src_pil = load_pil_rgb(source_image)

    ref_pil = load_pil_rgb(reference_image)
    src_dna = extract_reference_dna(src_pil)
    ref_dna = extract_reference_dna(ref_pil)
    d0 = compute_dna_distance(src_dna, ref_dna)

    # Pass 1: Synthesize & Apply initial Pro Adaptive DAG
    pass1_match = synthesize_dag_match(
        src_pil,
        ref_pil,
        base_color_management=cm,
        strength=strength,
        skin_protect=skin_protect,
        include_adaptive_fx=include_adaptive_fx,
        adaptive_portrait=adaptive_portrait,
        topology_mode=topology_mode,
        source_label=source_label,
        reference_label=reference_label,
        source_dna=src_dna,
        reference_dna=ref_dna,
    )
    snap1 = bridge.apply_dag(pass1_match.dag, preserve_user_nodes=preserve_user_nodes)
    if capture_settle_s > 0:
        time.sleep(capture_settle_s)
    _snap1_cap, pass1_img = bridge.capture_current_frame_image()
    pass1_dna = extract_reference_dna(pass1_img)
    d1 = compute_dna_distance(pass1_dna, ref_dna)

    # Pass 2: Damped Residual Correction
    pass2_match = compute_damped_residual_match(
        pass1_match,
        pass1_dna,
        ref_dna,
        damping=damping,
    )
    snap2 = bridge.apply_dag(pass2_match.dag, preserve_user_nodes=preserve_user_nodes)
    if capture_settle_s > 0:
        time.sleep(capture_settle_s)
    _snap2_cap, pass2_img = bridge.capture_current_frame_image()
    pass2_dna = extract_reference_dna(pass2_img)
    d2 = compute_dna_distance(pass2_dna, ref_dna)

    # Safety Guard (No Regression): automatically revert to Pass 1 if Pass 2 regressed
    if d2.total_score > d1.total_score + 1e-4:
        snap_final = bridge.apply_dag(pass1_match.dag, preserve_user_nodes=preserve_user_nodes)
        return LiveRefineResult(
            initial_distance=d0,
            pass1_distance=d1,
            pass2_distance=d2,
            kept_pass=1,
            final_match=pass1_match,
            snapshot=snap_final,
            source_image=src_pil,
            pass1_image=pass1_img,
            pass2_image=pass2_img,
            final_image=pass1_img,
        )

    return LiveRefineResult(
        initial_distance=d0,
        pass1_distance=d1,
        pass2_distance=d2,
        kept_pass=2,
        final_match=pass2_match,
        snapshot=snap2,
        source_image=src_pil,
        pass1_image=pass1_img,
        pass2_image=pass2_img,
        final_image=pass2_img,
    )

"""Original curated built-in cinematic looks for Nodecraft (100% Native Nodes).

Every look is a pure declarative `GradeState` recipe using only verified
DaVinci Resolve Studio 20.3+ native nodes (`BASE`, `TONE`, `COLOR`, `SKIN`,
`BW`, `LOOK`, `HALATION`, `GLOW`, `GRAIN`, `VIGNETTE`). Strictly zero LUTs,
zero DCTL, and preserves the active clip's Camera `CST IN` / `CST OUT` pipeline.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from nodecraft.engine.matcher import blend_grade_state
from nodecraft.engine.state import (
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


@dataclass(frozen=True)
class BuiltInLook:
    """Single curated starter look built entirely from native Resolve nodes."""

    id: str
    name: str
    category: str
    description: str
    build_state: Callable[[], GradeState]


def _look_clean_cinema() -> GradeState:
    return GradeState(
        base=BaseState(exposure_ev=0.0, saturation=1.04, temp=45.0, tint=1.5),
        tone=ToneState(contrast=1.12, pivot=0.435, highlights=-14.0, shadows=8.0),
        skin=SkinState(enabled=True, hue=0.01, sat=0.97, density=0.04),
        look=LookState(
            enabled=True,
            core_look="cinematic",
            look_blend=0.35,
            highlight_rolloff=0.38,
            subtractive_sat=1.08,
        ),
    ).clamped()


def _look_amber_coast() -> GradeState:
    return GradeState(
        base=BaseState(exposure_ev=0.10, saturation=1.08, temp=210.0, tint=4.0),
        tone=ToneState(contrast=1.14, pivot=0.425, highlights=-18.0, shadows=12.0),
        color_slice=ColorSliceState(
            enabled=True,
            bands={
                "Red": ColorSliceBandState(hue=0.05, sat=1.10, density=0.14),
                "Yellow": ColorSliceBandState(hue=-0.08, sat=1.14, density=0.10),
                "Cyan": ColorSliceBandState(hue=0.10, sat=1.12, density=0.22),
                "Blue": ColorSliceBandState(hue=-0.06, sat=1.15, density=0.28),
            },
        ),
        skin=SkinState(enabled=True, hue=0.02, sat=0.94, density=0.06),
        look=LookState(
            enabled=True,
            core_look="rochester",
            look_blend=0.45,
            highlight_rolloff=0.42,
            faded_blacks=0.10,
            subtractive_sat=1.12,
        ),
        film=FilmFxState(
            halation=HalationState(enabled=True, strength=0.36, spread=0.32, threshold=0.22),
            grain=GrainState(enabled=True, stock_preset="35mm_200t"),
        ),
    ).clamped()


def _look_tungsten_noir() -> GradeState:
    return GradeState(
        base=BaseState(exposure_ev=-0.12, saturation=0.96, temp=-140.0, tint=2.0),
        tone=ToneState(contrast=1.22, pivot=0.410, highlights=-22.0, shadows=-10.0),
        color_slice=ColorSliceState(
            enabled=True,
            bands={
                "Red": ColorSliceBandState(hue=-0.04, sat=1.14, density=0.24),
                "Yellow": ColorSliceBandState(hue=-0.10, sat=1.08, density=0.14),
                "Cyan": ColorSliceBandState(hue=0.06, sat=1.16, density=0.30),
                "Blue": ColorSliceBandState(hue=0.04, sat=1.12, density=0.34),
            },
        ),
        look=LookState(
            enabled=True,
            core_look="akasaka",
            look_blend=0.50,
            highlight_rolloff=0.45,
            split_amount=0.32,
            split_angle=24.0,
            split_pivot=0.34,
        ),
        film=FilmFxState(
            glow=GlowState(enabled=True, gain=0.42, spread=0.55, threshold=0.72, opacity=0.34),
            vignette=VignetteState(enabled=True, size=0.52, softness=0.62, opacity=0.45),
        ),
    ).clamped()


def _look_bleach_print() -> GradeState:
    return GradeState(
        base=BaseState(exposure_ev=0.0, saturation=0.84, temp=-40.0, tint=-2.0),
        tone=ToneState(contrast=1.20, pivot=0.440, highlights=-12.0, shadows=-12.0),
        color_slice=ColorSliceState(
            enabled=True,
            bands={
                "Red": ColorSliceBandState(sat=0.90, density=0.24),
                "Green": ColorSliceBandState(sat=0.82, density=0.18),
                "Blue": ColorSliceBandState(sat=0.86, density=0.26),
            },
        ),
        look=LookState(
            enabled=True,
            core_look="clean",
            look_blend=0.0,
            bleach_bypass=0.62,
            highlight_rolloff=0.35,
            faded_blacks=0.08,
            subtractive_sat=0.95,
        ),
        film=FilmFxState(
            grain=GrainState(enabled=True, stock_preset="35mm_400t"),
            vignette=VignetteState(enabled=True, size=0.58, softness=0.65, opacity=0.35),
        ),
    ).clamped()


def _look_faded_matte() -> GradeState:
    return GradeState(
        base=BaseState(exposure_ev=0.05, saturation=0.94, temp=115.0, tint=5.0),
        tone=ToneState(contrast=1.04, pivot=0.450, highlights=-26.0, shadows=22.0),
        color_slice=ColorSliceState(
            enabled=True,
            bands={
                "Yellow": ColorSliceBandState(hue=-0.06, sat=0.96, density=0.08),
                "Green": ColorSliceBandState(hue=-0.08, sat=0.86, density=0.16),
                "Blue": ColorSliceBandState(hue=0.06, sat=0.88, density=0.14),
            },
        ),
        look=LookState(
            enabled=True,
            core_look="vintage",
            look_blend=0.55,
            faded_blacks=0.45,
            highlight_rolloff=0.50,
            gate_weave=0.18,
            flicker=0.10,
        ),
        film=FilmFxState(
            grain=GrainState(enabled=True, stock_preset="16mm_250d"),
            vignette=VignetteState(enabled=True, size=0.56, softness=0.70, opacity=0.30),
        ),
    ).clamped()


def _look_soft_portrait() -> GradeState:
    return GradeState(
        base=BaseState(exposure_ev=0.12, saturation=0.98, temp=85.0, tint=4.5),
        tone=ToneState(contrast=1.05, pivot=0.455, highlights=-24.0, shadows=18.0),
        skin=SkinState(enabled=True, hue=0.02, sat=0.96, density=0.05),
        look=LookState(
            enabled=True,
            core_look="elated",
            look_blend=0.30,
            faded_blacks=0.14,
            highlight_rolloff=0.52,
            subtractive_sat=1.04,
        ),
        film=FilmFxState(
            glow=GlowState(enabled=True, gain=0.38, spread=0.65, threshold=0.76, opacity=0.30),
            grain=GrainState(enabled=True, stock_preset="16mm_50d"),
        ),
    ).clamped()


def _look_nordic_cool() -> GradeState:
    return GradeState(
        base=BaseState(exposure_ev=0.0, saturation=0.92, temp=-185.0, tint=-4.0),
        tone=ToneState(contrast=1.13, pivot=0.430, highlights=-16.0, shadows=10.0),
        color_slice=ColorSliceState(
            enabled=True,
            bands={
                "Yellow": ColorSliceBandState(hue=-0.04, sat=0.84, density=0.12),
                "Green": ColorSliceBandState(hue=-0.10, sat=0.76, density=0.22),
                "Cyan": ColorSliceBandState(hue=0.05, sat=1.06, density=0.18),
                "Blue": ColorSliceBandState(hue=-0.04, sat=1.10, density=0.26),
            },
        ),
        skin=SkinState(enabled=True, hue=-0.02, sat=1.02, density=0.04),
        look=LookState(
            enabled=True,
            core_look="akasaka",
            look_blend=0.35,
            highlight_rolloff=0.32,
            faded_blacks=0.12,
        ),
        film=FilmFxState(
            grain=GrainState(enabled=True, stock_preset="16mm_50d"),
        ),
    ).clamped()


def _look_silver_mono() -> GradeState:
    return GradeState(
        base=BaseState(exposure_ev=0.0, saturation=1.0, temp=0.0, tint=0.0),
        tone=ToneState(contrast=1.24, pivot=0.430, highlights=-14.0, shadows=-8.0),
        bw=BwState(enabled=True),
        look=LookState(
            enabled=True,
            core_look="clean",
            look_blend=0.0,
            faded_blacks=0.16,
            highlight_rolloff=0.42,
        ),
        film=FilmFxState(
            grain=GrainState(enabled=True, stock_preset="35mm_bw"),
            vignette=VignetteState(enabled=True, size=0.54, softness=0.64, opacity=0.40),
        ),
    ).clamped()


BUILTIN_LOOKS: tuple[BuiltInLook, ...] = (
    BuiltInLook(
        id="clean_cinema",
        name="Clean Cinema",
        category="Cinema",
        description="Balanced DWG contrast, gentle highlight roll-off, and natural skin tone.",
        build_state=_look_clean_cinema,
    ),
    BuiltInLook(
        id="amber_coast",
        name="Amber Coast",
        category="Warm",
        description="Golden highlights, deep slate-teal shadows, subtle halation, and 35mm grain.",
        build_state=_look_amber_coast,
    ),
    BuiltInLook(
        id="tungsten_noir",
        name="Tungsten Noir",
        category="Moody",
        description="Cool cyan-indigo shadows, warm practical highlights, and subtle soft glow.",
        build_state=_look_tungsten_noir,
    ),
    BuiltInLook(
        id="bleach_print",
        name="Bleach Print",
        category="Film Lab",
        description="Silver-retention bleach bypass with restrained saturation and 35mm 400T grain.",
        build_state=_look_bleach_print,
    ),
    BuiltInLook(
        id="faded_matte",
        name="Faded Matte",
        category="Vintage",
        description="Lifted matte blacks, vintage print warmth, 16mm 250D stock, and subtle gate weave.",
        build_state=_look_faded_matte,
    ),
    BuiltInLook(
        id="soft_portrait",
        name="Soft Portrait",
        category="Editorial",
        description="Skin-protected pastel roll-off with gentle bloom and fine 16mm 50D grain.",
        build_state=_look_soft_portrait,
    ),
    BuiltInLook(
        id="nordic_cool",
        name="Nordic Cool",
        category="Editorial",
        description="Cool overcast balance, restrained muted foliage, deep blues, and crisp contrast.",
        build_state=_look_nordic_cool,
    ),
    BuiltInLook(
        id="silver_mono",
        name="Silver Mono",
        category="Monochrome",
        description="Native RGB Mixer black-and-white with sculpted contrast and 35mm Reversal B&W grain.",
        build_state=_look_silver_mono,
    ),
)

BUILTIN_LOOK_BY_ID: dict[str, BuiltInLook] = {lk.id: lk for lk in BUILTIN_LOOKS}


def get_builtin_look(look_id: str) -> BuiltInLook:
    """Retrieve a built-in look by ID, raising KeyError for unknown IDs."""
    if look_id not in BUILTIN_LOOK_BY_ID:
        raise KeyError(f"Unknown Nodecraft built-in look: {look_id!r}")
    return BUILTIN_LOOK_BY_ID[look_id]


def apply_builtin_look(
    look_id: str,
    *,
    base_color_management: ColorManagementState | None = None,
    intensity: float = 1.0,
    preserve_ratio: RatioState | None = None,
) -> GradeState:
    """Build a blended native `GradeState` for a built-in look while preserving Camera CST."""
    look = get_builtin_look(look_id)
    cm = (
        base_color_management.clamped()
        if base_color_management is not None
        else ColorManagementState()
    )
    full_state = look.build_state()
    full_state.color_management = cm
    blended = blend_grade_state(full_state, intensity, base_color_management=cm)
    if preserve_ratio is not None:
        blended.ratio = preserve_ratio.clamped()
    return blended.clamped()

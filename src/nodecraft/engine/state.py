"""Typed grading state, clamped ranges, and neutral defaults for Nodecraft.

Represents every verified Resolve 20.3.2+ parameter controllable in Nodecraft
cleanly in memory and serializes losslessly to/from JSON preset files.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from nodecraft.engine.drx_engine import (
    ASPECT_RATIO_BY_ID,
    COLOR_SLICE_ORDER,
    FILM_GRAIN_ENUM_BY_ID,
    FILM_LOOK_CORE_ENUM_BY_ID,
    ColorSliceBandValues,
)

DEFAULT_PIVOT = 0.435


def _clamp(val: float, lo: float, hi: float) -> float:
    if not math.isfinite(val):
        return lo
    return max(lo, min(hi, float(val)))


def _is_close(a: float, b: float, eps: float = 1e-4) -> bool:
    return abs(a - b) <= eps


@dataclass
class ColorManagementState:
    """Camera CST IN and Output CST OUT settings."""

    input_profile: str = "rec709"
    output_cst_enabled: bool = False
    output_profile: str = "rec709_g24"

    def clamped(self) -> ColorManagementState:
        return ColorManagementState(
            input_profile=str(self.input_profile or "rec709"),
            output_cst_enabled=bool(self.output_cst_enabled),
            output_profile=str(self.output_profile or "rec709_g24"),
        )

    def needs_cst_in(self) -> bool:
        return self.input_profile != "rec709"

    def is_active(self) -> bool:
        return self.needs_cst_in() or self.output_cst_enabled

    def to_dict(self) -> dict[str, Any]:
        return {
            "input_profile": self.input_profile,
            "output_cst_enabled": self.output_cst_enabled,
            "output_profile": self.output_profile,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> ColorManagementState:
        d = data or {}
        return cls(
            input_profile=str(d.get("input_profile", "rec709")),
            output_cst_enabled=bool(d.get("output_cst_enabled", False)),
            output_profile=str(d.get("output_profile", "rec709_g24")),
        ).clamped()


@dataclass
class BaseState:
    """Native `BASE` node controls (Exposure, Saturation, WB Temp & Tint)."""

    exposure_ev: float = 0.0   # -3.00 .. +3.00 EV (CDL Slope = 2 ** ev)
    saturation: float = 1.0    # 0.00 .. 2.00 (CDL Saturation)
    temp: float = 0.0          # -1000 .. +1000
    tint: float = 0.0          # -100 .. +100

    def clamped(self) -> BaseState:
        return BaseState(
            exposure_ev=round(_clamp(self.exposure_ev, -3.0, 3.0), 4),
            saturation=round(_clamp(self.saturation, 0.0, 2.0), 4),
            temp=round(_clamp(self.temp, -1000.0, 1000.0), 2),
            tint=round(_clamp(self.tint, -100.0, 100.0), 2),
        )

    def slope_gain(self) -> float:
        return max(0.05, min(8.0, 2.0 ** self.exposure_ev))

    def is_active(self) -> bool:
        return (
            not _is_close(self.exposure_ev, 0.0)
            or not _is_close(self.saturation, 1.0)
            or not _is_close(self.temp, 0.0, eps=1e-2)
            or not _is_close(self.tint, 0.0, eps=1e-2)
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "exposure_ev": self.exposure_ev,
            "saturation": self.saturation,
            "temp": self.temp,
            "tint": self.tint,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> BaseState:
        d = data or {}
        return cls(
            exposure_ev=float(d.get("exposure_ev", 0.0)),
            saturation=float(d.get("saturation", 1.0)),
            temp=float(d.get("temp", 0.0)),
            tint=float(d.get("tint", 0.0)),
        ).clamped()


@dataclass
class ToneState:
    """Native `TONE` node controls (Contrast, Pivot, Highlights, Shadows)."""

    contrast: float = 1.0         # 0.00 .. 2.00
    pivot: float = DEFAULT_PIVOT  # 0.00 .. 1.00
    highlights: float = 0.0       # -100.0 .. +100.0
    shadows: float = 0.0          # -100.0 .. +100.0

    def clamped(self) -> ToneState:
        return ToneState(
            contrast=round(_clamp(self.contrast, 0.0, 2.0), 4),
            pivot=round(_clamp(self.pivot, 0.0, 1.0), 4),
            highlights=round(_clamp(self.highlights, -100.0, 100.0), 2),
            shadows=round(_clamp(self.shadows, -100.0, 100.0), 2),
        )

    def is_active(self) -> bool:
        return (
            not _is_close(self.contrast, 1.0)
            or not _is_close(self.pivot, DEFAULT_PIVOT)
            or not _is_close(self.highlights, 0.0, eps=1e-2)
            or not _is_close(self.shadows, 0.0, eps=1e-2)
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "contrast": self.contrast,
            "pivot": self.pivot,
            "highlights": self.highlights,
            "shadows": self.shadows,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> ToneState:
        d = data or {}
        return cls(
            contrast=float(d.get("contrast", 1.0)),
            pivot=float(d.get("pivot", DEFAULT_PIVOT)),
            highlights=float(d.get("highlights", 0.0)),
            shadows=float(d.get("shadows", 0.0)),
        ).clamped()


@dataclass
class ColorSliceBandState:
    """Single Color Slice band (Hue, Saturation, Density, Center)."""

    hue: float = 0.0      # -0.50 .. +0.50 (Resolve UI sign)
    sat: float = 1.0      #  0.00 ..  2.00
    density: float = 0.0  # -1.00 .. +1.00
    center: float = 0.0   # -0.50 .. +0.50 (Resolve UI Center)

    def clamped(self) -> ColorSliceBandState:
        return ColorSliceBandState(
            hue=round(_clamp(self.hue, -0.5, 0.5), 4),
            sat=round(_clamp(self.sat, 0.0, 2.0), 4),
            density=round(_clamp(self.density, -1.0, 1.0), 4),
            center=round(_clamp(self.center, -0.5, 0.5), 4),
        )

    def is_non_neutral(self) -> bool:
        return (
            not _is_close(self.hue, 0.0)
            or not _is_close(self.sat, 1.0)
            or not _is_close(self.density, 0.0)
            or not _is_close(self.center, 0.0)
        )

    def to_band_values(self) -> ColorSliceBandValues:
        c = self.clamped()
        return ColorSliceBandValues(sat=c.sat, density=c.density, hue=c.hue, center=c.center)

    def to_dict(self) -> dict[str, float]:
        c = self.clamped()
        data = {"hue": c.hue, "sat": c.sat, "density": c.density}
        if abs(c.center) > 1e-5:
            data["center"] = c.center
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> ColorSliceBandState:
        d = data or {}
        return cls(
            hue=float(d.get("hue", 0.0)),
            sat=float(d.get("sat", 1.0)),
            density=float(d.get("density", 0.0)),
            center=float(d.get("center", 0.0)),
        ).clamped()


@dataclass
class ColorSliceState:
    """Native `COLOR` node (Resolve Color Slice 7-band Hue/Sat/Density)."""

    enabled: bool = False
    bands: dict[str, ColorSliceBandState] = field(
        default_factory=lambda: {name: ColorSliceBandState() for name in COLOR_SLICE_ORDER}
    )

    def clamped(self) -> ColorSliceState:
        clean: dict[str, ColorSliceBandState] = {}
        for name in COLOR_SLICE_ORDER:
            b = self.bands.get(name)
            clean[name] = b.clamped() if isinstance(b, ColorSliceBandState) else ColorSliceBandState()
        return ColorSliceState(enabled=bool(self.enabled), bands=clean)

    def band(self, name: str) -> ColorSliceBandState:
        if name not in self.bands:
            self.bands[name] = ColorSliceBandState()
        return self.bands[name]

    def band_values_tuple(self) -> tuple[ColorSliceBandValues, ...]:
        return tuple(self.band(name).to_band_values() for name in COLOR_SLICE_ORDER)

    def has_non_neutral_values(self) -> bool:
        return any(self.band(name).is_non_neutral() for name in COLOR_SLICE_ORDER)

    def is_active(self) -> bool:
        return self.enabled

    def to_dict(self) -> dict[str, Any]:
        c = self.clamped()
        return {
            "enabled": c.enabled,
            "bands": {name: c.bands[name].to_dict() for name in COLOR_SLICE_ORDER},
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> ColorSliceState:
        d = data or {}
        raw_bands = d.get("bands") if isinstance(d.get("bands"), dict) else {}
        legacy_sat = d.get("sat") if isinstance(d.get("sat"), dict) else {}
        bands: dict[str, ColorSliceBandState] = {}
        for name in COLOR_SLICE_ORDER:
            if name in raw_bands and isinstance(raw_bands[name], dict):
                bands[name] = ColorSliceBandState.from_dict(raw_bands[name])
            elif name in legacy_sat:
                bands[name] = ColorSliceBandState(sat=float(legacy_sat[name])).clamped()
            else:
                bands[name] = ColorSliceBandState()
        return cls(enabled=bool(d.get("enabled", False)), bands=bands).clamped()


@dataclass
class SkinState:
    """Native `SKIN` node (dedicated Resolve Color Slice Skin-band protection)."""

    enabled: bool = False
    hue: float = 0.0      # -0.50 .. +0.50 (Resolve UI sign)
    sat: float = 1.0      #  0.00 ..  2.00
    density: float = 0.0  # -1.00 .. +1.00

    def clamped(self) -> SkinState:
        return SkinState(
            enabled=bool(self.enabled),
            hue=round(_clamp(self.hue, -0.5, 0.5), 4),
            sat=round(_clamp(self.sat, 0.0, 2.0), 4),
            density=round(_clamp(self.density, -1.0, 1.0), 4),
        )

    def is_non_neutral(self) -> bool:
        return (
            not _is_close(self.hue, 0.0)
            or not _is_close(self.sat, 1.0)
            or not _is_close(self.density, 0.0)
        )

    def is_active(self) -> bool:
        return self.enabled

    def to_band_values(self) -> ColorSliceBandValues:
        c = self.clamped()
        return ColorSliceBandValues(sat=c.sat, density=c.density, hue=c.hue)

    def to_dict(self) -> dict[str, Any]:
        c = self.clamped()
        return {
            "enabled": c.enabled,
            "hue": c.hue,
            "sat": c.sat,
            "density": c.density,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> SkinState:
        d = data or {}
        return cls(
            enabled=bool(d.get("enabled", False)),
            hue=float(d.get("hue", 0.0)),
            sat=float(d.get("sat", 1.0)),
            density=float(d.get("density", 0.0)),
        ).clamped()


@dataclass
class BwState:
    """Native `BW` node (RGB Mixer Monochrome)."""

    enabled: bool = False

    def clamped(self) -> BwState:
        return BwState(enabled=bool(self.enabled))

    def is_active(self) -> bool:
        return self.enabled

    def to_dict(self) -> dict[str, Any]:
        return {"enabled": self.enabled}

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> BwState:
        d = data or {}
        return cls(enabled=bool(d.get("enabled", False))).clamped()


@dataclass
class LookState:
    """Native `LOOK` node (ResolveFX Film Look Creator 1.4 verified controls)."""

    enabled: bool = False
    core_look: str = "clean"          # clean | cinematic | rochester | akasaka | elated | vintage
    look_blend: float = 0.0           # 0.0 .. 1.0 (film stock character blend)
    bleach_bypass: float = 0.0        # 0.0 .. 1.0
    faded_blacks: float = 0.0         # 0.0 .. 1.0
    highlight_rolloff: float = 0.0    # 0.0 .. 1.0 (Highlight Compressor)
    subtractive_sat: float = 1.0      # 0.0 .. 2.0
    split_amount: float = 0.0         # 0.0 .. 1.0 (Split Tone strength)
    split_angle: float = 20.0         # 0.0 .. 360.0 deg
    split_pivot: float = 0.30         # 0.0 .. 1.0
    gate_weave: float = 0.0           # 0.0 .. 1.0 (Analog Gate Weave)
    flicker: float = 0.0              # 0.0 .. 1.0 (Analog Flicker)

    def clamped(self) -> LookState:
        core = str(self.core_look or "clean")
        if core not in FILM_LOOK_CORE_ENUM_BY_ID:
            core = "clean"
        return LookState(
            enabled=bool(self.enabled),
            core_look=core,
            look_blend=round(_clamp(self.look_blend, 0.0, 1.0), 4),
            bleach_bypass=round(_clamp(self.bleach_bypass, 0.0, 1.0), 4),
            faded_blacks=round(_clamp(self.faded_blacks, 0.0, 1.0), 4),
            highlight_rolloff=round(_clamp(self.highlight_rolloff, 0.0, 1.0), 4),
            subtractive_sat=round(_clamp(self.subtractive_sat, 0.0, 2.0), 4),
            split_amount=round(_clamp(self.split_amount, 0.0, 1.0), 4),
            split_angle=round(_clamp(self.split_angle, 0.0, 360.0), 2),
            split_pivot=round(_clamp(self.split_pivot, 0.0, 1.0), 4),
            gate_weave=round(_clamp(self.gate_weave, 0.0, 1.0), 4),
            flicker=round(_clamp(self.flicker, 0.0, 1.0), 4),
        )

    def is_active(self) -> bool:
        return self.enabled

    def to_dict(self) -> dict[str, Any]:
        c = self.clamped()
        return {
            "enabled": c.enabled,
            "core_look": c.core_look,
            "look_blend": c.look_blend,
            "bleach_bypass": c.bleach_bypass,
            "faded_blacks": c.faded_blacks,
            "highlight_rolloff": c.highlight_rolloff,
            "subtractive_sat": c.subtractive_sat,
            "split_amount": c.split_amount,
            "split_angle": c.split_angle,
            "split_pivot": c.split_pivot,
            "gate_weave": c.gate_weave,
            "flicker": c.flicker,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> LookState:
        d = data or {}
        return cls(
            enabled=bool(d.get("enabled", False)),
            core_look=str(d.get("core_look", "clean")),
            look_blend=float(d.get("look_blend", 0.0)),
            bleach_bypass=float(d.get("bleach_bypass", 0.0)),
            faded_blacks=float(d.get("faded_blacks", 0.0)),
            highlight_rolloff=float(d.get("highlight_rolloff", 0.0)),
            subtractive_sat=float(d.get("subtractive_sat", 1.0)),
            split_amount=float(d.get("split_amount", 0.0)),
            split_angle=float(d.get("split_angle", 20.0)),
            split_pivot=float(d.get("split_pivot", 0.30)),
            gate_weave=float(d.get("gate_weave", 0.0)),
            flicker=float(d.get("flicker", 0.0)),
        ).clamped()


@dataclass
class RatioState:
    """Native `RATIO` node (ResolveFX Transform 1.4 aspect matte)."""

    enabled: bool = False
    aspect: str = "2.39"
    edge_softness: float = 0.0

    def clamped(self) -> RatioState:
        asp = str(self.aspect or "2.39")
        if asp not in ASPECT_RATIO_BY_ID:
            asp = "2.39"
        return RatioState(
            enabled=bool(self.enabled),
            aspect=asp,
            edge_softness=round(_clamp(self.edge_softness, 0.0, 1.0), 4),
        )

    def is_active(self) -> bool:
        return self.enabled

    def to_dict(self) -> dict[str, Any]:
        c = self.clamped()
        return {
            "enabled": c.enabled,
            "aspect": c.aspect,
            "edge_softness": c.edge_softness,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> RatioState:
        d = data or {}
        return cls(
            enabled=bool(d.get("enabled", False)),
            aspect=str(d.get("aspect", "2.39")),
            edge_softness=float(d.get("edge_softness", 0.0)),
        ).clamped()


@dataclass
class HalationState:
    """Native `HALATION` node (ResolveFX Halation 1.1 verified sliders)."""

    enabled: bool = False
    strength: float = 0.50   # dyeReflStrength [0.0, 1.0]
    spread: float = 0.333    # dyeReflspread   [0.0, 1.0]
    threshold: float = 0.20  # isolationSharp  [0.0, 1.0]

    def clamped(self) -> HalationState:
        return HalationState(
            enabled=bool(self.enabled),
            strength=round(_clamp(self.strength, 0.0, 1.0), 4),
            spread=round(_clamp(self.spread, 0.0, 1.0), 4),
            threshold=round(_clamp(self.threshold, 0.0, 1.0), 4),
        )

    def to_dict(self) -> dict[str, Any]:
        c = self.clamped()
        return {
            "enabled": c.enabled,
            "strength": c.strength,
            "spread": c.spread,
            "threshold": c.threshold,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> HalationState:
        d = data or {}
        return cls(
            enabled=bool(d.get("enabled", False)),
            strength=float(d.get("strength", 0.50)),
            spread=float(d.get("spread", 0.333)),
            threshold=float(d.get("threshold", 0.20)),
        ).clamped()


@dataclass
class GlowState:
    """Native `GLOW` node (ResolveFX Glow 1.8 verified sliders)."""

    enabled: bool = False
    gain: float = 0.50       # brightness [0.0, 2.0]
    spread: float = 0.50     # spread     [0.0, 2.0]
    threshold: float = 0.75  # threshold  [0.0, 1.0]
    opacity: float = 0.50    # opacity    [0.0, 1.0]

    def clamped(self) -> GlowState:
        return GlowState(
            enabled=bool(self.enabled),
            gain=round(_clamp(self.gain, 0.0, 2.0), 4),
            spread=round(_clamp(self.spread, 0.0, 2.0), 4),
            threshold=round(_clamp(self.threshold, 0.0, 1.0), 4),
            opacity=round(_clamp(self.opacity, 0.0, 1.0), 4),
        )

    def to_dict(self) -> dict[str, Any]:
        c = self.clamped()
        return {
            "enabled": c.enabled,
            "gain": c.gain,
            "spread": c.spread,
            "threshold": c.threshold,
            "opacity": c.opacity,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> GlowState:
        d = data or {}
        return cls(
            enabled=bool(d.get("enabled", False)),
            gain=float(d.get("gain", 0.50)),
            spread=float(d.get("spread", 0.50)),
            threshold=float(d.get("threshold", 0.75)),
            opacity=float(d.get("opacity", 0.50)),
        ).clamped()


@dataclass
class GrainState:
    """Native `GRAIN` node (ResolveFX Film Grain 3.2 verified stock presets & sliders)."""

    enabled: bool = False
    stock_preset: str = "custom"  # verified id in FILM_GRAIN_ENUM_BY_ID
    strength: float = 0.15        # GrainStrength [0.0, 1.0] (used when stock_preset == "custom")
    size: float = 0.66            # GrainSize     [0.0, 1.0]
    texture: float = 0.70         # Textureness   [0.0, 1.0]

    def clamped(self) -> GrainState:
        preset = str(self.stock_preset or "custom")
        if preset not in FILM_GRAIN_ENUM_BY_ID:
            preset = "custom"
        return GrainState(
            enabled=bool(self.enabled),
            stock_preset=preset,
            strength=round(_clamp(self.strength, 0.0, 1.0), 4),
            size=round(_clamp(self.size, 0.0, 1.0), 4),
            texture=round(_clamp(self.texture, 0.0, 1.0), 4),
        )

    def to_dict(self) -> dict[str, Any]:
        c = self.clamped()
        return {
            "enabled": c.enabled,
            "stock_preset": c.stock_preset,
            "strength": c.strength,
            "size": c.size,
            "texture": c.texture,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> GrainState:
        d = data or {}
        return cls(
            enabled=bool(d.get("enabled", False)),
            stock_preset=str(d.get("stock_preset", "custom")),
            strength=float(d.get("strength", 0.15)),
            size=float(d.get("size", 0.66)),
            texture=float(d.get("texture", 0.70)),
        ).clamped()


@dataclass
class VignetteState:
    """Native `VIGNETTE` node (ResolveFX Vignette 1.2 verified sliders)."""

    enabled: bool = False
    size: float = 0.50      # size         [0.125, 1.0]
    softness: float = 0.50  # softness     [0.0, 1.0]
    opacity: float = 0.70   # 1 - transparency [0.0, 1.0]

    def clamped(self) -> VignetteState:
        return VignetteState(
            enabled=bool(self.enabled),
            size=round(_clamp(self.size, 0.125, 1.0), 4),
            softness=round(_clamp(self.softness, 0.0, 1.0), 4),
            opacity=round(_clamp(self.opacity, 0.0, 1.0), 4),
        )

    @property
    def transparency(self) -> float:
        return round(_clamp(1.0 - self.opacity, 0.0, 1.0), 4)

    def to_dict(self) -> dict[str, Any]:
        c = self.clamped()
        return {
            "enabled": c.enabled,
            "size": c.size,
            "softness": c.softness,
            "opacity": c.opacity,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> VignetteState:
        d = data or {}
        return cls(
            enabled=bool(d.get("enabled", False)),
            size=float(d.get("size", 0.50)),
            softness=float(d.get("softness", 0.50)),
            opacity=float(d.get("opacity", 0.70)),
        ).clamped()


@dataclass
class FilmFxState:
    """Aggregate native ResolveFX Film Modules (`HALATION`, `GLOW`, `GRAIN`, `VIGNETTE`)."""

    halation: HalationState = field(default_factory=HalationState)
    glow: GlowState = field(default_factory=GlowState)
    grain: GrainState = field(default_factory=GrainState)
    vignette: VignetteState = field(default_factory=VignetteState)

    def clamped(self) -> FilmFxState:
        return FilmFxState(
            halation=self.halation.clamped(),
            glow=self.glow.clamped(),
            grain=self.grain.clamped(),
            vignette=self.vignette.clamped(),
        )

    def is_active(self) -> bool:
        return (
            self.halation.enabled
            or self.glow.enabled
            or self.grain.enabled
            or self.vignette.enabled
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "halation": self.halation.to_dict(),
            "glow": self.glow.to_dict(),
            "grain": self.grain.to_dict(),
            "vignette": self.vignette.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> FilmFxState:
        d = data or {}
        return cls(
            halation=HalationState.from_dict(d.get("halation")),
            glow=GlowState.from_dict(d.get("glow")),
            grain=GrainState.from_dict(d.get("grain")),
            vignette=VignetteState.from_dict(d.get("vignette")),
        ).clamped()


@dataclass
class GradeState:
    """Complete declarative Nodecraft grade state for a single clip."""

    color_management: ColorManagementState = field(default_factory=ColorManagementState)
    base: BaseState = field(default_factory=BaseState)
    tone: ToneState = field(default_factory=ToneState)
    color_slice: ColorSliceState = field(default_factory=ColorSliceState)
    skin: SkinState = field(default_factory=SkinState)
    bw: BwState = field(default_factory=BwState)
    look: LookState = field(default_factory=LookState)
    film: FilmFxState = field(default_factory=FilmFxState)
    ratio: RatioState = field(default_factory=RatioState)

    def clamped(self) -> GradeState:
        return GradeState(
            color_management=self.color_management.clamped(),
            base=self.base.clamped(),
            tone=self.tone.clamped(),
            color_slice=self.color_slice.clamped(),
            skin=self.skin.clamped(),
            bw=self.bw.clamped(),
            look=self.look.clamped(),
            film=self.film.clamped(),
            ratio=self.ratio.clamped(),
        )

    def is_neutral(self) -> bool:
        return not (
            self.color_management.is_active()
            or self.base.is_active()
            or self.tone.is_active()
            or self.color_slice.is_active()
            or self.skin.is_active()
            or self.bw.is_active()
            or self.look.is_active()
            or self.film.is_active()
            or self.ratio.is_active()
        )

    def managed_enabled_map(self) -> dict[str, bool]:
        """Return desired Resolve `SetNodeEnabled` state per Nodecraft node label."""
        c = self.clamped()
        return {
            "CST IN": c.color_management.needs_cst_in(),
            "BASE": True,
            "TONE": True,
            "COLOR": c.color_slice.enabled,
            "SKIN": c.skin.enabled,
            "BW": c.bw.enabled,
            "LOOK": c.look.enabled,
            "HALATION": c.film.halation.enabled,
            "GLOW": c.film.glow.enabled,
            "CST OUT": c.color_management.output_cst_enabled,
            "GRAIN": c.film.grain.enabled,
            "VIGNETTE": c.film.vignette.enabled,
            "RATIO": c.ratio.enabled,
        }

    def to_dict(self) -> dict[str, Any]:
        c = self.clamped()
        return {
            "color_management": c.color_management.to_dict(),
            "base": c.base.to_dict(),
            "tone": c.tone.to_dict(),
            "color_slice": c.color_slice.to_dict(),
            "skin": c.skin.to_dict(),
            "bw": c.bw.to_dict(),
            "look": c.look.to_dict(),
            "film": c.film.to_dict(),
            "ratio": c.ratio.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> GradeState:
        d = data or {}
        return cls(
            color_management=ColorManagementState.from_dict(d.get("color_management")),
            base=BaseState.from_dict(d.get("base")),
            tone=ToneState.from_dict(d.get("tone")),
            color_slice=ColorSliceState.from_dict(d.get("color_slice")),
            skin=SkinState.from_dict(d.get("skin")),
            bw=BwState.from_dict(d.get("bw")),
            look=LookState.from_dict(d.get("look")),
            film=FilmFxState.from_dict(d.get("film")),
            ratio=RatioState.from_dict(d.get("ratio")),
        ).clamped()

"""Deterministic OkLCh Eyedropper sampler targeting Resolve's native ColorSlice.

Samples a noise-resistant median patch from a captured frame, converts it to
perceptual OkLCh, selects the nearest of DaVinci Resolve's 7 ColorSlice bands
(`Red`, `Skin`, `Yellow`, `Green`, `Cyan`, `Blue`, `Magenta`), and computes the
normalized `Center` offset (`param 2248148487`) to lock Resolve's slice onto
the sampled hue.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from nodecraft.engine.drx_engine import COLOR_SLICE_ORDER
from nodecraft.engine.matcher import _BAND_SECTORS, _wrap_angle_deg
from nodecraft.engine.palette import (
    ImageInput,
    load_pil_rgb,
    oklab_to_oklch,
    srgb_to_oklab,
)

# Minimum OkLCh chroma required to treat a pixel as chromatic (below = neutral gray).
ACHROMATIC_CHROMA_THRESHOLD = 0.022
# Degrees of hue shift corresponding to +1.00 Resolve ColorSlice Center offset.
CENTER_DEGREES_PER_UNIT = 75.0


@dataclass(frozen=True)
class ColorPickResult:
    """Sampled pixel readout and target Resolve ColorSlice band/center mapping."""

    rgb: tuple[int, int, int]
    hex_code: str
    band_name: str
    center_offset: float   # Clamped Resolve UI Center [-0.45, +0.45]
    oklch_l: float
    oklch_c: float
    oklch_h_deg: float
    is_achromatic: bool

    @property
    def summary_text(self) -> str:
        if self.is_achromatic:
            return f"{self.hex_code} (Neutral gray — tweak WB / Tone)"
        sign = "+" if self.center_offset >= 0 else ""
        return (
            f"{self.hex_code} -> {self.band_name} "
            f"(Center {sign}{self.center_offset:.3f}, H {self.oklch_h_deg:.0f}°)"
        )


def _clamp(val: float, lo: float, hi: float) -> float:
    if not math.isfinite(val):
        return lo
    return max(lo, min(hi, float(val)))


def sample_region_rgb(
    image: ImageInput,
    x_norm: float,
    y_norm: float,
    *,
    radius_px: int = 2,
) -> tuple[int, int, int]:
    """Sample a noise-resistant median RGB patch around normalized `(x_norm, y_norm)`."""
    pil_img = load_pil_rgb(image)
    w, h = pil_img.size
    if w <= 0 or h <= 0:
        return (0, 0, 0)

    cx = int(round(_clamp(x_norm, 0.0, 1.0) * (w - 1)))
    cy = int(round(_clamp(y_norm, 0.0, 1.0) * (h - 1)))
    r = max(0, int(radius_px))
    x0 = max(0, cx - r)
    x1 = min(w, cx + r + 1)
    y0 = max(0, cy - r)
    y1 = min(h, cy + r + 1)

    patch = np.asarray(pil_img.crop((x0, y0, x1, y1)), dtype=np.float64)
    med = np.median(patch.reshape(-1, 3), axis=0)
    return (
        int(round(_clamp(med[0], 0.0, 255.0))),
        int(round(_clamp(med[1], 0.0, 255.0))),
        int(round(_clamp(med[2], 0.0, 255.0))),
    )


def map_rgb_to_color_slice(rgb: tuple[int, int, int]) -> ColorPickResult:
    """Map an sRGB triplet to Resolve's nearest ColorSlice band and `Center` offset."""
    r8 = int(round(_clamp(rgb[0], 0.0, 255.0)))
    g8 = int(round(_clamp(rgb[1], 0.0, 255.0)))
    b8 = int(round(_clamp(rgb[2], 0.0, 255.0)))
    hex_code = f"#{r8:02X}{g8:02X}{b8:02X}"

    arr = np.array([[[r8 / 255.0, g8 / 255.0, b8 / 255.0]]], dtype=np.float64)
    lch = oklab_to_oklch(srgb_to_oklab(arr))
    L_val = float(lch[0, 0, 0])
    C_val = float(lch[0, 0, 1])
    h_deg = float(lch[0, 0, 2]) % 360.0

    if C_val < ACHROMATIC_CHROMA_THRESHOLD:
        return ColorPickResult(
            rgb=(r8, g8, b8),
            hex_code=hex_code,
            band_name="Red",
            center_offset=0.0,
            oklch_l=round(L_val, 4),
            oklch_c=round(C_val, 4),
            oklch_h_deg=round(h_deg, 1),
            is_achromatic=True,
        )

    # Pick the ColorSlice band whose canonical OkLCh center is closest angularly
    best_band = COLOR_SLICE_ORDER[0]
    best_delta = 180.0
    for name in COLOR_SLICE_ORDER:
        _start, _end, center_deg = _BAND_SECTORS[name]
        delta = _wrap_angle_deg(h_deg - center_deg)
        if abs(delta) < abs(best_delta):
            best_delta = delta
            best_band = name

    # Convert angular offset from canonical band center into Resolve ColorSlice `Center`
    center_offset = round(_clamp(best_delta / CENTER_DEGREES_PER_UNIT, -0.45, 0.45), 3)
    if abs(center_offset) < 0.015:
        center_offset = 0.0

    return ColorPickResult(
        rgb=(r8, g8, b8),
        hex_code=hex_code,
        band_name=best_band,
        center_offset=center_offset,
        oklch_l=round(L_val, 4),
        oklch_c=round(C_val, 4),
        oklch_h_deg=round(h_deg, 1),
        is_achromatic=False,
    )


def pick_color_from_image(
    image: ImageInput,
    x_norm: float,
    y_norm: float,
    *,
    radius_px: int = 2,
) -> ColorPickResult:
    """Sample normalized `(x_norm, y_norm)` on an image and map it to ColorSlice."""
    rgb = sample_region_rgb(image, x_norm, y_norm, radius_px=radius_px)
    return map_rgb_to_color_slice(rgb)

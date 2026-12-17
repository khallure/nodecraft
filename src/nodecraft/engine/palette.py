"""Offline perceptual OkLab color math, 8-color palette extraction & visual exports.

Pure local `numpy` + `Pillow` computation — zero cloud APIs, zero ML weights,
and 100% deterministic seeded clustering in Björn Ottosson's perceptual OkLab space.
"""

from __future__ import annotations

import math
import os
import platform
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFont

ImageInput = Path | str | Image.Image | np.ndarray

# Exact Björn Ottosson OkLab matrices (Linear sRGB <-> LMS^(1/3) <-> OkLab).
_M1 = np.array(
    [
        [0.4122214708, 0.5363325363, 0.0514459929],
        [0.2119034982, 0.6806995451, 0.1073969566],
        [0.0883024619, 0.2817188376, 0.6299787005],
    ],
    dtype=np.float64,
)
_M2 = np.array(
    [
        [0.2104542553, 0.7936177850, -0.0040720468],
        [1.9779984951, -2.4285922050, 0.4505937099],
        [0.0259040371, 0.7827717662, -0.8086757660],
    ],
    dtype=np.float64,
)
_M1_INV = np.linalg.inv(_M1)
_M2_INV = np.linalg.inv(_M2)


# ---------------------------------------------------------------------------
# Exact sRGB <-> Linear RGB <-> OkLab <-> OkLCh Conversions
# ---------------------------------------------------------------------------


def srgb_to_linear(srgb: np.ndarray) -> np.ndarray:
    """Convert sRGB floats in `[0.0, 1.0]` to linear RGB (IEC 61966-2-1)."""
    x = np.asarray(srgb, dtype=np.float64)
    x = np.clip(x, 0.0, 1.0)
    return np.where(x <= 0.04045, x / 12.92, ((x + 0.055) / 1.055) ** 2.4)


def linear_to_srgb(linear: np.ndarray) -> np.ndarray:
    """Convert linear RGB floats to sRGB `[0.0, 1.0]`."""
    x = np.asarray(linear, dtype=np.float64)
    x = np.clip(x, 0.0, 1.0)
    return np.where(x <= 0.0031308, 12.92 * x, 1.055 * (x ** (1.0 / 2.4)) - 0.055)


def srgb_to_oklab(srgb: np.ndarray) -> np.ndarray:
    """Convert sRGB `[..., 3]` in `[0.0, 1.0]` to perceptual OkLab `(L, a, b)`."""
    lin = srgb_to_linear(srgb)
    lms = np.einsum("...i,ji->...j", lin, _M1)
    lms_c = np.cbrt(lms)
    return np.einsum("...i,ji->...j", lms_c, _M2)


def oklab_to_srgb(oklab: np.ndarray, *, clip: bool = True) -> np.ndarray:
    """Convert perceptual OkLab `(L, a, b)` `[..., 3]` back to sRGB `[0.0, 1.0]`."""
    lab = np.asarray(oklab, dtype=np.float64)
    lms_c = np.einsum("...i,ji->...j", lab, _M2_INV)
    lms = lms_c * lms_c * lms_c
    lin = np.einsum("...i,ji->...j", lms, _M1_INV)
    if clip:
        lin = np.clip(lin, 0.0, 1.0)
    return linear_to_srgb(lin)


def oklab_to_oklch(oklab: np.ndarray) -> np.ndarray:
    """Convert OkLab `(L, a, b)` to cylindrical OkLCh `(L, C, h_deg)` (`h_deg in [0, 360)`)."""
    lab = np.asarray(oklab, dtype=np.float64)
    L = lab[..., 0]
    a = lab[..., 1]
    b = lab[..., 2]
    C = np.hypot(a, b)
    h_deg = np.degrees(np.arctan2(b, a)) % 360.0
    return np.stack([L, C, h_deg], axis=-1)


def oklch_to_oklab(oklch: np.ndarray) -> np.ndarray:
    """Convert cylindrical OkLCh `(L, C, h_deg)` back to OkLab `(L, a, b)`."""
    lch = np.asarray(oklch, dtype=np.float64)
    L = lch[..., 0]
    C = lch[..., 1]
    rad = np.radians(lch[..., 2])
    a = C * np.cos(rad)
    b = C * np.sin(rad)
    return np.stack([L, a, b], axis=-1)


# ---------------------------------------------------------------------------
# Image Loading & Preparation
# ---------------------------------------------------------------------------


def load_pil_rgb(source: ImageInput) -> Image.Image:
    """Load a `Path`, string path, `PIL.Image`, or RGB `ndarray` into an 8-bit RGB PIL Image."""
    if isinstance(source, (Path, str)):
        path = Path(source)
        if not path.is_file():
            raise FileNotFoundError(f"Image file not found: {path}")
        with Image.open(path) as img:
            return img.convert("RGB")
    if isinstance(source, Image.Image):
        return source.convert("RGB")
    if isinstance(source, np.ndarray):
        arr = source
        if arr.ndim != 3 or arr.shape[2] < 3:
            raise ValueError(f"Expected HxWx3 RGB array, got shape {arr.shape}.")
        rgb = arr[..., :3]
        if np.issubdtype(rgb.dtype, np.floating):
            u8 = np.clip(np.round(rgb * 255.0), 0, 255).astype(np.uint8)
        else:
            u8 = np.clip(rgb, 0, 255).astype(np.uint8)
        return Image.fromarray(u8, mode="RGB")
    raise TypeError(f"Unsupported image input type: {type(source).__name__}")


def load_rgb_array(source: ImageInput, *, max_dim: int | None = None) -> tuple[Image.Image, np.ndarray]:
    """Return `(pil_rgb_full, float64_srgb_array)` with optional aspect-preserving downsample."""
    pil_full = load_pil_rgb(source)
    work = pil_full
    if max_dim is not None and max_dim > 0:
        w, h = pil_full.size
        longest = max(w, h)
        if longest > max_dim:
            scale = max_dim / float(longest)
            nw = max(1, int(round(w * scale)))
            nh = max(1, int(round(h * scale)))
            work = pil_full.resize((nw, nh), Image.Resampling.BILINEAR)
    arr = np.asarray(work, dtype=np.float64) / 255.0
    return pil_full, arr


# ---------------------------------------------------------------------------
# 8-Color Perceptual Palette Extractor
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PaletteSwatch:
    """Single dominant perceptual color swatch."""

    hex: str
    rgb: tuple[int, int, int]
    oklab: tuple[float, float, float]
    coverage_pct: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "hex": self.hex,
            "rgb": list(self.rgb),
            "oklab": [round(v, 5) for v in self.oklab],
            "coverage_pct": round(self.coverage_pct, 2),
        }


@dataclass(frozen=True)
class ColorPalette:
    """Ordered 8-color perceptual palette extracted in OkLab space."""

    swatches: tuple[PaletteSwatch, ...]
    source_label: str = ""
    sort_mode: str = "luminance"

    @property
    def hex_codes(self) -> tuple[str, ...]:
        return tuple(s.hex for s in self.swatches)

    @property
    def hex_text(self) -> str:
        return ", ".join(self.hex_codes)

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_label": self.source_label,
            "sort_mode": self.sort_mode,
            "swatches": [s.to_dict() for s in self.swatches],
        }


def _rgb_to_hex(rgb: tuple[int, int, int]) -> str:
    return f"#{rgb[0]:02X}{rgb[1]:02X}{rgb[2]:02X}"


def _kmeans_oklab_deterministic(
    pixels_lab: np.ndarray,
    k: int,
    *,
    max_iter: int = 24,
    seed: int = 42,
) -> tuple[np.ndarray, np.ndarray]:
    """Run deterministic seeded K-Means++ in perceptual OkLab space.

    Returns `(centroids[k, 3], counts[k])`. Always produces `k` finite centroids
    even on flat or low-color synthetic frames.
    """
    n = pixels_lab.shape[0]
    if n == 0:
        zeros = np.zeros((k, 3), dtype=np.float64)
        return zeros, np.zeros(k, dtype=np.int64)

    # Deduplicate quantized Lab points for fast initialization when image has few colors.
    rng = np.random.default_rng(seed)

    # First centroid: pixel closest to median lightness/chroma for determinism.
    med = np.median(pixels_lab, axis=0)
    first_idx = int(np.argmin(np.sum((pixels_lab - med) ** 2, axis=1)))
    centroids = np.empty((k, 3), dtype=np.float64)
    centroids[0] = pixels_lab[first_idx]

    # K-Means++ probabilistic farthest-point seeding (seeded RNG -> 100% reproducible).
    min_sq_dist = np.sum((pixels_lab - centroids[0]) ** 2, axis=1)
    for c_idx in range(1, k):
        total = float(np.sum(min_sq_dist))
        if total <= 1e-12:
            # Flat/nearly-flat frame: pick deterministic evenly spaced pixel indices.
            pick = (c_idx * n) // max(1, k)
            centroids[c_idx] = pixels_lab[min(pick, n - 1)]
        else:
            probs = min_sq_dist / total
            pick = int(rng.choice(n, p=probs))
            centroids[c_idx] = pixels_lab[pick]
            d_new = np.sum((pixels_lab - centroids[c_idx]) ** 2, axis=1)
            min_sq_dist = np.minimum(min_sq_dist, d_new)

    labels = np.zeros(n, dtype=np.int64)
    for _ in range(max_iter):
        # Compute squared Euclidean distances in OkLab: shape (n, k)
        diff = pixels_lab[:, None, :] - centroids[None, :, :]
        dist_sq = np.sum(diff * diff, axis=2)
        new_labels = np.argmin(dist_sq, axis=1)

        new_centroids = centroids.copy()
        for c_idx in range(k):
            mask = new_labels == c_idx
            if np.any(mask):
                new_centroids[c_idx] = pixels_lab[mask].mean(axis=0)

        shift = float(np.max(np.abs(new_centroids - centroids)))
        centroids = new_centroids
        labels = new_labels
        if shift < 1e-4:
            break

    counts = np.bincount(labels, minlength=k)
    return centroids, counts


def _sort_swatches(swatches: list[PaletteSwatch], sort_by: str) -> list[PaletteSwatch]:
    mode = (sort_by or "luminance").strip().lower()
    if mode == "dominance":
        return sorted(swatches, key=lambda s: (-s.coverage_pct, s.oklab[0], s.hex))
    if mode == "hue":
        def _hue_key(s: PaletteSwatch) -> tuple[int, float, float]:
            L, a, b = s.oklab
            C = math.hypot(a, b)
            # Group near-neutrals cleanly first, sorted by lightness; then chromatic by hue.
            if C < 0.025:
                return (0, L, C)
            h = math.degrees(math.atan2(b, a)) % 360.0
            return (1, h, L)

        return sorted(swatches, key=_hue_key)
    # Default: perceptual luminance (dark -> light)
    return sorted(swatches, key=lambda s: (s.oklab[0], -s.coverage_pct, s.hex))


def extract_palette(
    source: ImageInput,
    num_colors: int = 8,
    *,
    max_dim: int = 160,
    sort_by: str = "luminance",
    seed: int = 42,
    source_label: str = "",
) -> ColorPalette:
    """Extract a deterministic `num_colors`-swatch perceptual palette in OkLab."""
    k = max(1, min(16, int(num_colors)))
    _pil, arr = load_rgb_array(source, max_dim=max_dim)
    flat_rgb = arr.reshape(-1, 3)
    flat_lab = srgb_to_oklab(flat_rgb)

    centroids, counts = _kmeans_oklab_deterministic(flat_lab, k, seed=seed)
    total_px = max(1, int(np.sum(counts)))

    rgb_centroids = oklab_to_srgb(centroids, clip=True)
    swatches: list[PaletteSwatch] = []
    for idx in range(k):
        r, g, b = (int(round(float(v) * 255.0)) for v in rgb_centroids[idx])
        r = max(0, min(255, r))
        g = max(0, min(255, g))
        b = max(0, min(255, b))
        pct = round(100.0 * float(counts[idx]) / float(total_px), 2)
        lab_t = (
            round(float(centroids[idx, 0]), 5),
            round(float(centroids[idx, 1]), 5),
            round(float(centroids[idx, 2]), 5),
        )
        swatches.append(
            PaletteSwatch(
                hex=_rgb_to_hex((r, g, b)),
                rgb=(r, g, b),
                oklab=lab_t,
                coverage_pct=pct,
            )
        )

    ordered = _sort_swatches(swatches, sort_by)
    label = source_label
    if not label and isinstance(source, (Path, str)):
        label = Path(source).name
    return ColorPalette(
        swatches=tuple(ordered),
        source_label=label,
        sort_mode=(sort_by or "luminance").strip().lower(),
    )


# ---------------------------------------------------------------------------
# Studio Visual Exports (Palette Card PNG, Side-by-Side PNG, Animated Wipe GIF)
# ---------------------------------------------------------------------------


def _load_ui_font(size: int, *, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Load a crisp cross-platform sans-serif font without any user-specific paths."""
    system = platform.system()
    candidates: list[Path] = []
    if system == "Windows":
        win_fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        names = ["segoeuib.ttf", "arialbd.ttf", "segoeui.ttf"] if bold else ["segoeui.ttf", "arial.ttf"]
        candidates.extend(win_fonts / n for n in names)
    elif system == "Darwin":
        candidates.extend(
            [
                Path("/System/Library/Fonts/Supplemental/Arial Bold.ttf" if bold else "/System/Library/Fonts/Supplemental/Arial.ttf"),
                Path("/System/Library/Fonts/Helvetica.ttc"),
            ]
        )
    else:
        candidates.extend(
            [
                Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
            ]
        )

    for path in candidates:
        if path.is_file():
            try:
                return ImageFont.truetype(str(path), size=size)
            except OSError:
                continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _fit_cover_or_contain(
    img: Image.Image,
    target_w: int,
    target_h: int,
    *,
    bg: tuple[int, int, int] = (18, 18, 22),
) -> Image.Image:
    """Aspect-preserving contain fit inside `(target_w, target_h)`."""
    canvas = Image.new("RGB", (target_w, target_h), bg)
    w, h = img.size
    if w <= 0 or h <= 0:
        return canvas
    scale = min(target_w / float(w), target_h / float(h))
    nw = max(1, int(round(w * scale)))
    nh = max(1, int(round(h * scale)))
    resized = img.resize((nw, nh), Image.Resampling.LANCZOS)
    ox = (target_w - nw) // 2
    oy = (target_h - nh) // 2
    canvas.paste(resized, (ox, oy))
    return canvas


def _safe_display_title(raw: str, fallback: str) -> str:
    text = raw.strip()
    if not text:
        return fallback
    # Only strip filesystem path prefixes; preserve display phrases like "Before / After".
    if re.match(r"^(?:[A-Za-z]:[\\/]|/|\\\\)", text) or "\\" in text:
        return Path(text).name or fallback
    return text


def export_palette_card(
    image: ImageInput,
    palette: ColorPalette,
    destination: Path,
    *,
    title: str = "",
    subtitle: str = "8-Color Perceptual Palette (OkLab)",
) -> Path:
    """Render and save a clean dark-neutral Studio Palette Card PNG."""
    pil_img = load_pil_rgb(image)
    target = Path(destination)
    if target.suffix.lower() != ".png":
        target = target.with_suffix(".png")
    target.parent.mkdir(parents=True, exist_ok=True)

    card_w = 1600
    pad = 48
    header_h = 74
    preview_w = card_w - 2 * pad
    preview_h = int(round(preview_w * 9.0 / 16.0))  # 1504 x 846
    swatch_gap = 12
    swatch_h = 124
    swatch_label_h = 54
    footer_pad = 36
    card_h = pad + header_h + preview_h + 28 + swatch_h + swatch_label_h + footer_pad

    card = Image.new("RGB", (card_w, card_h), (20, 20, 24))
    draw = ImageDraw.Draw(card)

    font_title = _load_ui_font(28, bold=True)
    font_sub = _load_ui_font(17, bold=False)
    font_hex = _load_ui_font(17, bold=True)
    font_pct = _load_ui_font(14, bold=False)

    # Header bar text
    heading = _safe_display_title(title or palette.source_label, "Nodecraft Palette")
    draw.text((pad, pad - 4), heading, fill=(238, 238, 244), font=font_title)
    draw.text((pad, pad + 34), subtitle, fill=(142, 142, 154), font=font_sub)

    brand_txt = "NODECRAFT"
    bb = draw.textbbox((0, 0), brand_txt, font=font_pct)
    bw = bb[2] - bb[0]
    draw.text((card_w - pad - bw, pad + 8), brand_txt, fill=(116, 116, 128), font=font_pct)

    # Frame preview with subtle hairline frame
    preview_y = pad + header_h
    fitted = _fit_cover_or_contain(pil_img, preview_w, preview_h, bg=(14, 14, 17))
    card.paste(fitted, (pad, preview_y))
    draw.rectangle(
        [pad, preview_y, pad + preview_w - 1, preview_y + preview_h - 1],
        outline=(48, 48, 56),
        width=1,
    )

    # Swatches strip
    swatches = palette.swatches
    count = max(1, len(swatches))
    sw_top = preview_y + preview_h + 28
    total_gaps = swatch_gap * (count - 1)
    sw_w = (preview_w - total_gaps) // count

    for idx, sw in enumerate(swatches):
        sx = pad + idx * (sw_w + swatch_gap)
        ex = sx + sw_w if idx < count - 1 else (pad + preview_w)
        draw.rounded_rectangle(
            [sx, sw_top, ex, sw_top + swatch_h],
            radius=8,
            fill=sw.rgb,
            outline=(54, 54, 62),
            width=1,
        )
        # Centered HEX and coverage under each swatch
        cx = (sx + ex) // 2
        hex_bb = draw.textbbox((0, 0), sw.hex, font=font_hex)
        hex_w = hex_bb[2] - hex_bb[0]
        draw.text((cx - hex_w // 2, sw_top + swatch_h + 10), sw.hex, fill=(230, 230, 238), font=font_hex)

        pct_str = f"{sw.coverage_pct:.1f}%"
        pct_bb = draw.textbbox((0, 0), pct_str, font=font_pct)
        pct_w = pct_bb[2] - pct_bb[0]
        draw.text((cx - pct_w // 2, sw_top + swatch_h + 34), pct_str, fill=(136, 136, 148), font=font_pct)

    card.save(target, format="PNG", optimize=True)
    return target


def render_split_frame(
    before_img: Image.Image,
    after_img: Image.Image,
    split_ratio: float,
    *,
    width: int = 960,
    show_labels: bool = True,
) -> Image.Image:
    """Composite a single vertical Before (left) / After (right) split frame."""
    b_rgb = load_pil_rgb(before_img)
    a_rgb = load_pil_rgb(after_img)
    bw, bh = b_rgb.size
    height = max(120, int(round(width * bh / max(1, bw))))
    b_fit = _fit_cover_or_contain(b_rgb, width, height)
    a_fit = _fit_cover_or_contain(a_rgb, width, height)

    ratio = max(0.0, min(1.0, float(split_ratio)))
    split_x = int(round(width * ratio))

    out = a_fit.copy()
    if split_x > 0:
        crop = b_fit.crop((0, 0, split_x, height))
        out.paste(crop, (0, 0))

    draw = ImageDraw.Draw(out)
    # Crisp vertical wipe divider
    line_x = max(0, min(width - 1, split_x))
    draw.line([(line_x, 0), (line_x, height)], fill=(238, 238, 246), width=2)

    if show_labels:
        font = _load_ui_font(14, bold=True)
        for text, align_left in (("BEFORE", True), ("AFTER", False)):
            tb = draw.textbbox((0, 0), text, font=font)
            tw, th = tb[2] - tb[0], tb[3] - tb[1]
            px = 14 if align_left else (width - tw - 28)
            py = 14
            draw.rounded_rectangle(
                [px, py, px + tw + 14, py + th + 10],
                radius=4,
                fill=(22, 22, 27),
                outline=(74, 74, 86),
                width=1,
            )
            draw.text((px + 7, py + 4), text, fill=(232, 232, 240), font=font)
    return out


def export_before_after_side_by_side(
    before_img: ImageInput,
    after_img: ImageInput,
    destination: Path,
    *,
    title: str = "Nodecraft Before / After",
) -> Path:
    """Export a clean dark-neutral side-by-side Before / After PNG card."""
    b_rgb = load_pil_rgb(before_img)
    a_rgb = load_pil_rgb(after_img)
    target = Path(destination)
    if target.suffix.lower() != ".png":
        target = target.with_suffix(".png")
    target.parent.mkdir(parents=True, exist_ok=True)

    pad = 36
    gap = 20
    panel_w = 780
    panel_h = 439  # 16:9
    header_h = 56
    label_h = 34
    w = pad * 2 + panel_w * 2 + gap
    h = pad + header_h + panel_h + label_h + pad

    card = Image.new("RGB", (w, h), (20, 20, 24))
    draw = ImageDraw.Draw(card)
    font_title = _load_ui_font(22, bold=True)
    font_lbl = _load_ui_font(14, bold=True)

    draw.text((pad, pad), _safe_display_title(title, "Nodecraft Before / After"), fill=(236, 236, 244), font=font_title)

    top_y = pad + header_h
    b_fit = _fit_cover_or_contain(b_rgb, panel_w, panel_h)
    a_fit = _fit_cover_or_contain(a_rgb, panel_w, panel_h)
    card.paste(b_fit, (pad, top_y))
    card.paste(a_fit, (pad + panel_w + gap, top_y))

    for ox, lbl in ((pad, "BEFORE (ORIGINAL)"), (pad + panel_w + gap, "AFTER (NODECRAFT NATIVE NODES)")):
        draw.rectangle([ox, top_y, ox + panel_w - 1, top_y + panel_h - 1], outline=(52, 52, 62), width=1)
        draw.text((ox, top_y + panel_h + 10), lbl, fill=(166, 166, 178), font=font_lbl)

    card.save(target, format="PNG", optimize=True)
    return target


def export_before_after_wipe_gif(
    before_img: ImageInput,
    after_img: ImageInput,
    destination: Path,
    *,
    width: int = 960,
    frames: int = 36,
    fps: int = 20,
) -> Path:
    """Export a smooth looping animated Before/After wipe GIF using Pillow."""
    b_rgb = load_pil_rgb(before_img)
    a_rgb = load_pil_rgb(after_img)
    target = Path(destination)
    if target.suffix.lower() != ".gif":
        target = target.with_suffix(".gif")
    target.parent.mkdir(parents=True, exist_ok=True)

    total = max(8, int(frames))
    duration_ms = max(20, int(round(1000.0 / max(5, int(fps)))))
    rendered: list[Image.Image] = []
    for idx in range(total):
        # Smooth sinusoidal back-and-forth wipe sweep (0.08 .. 0.92)
        phase = 2.0 * math.pi * idx / float(total)
        ratio = 0.5 - 0.42 * math.cos(phase)
        frame = render_split_frame(b_rgb, a_rgb, ratio, width=width, show_labels=True)
        rendered.append(frame.convert("P", palette=Image.Palette.ADAPTIVE, colors=256))

    rendered[0].save(
        target,
        save_all=True,
        append_images=rendered[1:],
        duration=duration_ms,
        loop=0,
        optimize=True,
    )
    return target

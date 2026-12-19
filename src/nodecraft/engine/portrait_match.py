"""Native selective lighting for a bright exterior matched to a low-key portrait.

Only display-referred samples are analysed. The qualifier thresholds and curve
anchors belong to DaVinci Intermediate, between the two color transforms.
"""
from __future__ import annotations

from dataclasses import dataclass, replace

import numpy as np

from nodecraft.engine import dag_compiler as dc
from nodecraft.engine.dag_compiler import DagNode, DagSpec, NativeTrim, key_edge, rgb_edge
from nodecraft.engine.drx_engine import (
    COLOR_SLICE_ORDER, PARAM_COLOR_SLICE_SAT, PARAM_SATURATION, ColorSliceBandValues,
)
from nodecraft.engine.palette import ImageInput, load_rgb_array
from nodecraft.engine.planner import plan_node_specs
from nodecraft.engine.state import GradeState


@dataclass(frozen=True)
class PortraitLight:
    """Small, reusable source and reference measurements for the strength slider."""

    foliage: bool
    sky: bool
    temperature: float
    tint: float
    darkness: float
    warm_light: float
    sunlight: float
    olive: float
    grass: float
    separation: float
    background_trim: float = 0.0

    @property
    def golden(self) -> bool:
        return self.warm_light >= 0.5


def _unit(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def _sample(image: ImageInput) -> tuple[np.ndarray, ...] | None:
    _, rgb = load_rgb_array(image, max_dim=480)
    pixels = rgb.reshape(-1, 3) * 255.0
    y = pixels @ np.array([0.2126, 0.7152, 0.0722])
    valid = (y > 8) & (y < 248)
    if valid.sum() < max(128, len(y) * 0.45):
        return None
    pixels, y = pixels[valid], y[valid]
    r, g, b = pixels.T
    # Warm midtones are a proxy. Also require independent evidence of
    # an exterior, a contrasting environment and directional warm light.
    skin = (r > g + 8) & (g > b + 3) & (r-g > 0.46*(g-b)) & (y > 74) & (y < 195)
    leaves = (g > r-5) & (g > b+23) & (y > 52) & (y < 170) & (r+g > 2*b+30)
    sky = (b > r+12) & (g > r+5) & (y > 155) & (y < 221)
    return pixels, y, skin, leaves, sky


def detect_portrait_light(source: ImageInput, reference: ImageInput) -> PortraitLight | None:
    src = _sample(source)
    if src is None:
        return None
    rgb, y, skin, leaves, sky = src
    foliage = bool(leaves.mean() > 0.04)
    sky_present = bool(sky.mean() > 0.06)
    if not (foliage or sky_present) or skin.mean() < 0.005 or skin.sum() < 32:
        return None
    low, middle, high = np.percentile(y, (6, 50, 96))
    if high - low < 105 or middle < 105:
        return None
    ref = _sample(reference)
    if ref is None:
        return None
    colors, ry, warm, greens, _ = ref
    median, bright = np.percentile(ry, (50, 92))
    if warm.mean() < 0.06 or median > 100 or middle - median < 36 or bright - median < 55:
        return None
    red, green, blue = np.median(colors[ry >= bright], axis=0)
    sun = _unit((green - blue) / 38)
    if sun < 0.42:
        return None
    olive = grass = 0.0
    if greens.any():
        r, g, b = np.median(colors[greens], axis=0)
        weight = _unit(greens.mean() / 0.18)
        olive = _unit((r - g + 21) / 20) * weight
        grass = _unit((g - b - 44) / 44) * weight

    neutral = (np.ptp(rgb, axis=1) < 12) & (y > 210)
    temp = tint = 0.0
    if neutral.sum() >= max(24, len(y) * 0.002):
        r, g, b = np.median(rgb[neutral], axis=0)
        temp = float(np.clip((b - r) * 6, -75, 75))
        tint = float(np.clip((g - (r + b) / 2 + 1) * 1.8, -4.8, 4.8))

    # Limit relighting if skin is already bright or the reference has weak highlights.
    separation = _unit((175 - np.median(y[skin])) / 40) * _unit((bright - median) / 65)
    if separation < 0.1:
        return None
    return PortraitLight(
        foliage, sky_present, temp, tint, _unit((136 - median) / 78),
        _unit((red - green) / 34), sun, olive, grass, separation,
    )


def _curve(deltas: tuple[float, ...], amount: float) -> list[tuple[float, float]]:
    points = [(0.0, 0.0)]
    for x, delta in zip(range(160, 661, 100), deltas, strict=True):
        points.append((float(x), max(points[-1][1] + 20.25, x + delta * amount)))
    return dc.build_custom_yrgb_curve([*points, (1023.0, 1023.0)])


def _hues(deltas: dict[int, float], amount: float) -> list[tuple[float, float]]:
    return dc.build_periodic_hue_curve(
        [(i / 12, 0.5 + deltas.get(i, 0.0) * amount) for i in range(12)]
    )


def _slices(bands: dict[str, tuple[float, float]], amount: float) -> dict:
    def band(name: str) -> ColorSliceBandValues:
        sat, density = bands.get(name, (0.0, 0.0))
        return ColorSliceBandValues(max(0.05, 1 + sat * amount), density * amount, 0.0)

    return {PARAM_COLOR_SLICE_SAT: tuple(band(name) for name in COLOR_SLICE_ORDER)}


def _trim(amount: float, slope: tuple[float, float, float], power: float,
          sat: float, offset: tuple[float, float, float] = (0.0, 0.0, 0.0)) -> NativeTrim:
    def scale(v: float) -> float:
        return 1 + (v - 1) * amount

    return NativeTrim(tuple(map(scale, slope)), tuple(v * amount for v in offset),
                      scale(power), scale(sat))


def _key(key: str, label: str, blur: float, values: dict[int, float]) -> DagNode:
    return DagNode(key, label, int_params={dc.PARAM_QUAL_MODE: 0},
                   float_params={dc.PARAM_MATTE_BLUR_RADIUS: blur, **values})


def _light(key: str, label: str, low: float, softness: float, blur: float,
           amount: float, red: float, y: float, blue: float, sat: float) -> DagNode:
    return _key(key, label, blur, {
        dc.PARAM_QUAL_LUM_LOW: low, dc.PARAM_QUAL_LUM_LOW_SOFT: softness,
        dc.PARAM_GAMMA_R: red * amount, dc.PARAM_GAMMA_Y: y * amount,
        dc.PARAM_GAMMA_B: blue * amount, PARAM_SATURATION: 1 + sat * amount,
    })


def _palette(p: PortraitLight, amount: float) -> DagNode:
    dark, sun, grass = p.darkness, p.sunlight, p.grass
    gold = p.warm_light * dark
    factor = amount * (2 / 3 if p.golden else 1)
    channels = {
        dc.PARAM_GAMMA_R: (0.024 * gold + 0.017 * dark + 0.003 * grass) * factor,
        dc.PARAM_GAMMA_B: (-0.020 * sun + 0.017 * grass - 0.008 * gold) * factor,
    }
    if p.golden:
        channels[PARAM_SATURATION] = 1 + (-0.095 * gold + 0.03 * dark) * factor
    bands = {}
    splines = {}
    if p.foliage:
        if p.golden:
            shifts = {2: -0.006*p.olive + 0.005*dark, 4: -0.04*p.olive,
                      3: -0.025 - 0.056*p.olive - 0.021*gold + 0.086*dark*(1-gold)}
            bands["Green"] = (-0.07*dark + 0.46*dark*(1-gold), 0.56*dark + 0.19*grass)
        else:
            shifts = {2: 0.002, 3: 0.014, 4: -0.008}
            bands["Green"] = (0.178, 0.47)
        bands["Yellow"] = (-0.295*dark + 0.06*grass, 0.13*(dark + grass))
        splines[dc.PARAM_HUE_VS_HUE] = _hues(shifts, factor)
    if p.sky:
        bands["Cyan"] = (-0.32*dark - 0.61*grass, 0.54*dark)
        bands["Blue"] = (-0.3*dark, 0.35*dark)
    return DagNode("palette", "Palette", float_params=channels, spline_params=splines,
                   slice_params=_slices(bands, factor), color_slice_active=True)


def compile_portrait(
    p: PortraitLight, state: GradeState, strength: float, skin_gain: float,
) -> tuple[DagSpec, tuple[str, ...]]:
    """Assemble two color paths and a separate background exclusion key."""
    # 75% is the calibrated working point. Keep headroom for a stronger look.
    amount = strength / 0.75
    light = amount * p.separation * min(1, p.sunlight / 0.9)
    gold = p.golden
    nodes: list[DagNode] = []
    edges: list[dc.DagEdge] = []
    modules = ["Skin balance", "Subject light", "Scene density"]

    def put(node: DagNode, col: int, row: int) -> None:
        nodes.append(replace(node, grid_cell=(col, row)))

    def link(*keys: str) -> None:
        edges.extend(rgb_edge(a, b) for a, b in zip(keys, keys[1:]))

    # Reuse the same camera transforms, white balance and tone controls as Grade.
    specs = plan_node_specs(GradeState(color_management=state.color_management,
                                       base=state.base, tone=state.tone))
    if [s.label for s in specs] != ["CST IN", "BASE", "TONE", "CST OUT"]:
        raise ValueError("Portrait lighting requires camera and output transforms.")
    for col, key in enumerate(("cst_in", "base", "tone")):
        put(DagNode.from_node_spec(key, specs[col]), col, 0)
    put(DagNode("prep", "Skin prep", float_params={
        dc.PARAM_GAMMA_R: 0.025*amount, dc.PARAM_GAMMA_B: -0.009*amount,
    }, spline_params={
        dc.PARAM_CURVE_Y: _curve((-23, -22, 7, 11, -7, -15), amount),
        dc.PARAM_HUE_VS_HUE: _hues({1: -0.023, 2: -0.020}, amount),
    }, slice_params=_slices({"Skin": (0.115, 0.0)}, amount), color_slice_active=True), 3, 0)
    link("cst_in", "base", "tone", "prep")

    # Subject path. A soft highlight key keeps the cheek separate from the rim.
    depth = (-14, -24, -5, 17, 6, 0) if gold else (-12, -27, -5, 12, 9, 0)
    put(DagNode("portrait", "Skin balance", float_params={
        dc.PARAM_GAMMA_R: (0.069 if gold else 0.112) * amount,
        dc.PARAM_GAMMA_Y: (-0.036 if gold else -0.128) * amount,
        dc.PARAM_GAMMA_B: (-0.022 if gold else -0.042) * amount,
        PARAM_SATURATION: 1 + (0.022 if gold else 0.009) * amount,
    }, spline_params={
        dc.PARAM_CURVE_Y: _curve(depth, amount),
        dc.PARAM_LUM_VS_SAT: dc.build_lum_vs_sat_curve([
            (0, -0.12*amount), (0.24, -0.115*amount), (0.34, -0.056*amount),
            (0.44, 0.0), (0.65, 0.0), (1.0, 0.0),
        ]),
    }), 0, 1)
    put(DagNode("subject", "Subject light", spline_params={
        dc.PARAM_CURVE_Y: _curve((0, 0, -3, 49 if gold else 72, 42, 8), light),
    }, live_trim=_trim(light, (1.152, 1.166, 1.19), 1.166, 0.975,
                        (0.0045, 0.0008, 0.004)) if gold else None), 1, 1)
    link("prep", "portrait", "subject")
    highlights = light > 0.12
    if highlights:
        sun = _light("sun", "Sunlit skin", 0.613 if gold else 0.609, 0.021, 0.22,
                     light, 0.028, 0.122, -0.031, -0.025)
        if gold:
            sun = replace(sun, live_trim=_trim(light, (1.261, 1.287, 1.162), 1, 0.952))
        put(sun, 2, 1)
        link("subject", "sun")
        modules.append("Sunlit skin")
    put(DagNode("skin", "Skin mix", key_input_invert=True,
                float_params={dc.PARAM_KEY_OUTPUT_GAIN: skin_gain}), 3, 1)
    link("sun" if highlights else "subject", "skin")
    put(dc.make_layer_mixer_node("layer", "Portrait composite"), 4, 1)

    # Environment path. Pass two only adjusts this path, never global face exposure.
    density = (-23, -49, -45, -58, -82, -72) if gold else (-36, -69, -71, -78, -85, -44)
    if gold:
        values = {dc.PARAM_LIFT_R: 0.009*amount, dc.PARAM_LIFT_B: -0.005*amount}
    else:
        values = {dc.PARAM_GAIN_R: 1 - 0.004*amount, dc.PARAM_GAIN_B: 1 - 0.033*amount,
                  dc.PARAM_LIFT_R: -0.013*p.darkness*amount, dc.PARAM_LIFT_B: 0.005*p.sunlight*amount}
    density_scale = amount * min(1.0, p.darkness / 0.85) + p.background_trim
    put(DagNode("density", "Density", float_params=values,
                spline_params={dc.PARAM_CURVE_Y: _curve(density, density_scale)}), 0, 2)
    link("prep", "density")
    if gold:
        warmth = p.darkness * p.warm_light
        put(DagNode("channels", "RGB light", spline_params={
            dc.PARAM_CURVE_R: _curve((0, 1, 3, 10, 31+23*warmth, 30+12*warmth), amount*2/3),
            dc.PARAM_CURVE_G: _curve((0, 0, -1, 1, 14, 14), amount),
            dc.PARAM_CURVE_B: _curve((1, 2, -3, -14, -55, -46), amount*warmth*2/3),
        }, live_trim=_trim(amount, (0.986, 0.990, 0.983), 1.018, 1.024,
                           (0.0003, -0.0003, -0.0018))), 1, 2)
        link("density", "channels")
        modules.append("RGB light")
    put(_palette(p, amount), 2 if gold else 1, 2)
    link("channels" if gold else "density", "palette")
    edges.extend([rgb_edge("palette", "layer", dst_port=0), rgb_edge("skin", "layer", dst_port=1)])
    put(DagNode("finish", "Finish", float_params={
        dc.PARAM_GAIN_R: 1 + (0.010 if gold else 0.009)*amount,
        dc.PARAM_GAIN_B: 1 - (0.011 if gold else 0.007)*amount,
    }, spline_params={dc.PARAM_CURVE_Y: _curve((-18, -7, -2, 6, -4, -16), amount)}), 4, 2)

    # These branches send keys only. The monochrome sky input never reaches RGB output.
    masks = []
    if p.foliage:
        put(_key("leaves", "Foliage", 0.57, {
            dc.PARAM_QUAL_HUE_CENTER: 0.13, dc.PARAM_QUAL_HUE_SOFT: 0.047,
        }), 0, 3)
        link("tone", "leaves")
        masks.append("leaves")
    put(_key("shade", "Shade", 0.47, {dc.PARAM_QUAL_LUM_HIGH: 0.574}), 1, 3)
    link("tone", "shade")
    if p.sky:
        put(DagNode("extract", "Sky input", int_params={
            dc.PARAM_RGB_MIXER_MODE: 4, dc.PARAM_RGB_MIXER_PRESERVE_LUM: 0,
        }, float_params={
            dc.PARAM_RGB_MIXER_WEIGHT_R: -1.95, dc.PARAM_RGB_MIXER_WEIGHT_G: 1.91,
            dc.PARAM_RGB_MIXER_WEIGHT_B: 1.04,
        }), 0, 4)
        put(_key("sky", "Sky", 0.53, {dc.PARAM_QUAL_LUM_LOW: 0.611}), 1, 4)
        link("tone", "extract", "sky")
        masks.append("sky")
    masks.append("shade")
    put(dc.make_key_mixer_node("join", "Skin key"), 3, 3)
    edges.extend(key_edge(key, "join", dst_port=i) for i, key in enumerate(masks))
    edges.append(key_edge("join", "skin", src_port=None))
    modules.append("Background key (" + ", ".join(masks) + ")")
    link("layer", "finish")
    if highlights:
        put(_light("rim", "Rim light", 0.621 if gold else 0.609, 0.015, 0.12,
                   light, 0.014, 0.052, -0.019, -0.016), 4, 3)
        link("finish", "rim")
    put(DagNode.from_node_spec("cst_out", specs[-1]), 4, 4)
    link("rim" if highlights else "finish", "cst_out")
    return DagSpec(tuple(nodes), tuple(edges), ("cst_in",), "cst_out"), tuple(modules)

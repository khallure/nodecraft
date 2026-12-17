"""Adaptive Node Planner converting GradeState into minimal native Resolve NodeSpecs.

Strictly enforces the sacred DaVinci Wide Gamut (DWG) node order:
    NR -> CST IN -> BASE -> TONE -> COLOR -> SKIN -> BW -> LOOK ->
    HALATION -> GLOW -> CST OUT -> GRAIN -> VIGNETTE -> RATIO -> SPLIT

- Automatically skips `CST IN` when the input profile is Rec.709.
- Instantiates optional modules (`COLOR`, `BW`, `HALATION`, `GLOW`, `GRAIN`,
  `VIGNETTE`) only when enabled (or when explicitly preserved in a bypassed state
  for instant `SetNodeEnabled` toggling).
- Hydrates `GradeState` cleanly back from decoded `.drx` node parameters.
"""

from __future__ import annotations

import math
from typing import Iterable

from nodecraft.engine.drx_engine import (
    ASPECT_RATIO_PRESETS,
    COLOR_SLICE_ORDER,
    FILM_GRAIN_ENUM_BY_ID,
    FILM_GRAIN_ID_BY_ENUM,
    FILM_LOOK_CORE_ID_BY_ENUM,
    OFX_PLUGIN_CST,
    OFX_PLUGIN_FILM_GRAIN,
    OFX_PLUGIN_FILM_LOOK,
    OFX_PLUGIN_GLOW,
    OFX_PLUGIN_HALATION,
    OFX_PLUGIN_TRANSFORM,
    OFX_PLUGIN_VIGNETTE,
    PARAM_COLOR_SLICE_SAT,
    PARAM_CONTRAST,
    PARAM_HIGHLIGHTS,
    PARAM_OFFSET_B,
    PARAM_OFFSET_G,
    PARAM_OFFSET_R,
    PARAM_PIVOT,
    PARAM_POWER_B,
    PARAM_POWER_G,
    PARAM_POWER_R,
    PARAM_RGB_MIXER_MODE,
    PARAM_SATURATION,
    PARAM_SHADOWS,
    PARAM_SLOPE_B,
    PARAM_SLOPE_G,
    PARAM_SLOPE_R,
    PARAM_TEMP,
    PARAM_TINT,
    ColorSliceBandValues,
    NodeSpec,
    compute_aspect_crop,
    make_cst_spec,
    make_film_grain_spec,
    make_film_look_spec,
    make_glow_spec,
    make_halation_spec,
    make_ratio_spec,
    make_vignette_spec,
    read_node_params,
)
from nodecraft.engine.presets import (
    find_camera_profile_by_enums,
    find_output_profile_by_enums,
    get_camera_profile,
    get_output_profile,
)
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

DWG_COLORSPACE = "DWG_COLORSPACE"
DWG_GAMMA = "DAV_INTER_OETF_GAMMA"


def build_base_spec(base: BaseState, enabled: bool = True) -> NodeSpec:
    """Build native `BASE` node spec with explicit CDL + WB fields."""
    b = base.clamped()
    gain = b.slope_gain()
    return NodeSpec(
        label="BASE",
        enabled=enabled,
        float_params={
            PARAM_SATURATION: b.saturation,
            PARAM_OFFSET_R: 0.0,
            PARAM_OFFSET_G: 0.0,
            PARAM_OFFSET_B: 0.0,
            PARAM_SLOPE_R: gain,
            PARAM_SLOPE_G: gain,
            PARAM_SLOPE_B: gain,
            PARAM_POWER_R: 1.0,
            PARAM_POWER_G: 1.0,
            PARAM_POWER_B: 1.0,
            PARAM_TEMP: b.temp,
            PARAM_TINT: b.tint,
        },
    )


def build_tone_spec(tone: ToneState, enabled: bool = True) -> NodeSpec:
    """Build native `TONE` node spec with Contrast, Pivot, Highlights, Shadows."""
    t = tone.clamped()
    return NodeSpec(
        label="TONE",
        enabled=enabled,
        float_params={
            PARAM_PIVOT: t.pivot,
            PARAM_CONTRAST: t.contrast,
            PARAM_HIGHLIGHTS: t.highlights,
            PARAM_SHADOWS: t.shadows,
        },
    )


def build_color_slice_spec(color_slice: ColorSliceState) -> NodeSpec:
    """Build native `COLOR` node spec using verified Resolve Color Slice 7-band payload."""
    cs = color_slice.clamped()
    return NodeSpec(
        label="COLOR",
        enabled=cs.enabled,
        slice_params={PARAM_COLOR_SLICE_SAT: cs.band_values_tuple()},
        color_slice_active=True,
    )


def build_skin_spec(skin: SkinState) -> NodeSpec:
    """Build native `SKIN` protection node using verified Color Slice Skin band."""
    sk = skin.clamped()
    bands = tuple(
        sk.to_band_values() if name == "Skin" else ColorSliceBandValues()
        for name in COLOR_SLICE_ORDER
    )
    return NodeSpec(
        label="SKIN",
        enabled=sk.enabled,
        slice_params={PARAM_COLOR_SLICE_SAT: bands},
        color_slice_active=True,
    )


def build_bw_spec(enabled: bool = True) -> NodeSpec:
    """Build native `BW` node spec using RGB Mixer Monochrome (`mode = 4`)."""
    return NodeSpec(
        label="BW",
        enabled=enabled,
        int_params={PARAM_RGB_MIXER_MODE: 4},
    )


def plan_node_specs(
    state: GradeState,
    *,
    include_neutral_backbone: bool = False,
    preserve_disabled_labels: Iterable[str] = (),
) -> list[NodeSpec]:
    """Plan the minimal ordered list of native Resolve NodeSpecs for `state`.

    - Skips `CST IN` automatically when `input_profile == "rec709"`.
    - Creates `BASE` and `TONE` whenever active, or as part of the DWG backbone
      when a LOG camera input or `include_neutral_backbone=True` is active.
    - Creates optional adaptive modules (`COLOR`, `BW`, `HALATION`, `GLOW`,
      `GRAIN`, `VIGNETTE`) only when enabled, or if their label is listed in
      `preserve_disabled_labels` (so toggled-off nodes stay instant-toggleable).
    """
    s = state.clamped()
    keep_off = set(preserve_disabled_labels)
    specs: list[NodeSpec] = []

    cam = get_camera_profile(s.color_management.input_profile)
    out_prof = get_output_profile(s.color_management.output_profile)
    dwg_backbone = include_neutral_backbone or (not cam.skips_cst_in)

    # 1. CST IN (only for non-Rec.709 LOG inputs)
    if not cam.skips_cst_in and cam.input_color_space and cam.input_gamma:
        specs.append(
            make_cst_spec(
                label="CST IN",
                input_cs=cam.input_color_space,
                input_gamma=cam.input_gamma,
                output_cs=DWG_COLORSPACE,
                output_gamma=DWG_GAMMA,
                fwd_ootf=cam.do_fwd_ootf,
                inv_ootf=cam.do_inv_ootf,
                enabled=True,
            )
        )

    # 2. BASE
    if dwg_backbone or s.base.is_active() or "BASE" in keep_off:
        specs.append(build_base_spec(s.base, enabled=True))

    # 3. TONE
    if dwg_backbone or s.tone.is_active() or "TONE" in keep_off:
        specs.append(build_tone_spec(s.tone, enabled=True))

    # 4. COLOR (Color Slice 7-band Hue/Sat/Density)
    if s.color_slice.enabled or "COLOR" in keep_off:
        specs.append(build_color_slice_spec(s.color_slice))

    # 4b. SKIN (Dedicated native Color Slice Skin-band protection)
    if s.skin.enabled or "SKIN" in keep_off:
        specs.append(build_skin_spec(s.skin))

    # 5. BW (RGB Mixer Monochrome)
    if s.bw.enabled or "BW" in keep_off:
        specs.append(build_bw_spec(enabled=s.bw.enabled))

    # 5b. LOOK (Film Look Creator: Bleach Bypass, Faded Blacks, Highlight Roll-Off, Analog Motion)
    if s.look.enabled or "LOOK" in keep_off:
        lk = s.look
        specs.append(
            make_film_look_spec(
                enabled=lk.enabled,
                core_look=lk.core_look,
                look_blend=lk.look_blend,
                bleach_bypass=lk.bleach_bypass,
                faded_blacks=lk.faded_blacks,
                highlight_rolloff=lk.highlight_rolloff,
                subtractive_sat=lk.subtractive_sat,
                split_amount=lk.split_amount,
                split_angle=lk.split_angle,
                split_pivot=lk.split_pivot,
                gate_weave=lk.gate_weave,
                flicker=lk.flicker,
            )
        )

    # 6. HALATION (mid-pipeline, pre-CST OUT)
    if s.film.halation.enabled or "HALATION" in keep_off:
        h = s.film.halation
        specs.append(
            make_halation_spec(
                enabled=h.enabled,
                strength=h.strength,
                spread=h.spread,
                threshold=h.threshold,
            )
        )

    # 7. GLOW (mid-pipeline, pre-CST OUT)
    if s.film.glow.enabled or "GLOW" in keep_off:
        g = s.film.glow
        specs.append(
            make_glow_spec(
                enabled=g.enabled,
                threshold=g.threshold,
                spread=g.spread,
                gain=g.gain,
                opacity=g.opacity,
            )
        )

    # 8. CST OUT (DWG -> Rec.709)
    if s.color_management.output_cst_enabled:
        specs.append(
            make_cst_spec(
                label="CST OUT",
                input_cs=DWG_COLORSPACE,
                input_gamma=DWG_GAMMA,
                output_cs=out_prof.output_color_space,
                output_gamma=out_prof.output_gamma,
                fwd_ootf=out_prof.do_fwd_ootf,
                inv_ootf=out_prof.do_inv_ootf,
                enabled=True,
            )
        )

    # 9. GRAIN (post-CST OUT)
    if s.film.grain.enabled or "GRAIN" in keep_off:
        gr = s.film.grain
        preset_enum = FILM_GRAIN_ENUM_BY_ID.get(gr.stock_preset, "GRAIN_PRE_CUSTOM")
        if gr.stock_preset == "custom":
            specs.append(
                make_film_grain_spec(
                    enabled=gr.enabled,
                    preset=preset_enum,
                    strength=gr.strength,
                    size=gr.size,
                    texture=gr.texture,
                )
            )
        else:
            specs.append(
                make_film_grain_spec(
                    enabled=gr.enabled,
                    preset=preset_enum,
                )
            )

    # 10. VIGNETTE (post-CST OUT)
    if s.film.vignette.enabled or "VIGNETTE" in keep_off:
        v = s.film.vignette
        specs.append(
            make_vignette_spec(
                enabled=v.enabled,
                size=v.size,
                softness=v.softness,
                transparency=v.transparency,
            )
        )

    # 11. RATIO (post-VIGNETTE native Transform aspect matte)
    if s.ratio.enabled or "RATIO" in keep_off:
        rt = s.ratio
        specs.append(
            make_ratio_spec(
                enabled=rt.enabled,
                aspect=rt.aspect,
                edge_softness=rt.edge_softness,
            )
        )

    return specs


def _as_float(val: object, default: float) -> float:
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return float(val)
    return default


def state_from_drx(drx_xml: str) -> GradeState:
    """Hydrate a `GradeState` from Nodecraft-managed nodes present in `.drx` XML."""
    nodes = read_node_params(drx_xml)
    by_label = {n["label"]: n for n in nodes if n.get("label")}

    cm = ColorManagementState()
    cst_in = by_label.get("CST IN")
    if cst_in and cst_in.get("ofx_plugin_id") == OFX_PLUGIN_CST:
        op = cst_in.get("ofx_params") or {}
        cm.input_profile = find_camera_profile_by_enums(
            str(op.get("inputColorSpace") or ""),
            str(op.get("inputGamma") or ""),
        )
    cst_out = by_label.get("CST OUT")
    if cst_out and cst_out.get("ofx_plugin_id") == OFX_PLUGIN_CST and cst_out.get("enabled", True):
        op = cst_out.get("ofx_params") or {}
        cm.output_cst_enabled = True
        cm.output_profile = find_output_profile_by_enums(
            str(op.get("outputColorSpace") or ""),
            str(op.get("outputGamma") or ""),
        )

    base = BaseState()
    n_base = by_label.get("BASE")
    if n_base:
        fp = n_base.get("float_params") or {}
        if PARAM_SLOPE_R in fp and fp[PARAM_SLOPE_R] > 0.0:
            base.exposure_ev = round(math.log2(fp[PARAM_SLOPE_R]), 3)
        if PARAM_SATURATION in fp:
            base.saturation = fp[PARAM_SATURATION]
        if PARAM_TEMP in fp:
            base.temp = fp[PARAM_TEMP]
        if PARAM_TINT in fp:
            base.tint = fp[PARAM_TINT]

    tone = ToneState()
    n_tone = by_label.get("TONE")
    if n_tone:
        fp = n_tone.get("float_params") or {}
        tone.contrast = fp.get(PARAM_CONTRAST, 1.0)
        tone.pivot = fp.get(PARAM_PIVOT, DEFAULT_PIVOT)
        tone.highlights = fp.get(PARAM_HIGHLIGHTS, 0.0)
        tone.shadows = fp.get(PARAM_SHADOWS, 0.0)

    color_slice = ColorSliceState()
    n_color = by_label.get("COLOR")
    if n_color:
        color_slice.enabled = bool(n_color.get("enabled", True))
        raw_bands = n_color.get("color_slice_bands")
        if isinstance(raw_bands, list) and len(raw_bands) == len(COLOR_SLICE_ORDER):
            color_slice.bands = {
                name: ColorSliceBandState(
                    hue=float(raw_bands[idx].get("hue", 0.0)),
                    sat=float(raw_bands[idx].get("sat", 1.0)),
                    density=float(raw_bands[idx].get("density", 0.0)),
                    center=float(raw_bands[idx].get("center", 0.0)),
                )
                for idx, name in enumerate(COLOR_SLICE_ORDER)
            }

    skin = SkinState()
    n_skin = by_label.get("SKIN")
    if n_skin:
        skin.enabled = bool(n_skin.get("enabled", True))
        raw_skin_bands = n_skin.get("color_slice_bands")
        skin_idx = COLOR_SLICE_ORDER.index("Skin")
        if isinstance(raw_skin_bands, list) and len(raw_skin_bands) > skin_idx:
            sb = raw_skin_bands[skin_idx]
            skin.hue = float(sb.get("hue", 0.0))
            skin.sat = float(sb.get("sat", 1.0))
            skin.density = float(sb.get("density", 0.0))

    bw = BwState()
    n_bw = by_label.get("BW")
    if n_bw:
        ip = n_bw.get("int_params") or {}
        if ip.get(PARAM_RGB_MIXER_MODE) == 4:
            bw.enabled = bool(n_bw.get("enabled", True))

    look = LookState()
    n_look = by_label.get("LOOK")
    if n_look and n_look.get("ofx_plugin_id") == OFX_PLUGIN_FILM_LOOK:
        op = n_look.get("ofx_params") or {}
        l_blend = _as_float(op.get("filmLookBlend"), 0.0)
        raw_core = str(op.get("filmLookCore") or "")
        core_id = FILM_LOOK_CORE_ID_BY_ENUM.get(raw_core, "cinematic") if l_blend > 1e-4 else "clean"
        split_on = int(op.get("splitIsEnable") or 0) != 0
        weave_on = int(op.get("gateWeaveIsEnable") or 0) != 0
        flicker_on = int(op.get("flickerIsEnable") or 0) != 0
        look = LookState(
            enabled=bool(n_look.get("enabled", True)),
            core_look=core_id,
            look_blend=l_blend,
            bleach_bypass=_as_float(op.get("colorBleachBypass"), 0.0),
            faded_blacks=_as_float(op.get("colorFade"), 0.0),
            highlight_rolloff=_as_float(op.get("colorHighlights"), 0.0),
            subtractive_sat=_as_float(op.get("colorPostSat"), 1.0),
            split_amount=_as_float(op.get("splitAmount"), 0.0) if split_on else 0.0,
            split_angle=_as_float(op.get("splitAngle"), 20.0),
            split_pivot=_as_float(op.get("splitPivot"), 0.30),
            gate_weave=_as_float(op.get("gateWeaveAmount"), 0.0) if weave_on else 0.0,
            flicker=_as_float(op.get("flickerAmount"), 0.0) if flicker_on else 0.0,
        )

    halation = HalationState()
    n_hal = by_label.get("HALATION")
    if n_hal and n_hal.get("ofx_plugin_id") == OFX_PLUGIN_HALATION:
        op = n_hal.get("ofx_params") or {}
        halation = HalationState(
            enabled=bool(n_hal.get("enabled", True)),
            strength=_as_float(op.get("dyeReflStrength"), halation.strength),
            spread=_as_float(op.get("dyeReflspread"), halation.spread),
            threshold=_as_float(op.get("isolationSharp"), halation.threshold),
        )

    glow = GlowState()
    n_glow = by_label.get("GLOW")
    if n_glow and n_glow.get("ofx_plugin_id") == OFX_PLUGIN_GLOW:
        op = n_glow.get("ofx_params") or {}
        glow = GlowState(
            enabled=bool(n_glow.get("enabled", True)),
            gain=_as_float(op.get("brightness"), glow.gain),
            spread=_as_float(op.get("spread"), glow.spread),
            threshold=_as_float(op.get("threshold"), glow.threshold),
            opacity=_as_float(op.get("opacity"), glow.opacity),
        )

    grain = GrainState()
    n_grain = by_label.get("GRAIN")
    if n_grain and n_grain.get("ofx_plugin_id") == OFX_PLUGIN_FILM_GRAIN:
        op = n_grain.get("ofx_params") or {}
        raw_pre = str(op.get("filmGrainPresets") or "GRAIN_PRE_CUSTOM")
        stock_id = FILM_GRAIN_ID_BY_ENUM.get(raw_pre, "custom")
        grain = GrainState(
            enabled=bool(n_grain.get("enabled", True)),
            stock_preset=stock_id,
            strength=_as_float(op.get("GrainStrength"), grain.strength),
            size=_as_float(op.get("GrainSize"), grain.size),
            texture=_as_float(op.get("Textureness"), grain.texture),
        )

    vignette = VignetteState()
    n_vig = by_label.get("VIGNETTE")
    if n_vig and n_vig.get("ofx_plugin_id") == OFX_PLUGIN_VIGNETTE:
        op = n_vig.get("ofx_params") or {}
        trans = _as_float(op.get("transparency"), 1.0 - vignette.opacity)
        vignette = VignetteState(
            enabled=bool(n_vig.get("enabled", True)),
            size=_as_float(op.get("size"), vignette.size),
            softness=_as_float(op.get("softness"), vignette.softness),
            opacity=1.0 - trans,
        )

    ratio = RatioState()
    n_ratio = by_label.get("RATIO")
    if n_ratio and n_ratio.get("ofx_plugin_id") == OFX_PLUGIN_TRANSFORM:
        op = n_ratio.get("ofx_params") or {}
        ct = _as_float(op.get("cropT"), 0.0)
        cl = _as_float(op.get("cropL"), 0.0)
        best_aspect = "2.39"
        best_err = 999.0
        for aid, _lbl, target_r in ASPECT_RATIO_PRESETS:
            et, _eb, el, _er = compute_aspect_crop(target_r)
            err = abs(ct - et) + abs(cl - el)
            if err < best_err:
                best_err = err
                best_aspect = aid
        ratio = RatioState(
            enabled=bool(n_ratio.get("enabled", True)),
            aspect=best_aspect,
            edge_softness=_as_float(op.get("edgeSoftness"), 0.0),
        )

    return GradeState(
        color_management=cm,
        base=base,
        tone=tone,
        color_slice=color_slice,
        skin=skin,
        bw=bw,
        look=look,
        film=FilmFxState(halation=halation, glow=glow, grain=grain, vignette=vignette),
        ratio=ratio,
    ).clamped()

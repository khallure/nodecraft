"""General DAG `.drx` compiler, deep Corrector encoder, and 2D auto-layout engine.

Compiles declarative non-serial DaVinci Resolve Color Page node graphs (Parallel
Mixer, Layer Mixer + composite modes, Key Mixer, RGB Splitter/Combiner, RGB and
Key/Alpha pipes, Primary & Log Wheels, Custom YRGB & HSL/Luma cubic Bezier
curves, Qualifiers, Matte Finesse, Key I/O, RGB Mixer Monochrome, Color Slice,
and native ResolveFX) into valid DaVinci Resolve Studio 20.3.2+ `.drx` documents.

Every Protobuf field, node type, parameter ID, tool group, and wire invariant in
this module is empirically verified against DaVinci Resolve Studio 20.3.2.9 and
documented in `lab/SCHEMA_MAP.md` Section 10.

Strictly 100% native DaVinci Resolve Color Page nodes — zero DCTL, zero LUTs.
"""

from __future__ import annotations

import math
import struct
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Sequence

from nodecraft.engine.drx_engine import (
    COLOR_SLICE_ORDER,
    MANAGED_DAG_PREFIX,
    MANAGED_LABELS,
    META_COLOR_SLICE_ACTIVE,
    META_LAYER_COMPOSITE_MODE,
    META_NODE_ENABLED,
    META_OFX_FLAG_A,
    META_OFX_FLAG_B,
    META_OFX_INSTANCE_ID,
    META_OFX_PARAMS,
    META_OFX_PLUGIN_ID,
    NODE_DEFAULT_ORDER_BYTES,
    NODE_DEFAULT_X,
    NODE_DEFAULT_Y,
    NODE_TYPE_COMBINER,
    NODE_TYPE_CORRECTOR,
    NODE_TYPE_KEY_MIXER,
    NODE_TYPE_LAYER_MIXER,
    NODE_TYPE_PARALLEL_MIXER,
    NODE_TYPE_SPLITTER,
    OFX_MAGIC_VER,
    PARAM_COLOR_SLICE_CENTER,
    PARAM_COLOR_SLICE_SAT,
    PARAM_CONTRAST,
    PARAM_HIGHLIGHTS,
    PARAM_PIVOT,
    PARAM_RGB_MIXER_MODE,
    PARAM_SATURATION,
    PARAM_SHADOWS,
    PARAM_TEMP,
    PARAM_TINT,
    ColorSliceBandValues,
    NodeSpec,
    RawField,
    _bytes_field,
    _encode_scalar_param_entry,
    _encode_slice_center_entry,
    _encode_slice_param_entry,
    _f32_field,
    _f64_field,
    _get_first,
    _get_str,
    _get_varint,
    _msg_field,
    _set_or_replace,
    _str_field,
    _update_existing_raw_node,
    _varint_field,
    decode_clip_body,
    is_managed_label,
    parse_fields,
    replace_clip_body,
    serialize_fields,
)

# ---------------------------------------------------------------------------
# Verified DaVinci Resolve 20.3.2.9 Graph & Deep Corrector Schema Constants
# ---------------------------------------------------------------------------

VALID_NODE_TYPES: frozenset[int] = frozenset(
    {
        NODE_TYPE_CORRECTOR,
        NODE_TYPE_PARALLEL_MIXER,
        NODE_TYPE_LAYER_MIXER,
        NODE_TYPE_KEY_MIXER,
        NODE_TYPE_COMBINER,
        NODE_TYPE_SPLITTER,
    }
)

PIPE_RGB = 64
PIPE_KEY = 16
VALID_PIPE_TYPES: frozenset[int] = frozenset({PIPE_RGB, PIPE_KEY})

LAYER_COMPOSITE_MODES: dict[str, int | None] = {
    "Normal": None,
    "Multiply": 8,
    "Screen": 10,
    "Overlay": 12,
    "Softlight": 16,
    "Saturation": 30,
}
_LAYER_MODE_CANONICAL: dict[str, str] = {name.lower(): name for name in LAYER_COMPOSITE_MODES}
LAYER_COMPOSITE_MODE_BY_ID: dict[int, str] = {
    val: name for name, val in LAYER_COMPOSITE_MODES.items() if val is not None
}

# Tool group container IDs (`Node.f9.f1.f1`)
TOOL_GROUP_PRIMARY = 1
TOOL_GROUP_QUALIFIER = 2
TOOL_GROUP_KEY = 9
VALID_TOOL_GROUPS: frozenset[int] = frozenset(
    {TOOL_GROUP_PRIMARY, TOOL_GROUP_QUALIFIER, TOOL_GROUP_KEY}
)

# Primary Wheels (`group = 1`, f32)
PARAM_LIFT_R = 100663320          # neutral 0.0
PARAM_LIFT_G = 100663321          # neutral 0.0
PARAM_LIFT_B = 100663322          # neutral 0.0
PARAM_LIFT_Y = 100663323          # neutral 0.0
PARAM_GAIN_R = 100663325          # neutral 1.0
PARAM_GAIN_G = 100663326          # neutral 1.0
PARAM_GAIN_B = 100663327          # neutral 1.0
PARAM_GAIN_Y = 100663328          # neutral 1.0
PARAM_GAMMA_R = 100663330         # neutral 0.0
PARAM_GAMMA_G = 100663331         # neutral 0.0
PARAM_GAMMA_B = 100663332         # neutral 0.0
PARAM_GAMMA_Y = 100663333         # neutral 0.0
PARAM_PRIMARY_OFFSET_R = 100663421  # neutral 0.0
PARAM_PRIMARY_OFFSET_G = 100663422  # neutral 0.0
PARAM_PRIMARY_OFFSET_B = 100663423  # neutral 0.0

# Log Wheels & Ranges (`group = 1`, f32)
PARAM_LOG_SHADOW_R = 2248147138   # neutral 0.0
PARAM_LOG_SHADOW_G = 2248147139   # neutral 0.0
PARAM_LOG_SHADOW_B = 2248147140   # neutral 0.0
PARAM_LOG_MID_R = 2248147141      # neutral 0.0
PARAM_LOG_MID_G = 2248147142      # neutral 0.0
PARAM_LOG_MID_B = 2248147143      # neutral 0.0
PARAM_LOG_HIGH_R = 2248147144     # neutral 0.0
PARAM_LOG_HIGH_G = 2248147145     # neutral 0.0
PARAM_LOG_HIGH_B = 2248147146     # neutral 0.0
PARAM_LOG_LOW_RANGE = 2248147147
PARAM_LOG_HIGH_RANGE = 2248147148

# Custom YRGB Curves (`group = 1`, [0..1023] + (-1024, -1024) pre-sentinel)
PARAM_CURVE_R = 2248148230
PARAM_CURVE_G = 2248148231
PARAM_CURVE_B = 2248148232
PARAM_CURVE_Y = 2248148233
PARAM_CURVE_GANG = 2248147131     # varint: 1=gang, 2=ungang
PARAM_CURVE_FLAG_R = 2248147133   # varint: 2
PARAM_CURVE_FLAG_G = 2248147134   # varint: 2
PARAM_CURVE_FLAG_B = 2248147135   # varint: 2
CUSTOM_CURVE_PARAM_IDS: frozenset[int] = frozenset(
    {PARAM_CURVE_R, PARAM_CURVE_G, PARAM_CURVE_B, PARAM_CURVE_Y}
)

# HSL / Luma Curves (`group = 1`, normalized [0..1])
PARAM_HUE_VS_HUE = 2248147968
PARAM_HUE_VS_SAT = 2248147969
PARAM_HUE_VS_LUM = 2248147970
PARAM_LUM_VS_SAT = 2248147971     # screen-inverted Y: y<0.5 boosts sat, y>0.5 reduces sat
PARAM_SAT_VS_SAT = 2248147972
PARAM_FLAG_HUE_VS_HUE = 2248147127       # varint: 2
PARAM_FLAG_HUE_VS_SAT = 2248147128       # varint: 2
PARAM_FLAG_HUE_VS_LUM = 2248147129       # varint: 2
PARAM_FLAG_HUE_VS_LUM_B = 2248147224     # varint: 2
PARAM_FLAG_LUM_VS_SAT = 2248147130       # varint: 4
PARAM_FLAG_SAT_VS_SAT = 2248147203       # varint: 4
PARAM_FLAG_HSL_CURVES_ACTIVE = 2248147151  # varint: 2
HSL_CURVE_PARAM_IDS: frozenset[int] = frozenset(
    {
        PARAM_HUE_VS_HUE,
        PARAM_HUE_VS_SAT,
        PARAM_HUE_VS_LUM,
        PARAM_LUM_VS_SAT,
        PARAM_SAT_VS_SAT,
    }
)
PERIODIC_HUE_CURVE_IDS: frozenset[int] = frozenset(
    {PARAM_HUE_VS_HUE, PARAM_HUE_VS_SAT, PARAM_HUE_VS_LUM}
)
ALL_SPLINE_PARAM_IDS: frozenset[int] = CUSTOM_CURVE_PARAM_IDS | HSL_CURVE_PARAM_IDS

# Matte Finesse (`group = 1`, f32)
PARAM_MATTE_BLUR_RADIUS = 2248147025

# RGB Mixer Monochrome (`group = 1`)
PARAM_RGB_MIXER_PRESERVE_LUM = 2248147132  # varint: 0 = Preserve Luminance OFF
PARAM_RGB_MIXER_WEIGHT_R = 2248147120      # f32
PARAM_RGB_MIXER_WEIGHT_G = 2248147121      # f32
PARAM_RGB_MIXER_WEIGHT_B = 2248147122      # f32

# Qualifiers (`group = 2`)
PARAM_QUAL_MODE = 2284847105        # varint: 0=HSL, 4=Luma
PARAM_QUAL_HUE_CENTER = 137363471   # f32
PARAM_QUAL_HUE_SOFT = 137363473     # f32
PARAM_QUAL_HUE_WIDTH = 137363493    # f32
PARAM_QUAL_SAT_HIGH = 137363474     # f32
PARAM_QUAL_SAT_LOW = 137363475      # f32
PARAM_QUAL_LUM_HIGH = 137363478     # f32
PARAM_QUAL_LUM_LOW = 137363479      # f32
PARAM_QUAL_LUM_LOW_SOFT = 137363481 # f32
PARAM_QUAL_LUM_FLAG = 137363567     # varint: 4
QUALIFIER_PARAM_IDS: frozenset[int] = frozenset(
    {
        PARAM_QUAL_MODE,
        PARAM_QUAL_HUE_CENTER,
        PARAM_QUAL_HUE_SOFT,
        PARAM_QUAL_HUE_WIDTH,
        PARAM_QUAL_SAT_HIGH,
        PARAM_QUAL_SAT_LOW,
        PARAM_QUAL_LUM_HIGH,
        PARAM_QUAL_LUM_LOW,
        PARAM_QUAL_LUM_LOW_SOFT,
        PARAM_QUAL_LUM_FLAG,
    }
)

# Key I/O (`group = 9`)
PARAM_KEY_INPUT_INVERT = 204472347    # varint: 0=OFF (Inside), 1 or omitted=ON (Outside)
PARAM_KEY_INPUT_TOGGLE_B = 204472348  # varint
PARAM_KEY_OUTPUT_GAIN = 204472349     # f32: 0.0..1.0
KEY_GROUP_PARAM_IDS: frozenset[int] = frozenset(
    {
        PARAM_KEY_INPUT_INVERT,
        PARAM_KEY_INPUT_TOGGLE_B,
        PARAM_KEY_OUTPUT_GAIN,
    }
)

# Empirically verified Resolve 20.3.2.9 Node Graph canvas spacing defaults
MIN_SPACING_X = 260
MIN_SPACING_Y = 220
DAG_SPACING_X = 280
DAG_SPACING_Y = 230
MIN_CANVAS_X = 80
MIN_CANVAS_Y = 80

CUSTOM_CURVE_SENTINEL = (-1024.0, -1024.0)


class DagValidationError(ValueError):
    """Raised when a declarative DAG or compiled `.drx` violates Resolve invariants."""


# ---------------------------------------------------------------------------
# Declarative Graph Data Models
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class NativeTrim:
    """An ASC CDL adjustment applied through Resolve after importing the graph."""

    slope: tuple[float, float, float]
    offset: tuple[float, float, float]
    power: float
    saturation: float

    def parameters(self, index: int) -> dict[str, str]:
        def vector(values: tuple[float, ...]) -> str:
            return " ".join(str(round(v, 6)) for v in values)

        return {
            "NodeIndex": str(index),
            "Slope": vector(self.slope),
            "Offset": vector(self.offset),
            "Power": vector((self.power,) * 3),
            "Saturation": str(round(self.saturation, 6)),
        }


@dataclass(frozen=True)
class DagNode:
    """Declarative native DaVinci Resolve node for general DAG compilation."""

    key: str
    label: str = ""
    node_type: int = NODE_TYPE_CORRECTOR
    enabled: bool = True
    managed: bool = True
    float_params: dict[int, float] = field(default_factory=dict)
    int_params: dict[int, int] = field(default_factory=dict)
    spline_params: dict[int, list[tuple[float, float]]] = field(default_factory=dict)
    slice_params: dict[int, tuple[ColorSliceBandValues | float, ...]] = field(
        default_factory=dict
    )
    color_slice_active: bool = False
    ofx_plugin_id: str | None = None
    ofx_params: list[tuple[str, str | int | float]] = field(default_factory=list)
    ofx_flags: tuple[int, int] = (0, 0)
    composite_mode: str = "Normal"
    key_input_invert: bool | None = None
    x: int | None = None
    y: int | None = None
    lane_hint: int | None = None
    grid_cell: tuple[int, int] | None = None
    live_trim: NativeTrim | None = None

    @classmethod
    def from_node_spec(
        cls,
        key: str,
        spec: NodeSpec,
        *,
        managed: bool = True,
        lane_hint: int | None = None,
    ) -> DagNode:
        """Promote a classic v1.0-v1.2 `NodeSpec` (including ResolveFX) into a `DagNode`."""
        return cls(
            key=key,
            label=spec.label,
            node_type=NODE_TYPE_CORRECTOR,
            enabled=spec.enabled,
            managed=managed,
            float_params=dict(spec.float_params),
            int_params=dict(spec.int_params),
            slice_params=dict(spec.slice_params),
            color_slice_active=spec.color_slice_active,
            ofx_plugin_id=spec.ofx_plugin_id,
            ofx_params=list(spec.ofx_params),
            ofx_flags=spec.ofx_flags,
            lane_hint=lane_hint,
        )


@dataclass(frozen=True)
class DagEdge:
    """Directed RGB (`64`) or Key/Alpha (`16`) connection between two DAG nodes."""

    src: str
    dst: str
    src_port: int | None = None
    dst_port: int | None = None
    src_pipe: int = PIPE_RGB
    dst_pipe: int = PIPE_RGB


@dataclass(frozen=True)
class DagSpec:
    """Complete declarative native Resolve DAG specification."""

    nodes: tuple[DagNode, ...]
    edges: tuple[DagEdge, ...] = ()
    input_targets: tuple[str, ...] = ()
    output_source: str | None = None


@dataclass(frozen=True)
class CompiledDag:
    """Graph import plus optional label-addressed trims for ResolveBridge.apply_dag."""

    drx_xml: str
    positions: dict[str, tuple[int, int]]
    node_ids: dict[str, int]
    resolved_labels: dict[str, str]
    user_nodes_preserved: int
    user_node_labels: tuple[str, ...]
    total_nodes: int
    edges_count: int
    rev: int
    live_trims: dict[str, NativeTrim] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Ergonomic Node & Edge Builders
# ---------------------------------------------------------------------------


def make_parallel_mixer_node(
    key: str,
    label: str = "PAR MIX",
    *,
    enabled: bool = True,
    managed: bool = True,
    lane_hint: int | None = None,
) -> DagNode:
    """Create a native DaVinci Resolve Parallel Mixer (`68`) node."""
    return DagNode(
        key=key,
        label=label,
        node_type=NODE_TYPE_PARALLEL_MIXER,
        enabled=enabled,
        managed=managed,
        lane_hint=lane_hint,
    )


def make_layer_mixer_node(
    key: str,
    label: str = "LAYER MIX",
    *,
    composite_mode: str = "Normal",
    enabled: bool = True,
    managed: bool = True,
    lane_hint: int | None = None,
) -> DagNode:
    """Create a native DaVinci Resolve Layer Mixer (`90`) node with composite mode."""
    canonical = normalize_composite_mode(composite_mode)
    return DagNode(
        key=key,
        label=label,
        node_type=NODE_TYPE_LAYER_MIXER,
        enabled=enabled,
        managed=managed,
        composite_mode=canonical,
        lane_hint=lane_hint,
    )


def make_key_mixer_node(
    key: str,
    label: str = "KEY MIX",
    *,
    enabled: bool = True,
    managed: bool = True,
    lane_hint: int | None = None,
) -> DagNode:
    """Create a native DaVinci Resolve Key Mixer (`91`) node."""
    return DagNode(
        key=key,
        label=label,
        node_type=NODE_TYPE_KEY_MIXER,
        enabled=enabled,
        managed=managed,
        lane_hint=lane_hint,
    )


def make_rgb_splitter_node(
    key: str,
    label: str = "SPLITTER",
    *,
    enabled: bool = True,
    managed: bool = True,
    lane_hint: int | None = None,
) -> DagNode:
    """Create a native DaVinci Resolve RGB Splitter (`117`) node."""
    return DagNode(
        key=key,
        label=label,
        node_type=NODE_TYPE_SPLITTER,
        enabled=enabled,
        managed=managed,
        lane_hint=lane_hint,
    )


def make_rgb_combiner_node(
    key: str,
    label: str = "COMBINER",
    *,
    enabled: bool = True,
    managed: bool = True,
    lane_hint: int | None = None,
) -> DagNode:
    """Create a native DaVinci Resolve RGB Combiner (`116`) node."""
    return DagNode(
        key=key,
        label=label,
        node_type=NODE_TYPE_COMBINER,
        enabled=enabled,
        managed=managed,
        lane_hint=lane_hint,
    )


def rgb_edge(
    src: str,
    dst: str,
    *,
    src_port: int | None = None,
    dst_port: int | None = None,
) -> DagEdge:
    """Create a green RGB (`64`) edge between two nodes."""
    return DagEdge(
        src=src,
        dst=dst,
        src_port=src_port,
        dst_port=dst_port,
        src_pipe=PIPE_RGB,
        dst_pipe=PIPE_RGB,
    )


def key_edge(
    src: str,
    dst: str,
    *,
    src_port: int | None = 1,
    dst_port: int | None = 1,
) -> DagEdge:
    """Create a blue Key/Alpha (`16`) edge between two nodes.

    Defaults (`src_port=1, dst_port=1`) match Corrector Key Out -> Corrector Key In.
    Pass `dst_port=None/0, 1, 2...` when connecting into a Key Mixer (`91`), and
    `src_port=None` when connecting out of a Key Mixer (`91`).
    """
    return DagEdge(
        src=src,
        dst=dst,
        src_port=src_port,
        dst_port=dst_port,
        src_pipe=PIPE_KEY,
        dst_pipe=PIPE_KEY,
    )


# ---------------------------------------------------------------------------
# Spline, Curve & Parameter Helpers
# ---------------------------------------------------------------------------


def normalize_composite_mode(mode: str) -> str:
    """Validate and return canonical Layer Mixer composite mode name."""
    key = str(mode or "Normal").strip().lower()
    if key not in _LAYER_MODE_CANONICAL:
        valid = ", ".join(LAYER_COMPOSITE_MODES.keys())
        raise ValueError(f"Unsupported Layer Mixer composite mode {mode!r}. Valid: {valid}")
    return _LAYER_MODE_CANONICAL[key]


def param_group_for_id(param_id: int) -> int:
    """Route a verified Resolve Corrector parameter ID to its tool group (`1`, `2`, `9`)."""
    if param_id in KEY_GROUP_PARAM_IDS:
        return TOOL_GROUP_KEY
    if param_id in QUALIFIER_PARAM_IDS:
        return TOOL_GROUP_QUALIFIER
    return TOOL_GROUP_PRIMARY


def resolve_managed_label(
    label: str,
    key: str,
    *,
    managed: bool = True,
    auto_prefix_managed: bool = True,
) -> str:
    """Resolve final Resolve node label, auto-prefixing custom managed DAG nodes with `NC:`."""
    clean = str(label or "").strip()
    if not managed or not auto_prefix_managed:
        return clean
    if not clean:
        return f"{MANAGED_DAG_PREFIX}{key.upper()}"
    if clean in MANAGED_LABELS or clean.startswith(MANAGED_DAG_PREFIX):
        return clean
    return f"{MANAGED_DAG_PREFIX}{clean}"


def build_cubic_bezier_spline(
    anchors: Sequence[tuple[float, float]],
    *,
    prepend_sentinel: bool = False,
) -> list[tuple[float, float]]:
    """Expand anchor `(x, y)` knots into Resolve's `3*segments + 1` cubic Bezier points.

    Uses monotonic-safe piecewise slopes (zero tangent at local extrema, average
    secant otherwise). When `prepend_sentinel=True` (Custom YRGB curves), prepends
    `(-1024.0, -1024.0)` for `3*segments + 2` total wire points.
    """
    if len(anchors) < 2:
        raise ValueError("Cubic Bezier spline requires at least 2 anchors.")

    pts_in: list[tuple[float, float]] = []
    for x_raw, y_raw in anchors:
        xf, yf = float(x_raw), float(y_raw)
        if not (math.isfinite(xf) and math.isfinite(yf)):
            raise ValueError(f"Spline anchor contains non-finite value: {(x_raw, y_raw)}")
        pts_in.append((xf, yf))

    for i in range(len(pts_in) - 1):
        if pts_in[i + 1][0] <= pts_in[i][0]:
            raise ValueError(f"Spline anchors must have strictly increasing x: {pts_in}")

    secants = [
        (pts_in[i + 1][1] - pts_in[i][1]) / (pts_in[i + 1][0] - pts_in[i][0])
        for i in range(len(pts_in) - 1)
    ]
    slopes: list[float] = [secants[0]]
    for i in range(1, len(pts_in) - 1):
        if secants[i - 1] * secants[i] <= 0.0:
            slopes.append(0.0)
        else:
            slopes.append(0.5 * (secants[i - 1] + secants[i]))
    slopes.append(secants[-1])

    out: list[tuple[float, float]] = []
    if prepend_sentinel:
        out.append(CUSTOM_CURVE_SENTINEL)
    out.append(pts_in[0])

    for i in range(len(pts_in) - 1):
        x0, y0 = pts_in[i]
        x1, y1 = pts_in[i + 1]
        dx = x1 - x0
        out.append((x0 + dx / 3.0, y0 + slopes[i] * dx / 3.0))
        out.append((x1 - dx / 3.0, y1 - slopes[i + 1] * dx / 3.0))
        out.append((x1, y1))
    return out


def build_custom_yrgb_curve(
    anchors: Sequence[tuple[float, float]],
) -> list[tuple[float, float]]:
    """Build a Resolve Custom YRGB curve (`[0..1023]` + `(-1024, -1024)` pre-sentinel)."""
    clamped = [
        (max(0.0, min(1023.0, float(x))), max(0.0, min(1023.0, float(y))))
        for x, y in anchors
    ]
    return build_cubic_bezier_spline(clamped, prepend_sentinel=True)


def tile_periodic_hue_anchors(
    anchors: Sequence[tuple[float, float]],
    *,
    period: float = 1.0,
) -> list[tuple[float, float]]:
    """Tile `[0, 1]` hue anchors periodically across `[-period, 2*period]` for seamless wrap.

    If anchors already span outside `[0, period]` (caller pre-tiled), validates
    strictly increasing `x` and returns them verbatim.
    """
    if len(anchors) < 2:
        raise ValueError("Periodic hue curve requires at least 2 anchors.")
    if period <= 0.0 or not math.isfinite(period):
        raise ValueError(f"Period must be positive and finite, got {period}")

    raw = [(float(x), float(y)) for x, y in anchors]
    if min(x for x, _ in raw) < 0.0 or max(x for x, _ in raw) > period:
        for i in range(len(raw) - 1):
            if raw[i + 1][0] <= raw[i][0]:
                raise ValueError(f"Pre-tiled hue anchors must have strictly increasing x: {raw}")
        return raw

    base = sorted(raw, key=lambda pt: pt[0])
    # Drop wrap-duplicate endpoint if both x=0 and x=period are present
    if len(base) >= 2 and abs((base[-1][0] - base[0][0]) - period) < 1e-6:
        base = base[:-1]
    if len(base) < 2:
        raise ValueError("Periodic hue curve requires at least 2 distinct anchors within one period.")

    tiled: list[tuple[float, float]] = []
    for shift in (-period, 0.0, period):
        for x, y in base:
            tiled.append((x + shift, y))
    return tiled


def build_periodic_hue_curve(
    anchors: Sequence[tuple[float, float]],
    *,
    period: float = 1.0,
) -> list[tuple[float, float]]:
    """Build a periodically wrapped `Hue vs *` cubic Bezier spline (`3*k + 1` points)."""
    tiled = tile_periodic_hue_anchors(anchors, period=period)
    return build_cubic_bezier_spline(tiled, prepend_sentinel=False)


def lum_vs_sat_delta_to_wire_y(sat_delta: float) -> float:
    """Convert intuitive saturation delta (`+` boost, `-` reduce) to Resolve `Lum vs Sat` wire Y.

    Empirically verified on Resolve 20.3.2.9:
    - `sat_delta =  0.00` -> `wire_y = 0.50` (neutral)
    - `sat_delta = +0.30` -> `wire_y = 0.20` (BOOSTS saturation)
    - `sat_delta = -0.30` -> `wire_y = 0.80` (REDUCES saturation)
    """
    val = float(sat_delta)
    if not math.isfinite(val):
        raise ValueError(f"Non-finite saturation delta: {sat_delta}")
    return max(0.0, min(1.0, 0.5 - val))


def wire_y_to_lum_vs_sat_delta(wire_y: float) -> float:
    """Inverse of `lum_vs_sat_delta_to_wire_y`: returns `+` for boost, `-` for reduce."""
    val = float(wire_y)
    if not math.isfinite(val):
        raise ValueError(f"Non-finite wire Y: {wire_y}")
    return 0.5 - val


def build_lum_vs_sat_curve(
    luma_sat_deltas: Sequence[tuple[float, float]],
) -> list[tuple[float, float]]:
    """Build a `Lum vs Sat` (`2248147971`) spline from intuitive `(luma, sat_delta)` knots.

    Positive `sat_delta` boosts saturation (`wire_y < 0.5`); negative reduces (`wire_y > 0.5`).
    """
    wire_anchors = [
        (max(0.0, min(1.0, float(luma))), lum_vs_sat_delta_to_wire_y(delta))
        for luma, delta in luma_sat_deltas
    ]
    return build_cubic_bezier_spline(wire_anchors, prepend_sentinel=False)


def _auto_curve_activation_flags(
    spline_params: dict[int, list[tuple[float, float]]],
    explicit_int_params: dict[int, int],
) -> dict[int, int]:
    """Derive required Resolve curve activation flags without overriding explicit caller flags."""
    derived: dict[int, int] = {}

    if any(pid in CUSTOM_CURVE_PARAM_IDS for pid in spline_params):
        derived.setdefault(PARAM_CURVE_GANG, 2)
        derived.setdefault(PARAM_CURVE_FLAG_R, 2)
        derived.setdefault(PARAM_CURVE_FLAG_G, 2)
        derived.setdefault(PARAM_CURVE_FLAG_B, 2)

    if PARAM_HUE_VS_HUE in spline_params:
        derived.setdefault(PARAM_FLAG_HUE_VS_HUE, 2)
        derived.setdefault(PARAM_FLAG_HSL_CURVES_ACTIVE, 2)
    if PARAM_HUE_VS_SAT in spline_params:
        derived.setdefault(PARAM_FLAG_HUE_VS_SAT, 2)
        derived.setdefault(PARAM_FLAG_HSL_CURVES_ACTIVE, 2)
    if PARAM_HUE_VS_LUM in spline_params:
        derived.setdefault(PARAM_FLAG_HUE_VS_LUM, 2)
        derived.setdefault(PARAM_FLAG_HUE_VS_LUM_B, 2)
        derived.setdefault(PARAM_FLAG_HSL_CURVES_ACTIVE, 2)
    if PARAM_LUM_VS_SAT in spline_params:
        derived.setdefault(PARAM_FLAG_LUM_VS_SAT, 4)
        derived.setdefault(PARAM_FLAG_HSL_CURVES_ACTIVE, 2)
    if PARAM_SAT_VS_SAT in spline_params:
        derived.setdefault(PARAM_FLAG_SAT_VS_SAT, 4)
        derived.setdefault(PARAM_FLAG_HSL_CURVES_ACTIVE, 2)

    return {k: v for k, v in derived.items() if k not in explicit_int_params}


def _validate_spline_points(param_id: int, points: Sequence[tuple[float, float]]) -> None:
    if not points:
        raise DagValidationError(f"Spline param {param_id} cannot be empty.")
    for x, y in points:
        if not (math.isfinite(float(x)) and math.isfinite(float(y))):
            raise DagValidationError(f"Spline param {param_id} contains non-finite point {(x, y)}.")

    if param_id in CUSTOM_CURVE_PARAM_IDS:
        x0, y0 = float(points[0][0]), float(points[0][1])
        if abs(x0 - CUSTOM_CURVE_SENTINEL[0]) > 1e-4 or abs(y0 - CUSTOM_CURVE_SENTINEL[1]) > 1e-4:
            raise DagValidationError(
                f"Custom YRGB curve {param_id} must start with (-1024.0, -1024.0) sentinel; got {points[0]}."
            )
        eff = len(points) - 1
    else:
        eff = len(points)

    if eff < 4 or eff % 3 != 1:
        raise DagValidationError(
            f"Spline param {param_id} violates Resolve 3*k + 1 cubic Bezier invariant (eff={eff})."
        )


def _encode_spline_param_entry(
    param_id: int,
    points: Sequence[tuple[float, float]],
) -> RawField:
    _validate_spline_points(param_id, points)
    pt_msgs: list[RawField] = []
    for x, y in points:
        xf, yf = float(x), float(y)
        coords: list[RawField] = []
        if abs(xf) > 1e-7:
            coords.append(_f32_field(1, xf))
        if abs(yf) > 1e-7:
            coords.append(_f32_field(2, yf))
        pt_msgs.append(_bytes_field(1, serialize_fields(coords)))
    return _msg_field(3, [_varint_field(1, param_id), _msg_field(2, [_msg_field(8, pt_msgs)])])


# ---------------------------------------------------------------------------
# DAG Structural Validation & Deterministic 2D Auto-Layout
# ---------------------------------------------------------------------------


def _validate_and_resolve_dag(
    dag: DagSpec,
) -> tuple[dict[str, DagNode], dict[str, int], list[str], tuple[str, ...], str]:
    """Validate DAG topology, node/edge constraints, acyclicity, and I/O terminals."""
    if not dag.nodes:
        raise DagValidationError("Cannot compile a 0-node DAG.")

    node_map: dict[str, DagNode] = {}
    decl_index: dict[str, int] = {}
    for idx, node in enumerate(dag.nodes):
        if not node.key or not isinstance(node.key, str):
            raise DagValidationError(f"DagNode at index {idx} has an invalid key: {node.key!r}")
        if node.key in node_map:
            raise DagValidationError(f"Duplicate DagNode key: {node.key!r}")
        if node.node_type not in VALID_NODE_TYPES:
            raise DagValidationError(
                f"DagNode {node.key!r} has unsupported node_type={node.node_type}; "
                f"expected one of {sorted(VALID_NODE_TYPES)}."
            )
        if node.node_type != NODE_TYPE_CORRECTOR:
            if (
                node.float_params
                or node.int_params
                or node.spline_params
                or node.slice_params
                or node.color_slice_active
                or node.ofx_plugin_id is not None
                or node.ofx_params
                or node.key_input_invert is not None
            ):
                raise DagValidationError(
                    f"Non-Corrector node {node.key!r} (type={node.node_type}) cannot carry "
                    "Corrector parameters or ResolveFX metadata."
                )
        if node.node_type == NODE_TYPE_LAYER_MIXER:
            normalize_composite_mode(node.composite_mode)
        elif str(node.composite_mode or "Normal").strip().lower() != "normal":
            raise DagValidationError(
                f"Only Layer Mixer (90) nodes support composite_mode; got {node.composite_mode!r} "
                f"on {node.key!r} (type={node.node_type})."
            )

        # Check disjoint parameter IDs across float/int/spline/slice dicts
        all_pid_sets = (
            set(node.float_params.keys()),
            set(node.int_params.keys()),
            set(node.spline_params.keys()),
            set(node.slice_params.keys()),
        )
        seen_pids: set[int] = set()
        for pset in all_pid_sets:
            overlap = seen_pids & pset
            if overlap:
                raise DagValidationError(
                    f"DagNode {node.key!r} specifies duplicate param IDs across buckets: {sorted(overlap)}"
                )
            seen_pids |= pset

        for pid, fval in node.float_params.items():
            if not math.isfinite(float(fval)):
                raise DagValidationError(
                    f"DagNode {node.key!r} param {pid} has non-finite float value: {fval}"
                )

        for pid, pts in node.spline_params.items():
            _validate_spline_points(pid, pts)

        node_map[node.key] = node
        decl_index[node.key] = idx

    in_degree: dict[str, int] = {k: 0 for k in node_map}
    adj: dict[str, list[str]] = {k: [] for k in node_map}
    rgb_out_count: dict[str, int] = {k: 0 for k in node_map}
    any_out_count: dict[str, int] = {k: 0 for k in node_map}

    for e in dag.edges:
        if e.src not in node_map:
            raise DagValidationError(f"Edge references unknown source node: {e.src!r}")
        if e.dst not in node_map:
            raise DagValidationError(f"Edge references unknown destination node: {e.dst!r}")
        if e.src == e.dst:
            raise DagValidationError(f"Self-loop edge detected on node {e.src!r}")
        if e.src_pipe not in VALID_PIPE_TYPES or e.dst_pipe not in VALID_PIPE_TYPES:
            raise DagValidationError(
                f"Invalid pipe type on edge {e.src!r}->{e.dst!r}: "
                f"src_pipe={e.src_pipe}, dst_pipe={e.dst_pipe}"
            )
        if e.src_port is not None and e.src_port < 0:
            raise DagValidationError(f"Negative src_port on edge {e.src!r}->{e.dst!r}: {e.src_port}")
        if e.dst_port is not None and e.dst_port < 0:
            raise DagValidationError(f"Negative dst_port on edge {e.src!r}->{e.dst!r}: {e.dst_port}")

        adj[e.src].append(e.dst)
        in_degree[e.dst] += 1
        any_out_count[e.src] += 1
        if e.src_pipe == PIPE_RGB:
            rgb_out_count[e.src] += 1

    # Deterministic Kahn topological sort (preserves declaration order on ties)
    ready: list[str] = [k for k in node_map if in_degree[k] == 0]
    queue: deque[str] = deque(ready)
    topo: list[str] = []
    deg = dict(in_degree)
    while queue:
        u = queue.popleft()
        topo.append(u)
        newly_ready: list[str] = []
        for v in adj[u]:
            deg[v] -= 1
            if deg[v] == 0:
                newly_ready.append(v)
        newly_ready.sort(key=lambda k: decl_index[k])
        queue.extend(newly_ready)

    if len(topo) != len(node_map):
        remaining = sorted(set(node_map.keys()) - set(topo))
        raise DagValidationError(f"Cycle detected in DAG involving nodes: {remaining}")

    # Resolve input_targets
    if dag.input_targets:
        seen_in: set[str] = set()
        resolved_inputs: list[str] = []
        for k in dag.input_targets:
            if k not in node_map:
                raise DagValidationError(f"input_targets references unknown node: {k!r}")
            if k not in seen_in:
                resolved_inputs.append(k)
                seen_in.add(k)
        input_targets = tuple(resolved_inputs)
    else:
        roots = tuple(k for k in node_map if in_degree[k] == 0)
        if not roots:
            raise DagValidationError("Unable to infer DAG input_targets (no zero-in-degree node).")
        input_targets = roots

    # Resolve output_source
    if dag.output_source is not None:
        if dag.output_source not in node_map:
            raise DagValidationError(
                f"output_source references unknown node: {dag.output_source!r}"
            )
        output_source = dag.output_source
    else:
        sinks = [k for k in node_map if any_out_count[k] == 0]
        if len(sinks) == 1:
            output_source = sinks[0]
        else:
            rgb_sinks = [
                k for k in node_map if rgb_out_count[k] == 0 and node_map[k].node_type != NODE_TYPE_KEY_MIXER
            ]
            if len(rgb_sinks) == 1:
                output_source = rgb_sinks[0]
            else:
                raise DagValidationError(
                    f"Ambiguous DAG output sink (candidates={sinks}); set DagSpec.output_source explicitly."
                )

    return node_map, decl_index, topo, input_targets, output_source


def compute_dag_layout(
    dag: DagSpec,
    *,
    origin_x: int = NODE_DEFAULT_X,
    target_center_y: int = NODE_DEFAULT_Y,
    spacing_x: int = DAG_SPACING_X,
    spacing_y: int = DAG_SPACING_Y,
) -> dict[str, tuple[int, int]]:
    """Compute a deterministic, non-overlapping 2D canvas layout for a DAG.

    Guarantees:
    - Left-to-right topological ordering unless a complete compact grid is supplied.
    - Minimum horizontal spacing `dx >= max(260, spacing_x)` between columns.
    - Minimum vertical spacing `dy >= max(220, spacing_y)` within any column.
    - Strictly positive integer coordinates (`x >= 80, y >= 80`) safe for unsigned varints.
    - Mixer/Splitter port-aware row sorting to minimize wire crossings.
    - Bypass-line avoidance for single-node columns so straight pipes do not hide behind nodes.
    """
    node_map, decl_index, topo, _in_targets, _out_src = _validate_and_resolve_dag(dag)

    dx = max(MIN_SPACING_X, int(spacing_x))
    dy = max(MIN_SPACING_Y, int(spacing_y))
    start_x = max(MIN_CANVAS_X, int(origin_x))

    # Cells are relative to the free space after the last manual node.
    if any(node.grid_cell is not None for node in dag.nodes):
        start_y = max(MIN_CANVAS_Y, int(target_center_y))
        grid: dict[str, tuple[int, int]] = {}
        for node in dag.nodes:
            cell = node.grid_cell
            if cell is None or any(not isinstance(v, int) or v < 0 for v in cell):
                raise DagValidationError("A compact grid requires nonnegative cells for every node.")
            col, row = cell
            grid[node.key] = (start_x + col * dx, start_y + row * dy)
        _assert_positions_non_overlapping(grid, min_dx=dx, min_dy=dy)
        return grid

    preds: dict[str, list[DagEdge]] = {k: [] for k in node_map}
    succs: dict[str, list[DagEdge]] = {k: [] for k in node_map}
    for e in dag.edges:
        preds[e.dst].append(e)
        succs[e.src].append(e)

    # 1. Longest-path topological column assignment
    col: dict[str, int] = {k: 0 for k in node_map}
    for u in topo:
        for e in succs[u]:
            if col[e.dst] < col[u] + 1:
                col[e.dst] = col[u] + 1

    max_col = max(col.values())
    columns: list[list[str]] = [[] for _ in range(max_col + 1)]
    for k in node_map:
        columns[col[k]].append(k)

    # 2. Port-aware barycenter ordering per column
    row_rank: dict[str, float] = {}
    for c, keys in enumerate(columns):
        def _sort_key(k: str) -> tuple[int, int, float, int, int, int]:
            node = node_map[k]
            has_hint = 0 if node.lane_hint is not None else 1
            hint_val = node.lane_hint if node.lane_hint is not None else 0

            # Predecessor barycenter from earlier columns
            p_edges = preds[k]
            if p_edges:
                bary = sum(row_rank[e.src] for e in p_edges) / len(p_edges)
                in_port_min = min(int(e.src_port or 0) for e in p_edges)
            else:
                bary = float(decl_index[k])
                in_port_min = 0

            # Outgoing port hint (e.g. branches feeding Parallel/Layer/Key/Combiner ports 0, 1, 2)
            s_edges = succs[k]
            if s_edges:
                # Key-only side branches naturally sit below RGB branches
                rgb_targets = [e for e in s_edges if e.src_pipe == PIPE_RGB]
                if rgb_targets:
                    out_pipe_group = 0
                    out_port_min = min(int(e.dst_port or 0) for e in rgb_targets)
                else:
                    out_pipe_group = 1
                    out_port_min = min(int(e.dst_port or 0) for e in s_edges)
            else:
                out_pipe_group = 0
                out_port_min = 0

            return (has_hint, hint_val, bary, out_pipe_group, out_port_min * 10 + in_port_min, decl_index[k])

        keys.sort(key=_sort_key)
        count = len(keys)
        for i, k in enumerate(keys):
            row_rank[k] = i - (count - 1) / 2.0

    # 3. Assign initial centered (x, y) coordinates with safe >= MIN_CANVAS_Y floor
    min_rel_y = min(row_rank[k] * dy for k in node_map)
    base_center_y = int(round(max(float(target_center_y), float(MIN_CANVAS_Y) - min_rel_y)))

    positions: dict[str, tuple[int, int]] = {}
    for c, keys in enumerate(columns):
        px = start_x + c * dx
        for k in keys:
            py = int(round(base_center_y + row_rank[k] * dy))
            positions[k] = (px, py)

    # 4. Pass 2: Nudge single-node Corrector columns off RGB bypass edges (port-aware, zero wire crossing)
    for c, keys in enumerate(columns):
        if len(keys) != 1:
            continue
        k = keys[0]
        if node_map[k].node_type != NODE_TYPE_CORRECTOR:
            continue
        kx, ky = positions[k]
        crosses = False
        for e in dag.edges:
            if e.src_pipe != PIPE_RGB:
                continue
            cu, cw = col[e.src], col[e.dst]
            if cu < c < cw:
                y_u = positions[e.src][1]
                y_w = positions[e.dst][1]
                t = (c - cu) / float(cw - cu)
                y_line = y_u + (y_w - y_u) * t
                if abs(y_line - ky) < dy * 0.45:
                    crosses = True
                    break
        if not crosses:
            continue

        # Respect downstream mixer port pin order (port >= 1 sits below port 0)
        out_ports = [int(e.dst_port or 0) for e in succs[k] if e.src_pipe == PIPE_RGB]
        prefer_down = any(p >= 1 for p in out_ports)
        pred_ys = [positions[e.src][1] for e in preds[k]]
        off_axis = [py for py in pred_ys if abs(py - ky) >= dy * 0.5]
        if prefer_down:
            target_y = max([ky + dy] + [py for py in off_axis if py > ky])
        elif off_axis:
            target_y = int(round(sum(off_axis) / len(off_axis)))
            if abs(target_y - ky) < dy:
                direction = 1 if target_y >= ky else -1
                target_y = ky + direction * dy
        else:
            target_y = ky + dy
        if target_y < MIN_CANVAS_Y:
            target_y = ky + dy
        positions[k] = (kx, target_y)

    return positions


# ---------------------------------------------------------------------------
# Node & Metadata Serialization Helpers
# ---------------------------------------------------------------------------


def _build_corrector_f9(
    node: DagNode,
    *,
    has_incoming_key_pipe: bool,
) -> bytes:
    """Encode a Corrector (`44`) node's `Node.f9` across tool groups `1`, `2`, and `9`."""
    effective_ints = dict(node.int_params)
    effective_ints.update(_auto_curve_activation_flags(node.spline_params, effective_ints))

    # Explicit Key Input Invert (`204472347`) safety:
    # Resolve treats omitted 204472347 as 1 (Outside/Inverted), so default explicitly to 0 (Inside)
    # whenever a Corrector node receives a blue Key pipe unless overridden by caller.
    if node.key_input_invert is not None:
        effective_ints[PARAM_KEY_INPUT_INVERT] = 1 if node.key_input_invert else 0
    elif has_incoming_key_pipe and PARAM_KEY_INPUT_INVERT not in effective_ints:
        effective_ints[PARAM_KEY_INPUT_INVERT] = 0

    grouped: dict[int, list[tuple[int, RawField]]] = {}

    for pid, fval in node.float_params.items():
        grouped.setdefault(param_group_for_id(pid), []).append(
            (pid, _encode_scalar_param_entry(pid, float(fval)))
        )
    for pid, ival in effective_ints.items():
        grouped.setdefault(param_group_for_id(pid), []).append(
            (pid, _encode_scalar_param_entry(pid, int(ival)))
        )
    for pid, pts in node.spline_params.items():
        grouped.setdefault(param_group_for_id(pid), []).append(
            (pid, _encode_spline_param_entry(pid, pts))
        )
    for pid, svals in node.slice_params.items():
        grouped.setdefault(param_group_for_id(pid), []).append(
            (pid, _encode_slice_param_entry(pid, svals))
        )
        if pid == PARAM_COLOR_SLICE_SAT:
            centers = tuple(
                float(item.center) if isinstance(item, ColorSliceBandValues) else 0.0
                for item in svals
            )
            if any(abs(c) > 1e-6 for c in centers):
                grouped.setdefault(TOOL_GROUP_PRIMARY, []).append(
                    (PARAM_COLOR_SLICE_CENTER, _encode_slice_center_entry(centers))
                )

    f9_children: list[RawField] = []
    for gid in sorted(grouped.keys()):
        entries = sorted(grouped[gid], key=lambda item: item[0])
        # Invariant #5: EVERY tool-group f6.f2 container MUST begin with f1 = 1.
        f2_children = [_varint_field(1, 1), *(entry for _, entry in entries)]
        f6_msg = _msg_field(6, [_msg_field(2, f2_children)])
        f9_children.append(
            _msg_field(1, [_varint_field(1, gid), _varint_field(3, 1), f6_msg])
        )

    f9_children.append(_bytes_field(2, NODE_DEFAULT_ORDER_BYTES))
    return serialize_fields(f9_children)


def _build_node_f10(node: DagNode, node_id: int) -> list[RawField]:
    """Build sorted `Node.f10` repeated `f1` metadata entries (Invariant #4)."""
    enabled_val = 2 if node.enabled else 0
    meta_by_id: dict[int, RawField] = {
        META_NODE_ENABLED: _msg_field(
            1,
            [
                _varint_field(1, META_NODE_ENABLED),
                _msg_field(2, [_varint_field(2, enabled_val)]),
            ],
        )
    }

    if node.node_type == NODE_TYPE_LAYER_MIXER:
        canonical = normalize_composite_mode(node.composite_mode)
        mode_val = LAYER_COMPOSITE_MODES[canonical]
        if mode_val is not None:
            meta_by_id[META_LAYER_COMPOSITE_MODE] = _msg_field(
                1,
                [
                    _varint_field(1, META_LAYER_COMPOSITE_MODE),
                    _msg_field(2, [_varint_field(2, mode_val)]),
                ],
            )

    if node.node_type == NODE_TYPE_CORRECTOR:
        if node.color_slice_active or node.slice_params:
            meta_by_id[META_COLOR_SLICE_ACTIVE] = _msg_field(
                1,
                [
                    _varint_field(1, META_COLOR_SLICE_ACTIVE),
                    _msg_field(2, [_varint_field(4, 1)]),
                ],
            )
        if node.ofx_plugin_id is not None:
            instance_uid = f"OfxImageEffectContextFilter_{uuid.uuid4()}_{node_id}"
            meta_by_id[META_OFX_PLUGIN_ID] = _msg_field(
                1,
                [
                    _varint_field(1, META_OFX_PLUGIN_ID),
                    _msg_field(2, [_str_field(5, node.ofx_plugin_id)]),
                ],
            )
            meta_by_id[META_OFX_INSTANCE_ID] = _msg_field(
                1,
                [
                    _varint_field(1, META_OFX_INSTANCE_ID),
                    _msg_field(2, [_str_field(5, instance_uid)]),
                ],
            )
            meta_by_id[META_OFX_FLAG_A] = _msg_field(
                1,
                [
                    _varint_field(1, META_OFX_FLAG_A),
                    _msg_field(2, [_varint_field(4, int(node.ofx_flags[0]))]),
                ],
            )
            bag_children: list[RawField] = [
                _varint_field(1, OFX_MAGIC_VER),
                _str_field(2, node.ofx_plugin_id),
                _str_field(3, "OfxImageEffectContextFilter"),
                _varint_field(4, 1),
            ]
            for pname, pval in sorted(node.ofx_params, key=lambda kv: kv[0]):
                if isinstance(pval, bool):
                    pv_msg = [_varint_field(3, int(pval))]
                elif isinstance(pval, int):
                    pv_msg = [_varint_field(3, pval)]
                elif isinstance(pval, float):
                    pv_msg = [_f64_field(2, pval)]
                else:
                    pv_msg = [_str_field(5, str(pval))]
                bag_children.append(
                    _msg_field(5, [_str_field(1, pname), _msg_field(2, pv_msg)])
                )
            meta_by_id[META_OFX_PARAMS] = _msg_field(
                1,
                [
                    _varint_field(1, META_OFX_PARAMS),
                    _msg_field(2, [_msg_field(21, bag_children)]),
                ],
            )
            meta_by_id[META_OFX_FLAG_B] = _msg_field(
                1,
                [
                    _varint_field(1, META_OFX_FLAG_B),
                    _msg_field(2, [_varint_field(4, int(node.ofx_flags[1]))]),
                ],
            )

    return [meta_by_id[mid] for mid in sorted(meta_by_id.keys())]


def _make_dag_edge_field(
    src_id: int,
    dst_id: int,
    edge_id: int,
    *,
    src_port: int | None = None,
    dst_port: int | None = None,
    src_pipe: int = PIPE_RGB,
    dst_pipe: int = PIPE_RGB,
) -> RawField:
    ef: list[RawField] = [_varint_field(1, src_id)]
    if src_port is not None and src_port != 0:
        ef.append(_varint_field(2, int(src_port)))
    ef.append(_varint_field(3, dst_id))
    if dst_port is not None and dst_port != 0:
        ef.append(_varint_field(4, int(dst_port)))
    ef.extend(
        [
            _varint_field(5, int(src_pipe)),
            _varint_field(6, int(dst_pipe)),
            _varint_field(7, int(edge_id)),
        ]
    )
    return _msg_field(8, ef)


def _scan_source_drx(
    source_drx_xml: str,
) -> tuple[
    list[RawField],
    list[RawField],
    list[tuple[int, str, int, int, bytes]],
    list[tuple[int, int, RawField]],
    list[int],
    int,
    int,
]:
    """Parse source `.drx` top fields, graph template fields, nodes, edges, IO heads, max_id, old_rev."""
    top_fields = parse_fields(decode_clip_body(source_drx_xml))
    graph_field = _get_first(top_fields, 1)
    if graph_field is None or not isinstance(graph_field.value, bytes):
        raise DagValidationError("Missing top-level Graph field (field 1) in source .drx.")

    graph_fields = parse_fields(graph_field.value)
    other_graph_fields: list[RawField] = []
    existing_nodes: list[tuple[int, str, int, int, bytes]] = []
    existing_edges: list[tuple[int, int, RawField]] = []
    existing_in_targets: list[int] = []
    max_id = 0
    old_rev = 0

    for gf in graph_fields:
        if gf.field_no == 7 and gf.wire_type == 2 and isinstance(gf.value, bytes):
            nf = parse_fields(gf.value)
            nid = _get_varint(nf, 1, 0)
            nx = _get_varint(nf, 4, NODE_DEFAULT_X)
            ny = _get_varint(nf, 5, NODE_DEFAULT_Y)
            label = _get_str(nf, 6, "")
            nrev = _get_varint(nf, 12, 0)
            max_id = max(max_id, nid)
            old_rev = max(old_rev, nrev)
            existing_nodes.append((nid, label, nx, ny, gf.value))
        elif gf.field_no == 8 and gf.wire_type == 2 and isinstance(gf.value, bytes):
            ef = parse_fields(gf.value)
            src = _get_varint(ef, 1, 0)
            dst = _get_varint(ef, 3, 0)
            eid = _get_varint(ef, 7, 0)
            max_id = max(max_id, src, dst, eid)
            existing_edges.append((src, dst, gf))
        elif gf.field_no in (9, 10) and gf.wire_type == 2 and isinstance(gf.value, bytes):
            pf = parse_fields(gf.value)
            port_id = _get_varint(pf, 1, 0)
            max_id = max(max_id, port_id)
            for item in pf:
                if item.field_no == 3 and item.wire_type == 2 and isinstance(item.value, bytes):
                    for cf in parse_fields(item.value):
                        if cf.field_no in (1, 3, 4) and cf.wire_type == 0 and isinstance(cf.value, int):
                            max_id = max(max_id, cf.value)
                            if gf.field_no == 9 and cf.field_no == 4:
                                existing_in_targets.append(cf.value)
        elif gf.field_no in (1, 12):
            if gf.field_no == 12 and isinstance(gf.value, int):
                old_rev = max(old_rev, gf.value // 2)
        else:
            other_graph_fields.append(gf)

    if old_rev == 0:
        old_rev = 35195611125

    return (
        top_fields,
        other_graph_fields,
        existing_nodes,
        existing_edges,
        existing_in_targets,
        max_id,
        old_rev,
    )


# ---------------------------------------------------------------------------
# Public Compilation & Merge Entrypoints
# ---------------------------------------------------------------------------


def merge_dag_into_drx(
    source_drx_xml: str,
    dag: DagSpec,
    *,
    preserve_user_nodes: bool = True,
    auto_layout: bool = True,
    auto_prefix_managed: bool = True,
    spacing_x: int = DAG_SPACING_X,
    spacing_y: int = DAG_SPACING_Y,
    validate: bool = True,
) -> CompiledDag:
    """Compile a declarative `DagSpec` and merge it into `source_drx_xml`.

    When `preserve_user_nodes=True` (default):
    - Every pre-existing manual user node (label NOT in `MANAGED_LABELS` and NOT
      starting with `NC:`) and all internal user edges are preserved intact on the
      left side of the Node Graph.
    - All previous Nodecraft nodes (both classic `MANAGED_LABELS` and `NC:*` DAG
      nodes) are cleanly replaced by the new compiled DAG positioned to the right
      of the manual user subgraph (`max_user_x + spacing_x`).
    - All 6 Resolve 20.3.2.9 crash-prevention invariants are strictly enforced.
    """
    node_map, _decl_idx, _topo, input_targets, output_source = _validate_and_resolve_dag(dag)

    (
        top_fields,
        other_graph_fields,
        existing_nodes,
        existing_edges,
        existing_in_targets,
        max_id,
        old_rev,
    ) = _scan_source_drx(source_drx_xml)

    user_nodes: list[tuple[int, str, int, int, bytes]] = []
    if preserve_user_nodes:
        for item in existing_nodes:
            if not is_managed_label(item[1]):
                user_nodes.append(item)

    user_ids = {n[0] for n in user_nodes}
    preserved_user_edges = [
        ef for (src, dst, ef) in existing_edges if src in user_ids and dst in user_ids
    ]
    user_sources = {src for (src, dst, _) in existing_edges if src in user_ids and dst in user_ids}
    user_targets = {dst for (src, dst, _) in existing_edges if src in user_ids and dst in user_ids}

    user_heads: list[int] = []
    user_tail_id: int | None = None
    dx_eff = max(MIN_SPACING_X, int(spacing_x))
    dy_eff = max(MIN_SPACING_Y, int(spacing_y))
    origin_x = NODE_DEFAULT_X
    target_center_y = NODE_DEFAULT_Y

    if user_nodes:
        explicit_user_heads = [nid for nid in existing_in_targets if nid in user_ids]
        if explicit_user_heads:
            seen_uh: set[int] = set()
            for nid in explicit_user_heads:
                if nid not in seen_uh:
                    user_heads.append(nid)
                    seen_uh.add(nid)
        else:
            roots = [n for n in user_nodes if n[0] not in user_targets] or user_nodes
            roots_sorted = sorted(roots, key=lambda n: (n[2], n[3], n[0]))
            user_heads = [n[0] for n in roots_sorted]

        tails = [n for n in user_nodes if n[0] not in user_sources] or user_nodes
        tail = max(tails, key=lambda n: (n[2], n[0]))
        user_tail_id = tail[0]

        max_user_x = max(n[2] for n in user_nodes)
        origin_x = max_user_x + dx_eff
        target_center_y = tail[3]

    # Compute 2D positions
    if auto_layout:
        positions = compute_dag_layout(
            dag,
            origin_x=origin_x,
            target_center_y=target_center_y,
            spacing_x=dx_eff,
            spacing_y=dy_eff,
        )
    else:
        auto_fallback = compute_dag_layout(
            dag,
            origin_x=origin_x,
            target_center_y=target_center_y,
            spacing_x=dx_eff,
            spacing_y=dy_eff,
        )
        positions = {}
        for node in dag.nodes:
            if node.x is not None and node.y is not None:
                if node.x < 0 or node.y < 0:
                    raise DagValidationError(
                        f"Node {node.key!r} has negative coordinates ({node.x}, {node.y})."
                    )
                positions[node.key] = (int(node.x), int(node.y))
            else:
                positions[node.key] = auto_fallback[node.key]

    rev = old_rev + 1000
    next_id = max(max_id + 1, 10)

    # Strict Invariant #2 allocation: node_ids < edge_ids < in_id < out_id < conn_ids
    dag_node_ids: dict[str, int] = {}
    for node in dag.nodes:
        dag_node_ids[node.key] = next_id
        next_id += 1

    incoming_key_nodes: set[str] = {
        e.dst for e in dag.edges if e.dst_pipe == PIPE_KEY
    }

    ordinal = 1
    final_node_fields: list[RawField] = []
    for _nid, _label, _nx, _ny, raw_bytes in user_nodes:
        final_node_fields.append(_bytes_field(7, _update_existing_raw_node(raw_bytes, ordinal, rev)))
        ordinal += 1

    resolved_labels: dict[str, str] = {}
    for node in dag.nodes:
        nid = dag_node_ids[node.key]
        px, py = positions[node.key]
        final_label = resolve_managed_label(
            node.label,
            node.key,
            managed=node.managed,
            auto_prefix_managed=auto_prefix_managed,
        )
        resolved_labels[node.key] = final_label

        if node.node_type == NODE_TYPE_CORRECTOR:
            body_bytes = _build_corrector_f9(
                node,
                has_incoming_key_pipe=(node.key in incoming_key_nodes),
            )
        else:
            body_bytes = b""

        meta_entries = _build_node_f10(node, nid)
        node_children: list[RawField] = [
            _varint_field(1, nid),
            _varint_field(2, ordinal),
            _varint_field(4, px),
            _varint_field(5, py),
        ]
        if final_label:
            node_children.append(_str_field(6, final_label))
        node_children.extend(
            [
                _varint_field(7, 1),
                _varint_field(8, node.node_type),
                _bytes_field(9, body_bytes),
                _msg_field(10, meta_entries),
                _varint_field(12, rev),
            ]
        )
        final_node_fields.append(_msg_field(7, node_children))
        ordinal += 1

    # Allocate edge IDs strictly above all node IDs
    final_edge_fields: list[RawField] = []
    for raw_edge in preserved_user_edges:
        if isinstance(raw_edge.value, bytes):
            ef = _set_or_replace(parse_fields(raw_edge.value), _varint_field(7, next_id))
            next_id += 1
            final_edge_fields.append(_msg_field(8, ef))
        else:
            final_edge_fields.append(raw_edge)

    if user_tail_id is not None:
        for target_key in input_targets:
            edge_id = next_id
            next_id += 1
            final_edge_fields.append(
                _make_dag_edge_field(
                    user_tail_id,
                    dag_node_ids[target_key],
                    edge_id,
                    src_pipe=PIPE_RGB,
                    dst_pipe=PIPE_RGB,
                )
            )

    for edge in dag.edges:
        edge_id = next_id
        next_id += 1
        final_edge_fields.append(
            _make_dag_edge_field(
                dag_node_ids[edge.src],
                dag_node_ids[edge.dst],
                edge_id,
                src_port=edge.src_port,
                dst_port=edge.dst_port,
                src_pipe=edge.src_pipe,
                dst_pipe=edge.dst_pipe,
            )
        )

    # Allocate IO ports & connection IDs strictly above all edge IDs
    in_id = next_id
    next_id += 1
    out_id = next_id
    next_id += 1

    graph_in_node_ids = user_heads if user_heads else [dag_node_ids[k] for k in input_targets]
    in_links: list[RawField] = []
    for dst_nid in graph_in_node_ids:
        conn_id = next_id
        next_id += 1
        in_links.append(
            _msg_field(
                3,
                [
                    _varint_field(1, conn_id),
                    _varint_field(2, PIPE_RGB),
                    _varint_field(3, in_id),
                    _varint_field(4, dst_nid),
                ],
            )
        )
    in_field = _msg_field(9, [_varint_field(1, in_id), _varint_field(2, 80), *in_links])

    out_conn_id = next_id
    next_id += 1
    out_link = _msg_field(
        3,
        [
            _varint_field(1, out_conn_id),
            _varint_field(2, PIPE_RGB),
            _varint_field(3, out_id),
            _varint_field(4, dag_node_ids[output_source]),
        ],
    )
    out_field = _msg_field(10, [_varint_field(1, out_id), _varint_field(2, PIPE_RGB), out_link])

    selected_id = dag_node_ids[dag.nodes[0].key]
    # Invariant #3: exact Graph field sequence
    new_graph_fields: list[RawField] = (
        [_varint_field(1, selected_id)]
        + [f for f in other_graph_fields if f.field_no < 7]
        + final_node_fields
        + final_edge_fields
        + [in_field, out_field]
        + [f for f in other_graph_fields if f.field_no > 10]
        + [_varint_field(12, rev * 2)]
    )
    new_graph_bytes = serialize_fields(new_graph_fields)

    # Invariant #1: preserve top_fields[3] and sync top_fields[4] == Graph.f12 == rev * 2
    new_top_fields = _set_or_replace(top_fields, _bytes_field(1, new_graph_bytes))
    new_top_fields = _set_or_replace(new_top_fields, _varint_field(4, rev * 2))
    new_xml = replace_clip_body(source_drx_xml, serialize_fields(new_top_fields), has_correction=True)

    if validate:
        # Validate all 6 Resolve wire invariants; check spacing across DAG nodes (and all nodes if no pre-existing user layout)
        validate_compiled_drx(
            new_xml,
            source_drx_xml=source_drx_xml,
            min_dx=MIN_SPACING_X,
            min_dy=MIN_SPACING_Y,
            check_layout_spacing=(auto_layout and len(user_nodes) == 0),
        )
        if auto_layout:
            _assert_positions_non_overlapping(positions, min_dx=MIN_SPACING_X, min_dy=MIN_SPACING_Y)
            if user_nodes:
                max_ux = max(n[2] for n in user_nodes)
                for key, (px, _py) in positions.items():
                    if px - max_ux < MIN_SPACING_X:
                        raise DagValidationError(
                            f"DAG node {key!r} at x={px} is too close to manual user node max_x={max_ux}."
                        )

    trims = {}
    for node in dag.nodes:
        if node.live_trim is None:
            continue
        label = resolved_labels[node.key]
        if (not node.managed or node.node_type != NODE_TYPE_CORRECTOR
                or not is_managed_label(label) or list(resolved_labels.values()).count(label) != 1):
            raise DagValidationError("Live trims require uniquely labelled managed correctors.")
        trims[label] = node.live_trim

    return CompiledDag(
        drx_xml=new_xml,
        positions=positions,
        node_ids=dag_node_ids,
        resolved_labels=resolved_labels,
        user_nodes_preserved=len(user_nodes),
        user_node_labels=tuple(n[1] for n in user_nodes),
        total_nodes=len(final_node_fields),
        edges_count=len(final_edge_fields),
        rev=rev,
        live_trims=trims,
    )


def compile_dag_to_drx(
    baseline_drx_xml: str,
    dag: DagSpec,
    *,
    auto_layout: bool = True,
    auto_prefix_managed: bool = True,
    spacing_x: int = DAG_SPACING_X,
    spacing_y: int = DAG_SPACING_Y,
    validate: bool = True,
) -> CompiledDag:
    """Compile a standalone `DagSpec` from a baseline `.drx` template without preserving prior nodes."""
    return merge_dag_into_drx(
        baseline_drx_xml,
        dag,
        preserve_user_nodes=False,
        auto_layout=auto_layout,
        auto_prefix_managed=auto_prefix_managed,
        spacing_x=spacing_x,
        spacing_y=spacing_y,
        validate=validate,
    )


# ---------------------------------------------------------------------------
# Compiled `.drx` Inspector & Strict 6-Invariant Validator
# ---------------------------------------------------------------------------


def _assert_positions_non_overlapping(
    positions: dict[str, tuple[int, int]],
    *,
    min_dx: int = MIN_SPACING_X,
    min_dy: int = MIN_SPACING_Y,
) -> None:
    items = list(positions.items())
    for i in range(len(items)):
        k1, (x1, y1) = items[i]
        for j in range(i + 1, len(items)):
            k2, (x2, y2) = items[j]
            if abs(x1 - x2) < min_dx and abs(y1 - y2) < min_dy:
                raise DagValidationError(
                    f"Layout overlap detected between {k1!r} ({x1},{y1}) and {k2!r} ({x2},{y2}): "
                    f"|dx|={abs(x1 - x2)} < {min_dx} and |dy|={abs(y1 - y2)} < {min_dy}"
                )


def inspect_compiled_drx(drx_xml: str) -> dict[str, Any]:
    """Decode full topology, grouped parameters, splines, metadata, and IO ports from `.drx` XML."""
    pb_bytes = decode_clip_body(drx_xml)
    top_fields = parse_fields(pb_bytes)
    by_top = {f.field_no: f for f in top_fields}
    graph_field = by_top.get(1)
    if graph_field is None or not isinstance(graph_field.value, bytes):
        raise DagValidationError("Missing top-level Graph field (field 1).")

    graph_fields = parse_fields(graph_field.value)
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    in_links: list[dict[str, int]] = []
    out_links: list[dict[str, int]] = []
    in_id = 0
    out_id = 0

    for gf in graph_fields:
        if gf.field_no == 7 and gf.wire_type == 2 and isinstance(gf.value, bytes):
            nf = parse_fields(gf.value)
            groups: dict[int, dict[int, dict[str, Any]]] = {}
            f9 = _get_first(nf, 9)
            if f9 and isinstance(f9.value, bytes) and f9.value:
                for g_field in parse_fields(f9.value):
                    if g_field.field_no != 1 or not isinstance(g_field.value, bytes):
                        continue
                    gm = parse_fields(g_field.value)
                    gid = _get_varint(gm, 1, -1)
                    f6 = _get_first(gm, 6)
                    if f6 is None or not isinstance(f6.value, bytes):
                        continue
                    f2 = _get_first(parse_fields(f6.value), 2)
                    if f2 is None or not isinstance(f2.value, bytes):
                        continue
                    g_params: dict[int, dict[str, Any]] = {}
                    for entry in parse_fields(f2.value):
                        if entry.field_no != 3 or not isinstance(entry.value, bytes):
                            continue
                        ef = parse_fields(entry.value)
                        pid = _get_varint(ef, 1, -1)
                        pv = _get_first(ef, 2)
                        if pid < 0 or pv is None or not isinstance(pv.value, bytes):
                            continue
                        pvf = parse_fields(pv.value)
                        decoded_val: dict[str, Any] = {}
                        f32_f = _get_first(pvf, 1)
                        var_f = _get_first(pvf, 2)
                        spl_f = _get_first(pvf, 8)
                        ctr_f = _get_first(pvf, 12)
                        slc_f = _get_first(pvf, 24)
                        if f32_f and f32_f.wire_type == 5 and isinstance(f32_f.value, bytes):
                            decoded_val["f32"] = round(struct.unpack("<f", f32_f.value)[0], 6)
                        elif var_f and var_f.wire_type == 0 and isinstance(var_f.value, int):
                            decoded_val["varint"] = var_f.value
                        elif spl_f and spl_f.wire_type == 2 and isinstance(spl_f.value, bytes):
                            pts: list[tuple[float, float]] = []
                            for pf in parse_fields(spl_f.value):
                                if pf.field_no == 1 and isinstance(pf.value, bytes):
                                    cf = parse_fields(pf.value)
                                    xf = _get_first(cf, 1)
                                    yf = _get_first(cf, 2)
                                    xv = (
                                        round(struct.unpack("<f", xf.value)[0], 6)
                                        if (xf and xf.wire_type == 5 and isinstance(xf.value, bytes))
                                        else 0.0
                                    )
                                    yv = (
                                        round(struct.unpack("<f", yf.value)[0], 6)
                                        if (yf and yf.wire_type == 5 and isinstance(yf.value, bytes))
                                        else 0.0
                                    )
                                    pts.append((xv, yv))
                            decoded_val["spline"] = pts
                        elif ctr_f and ctr_f.wire_type == 2 and isinstance(ctr_f.value, bytes):
                            packed = _get_first(parse_fields(ctr_f.value), 1)
                            if packed and isinstance(packed.value, bytes) and len(packed.value) == 28:
                                decoded_val["centers"] = [
                                    round(v, 5) for v in struct.unpack("<7f", packed.value)
                                ]
                        elif slc_f and slc_f.wire_type == 2 and isinstance(slc_f.value, bytes):
                            decoded_val["slice_bands"] = len(parse_fields(slc_f.value))
                        g_params[pid] = decoded_val
                    groups[gid] = g_params

            metas: dict[int, dict[str, Any]] = {}
            enabled = True
            composite_mode = "Normal"
            ofx_plugin_id: str | None = None
            f10 = _get_first(nf, 10)
            if f10 and isinstance(f10.value, bytes):
                for entry in parse_fields(f10.value):
                    if entry.field_no != 1 or not isinstance(entry.value, bytes):
                        continue
                    ef = parse_fields(entry.value)
                    mid = _get_varint(ef, 1, -1)
                    mv = _get_first(ef, 2)
                    if mid < 0 or mv is None or not isinstance(mv.value, bytes):
                        continue
                    mvf = parse_fields(mv.value)
                    m_info: dict[str, Any] = {}
                    f2v = _get_first(mvf, 2)
                    f4v = _get_first(mvf, 4)
                    f5v = _get_first(mvf, 5)
                    if f2v and f2v.wire_type == 0 and isinstance(f2v.value, int):
                        m_info["varint"] = f2v.value
                        if mid == META_NODE_ENABLED:
                            enabled = f2v.value != 0
                        elif mid == META_LAYER_COMPOSITE_MODE:
                            composite_mode = LAYER_COMPOSITE_MODE_BY_ID.get(f2v.value, f"Unknown({f2v.value})")
                    if f4v and f4v.wire_type == 0 and isinstance(f4v.value, int):
                        m_info["flag"] = f4v.value
                    if f5v and f5v.wire_type == 2 and isinstance(f5v.value, bytes):
                        sval = f5v.value.decode("utf-8", errors="replace")
                        m_info["str"] = sval
                        if mid == META_OFX_PLUGIN_ID:
                            ofx_plugin_id = sval
                    metas[mid] = m_info

            nodes.append(
                {
                    "id": _get_varint(nf, 1, 0),
                    "ordinal": _get_varint(nf, 2, 0),
                    "x": _get_varint(nf, 4, 0),
                    "y": _get_varint(nf, 5, 0),
                    "label": _get_str(nf, 6, ""),
                    "f7": _get_varint(nf, 7, 0),
                    "node_type": _get_varint(nf, 8, 0),
                    "f9_len": len(f9.value) if (f9 and isinstance(f9.value, bytes)) else 0,
                    "rev": _get_varint(nf, 12, 0),
                    "enabled": enabled,
                    "composite_mode": composite_mode,
                    "ofx_plugin_id": ofx_plugin_id,
                    "groups": groups,
                    "metas": metas,
                }
            )
        elif gf.field_no == 8 and gf.wire_type == 2 and isinstance(gf.value, bytes):
            ef = parse_fields(gf.value)
            f2p = _get_first(ef, 2)
            f4p = _get_first(ef, 4)
            edges.append(
                {
                    "src": _get_varint(ef, 1, 0),
                    "src_port": f2p.value if (f2p and isinstance(f2p.value, int)) else None,
                    "dst": _get_varint(ef, 3, 0),
                    "dst_port": f4p.value if (f4p and isinstance(f4p.value, int)) else None,
                    "src_pipe": _get_varint(ef, 5, 0),
                    "dst_pipe": _get_varint(ef, 6, 0),
                    "edge_id": _get_varint(ef, 7, 0),
                }
            )
        elif gf.field_no == 9 and gf.wire_type == 2 and isinstance(gf.value, bytes):
            pf = parse_fields(gf.value)
            in_id = _get_varint(pf, 1, 0)
            for item in pf:
                if item.field_no == 3 and isinstance(item.value, bytes):
                    cf = parse_fields(item.value)
                    in_links.append(
                        {
                            "conn_id": _get_varint(cf, 1, 0),
                            "pipe": _get_varint(cf, 2, 0),
                            "port_id": _get_varint(cf, 3, 0),
                            "dst_id": _get_varint(cf, 4, 0),
                        }
                    )
        elif gf.field_no == 10 and gf.wire_type == 2 and isinstance(gf.value, bytes):
            pf = parse_fields(gf.value)
            out_id = _get_varint(pf, 1, 0)
            for item in pf:
                if item.field_no == 3 and isinstance(item.value, bytes):
                    cf = parse_fields(item.value)
                    out_links.append(
                        {
                            "conn_id": _get_varint(cf, 1, 0),
                            "pipe": _get_varint(cf, 2, 0),
                            "port_id": _get_varint(cf, 3, 0),
                            "src_id": _get_varint(cf, 4, 0),
                        }
                    )

    return {
        "top_field_nos": [f.field_no for f in top_fields],
        "graph_field_nos": [f.field_no for f in graph_fields],
        "selected_id": _get_varint(graph_fields, 1, 0),
        "graph_rev_x2": _get_varint(graph_fields, 12, 0),
        "top_rev_x2": _get_varint(top_fields, 4, 0),
        "in_id": in_id,
        "out_id": out_id,
        "in_links": in_links,
        "out_links": out_links,
        "nodes": nodes,
        "edges": edges,
    }


def validate_compiled_drx(
    drx_xml: str,
    *,
    source_drx_xml: str | None = None,
    min_dx: int = MIN_SPACING_X,
    min_dy: int = MIN_SPACING_Y,
    check_layout_spacing: bool = True,
) -> dict[str, Any]:
    """Verify all 6 Resolve 20.3.2.9 crash-prevention wire invariants on a compiled `.drx`.

    Raises `DagValidationError` on the first violation; returns `inspect_compiled_drx(drx_xml)`
    summary on success.
    """
    pb_bytes = decode_clip_body(drx_xml)
    top_fields = parse_fields(pb_bytes)
    by_top = {f.field_no: f for f in top_fields}

    # --- Invariant #1: top_fields[3] preserved verbatim when present & top.f4 == Graph.f12 == rev * 2 ---
    if 1 not in by_top or 4 not in by_top:
        raise DagValidationError(
            f"Invariant #1 failed: missing required top fields (1, 4) in {[f.field_no for f in top_fields]}"
        )
    if 3 in by_top:
        f3_top = by_top[3]
        if not isinstance(f3_top.value, bytes) or len(f3_top.value) == 0:
            raise DagValidationError(
                f"Invariant #1 failed: top_fields[3] must be non-empty bytes, got {type(f3_top.value)} len="
                f"{len(f3_top.value) if isinstance(f3_top.value, bytes) else -1}"
            )
    src_graph_f3: bytes | None = None
    if source_drx_xml is not None:
        src_top = {f.field_no: f for f in parse_fields(decode_clip_body(source_drx_xml))}
        if 3 in src_top:
            if 3 not in by_top or by_top[3].value != src_top[3].value:
                raise DagValidationError(
                    "Invariant #1 failed: top_fields[3] from source .drx was dropped or altered."
                )
        if 1 in src_top and isinstance(src_top[1].value, bytes):
            src_gf_f3 = _get_first(parse_fields(src_top[1].value), 3)
            if src_gf_f3 is not None and isinstance(src_gf_f3.value, bytes):
                src_graph_f3 = src_gf_f3.value
    top_f4 = by_top[4].value
    if not isinstance(top_f4, int) or top_f4 <= 0 or top_f4 % 2 != 0:
        raise DagValidationError(f"Invariant #1 failed: invalid top_fields[4]={top_f4!r}")

    graph_field = by_top[1]
    if not isinstance(graph_field.value, bytes):
        raise DagValidationError("Invariant #1 failed: top_fields[1] Graph is not bytes.")
    graph_fields = parse_fields(graph_field.value)

    # --- Invariant #3: exact Graph field sequence ---
    # f1 -> (f2, f3) -> f7* -> f8* -> f9 -> f10 -> f11 -> f12
    seq = [f.field_no for f in graph_fields]
    if not seq or seq[0] != 1 or seq[-1] != 12:
        raise DagValidationError(f"Invariant #3 failed: Graph must start with f1 and end with f12: {seq}")

    def _stage(fno: int) -> int:
        if fno == 1:
            return 0
        if fno < 7:
            return 1
        if fno == 7:
            return 2
        if fno == 8:
            return 3
        if fno == 9:
            return 4
        if fno == 10:
            return 5
        if fno < 12:
            return 6
        return 7

    stages = [_stage(fno) for fno in seq]
    if stages != sorted(stages):
        raise DagValidationError(f"Invariant #3 failed: out-of-order Graph field sequence: {seq}")

    gf_f2 = _get_first(graph_fields, 2)
    gf_f3 = _get_first(graph_fields, 3)
    gf_f11 = _get_first(graph_fields, 11)
    gf_f12 = _get_varint(graph_fields, 12, 0)
    if gf_f2 is None or gf_f2.value != 1:
        raise DagValidationError("Invariant #3 failed: Graph.f2 must equal 1.")
    if gf_f3 is None or not isinstance(gf_f3.value, bytes) or len(gf_f3.value) == 0:
        raise DagValidationError("Invariant #3 failed: Graph.f3 must be non-empty bytes.")
    if src_graph_f3 is not None and gf_f3.value != src_graph_f3:
        raise DagValidationError("Invariant #3 failed: Graph.f3 from source .drx was altered.")
    if gf_f11 is None or gf_f11.value != 1:
        raise DagValidationError("Invariant #3 failed: Graph.f11 must equal 1.")
    if top_f4 != gf_f12:
        raise DagValidationError(
            f"Invariant #1 failed: top_fields[4] ({top_f4}) != Graph.f12 ({gf_f12})."
        )

    # --- Invariant #2: strict monotonic IDs (node_ids < edge_ids < in_id < out_id < conn_ids) ---
    selected_id = _get_varint(graph_fields, 1, 0)
    raw_nodes = [f.value for f in graph_fields if f.field_no == 7 and isinstance(f.value, bytes)]
    raw_edges = [f.value for f in graph_fields if f.field_no == 8 and isinstance(f.value, bytes)]
    f9_in = _get_first(graph_fields, 9)
    f10_out = _get_first(graph_fields, 10)
    if not raw_nodes:
        raise DagValidationError("Invariant #2 failed: Graph contains 0 nodes.")
    if f9_in is None or not isinstance(f9_in.value, bytes):
        raise DagValidationError("Invariant #2 failed: Graph missing f9 input port.")
    if f10_out is None or not isinstance(f10_out.value, bytes):
        raise DagValidationError("Invariant #2 failed: Graph missing f10 output port.")

    node_ids: list[int] = []
    node_positions: dict[str, tuple[int, int]] = {}
    for idx, nbytes in enumerate(raw_nodes):
        nf = parse_fields(nbytes)
        nid = _get_varint(nf, 1, 0)
        ntype = _get_varint(nf, 8, 0)
        f7_flag = _get_varint(nf, 7, 0)
        nx = _get_varint(nf, 4, 0)
        ny = _get_varint(nf, 5, 0)
        nlabel = _get_str(nf, 6, "")
        node_ids.append(nid)
        node_positions[f"{nlabel or 'node'}#{nid}"] = (nx, ny)

        if f7_flag != 1:
            raise DagValidationError(f"Node {nid} ({nlabel!r}) has f7={f7_flag}, expected 1.")
        if ntype not in VALID_NODE_TYPES:
            raise DagValidationError(f"Node {nid} ({nlabel!r}) has invalid node_type={ntype}.")

        # --- Invariant #4: Node.f10 entries MUST use tag f1 sorted ascending by meta_id ---
        f10_node = _get_first(nf, 10)
        if f10_node is None or not isinstance(f10_node.value, bytes):
            raise DagValidationError(f"Invariant #4 failed: Node {nid} missing f10 metadata bag.")
        meta_ids: list[int] = []
        for mf in parse_fields(f10_node.value):
            if mf.field_no != 1 or mf.wire_type != 2 or not isinstance(mf.value, bytes):
                raise DagValidationError(
                    f"Invariant #4 failed: Node {nid} f10 contains non-f1 field {mf.field_no}."
                )
            mid = _get_varint(parse_fields(mf.value), 1, -1)
            if mid < 0:
                raise DagValidationError(f"Invariant #4 failed: Node {nid} f10 entry missing meta_id.")
            meta_ids.append(mid)
        if meta_ids != sorted(meta_ids) or len(meta_ids) != len(set(meta_ids)):
            raise DagValidationError(
                f"Invariant #4 failed: Node {nid} f10 meta_ids not strictly ascending: {meta_ids}"
            )
        if META_NODE_ENABLED not in meta_ids:
            raise DagValidationError(
                f"Invariant #4 failed: Node {nid} missing META_NODE_ENABLED in f10.f1."
            )

        # --- Invariant #5 & #6: Node.f9 tool groups & cubic Bezier splines ---
        f9_node = _get_first(nf, 9)
        if f9_node is None or not isinstance(f9_node.value, bytes):
            raise DagValidationError(f"Node {nid} missing f9 field.")
        if ntype != NODE_TYPE_CORRECTOR:
            if f9_node.value != b"":
                raise DagValidationError(
                    f"Non-Corrector node {nid} (type={ntype}) must have empty f9=b'', got {len(f9_node.value)}B."
                )
        elif f9_node.value:
            group_ids: list[int] = []
            for grp in parse_fields(f9_node.value):
                if grp.field_no != 1 or not isinstance(grp.value, bytes):
                    continue
                gm = parse_fields(grp.value)
                gid = _get_varint(gm, 1, -1)
                gf3 = _get_varint(gm, 3, -1)
                if gid not in VALID_TOOL_GROUPS:
                    raise DagValidationError(f"Invariant #5 failed: Node {nid} invalid tool group {gid}.")
                if gf3 != 1:
                    raise DagValidationError(f"Invariant #5 failed: Node {nid} group {gid} f3={gf3} != 1.")
                group_ids.append(gid)
                f6 = _get_first(gm, 6)
                if f6 is None or not isinstance(f6.value, bytes):
                    raise DagValidationError(f"Invariant #5 failed: Node {nid} group {gid} missing f6.")
                f2 = _get_first(parse_fields(f6.value), 2)
                if f2 is None or not isinstance(f2.value, bytes):
                    raise DagValidationError(f"Invariant #5 failed: Node {nid} group {gid} missing f6.f2.")
                f2_kids = parse_fields(f2.value)
                if not f2_kids or f2_kids[0].field_no != 1 or f2_kids[0].wire_type != 0 or f2_kids[0].value != 1:
                    raise DagValidationError(
                        f"Invariant #5 failed: Node {nid} group {gid} f6.f2 must start with (field=1, varint=1)."
                    )
                pids_in_group: list[int] = []
                for ent in f2_kids[1:]:
                    if ent.field_no != 3 or not isinstance(ent.value, bytes):
                        continue
                    ef = parse_fields(ent.value)
                    pid = _get_varint(ef, 1, -1)
                    pids_in_group.append(pid)
                    if pid in ALL_SPLINE_PARAM_IDS:
                        pv = _get_first(ef, 2)
                        if pv is None or not isinstance(pv.value, bytes):
                            raise DagValidationError(
                                f"Invariant #6 failed: Node {nid} spline {pid} missing value container."
                            )
                        f8_spl = _get_first(parse_fields(pv.value), 8)
                        if f8_spl is None or not isinstance(f8_spl.value, bytes):
                            raise DagValidationError(
                                f"Invariant #6 failed: Node {nid} spline {pid} missing f8 points."
                            )
                        pt_fields = [p for p in parse_fields(f8_spl.value) if p.field_no == 1 and isinstance(p.value, bytes)]
                        if pid in CUSTOM_CURVE_PARAM_IDS:
                            if not pt_fields:
                                raise DagValidationError(f"Invariant #6 failed: Custom curve {pid} has 0 points.")
                            p0 = parse_fields(pt_fields[0].value)
                            x0_f = _get_first(p0, 1)
                            y0_f = _get_first(p0, 2)
                            x0 = struct.unpack("<f", x0_f.value)[0] if (x0_f and isinstance(x0_f.value, bytes)) else 0.0
                            y0 = struct.unpack("<f", y0_f.value)[0] if (y0_f and isinstance(y0_f.value, bytes)) else 0.0
                            if abs(x0 - (-1024.0)) > 1e-4 or abs(y0 - (-1024.0)) > 1e-4:
                                raise DagValidationError(
                                    f"Invariant #6 failed: Custom curve {pid} missing (-1024,-1024) sentinel."
                                )
                            eff = len(pt_fields) - 1
                        else:
                            eff = len(pt_fields)
                        if eff < 4 or eff % 3 != 1:
                            raise DagValidationError(
                                f"Invariant #6 failed: Spline {pid} violates 3k+1 cubic Bezier rule (eff={eff})."
                            )
                if pids_in_group != sorted(pids_in_group):
                    raise DagValidationError(
                        f"Invariant #5 failed: Node {nid} group {gid} param IDs not ascending: {pids_in_group}"
                    )
            if group_ids != sorted(group_ids):
                raise DagValidationError(
                    f"Invariant #5 failed: Node {nid} tool groups not ascending: {group_ids}"
                )

    node_id_set = set(node_ids)
    if len(node_id_set) != len(node_ids):
        raise DagValidationError(f"Invariant #2 failed: duplicate node_ids: {node_ids}")
    if selected_id not in node_id_set:
        raise DagValidationError(f"Invariant #2 failed: selected_id {selected_id} not in node_ids.")

    edge_ids: list[int] = []
    for ebytes in raw_edges:
        ef = parse_fields(ebytes)
        src = _get_varint(ef, 1, 0)
        dst = _get_varint(ef, 3, 0)
        f5 = _get_varint(ef, 5, 0)
        f6 = _get_varint(ef, 6, 0)
        eid = _get_varint(ef, 7, 0)
        if src not in node_id_set or dst not in node_id_set:
            raise DagValidationError(f"Invariant #2 failed: edge {eid} references unknown node ({src}->{dst}).")
        if f5 not in VALID_PIPE_TYPES or f6 not in VALID_PIPE_TYPES:
            raise DagValidationError(f"Edge {eid} has invalid pipe types ({f5}, {f6}).")
        edge_ids.append(eid)

    if len(set(edge_ids)) != len(edge_ids):
        raise DagValidationError(f"Invariant #2 failed: duplicate edge_ids: {edge_ids}")

    pf_in = parse_fields(f9_in.value)
    pf_out = parse_fields(f10_out.value)
    in_id = _get_varint(pf_in, 1, 0)
    out_id = _get_varint(pf_out, 1, 0)

    conn_ids: list[int] = []
    in_link_count = 0
    for item in pf_in:
        if item.field_no == 3 and isinstance(item.value, bytes):
            cf = parse_fields(item.value)
            cid = _get_varint(cf, 1, 0)
            p_ref = _get_varint(cf, 3, 0)
            dst = _get_varint(cf, 4, 0)
            if p_ref != in_id or dst not in node_id_set:
                raise DagValidationError(f"Invariant #2 failed: invalid Graph.f9 link {cid} -> {dst}.")
            conn_ids.append(cid)
            in_link_count += 1

    out_link_count = 0
    for item in pf_out:
        if item.field_no == 3 and isinstance(item.value, bytes):
            cf = parse_fields(item.value)
            cid = _get_varint(cf, 1, 0)
            p_ref = _get_varint(cf, 3, 0)
            src = _get_varint(cf, 4, 0)
            if p_ref != out_id or src not in node_id_set:
                raise DagValidationError(f"Invariant #2 failed: invalid Graph.f10 link {cid} -> {src}.")
            conn_ids.append(cid)
            out_link_count += 1

    if in_link_count < 1 or out_link_count < 1:
        raise DagValidationError("Invariant #2 failed: Graph.f9 and Graph.f10 require explicit link structs.")

    if len(set(conn_ids)) != len(conn_ids):
        raise DagValidationError(f"Invariant #2 failed: duplicate conn_ids: {conn_ids}")
    if not (in_id < out_id < min(conn_ids)):
        raise DagValidationError(
            f"Invariant #2 failed: broken IO monotonicity in={in_id}, out={out_id}, conns={conn_ids}"
        )
    if max(node_ids) >= in_id:
        raise DagValidationError(f"Invariant #2 failed: max(node_ids)={max(node_ids)} >= in_id={in_id}")
    if edge_ids:
        if not (max(node_ids) < min(edge_ids) and max(edge_ids) < in_id):
            raise DagValidationError(
                f"Invariant #2 failed: broken edge_id monotonicity nodes={node_ids}, edges={edge_ids}, in={in_id}"
            )

    if check_layout_spacing:
        _assert_positions_non_overlapping(node_positions, min_dx=min_dx, min_dy=min_dy)

    return inspect_compiled_drx(drx_xml)

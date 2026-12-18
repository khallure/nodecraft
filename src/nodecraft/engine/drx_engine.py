"""Production DaVinci Resolve 20.3.2+ lossless .drx Protobuf codec and node merger.

Every Protobuf tag, parameter ID, Color Slice array path, and ResolveFX plugin
identifier in this module is backed by verified `.drx` diffs captured directly
from DaVinci Resolve Studio 20.3.2.9 (documented in `lab/SCHEMA_MAP.md`).

Strictly 100% native DaVinci Resolve Color Page nodes — zero DCTL, zero LUTs,
and zero external pip dependencies (uses Python 3.14 stdlib `compression.zstd`).
"""

from __future__ import annotations

import re
import struct
import uuid
from compression import zstd
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ZSTD_PREFIX = 0x81
ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"

# Canonical Nodecraft-managed labels in sacred DWG color-science order.
MANAGED_ORDER: tuple[str, ...] = (
    "NR",
    "CST IN",
    "BASE",
    "TONE",
    "COLOR",
    "SKIN",
    "BW",
    "LOOK",
    "HALATION",
    "GLOW",
    "CST OUT",
    "GRAIN",
    "VIGNETTE",
    "RATIO",
    "SPLIT",
)
MANAGED_LABELS: frozenset[str] = frozenset(MANAGED_ORDER)
MANAGED_DAG_PREFIX = "NC:"


def is_managed_label(label: str) -> bool:
    """Return True if a Resolve node label belongs to Nodecraft (classic or v1.3 DAG)."""
    return bool(label) and (label in MANAGED_LABELS or label.startswith(MANAGED_DAG_PREFIX))

# Verified Resolve 20.3.2 Corrector parameter IDs (node.f9.f1.f6.f2.f3[*]).
PARAM_SATURATION = 100663301        # f32 (entry.f2.f1)
PARAM_OFFSET_R = 100663320          # f32 (entry.f2.f1)
PARAM_OFFSET_G = 100663321          # f32 (entry.f2.f1)
PARAM_OFFSET_B = 100663322          # f32 (entry.f2.f1)
PARAM_SLOPE_R = 100663325           # f32 (entry.f2.f1)
PARAM_SLOPE_G = 100663326           # f32 (entry.f2.f1)
PARAM_SLOPE_B = 100663327           # f32 (entry.f2.f1)
PARAM_POWER_R = 100663330           # f32 (entry.f2.f1)
PARAM_POWER_G = 100663331           # f32 (entry.f2.f1)
PARAM_POWER_B = 100663332           # f32 (entry.f2.f1)
PARAM_RGB_MIXER_MODE = 2248147110   # varint (entry.f2.f2): 4 = Monochrome
PARAM_PIVOT = 2248147136            # f32 (entry.f2.f1)
PARAM_CONTRAST = 2248147137         # f32 (entry.f2.f1)
PARAM_HIGHLIGHTS = 2248147216       # f32 (entry.f2.f1)
PARAM_SHADOWS = 2248147217          # f32 (entry.f2.f1)
PARAM_TEMP = 2248147221             # f32 (entry.f2.f1)
PARAM_TINT = 2248147222             # f32 (entry.f2.f1)
PARAM_COLOR_SLICE_SAT = 2248148486     # nested message (entry.f2.f24.f1[0..6])
PARAM_COLOR_SLICE_CENTER = 2248148487  # packed <7f (entry.f2.f12.f1)

# Color Slice 7-band ordering verified in Resolve 20.3.2 UI & 07_color_slice.drx.
COLOR_SLICE_ORDER: tuple[str, ...] = (
    "Red",
    "Skin",
    "Yellow",
    "Green",
    "Cyan",
    "Blue",
    "Magenta",
)

# Verified Resolve 20.3.2 Node metadata IDs (node.f10.f1[*]).
META_NODE_ENABLED = 3221225473        # {f2: 2} enabled, {f2: 0} disabled
META_LAYER_COMPOSITE_MODE = 3221225539  # {f2: varint} on Layer Mixer (90)
META_OFX_PLUGIN_ID = 3221225545       # {f5: str}
META_OFX_INSTANCE_ID = 3221225566     # {f5: str}
META_OFX_FLAG_A = 3221225571          # {f4: varint}
META_OFX_PARAMS = 3221225607          # {f21: OfxParamBag}
META_OFX_FLAG_B = 3221225682          # {f4: varint}
META_COLOR_SLICE_ACTIVE = 3221225692  # {f4: 1}

# Verified native ResolveFX plugin identifiers & versions (Resolve 20.3.2.9).
OFX_PLUGIN_CST = "com.blackmagicdesign.resolvefx.colorspacetransformv2"
OFX_PLUGIN_FILM_LOOK = "com.blackmagicdesign.resolvefx.filmlook"
OFX_PLUGIN_FILM_GRAIN = "com.blackmagicdesign.resolvefx.filmgrain"
OFX_PLUGIN_HALATION = "com.blackmagicdesign.resolvefx.halationplugin"
OFX_PLUGIN_GLOW = "com.blackmagicdesign.resolvefx.glow"
OFX_PLUGIN_VIGNETTE = "com.blackmagicdesign.resolvefx.vignette"
OFX_PLUGIN_TRANSFORM = "com.blackmagicdesign.resolvefx.transform"

# Verified native Film Grain 3.2 stock presets (id, display label, Resolve enum).
FILM_GRAIN_STOCK_PRESETS: tuple[tuple[str, str, str], ...] = (
    ("custom", "Custom Sliders", "GRAIN_PRE_CUSTOM"),
    ("8mm_50d", "8mm 50D", "GRAIN_PRE_8MM_50D"),
    ("8mm_250d", "8mm 250D", "GRAIN_PRE_8MM_250D"),
    ("8mm_500t", "8mm 500T", "GRAIN_PRE_8MM_500T"),
    ("16mm_50d", "16mm 50D", "GRAIN_PRE_16MM_50D"),
    ("16mm_250d", "16mm 250D", "GRAIN_PRE_16MM_250D"),
    ("16mm_500t", "16mm 500T", "GRAIN_PRE_16MM_500T"),
    ("16mm_reversal", "16mm Reversal", "GRAIN_PRE_16MM_Reversal"),
    ("35mm_200t", "35mm 200T", "GRAIN_PRE_35MM_200T"),
    ("35mm_400t", "35mm 400T", "GRAIN_PRE_35MM_400T"),
    ("35mm_bw", "35mm Reversal B&W", "GRAIN_PRE_35MM_ReversalBW"),
)
FILM_GRAIN_ENUM_BY_ID: dict[str, str] = {pid: enum for pid, _lbl, enum in FILM_GRAIN_STOCK_PRESETS}
FILM_GRAIN_ID_BY_ENUM: dict[str, str] = {enum: pid for pid, _lbl, enum in FILM_GRAIN_STOCK_PRESETS}

# Verified native Film Look Creator 1.4 core look profiles (id, display label, Resolve enum).
FILM_LOOK_CORE_PRESETS: tuple[tuple[str, str, str], ...] = (
    ("clean", "Clean Slate", "CoreLookCinematic"),
    ("cinematic", "Cinema Print", "CoreLookCinematic"),
    ("rochester", "Classic Warm Print", "CoreLookRochester"),
    ("akasaka", "Crisp Cool Print", "CoreLookAkasaka"),
    ("elated", "Vibrant Print", "CoreLookElated"),
    ("vintage", "Vintage Print", "CoreLookVintage"),
)
FILM_LOOK_CORE_ENUM_BY_ID: dict[str, str] = {
    pid: enum for pid, _lbl, enum in FILM_LOOK_CORE_PRESETS
}
FILM_LOOK_CORE_ID_BY_ENUM: dict[str, str] = {
    enum: pid for pid, _lbl, enum in FILM_LOOK_CORE_PRESETS if pid != "clean"
}

# Native Aspect Ratio presets rendered via ResolveFX Transform crop matte (id, label, ratio).
ASPECT_RATIO_PRESETS: tuple[tuple[str, str, float], ...] = (
    ("2.39", "2.39:1 Scope", 2.39),
    ("2.00", "2.00:1 Univisium", 2.00),
    ("1.85", "1.85:1 Theatrical", 1.85),
    ("1.66", "1.66:1 European", 1.66),
    ("1.33", "4:3 Classic", 4.0 / 3.0),
    ("1.00", "1:1 Square", 1.0),
    ("0.5625", "9:16 Vertical", 9.0 / 16.0),
)
ASPECT_RATIO_BY_ID: dict[str, float] = {aid: val for aid, _lbl, val in ASPECT_RATIO_PRESETS}

OFX_MAGIC_VER = 5195353
NODE_TYPE_CORRECTOR = 44
NODE_TYPE_PARALLEL_MIXER = 68
NODE_TYPE_LAYER_MIXER = 90
NODE_TYPE_KEY_MIXER = 91
NODE_TYPE_COMBINER = 116
NODE_TYPE_SPLITTER = 117
NODE_DEFAULT_ORDER_BYTES = bytes.fromhex("0304050612")
NODE_SPACING_X = 256
NODE_DEFAULT_X = 190
NODE_DEFAULT_Y = 180

CLIP_BODY_RE = re.compile(
    r"(<pClipFullVer>.*?<ListMgt::LmVersion\b[^>]*>.*?<HasCorrection>)"
    r"(.*?)"
    r"(</HasCorrection>.*?<Body>)"
    r"(.*?)"
    r"(</Body>.*?</ListMgt::LmVersion>.*?</pClipFullVer>)",
    re.DOTALL,
)
DBID_ATTR_RE = re.compile(r'DbId="[0-9a-fA-F-]+"')
CLIP_THUMBS_RE = re.compile(
    r"<ClipThumbnails>.*?</ClipThumbnails>|<ClipThumbnails/>",
    re.DOTALL,
)


@dataclass
class RawField:
    """Single lossless Protobuf wire field."""

    field_no: int
    wire_type: int
    value: int | bytes  # varint int for wire 0; raw bytes for wire 1/2/5


def encode_varint(val: int) -> bytes:
    """Encode an unsigned (or 64-bit two's-complement) integer as Protobuf varint."""
    if val < 0:
        val &= (1 << 64) - 1
    out = bytearray()
    while True:
        chunk = val & 0x7F
        val >>= 7
        if val:
            out.append(chunk | 0x80)
        else:
            out.append(chunk)
            break
    return bytes(out)


def decode_varint(buf: bytes, pos: int) -> tuple[int, int]:
    """Decode one Protobuf varint starting at `pos`, returning `(value, next_pos)`."""
    result = 0
    shift = 0
    while pos < len(buf):
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not (b & 0x80):
            return result, pos
        shift += 7
        if shift > 70:
            raise ValueError("Varint overflow")
    raise ValueError("Truncated varint")


def parse_fields(buf: bytes) -> list[RawField]:
    """Parse one Protobuf message level without altering nested payload bytes."""
    pos = 0
    fields: list[RawField] = []
    n = len(buf)
    while pos < n:
        tag, pos = decode_varint(buf, pos)
        field_no = tag >> 3
        wire_type = tag & 0x07
        if wire_type == 0:
            val, pos = decode_varint(buf, pos)
            fields.append(RawField(field_no, 0, val))
        elif wire_type == 1:
            if pos + 8 > n:
                raise ValueError("Truncated 64-bit field")
            fields.append(RawField(field_no, 1, buf[pos : pos + 8]))
            pos += 8
        elif wire_type == 2:
            length, pos = decode_varint(buf, pos)
            if pos + length > n:
                raise ValueError("Truncated length-delimited field")
            fields.append(RawField(field_no, 2, buf[pos : pos + length]))
            pos += length
        elif wire_type == 5:
            if pos + 4 > n:
                raise ValueError("Truncated 32-bit field")
            fields.append(RawField(field_no, 5, buf[pos : pos + 4]))
            pos += 4
        else:
            raise ValueError(f"Unsupported wire type {wire_type}")
    return fields


def serialize_fields(fields: list[RawField]) -> bytes:
    """Serialize a list of RawField entries back to exact Protobuf wire bytes."""
    out = bytearray()
    for f in fields:
        out.extend(encode_varint((f.field_no << 3) | f.wire_type))
        if f.wire_type == 0:
            if not isinstance(f.value, int):
                raise TypeError("Wire type 0 requires int value")
            out.extend(encode_varint(f.value))
        elif f.wire_type == 2:
            if not isinstance(f.value, (bytes, bytearray)):
                raise TypeError("Wire type 2 requires bytes value")
            out.extend(encode_varint(len(f.value)))
            out.extend(f.value)
        elif f.wire_type in (1, 5):
            if not isinstance(f.value, (bytes, bytearray)):
                raise TypeError(f"Wire type {f.wire_type} requires bytes value")
            out.extend(f.value)
        else:
            raise ValueError(f"Unsupported wire type {f.wire_type}")
    return bytes(out)


def _varint_field(field_no: int, val: int) -> RawField:
    return RawField(field_no, 0, val)


def _f32_field(field_no: int, val: float) -> RawField:
    return RawField(field_no, 5, struct.pack("<f", float(val)))


def _f64_field(field_no: int, val: float) -> RawField:
    return RawField(field_no, 1, struct.pack("<d", float(val)))


def _bytes_field(field_no: int, data: bytes) -> RawField:
    return RawField(field_no, 2, data)


def _str_field(field_no: int, text: str) -> RawField:
    return RawField(field_no, 2, text.encode("utf-8"))


def _msg_field(field_no: int, children: list[RawField]) -> RawField:
    return RawField(field_no, 2, serialize_fields(children))


def _get_first(fields: list[RawField], field_no: int) -> RawField | None:
    for f in fields:
        if f.field_no == field_no:
            return f
    return None


def _get_varint(fields: list[RawField], field_no: int, default: int = 0) -> int:
    f = _get_first(fields, field_no)
    if f is not None and f.wire_type == 0 and isinstance(f.value, int):
        return f.value
    return default


def _get_str(fields: list[RawField], field_no: int, default: str = "") -> str:
    f = _get_first(fields, field_no)
    if f is not None and f.wire_type == 2 and isinstance(f.value, bytes):
        return f.value.decode("utf-8", errors="replace")
    return default


def _set_or_replace(fields: list[RawField], replacement: RawField) -> list[RawField]:
    updated = False
    out: list[RawField] = []
    for f in fields:
        if f.field_no == replacement.field_no and not updated:
            out.append(replacement)
            updated = True
        elif f.field_no == replacement.field_no:
            continue
        else:
            out.append(f)
    if not updated:
        out.append(replacement)
        out.sort(key=lambda x: x.field_no)
    return out


@dataclass(frozen=True)
class ColorSliceBandValues:
    """Verified per-band Resolve Color Slice values (UI sign convention)."""

    sat: float = 1.0
    density: float = 0.0
    hue: float = 0.0     # Resolve UI Hue; stored negated in .drx field 4
    center: float = 0.0  # Resolve UI Center; stored in packed <7f param 2248148487


@dataclass
class NodeSpec:
    """Declarative native Resolve node specification for safe `.drx` merging."""

    label: str
    float_params: dict[int, float] = field(default_factory=dict)
    int_params: dict[int, int] = field(default_factory=dict)
    slice_params: dict[int, tuple[ColorSliceBandValues | float, ...]] = field(default_factory=dict)
    color_slice_active: bool = False
    enabled: bool = True
    ofx_plugin_id: str | None = None
    ofx_params: list[tuple[str, str | int | float]] = field(default_factory=list)
    ofx_flags: tuple[int, int] = (0, 0)  # (flag_a, flag_b)


def _encode_scalar_param_entry(param_id: int, value: float | int) -> RawField:
    if isinstance(value, bool):
        val_msg = [_varint_field(2, int(value))]
    elif isinstance(value, int):
        val_msg = [_varint_field(2, value)]
    else:
        val_msg = [_f32_field(1, float(value))]
    return _msg_field(3, [_varint_field(1, param_id), _msg_field(2, val_msg)])


def _encode_slice_param_entry(
    param_id: int,
    values: tuple[ColorSliceBandValues | float, ...],
) -> RawField:
    """Encode verified Color Slice 7-band payload (`entry.f2.f24.f1[0..6]`).

    Verified against Resolve 20.3.2.9 (`07_color_slice.drx` & `t2_fx_modified.drx`):
    - `f1` (varint): `1` (band active)
    - `f2` (f32): Density (omitted when 0.0)
    - `f3` (f32): Saturation (always present, neutral 1.0)
    - `f4` (f32): Negated UI Hue (`-hue`, omitted when 0.0)
    """
    if len(values) != len(COLOR_SLICE_ORDER):
        raise ValueError(
            f"Color Slice param {param_id} requires {len(COLOR_SLICE_ORDER)} bands, got {len(values)}."
        )
    slice_entries: list[RawField] = []
    for item in values:
        if isinstance(item, ColorSliceBandValues):
            band = item
        else:
            band = ColorSliceBandValues(sat=float(item))
        children: list[RawField] = [_varint_field(1, 1)]
        if abs(band.density) > 1e-6:
            children.append(_f32_field(2, float(band.density)))
        children.append(_f32_field(3, float(band.sat)))
        if abs(band.hue) > 1e-6:
            children.append(_f32_field(4, float(-band.hue)))
        slice_entries.append(_msg_field(1, children))
    val_msg = [_msg_field(24, slice_entries)]
    return _msg_field(3, [_varint_field(1, param_id), _msg_field(2, val_msg)])


def _encode_slice_center_entry(centers: tuple[float, ...]) -> RawField:
    """Encode verified Color Slice 7-band Center array (`param 2248148487`, packed `<7f`)."""
    if len(centers) != len(COLOR_SLICE_ORDER):
        raise ValueError(
            f"Color Slice Center requires {len(COLOR_SLICE_ORDER)} bands, got {len(centers)}."
        )
    packed = struct.pack("<7f", *(float(c) for c in centers))
    val_msg = [_msg_field(12, [_bytes_field(1, packed)])]
    return _msg_field(3, [_varint_field(1, PARAM_COLOR_SLICE_CENTER), _msg_field(2, val_msg)])


def _upsert_node_params(
    existing_f9_bytes: bytes | None,
    float_params: dict[int, float],
    int_params: dict[int, int],
    slice_params: dict[int, tuple[ColorSliceBandValues | float, ...]] | None = None,
) -> bytes:
    """Update specific param IDs inside `node.f9` while preserving untouched params."""
    f9_fields = parse_fields(existing_f9_bytes) if existing_f9_bytes else []
    if not any(f.field_no == 2 for f in f9_fields):
        f9_fields.append(_bytes_field(2, NODE_DEFAULT_ORDER_BYTES))

    slice_params = slice_params or {}
    if not float_params and not int_params and not slice_params:
        f9_fields.sort(key=lambda x: x.field_no)
        return serialize_fields(f9_fields)

    f1 = _get_first(f9_fields, 1)
    if f1 and isinstance(f1.value, bytes):
        f1_fields = parse_fields(f1.value)
    else:
        f1_fields = [_varint_field(1, 1), _varint_field(3, 1)]
    if not any(f.field_no == 1 for f in f1_fields):
        f1_fields.append(_varint_field(1, 1))
    if not any(f.field_no == 3 for f in f1_fields):
        f1_fields.append(_varint_field(3, 1))

    f6 = _get_first(f1_fields, 6)
    f6_fields = parse_fields(f6.value) if (f6 and isinstance(f6.value, bytes)) else []
    f2 = _get_first(f6_fields, 2)
    if f2 and isinstance(f2.value, bytes):
        f2_fields = parse_fields(f2.value)
    else:
        f2_fields = [_varint_field(1, 1)]
    if not any(f.field_no == 1 for f in f2_fields):
        f2_fields.append(_varint_field(1, 1))

    param_map: dict[int, RawField] = {}
    other_f2: list[RawField] = []
    for item in f2_fields:
        if item.field_no == 3 and item.wire_type == 2 and isinstance(item.value, bytes):
            entry_fields = parse_fields(item.value)
            pid = _get_varint(entry_fields, 1, -1)
            if pid >= 0:
                param_map[pid] = item
                continue
        other_f2.append(item)

    for pid, fval in float_params.items():
        param_map[pid] = _encode_scalar_param_entry(pid, float(fval))
    for pid, ival in int_params.items():
        param_map[pid] = _encode_scalar_param_entry(pid, int(ival))
    for pid, svals in slice_params.items():
        param_map[pid] = _encode_slice_param_entry(pid, svals)
        if pid == PARAM_COLOR_SLICE_SAT:
            centers = tuple(
                float(item.center) if isinstance(item, ColorSliceBandValues) else 0.0
                for item in svals
            )
            if any(abs(c) > 1e-6 for c in centers):
                param_map[PARAM_COLOR_SLICE_CENTER] = _encode_slice_center_entry(centers)
            else:
                param_map.pop(PARAM_COLOR_SLICE_CENTER, None)

    new_f2 = other_f2 + [param_map[pid] for pid in sorted(param_map.keys())]
    f6_fields = _set_or_replace(f6_fields, _msg_field(2, new_f2))
    f1_fields = _set_or_replace(f1_fields, _msg_field(6, f6_fields))
    f9_fields = _set_or_replace(f9_fields, _msg_field(1, f1_fields))
    f9_fields.sort(key=lambda x: x.field_no)
    return serialize_fields(f9_fields)


def _upsert_node_meta(
    existing_f10_bytes: bytes | None,
    node_id: int,
    spec: NodeSpec,
) -> bytes:
    """Update `node.f10` metadata (enabled state, Color Slice flag, and ResolveFX bag)."""
    f10_fields = parse_fields(existing_f10_bytes) if existing_f10_bytes else []
    meta_map: dict[int, RawField] = {}
    other: list[RawField] = []
    for item in f10_fields:
        if item.field_no == 1 and item.wire_type == 2 and isinstance(item.value, bytes):
            ef = parse_fields(item.value)
            mid = _get_varint(ef, 1, -1)
            if mid >= 0:
                meta_map[mid] = item
                continue
        other.append(item)

    meta_map[META_NODE_ENABLED] = _msg_field(
        1,
        [
            _varint_field(1, META_NODE_ENABLED),
            _msg_field(2, [_varint_field(2, 2 if spec.enabled else 0)]),
        ],
    )

    if spec.color_slice_active or spec.slice_params:
        meta_map[META_COLOR_SLICE_ACTIVE] = _msg_field(
            1,
            [
                _varint_field(1, META_COLOR_SLICE_ACTIVE),
                _msg_field(2, [_varint_field(4, 1)]),
            ],
        )

    if spec.ofx_plugin_id is not None:
        instance_uid = f"OfxImageEffectContextFilter_{uuid.uuid4()}_{node_id}"
        prev_inst = meta_map.get(META_OFX_INSTANCE_ID)
        prev_pid = meta_map.get(META_OFX_PLUGIN_ID)
        if (
            prev_inst
            and prev_pid
            and isinstance(prev_pid.value, bytes)
            and isinstance(prev_inst.value, bytes)
        ):
            prev_pid_val = _get_first(parse_fields(prev_pid.value), 2)
            if prev_pid_val and isinstance(prev_pid_val.value, bytes):
                if _get_str(parse_fields(prev_pid_val.value), 5) == spec.ofx_plugin_id:
                    prev_inst_val = _get_first(parse_fields(prev_inst.value), 2)
                    if prev_inst_val and isinstance(prev_inst_val.value, bytes):
                        existing_uid = _get_str(parse_fields(prev_inst_val.value), 5)
                        if existing_uid:
                            instance_uid = existing_uid

        meta_map[META_OFX_PLUGIN_ID] = _msg_field(
            1,
            [
                _varint_field(1, META_OFX_PLUGIN_ID),
                _msg_field(2, [_str_field(5, spec.ofx_plugin_id)]),
            ],
        )
        meta_map[META_OFX_INSTANCE_ID] = _msg_field(
            1,
            [
                _varint_field(1, META_OFX_INSTANCE_ID),
                _msg_field(2, [_str_field(5, instance_uid)]),
            ],
        )
        meta_map[META_OFX_FLAG_A] = _msg_field(
            1,
            [
                _varint_field(1, META_OFX_FLAG_A),
                _msg_field(2, [_varint_field(4, spec.ofx_flags[0])]),
            ],
        )
        bag_children: list[RawField] = [
            _varint_field(1, OFX_MAGIC_VER),
            _str_field(2, spec.ofx_plugin_id),
            _str_field(3, "OfxImageEffectContextFilter"),
            _varint_field(4, 1),
        ]
        for pname, pval in sorted(spec.ofx_params, key=lambda kv: kv[0]):
            if isinstance(pval, bool):
                pv_msg = [_varint_field(3, int(pval))]
            elif isinstance(pval, int):
                pv_msg = [_varint_field(3, pval)]
            elif isinstance(pval, float):
                pv_msg = [_f64_field(2, pval)]
            else:
                pv_msg = [_str_field(5, str(pval))]
            bag_children.append(_msg_field(5, [_str_field(1, pname), _msg_field(2, pv_msg)]))
        meta_map[META_OFX_PARAMS] = _msg_field(
            1,
            [
                _varint_field(1, META_OFX_PARAMS),
                _msg_field(2, [_msg_field(21, bag_children)]),
            ],
        )
        meta_map[META_OFX_FLAG_B] = _msg_field(
            1,
            [
                _varint_field(1, META_OFX_FLAG_B),
                _msg_field(2, [_varint_field(4, spec.ofx_flags[1])]),
            ],
        )

    new_f10 = other + [meta_map[mid] for mid in sorted(meta_map.keys())]
    return serialize_fields(new_f10)


def _build_or_update_node(
    existing_node_bytes: bytes | None,
    node_id: int,
    ordinal: int,
    pos_x: int,
    pos_y: int,
    rev: int,
    spec: NodeSpec,
) -> bytes:
    if existing_node_bytes is not None:
        nfields = parse_fields(existing_node_bytes)
        prev_f9 = _get_first(nfields, 9)
        prev_f10 = _get_first(nfields, 10)
        f9_bytes = _upsert_node_params(
            prev_f9.value if (prev_f9 and isinstance(prev_f9.value, bytes)) else None,
            spec.float_params,
            spec.int_params,
            spec.slice_params,
        )
        f10_bytes = _upsert_node_meta(
            prev_f10.value if (prev_f10 and isinstance(prev_f10.value, bytes)) else None,
            node_id,
            spec,
        )
        nfields = _set_or_replace(nfields, _varint_field(1, node_id))
        nfields = _set_or_replace(nfields, _varint_field(2, ordinal))
        nfields = _set_or_replace(nfields, _varint_field(4, pos_x))
        nfields = _set_or_replace(nfields, _varint_field(5, pos_y))
        if spec.label:
            nfields = _set_or_replace(nfields, _str_field(6, spec.label))
        else:
            nfields = [f for f in nfields if f.field_no != 6]
        nfields = _set_or_replace(nfields, _bytes_field(9, f9_bytes))
        nfields = _set_or_replace(nfields, _bytes_field(10, f10_bytes))
        nfields = _set_or_replace(nfields, _varint_field(12, rev))
        nfields.sort(key=lambda x: x.field_no)
        return serialize_fields(nfields)

    f9_bytes = _upsert_node_params(None, spec.float_params, spec.int_params, spec.slice_params)
    f10_bytes = _upsert_node_meta(None, node_id, spec)
    nfields = [
        _varint_field(1, node_id),
        _varint_field(2, ordinal),
        _varint_field(4, pos_x),
        _varint_field(5, pos_y),
    ]
    if spec.label:
        nfields.append(_str_field(6, spec.label))
    nfields.extend(
        [
            _varint_field(7, 1),
            _varint_field(8, NODE_TYPE_CORRECTOR),
            _bytes_field(9, f9_bytes),
            _bytes_field(10, f10_bytes),
            _varint_field(12, rev),
        ]
    )
    return serialize_fields(nfields)


def _update_existing_raw_node(
    node_bytes: bytes,
    ordinal: int,
    rev: int,
    pos_x: int | None = None,
    pos_y: int | None = None,
) -> bytes:
    """Refresh ordinal/rev (and optional coordinates) without touching params or OFX."""
    nfields = parse_fields(node_bytes)
    nfields = _set_or_replace(nfields, _varint_field(2, ordinal))
    if pos_x is not None:
        nfields = _set_or_replace(nfields, _varint_field(4, pos_x))
    if pos_y is not None:
        nfields = _set_or_replace(nfields, _varint_field(5, pos_y))
    nfields = _set_or_replace(nfields, _varint_field(12, rev))
    nfields.sort(key=lambda x: x.field_no)
    return serialize_fields(nfields)


def _make_edge(src_id: int, dst_id: int, edge_id: int) -> RawField:
    return _msg_field(
        8,
        [
            _varint_field(1, src_id),
            _varint_field(3, dst_id),
            _varint_field(5, 64),
            _varint_field(6, 64),
            _varint_field(7, edge_id),
        ],
    )


def decode_clip_body(drx_xml: str) -> bytes:
    """Extract and decompress `pClipFullVer/.../Body` from raw `.drx` XML."""
    m = CLIP_BODY_RE.search(drx_xml)
    if not m:
        raise ValueError("Could not locate <pClipFullVer> <Body> inside .drx XML.")
    raw = bytes.fromhex(m.group(4).strip())
    if len(raw) < 5 or raw[0] != ZSTD_PREFIX or raw[1:5] != ZSTD_MAGIC:
        raise ValueError(f"Unexpected <Body> header: {raw[:8].hex()}")
    return zstd.decompress(raw[1:])


def replace_clip_body(drx_xml: str, pb_bytes: bytes, has_correction: bool = True) -> str:
    """Surgically replace `pClipFullVer` Body/HasCorrection, refresh DbIds, clear thumbnails."""
    m = CLIP_BODY_RE.search(drx_xml)
    if not m:
        raise ValueError("Could not locate <pClipFullVer> <Body> inside .drx XML.")
    compressed = bytes([ZSTD_PREFIX]) + zstd.compress(pb_bytes)
    hc_str = "true" if has_correction else "false"
    updated = (
        drx_xml[: m.start(2)]
        + hc_str
        + drx_xml[m.end(2) : m.start(4)]
        + compressed.hex()
        + drx_xml[m.end(4) :]
    )
    updated = DBID_ATTR_RE.sub(lambda _: f'DbId="{uuid.uuid4()}"', updated)
    updated = CLIP_THUMBS_RE.sub("<ClipThumbnails/>", updated)
    return updated


def merge_nodecraft_nodes(
    source_drx_xml: str,
    specs: list[NodeSpec],
    keep_missing_managed: bool = False,
    explicit_io_links: bool = True,
) -> tuple[str, dict[str, Any]]:
    """Merge Nodecraft NodeSpecs into a `.drx` graph while preserving all user nodes.

    Existing nodes whose label is NOT in `MANAGED_LABELS` are preserved intact
    along with all internal edges between them. Nodecraft nodes are ordered
    strictly by `MANAGED_ORDER`, placed serially to the right of user nodes,
    and linked cleanly from the user tail to Graph Output.
    """
    pb_bytes = decode_clip_body(source_drx_xml)
    top_fields = parse_fields(pb_bytes)
    graph_field = _get_first(top_fields, 1)
    if graph_field is None or not isinstance(graph_field.value, bytes):
        raise ValueError("Missing top-level graph message (field 1) in .drx Body.")

    graph_fields = parse_fields(graph_field.value)

    existing_nodes: list[tuple[int, str, int, int, bytes]] = []
    existing_edges: list[tuple[int, int, RawField]] = []
    other_graph_fields: list[RawField] = []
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
            old_rev = max(old_rev, nrev)
            max_id = max(max_id, nid)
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
        elif gf.field_no in (1, 12):
            if gf.field_no == 12 and isinstance(gf.value, int):
                old_rev = max(old_rev, gf.value // 2)
        else:
            other_graph_fields.append(gf)

    # Separate user nodes vs existing Nodecraft-managed nodes.
    user_nodes: list[tuple[int, str, int, int, bytes]] = []
    existing_nc: dict[str, tuple[int, bytes]] = {}
    for nid, label, nx, ny, raw_bytes in existing_nodes:
        if is_managed_label(label):
            existing_nc[label] = (nid, raw_bytes)
        else:
            user_nodes.append((nid, label, nx, ny, raw_bytes))

    user_ids = {n[0] for n in user_nodes}
    preserved_user_edges = [
        ef for (src, dst, ef) in existing_edges if src in user_ids and dst in user_ids
    ]
    user_sources = {
        src for (src, dst, _) in existing_edges if src in user_ids and dst in user_ids
    }
    user_targets = {
        dst for (src, dst, _) in existing_edges if src in user_ids and dst in user_ids
    }

    user_head_id: int | None = None
    user_tail_id: int | None = None
    start_x = NODE_DEFAULT_X
    start_y = NODE_DEFAULT_Y
    if user_nodes:
        heads = [n for n in user_nodes if n[0] not in user_targets] or user_nodes
        head = min(heads, key=lambda n: (n[2], n[0]))
        user_head_id = head[0]

        tails = [n for n in user_nodes if n[0] not in user_sources] or user_nodes
        tail = max(tails, key=lambda n: (n[2], n[0]))
        user_tail_id = tail[0]

        max_user_x = max(n[2] for n in user_nodes)
        start_x = max_user_x + NODE_SPACING_X
        start_y = tail[3]

    spec_by_label: dict[str, NodeSpec | None] = {s.label: s for s in specs}
    if keep_missing_managed:
        for lbl in existing_nc:
            if lbl in MANAGED_LABELS and lbl not in spec_by_label:
                spec_by_label[lbl] = None

    order_index = {lbl: i for i, lbl in enumerate(MANAGED_ORDER)}
    ordered_labels = sorted(spec_by_label.keys(), key=lambda lbl: order_index.get(lbl, 999))

    rev = old_rev + 1000
    next_id = max_id + 1
    ordinal = 1

    final_node_fields: list[RawField] = []
    for _nid, _label, _nx, _ny, raw_bytes in user_nodes:
        final_node_fields.append(_bytes_field(7, _update_existing_raw_node(raw_bytes, ordinal, rev)))
        ordinal += 1

    nc_ids: list[int] = []
    for idx, lbl in enumerate(ordered_labels):
        px = start_x + idx * NODE_SPACING_X
        py = start_y
        spec = spec_by_label[lbl]
        if spec is None:
            nid, raw_bytes = existing_nc[lbl]
            node_bytes = _update_existing_raw_node(raw_bytes, ordinal, rev, pos_x=px, pos_y=py)
        else:
            if lbl in existing_nc:
                nid, prev_bytes = existing_nc[lbl]
            else:
                nid = next_id
                next_id += 1
                prev_bytes = None
            node_bytes = _build_or_update_node(prev_bytes, nid, ordinal, px, py, rev, spec)
        final_node_fields.append(_bytes_field(7, node_bytes))
        nc_ids.append(nid)
        ordinal += 1

    # Guarantee Resolve never receives a 0-node graph (e.g. Reset when no user nodes exist).
    fallback_neutral_id: int | None = None
    if not final_node_fields:
        fallback_neutral_id = next_id
        next_id += 1
        neutral_bytes = _build_or_update_node(
            None,
            fallback_neutral_id,
            1,
            NODE_DEFAULT_X,
            NODE_DEFAULT_Y,
            rev,
            NodeSpec(label=""),
        )
        final_node_fields.append(_bytes_field(7, neutral_bytes))

    final_edges: list[RawField] = []
    for raw_edge in preserved_user_edges:
        if isinstance(raw_edge.value, bytes):
            ef = _set_or_replace(parse_fields(raw_edge.value), _varint_field(7, next_id))
            next_id += 1
            final_edges.append(_msg_field(8, ef))
        else:
            final_edges.append(raw_edge)
    chain: list[int] = ([] if user_tail_id is None else [user_tail_id]) + nc_ids
    for a, b in zip(chain, chain[1:]):
        final_edges.append(_make_edge(a, b, next_id))
        next_id += 1

    total_nodes = len(final_node_fields)

    # Strict monotonic allocation invariant: node_ids < in_id < out_id < conn_ids.
    in_id = next_id
    next_id += 1
    out_id = next_id
    next_id += 1

    if fallback_neutral_id is not None:
        head_id = fallback_neutral_id
        tail_id = fallback_neutral_id
    else:
        head_id = user_head_id if user_head_id is not None else nc_ids[0]
        tail_id = nc_ids[-1] if nc_ids else (user_tail_id if user_tail_id is not None else head_id)

    if total_nodes >= 2 and not explicit_io_links:
        in_field = _msg_field(9, [_varint_field(1, in_id), _varint_field(2, 80)])
        out_field = _msg_field(10, [_varint_field(1, out_id), _varint_field(2, 64)])
    else:
        in_conn_id = next_id
        out_conn_id = next_id + 1
        in_field = _msg_field(
            9,
            [
                _varint_field(1, in_id),
                _varint_field(2, 80),
                _msg_field(
                    3,
                    [
                        _varint_field(1, in_conn_id),
                        _varint_field(2, 64),
                        _varint_field(3, in_id),
                        _varint_field(4, head_id),
                    ],
                ),
            ],
        )
        out_field = _msg_field(
            10,
            [
                _varint_field(1, out_id),
                _varint_field(2, 64),
                _msg_field(
                    3,
                    [
                        _varint_field(1, out_conn_id),
                        _varint_field(2, 64),
                        _varint_field(3, out_id),
                        _varint_field(4, tail_id),
                    ],
                ),
            ],
        )

    selected_id = nc_ids[0] if nc_ids else head_id
    new_graph_fields: list[RawField] = (
        [_varint_field(1, selected_id)]
        + [f for f in other_graph_fields if f.field_no < 7]
        + final_node_fields
        + final_edges
        + [in_field, out_field]
        + [f for f in other_graph_fields if f.field_no > 10]
        + [_varint_field(12, rev * 2)]
    )
    new_graph_bytes = serialize_fields(new_graph_fields)

    new_top_fields = _set_or_replace(top_fields, _bytes_field(1, new_graph_bytes))
    new_top_fields = _set_or_replace(new_top_fields, _varint_field(4, rev * 2))
    new_pb_bytes = serialize_fields(new_top_fields)

    new_xml = replace_clip_body(source_drx_xml, new_pb_bytes, has_correction=True)
    summary = {
        "user_nodes_preserved": len(user_nodes),
        "user_node_labels": [n[1] for n in user_nodes],
        "nodecraft_nodes": ordered_labels,
        "total_nodes": total_nodes,
        "edges_count": len(final_edges),
        "rev": rev,
    }
    return new_xml, summary


def reset_nodecraft_nodes(source_drx_xml: str) -> tuple[str, dict[str, Any]]:
    """Remove all Nodecraft-managed nodes while preserving all user nodes intact."""
    return merge_nodecraft_nodes(source_drx_xml, specs=[], keep_missing_managed=False)


def rename_node_in_drx(source_drx_xml: str, target_ordinal: int, new_label: str) -> str:
    """Rename a node by 1-based ordinal (helpful in tests and clip seeding)."""
    pb_bytes = decode_clip_body(source_drx_xml)
    top_fields = parse_fields(pb_bytes)
    graph_field = _get_first(top_fields, 1)
    if graph_field is None or not isinstance(graph_field.value, bytes):
        raise ValueError("Missing top-level graph message.")
    graph_fields = parse_fields(graph_field.value)

    rev = 0
    node_count = 0
    out_fields: list[RawField] = []
    for gf in graph_fields:
        if gf.field_no == 7 and gf.wire_type == 2 and isinstance(gf.value, bytes):
            node_count += 1
            nf = parse_fields(gf.value)
            rev = max(rev, _get_varint(nf, 12, 0))
            if node_count == target_ordinal:
                nf = _set_or_replace(nf, _str_field(6, new_label))
                nf = _set_or_replace(nf, _varint_field(12, rev + 1000))
                nf.sort(key=lambda x: x.field_no)
                out_fields.append(_bytes_field(7, serialize_fields(nf)))
            else:
                out_fields.append(gf)
        else:
            out_fields.append(gf)

    new_rev = (rev + 1000) * 2
    out_fields = _set_or_replace(out_fields, _varint_field(12, new_rev))
    top_fields = _set_or_replace(top_fields, _bytes_field(1, serialize_fields(out_fields)))
    top_fields = _set_or_replace(top_fields, _varint_field(4, new_rev))
    return replace_clip_body(source_drx_xml, serialize_fields(top_fields), has_correction=True)


def read_node_params(drx_xml: str) -> list[dict[str, Any]]:
    """Decode every node's label, enable state, scalar/slice params, and OFX metadata."""
    pb_bytes = decode_clip_body(drx_xml)
    top_fields = parse_fields(pb_bytes)
    graph_field = _get_first(top_fields, 1)
    if graph_field is None or not isinstance(graph_field.value, bytes):
        return []
    graph_fields = parse_fields(graph_field.value)

    nodes_out: list[dict[str, Any]] = []
    for gf in graph_fields:
        if gf.field_no != 7 or gf.wire_type != 2 or not isinstance(gf.value, bytes):
            continue
        nf = parse_fields(gf.value)
        float_params: dict[int, float] = {}
        int_params: dict[int, int] = {}
        slice_params: dict[int, list[float]] = {}
        color_slice_bands: list[dict[str, float]] = []
        color_slice_centers: list[float] = []

        f9 = _get_first(nf, 9)
        if f9 and isinstance(f9.value, bytes):
            for f1 in parse_fields(f9.value):
                if f1.field_no != 1 or not isinstance(f1.value, bytes):
                    continue
                f6 = _get_first(parse_fields(f1.value), 6)
                if f6 and isinstance(f6.value, bytes):
                    f2 = _get_first(parse_fields(f6.value), 2)
                    if f2 and isinstance(f2.value, bytes):
                        for entry in parse_fields(f2.value):
                            if entry.field_no != 3 or not isinstance(entry.value, bytes):
                                continue
                            ef = parse_fields(entry.value)
                            pid = _get_varint(ef, 1, -1)
                            pv = _get_first(ef, 2)
                            if pid < 0 or pv is None or not isinstance(pv.value, bytes):
                                continue
                            pvf = parse_fields(pv.value)
                            f32_f = _get_first(pvf, 1)
                            var_f = _get_first(pvf, 2)
                            ctr_f = _get_first(pvf, 12)
                            sl_f = _get_first(pvf, 24)
                            if f32_f and f32_f.wire_type == 5 and isinstance(f32_f.value, bytes):
                                float_params[pid] = round(struct.unpack("<f", f32_f.value)[0], 5)
                            elif var_f and var_f.wire_type == 0 and isinstance(var_f.value, int):
                                int_params[pid] = var_f.value
                            elif (
                                pid == PARAM_COLOR_SLICE_CENTER
                                and ctr_f
                                and ctr_f.wire_type == 2
                                and isinstance(ctr_f.value, bytes)
                            ):
                                packed_f = _get_first(parse_fields(ctr_f.value), 1)
                                if (
                                    packed_f
                                    and packed_f.wire_type == 2
                                    and isinstance(packed_f.value, bytes)
                                    and len(packed_f.value) == 28
                                ):
                                    color_slice_centers = [
                                        round(v, 5) for v in struct.unpack("<7f", packed_f.value)
                                    ]
                            elif sl_f and sl_f.wire_type == 2 and isinstance(sl_f.value, bytes):
                                vals: list[float] = []
                                bands_decoded: list[dict[str, float]] = []
                                for se in parse_fields(sl_f.value):
                                    if se.field_no == 1 and isinstance(se.value, bytes):
                                        sf = parse_fields(se.value)
                                        den_f = _get_first(sf, 2)
                                        sat_f = _get_first(sf, 3)
                                        hue_f = _get_first(sf, 4)
                                        den_v = (
                                            round(struct.unpack("<f", den_f.value)[0], 5)
                                            if (den_f and den_f.wire_type == 5 and isinstance(den_f.value, bytes))
                                            else 0.0
                                        )
                                        sat_v = (
                                            round(struct.unpack("<f", sat_f.value)[0], 5)
                                            if (sat_f and sat_f.wire_type == 5 and isinstance(sat_f.value, bytes))
                                            else 1.0
                                        )
                                        hue_v = (
                                            round(-struct.unpack("<f", hue_f.value)[0], 5)
                                            if (hue_f and hue_f.wire_type == 5 and isinstance(hue_f.value, bytes))
                                            else 0.0
                                        )
                                        vals.append(sat_v)
                                        bands_decoded.append(
                                            {"sat": sat_v, "density": den_v, "hue": hue_v, "center": 0.0}
                                        )
                                if vals:
                                    slice_params[pid] = vals
                                if pid == PARAM_COLOR_SLICE_SAT and bands_decoded:
                                    color_slice_bands = bands_decoded

        if color_slice_centers and len(color_slice_centers) == len(COLOR_SLICE_ORDER):
            if not color_slice_bands:
                color_slice_bands = [
                    {"sat": 1.0, "density": 0.0, "hue": 0.0, "center": c}
                    for c in color_slice_centers
                ]
            else:
                for idx, cval in enumerate(color_slice_centers):
                    if idx < len(color_slice_bands):
                        color_slice_bands[idx]["center"] = cval

        enabled = True
        color_slice_active = False
        ofx_plugin_id: str | None = None
        ofx_params: dict[str, str | int | float] = {}
        f10 = _get_first(nf, 10)
        if f10 and isinstance(f10.value, bytes):
            for entry in parse_fields(f10.value):
                if entry.field_no != 1 or not isinstance(entry.value, bytes):
                    continue
                ef = parse_fields(entry.value)
                mid = _get_varint(ef, 1, -1)
                mv = _get_first(ef, 2)
                if mv is None or not isinstance(mv.value, bytes):
                    continue
                mvf = parse_fields(mv.value)
                if mid == META_NODE_ENABLED:
                    enabled = _get_varint(mvf, 2, 2) != 0
                elif mid == META_COLOR_SLICE_ACTIVE:
                    color_slice_active = _get_varint(mvf, 4, 0) != 0
                elif mid == META_OFX_PLUGIN_ID:
                    ofx_plugin_id = _get_str(mvf, 5, "")
                elif mid == META_OFX_PARAMS:
                    bag_f = _get_first(mvf, 21)
                    if bag_f and isinstance(bag_f.value, bytes):
                        for item in parse_fields(bag_f.value):
                            if item.field_no != 5 or not isinstance(item.value, bytes):
                                continue
                            pf = parse_fields(item.value)
                            pname = _get_str(pf, 1, "")
                            pvf = _get_first(pf, 2)
                            if pname and pvf and isinstance(pvf.value, bytes):
                                pvv = parse_fields(pvf.value)
                                fv = _get_first(pvv, 2)
                                iv = _get_first(pvv, 3)
                                sv = _get_first(pvv, 5)
                                if sv and isinstance(sv.value, bytes):
                                    ofx_params[pname] = sv.value.decode("utf-8", errors="replace")
                                elif iv and isinstance(iv.value, int):
                                    ofx_params[pname] = iv.value
                                elif fv and fv.wire_type == 1 and isinstance(fv.value, bytes):
                                    ofx_params[pname] = round(struct.unpack("<d", fv.value)[0], 6)

        nodes_out.append(
            {
                "id": _get_varint(nf, 1, 0),
                "ordinal": _get_varint(nf, 2, 0),
                "x": _get_varint(nf, 4, 0),
                "y": _get_varint(nf, 5, 0),
                "label": _get_str(nf, 6, ""),
                "node_type": _get_varint(nf, 8, NODE_TYPE_CORRECTOR),
                "enabled": enabled,
                "float_params": float_params,
                "int_params": int_params,
                "slice_params": slice_params,
                "color_slice_bands": color_slice_bands,
                "color_slice_centers": color_slice_centers,
                "color_slice_active": color_slice_active,
                "ofx_plugin_id": ofx_plugin_id,
                "ofx_params": ofx_params,
            }
        )
    return nodes_out


def make_cst_spec(
    label: str,
    input_cs: str,
    input_gamma: str,
    output_cs: str,
    output_gamma: str,
    fwd_ootf: int = 0,
    inv_ootf: int = 0,
    enabled: bool = True,
) -> NodeSpec:
    """Create a verified native ResolveFX Color Space Transform NodeSpec."""
    return NodeSpec(
        label=label,
        enabled=enabled,
        ofx_plugin_id=OFX_PLUGIN_CST,
        ofx_params=[
            ("doFwdOOTF", fwd_ootf),
            ("doInvOOTF", inv_ootf),
            ("inputColorSpace", input_cs),
            ("inputGamma", input_gamma),
            ("outputColorSpace", output_cs),
            ("outputGamma", output_gamma),
            ("resolvefxVersion", "1.4"),
        ],
        ofx_flags=(0, 0),
    )


def make_film_grain_spec(
    enabled: bool = True,
    *,
    strength: float | None = None,
    size: float | None = None,
    texture: float | None = None,
    preset: str | None = None,
) -> NodeSpec:
    """Create a verified native ResolveFX Film Grain (`3.2`) NodeSpec."""
    params: list[tuple[str, str | int | float]] = [("resolvefxVersion", "3.2")]
    if preset is not None:
        params.append(("filmGrainPresets", preset))
    if strength is not None:
        params.append(("GrainStrength", float(strength)))
    if size is not None:
        params.append(("GrainSize", float(size)))
    if texture is not None:
        params.append(("Textureness", float(texture)))
    return NodeSpec(
        label="GRAIN",
        enabled=enabled,
        ofx_plugin_id=OFX_PLUGIN_FILM_GRAIN,
        ofx_params=params,
        ofx_flags=(0, 0),
    )


def make_halation_spec(
    enabled: bool = True,
    *,
    strength: float | None = None,
    spread: float | None = None,
    threshold: float | None = None,
) -> NodeSpec:
    """Create a verified native ResolveFX Halation (`1.1`) NodeSpec."""
    params: list[tuple[str, str | int | float]] = [("resolvefxVersion", "1.1")]
    if strength is not None:
        params.append(("dyeReflStrength", float(strength)))
    if spread is not None:
        params.append(("dyeReflspread", float(spread)))
    if threshold is not None:
        params.append(("isolationSharp", float(threshold)))
    return NodeSpec(
        label="HALATION",
        enabled=enabled,
        ofx_plugin_id=OFX_PLUGIN_HALATION,
        ofx_params=params,
        ofx_flags=(0, 0),
    )


def make_glow_spec(
    enabled: bool = True,
    *,
    threshold: float | None = None,
    spread: float | None = None,
    gain: float | None = None,
    opacity: float | None = None,
) -> NodeSpec:
    """Create a verified native ResolveFX Glow (`1.8`) NodeSpec."""
    params: list[tuple[str, str | int | float]] = [
        ("inputAlphaUsage", "InputAlphaMasksSources"),
        ("resolvefxVersion", "1.8"),
    ]
    if threshold is not None:
        params.append(("threshold", float(threshold)))
    if spread is not None:
        params.append(("spread", float(spread)))
    if gain is not None:
        params.append(("brightness", float(gain)))
    if opacity is not None:
        params.append(("opacity", float(opacity)))
    return NodeSpec(
        label="GLOW",
        enabled=enabled,
        ofx_plugin_id=OFX_PLUGIN_GLOW,
        ofx_params=params,
        ofx_flags=(1, 1),
    )


def make_film_look_spec(
    enabled: bool = True,
    *,
    core_look: str = "clean",
    look_blend: float = 0.0,
    bleach_bypass: float = 0.0,
    faded_blacks: float = 0.0,
    highlight_rolloff: float = 0.0,
    subtractive_sat: float = 1.0,
    split_amount: float = 0.0,
    split_angle: float = 20.0,
    split_pivot: float = 0.30,
    gate_weave: float = 0.0,
    flicker: float = 0.0,
) -> NodeSpec:
    """Create a verified native ResolveFX Film Look Creator (`1.4`) `LOOK` NodeSpec.

    Explicitly disables overlapping internal FX (vignette, halation, bloom, grain,
    film gate) so Nodecraft's dedicated adaptive nodes stay cleanly modular.
    """
    core_enum = FILM_LOOK_CORE_ENUM_BY_ID.get(core_look, "CoreLookCinematic")
    eff_look_blend = 0.0 if core_look == "clean" else float(look_blend)
    split_on = 1 if float(split_amount) > 1e-4 else 0
    weave_on = 1 if float(gate_weave) > 1e-4 else 0
    flicker_on = 1 if float(flicker) > 1e-4 else 0

    has_color_work = (
        eff_look_blend > 1e-4
        or float(bleach_bypass) > 1e-4
        or float(faded_blacks) > 1e-4
        or float(highlight_rolloff) > 1e-4
        or abs(float(subtractive_sat) - 1.0) > 1e-4
        or split_on == 1
    )
    has_motion_fx = weave_on == 1 or flicker_on == 1

    params: list[tuple[str, str | int | float]] = [
        ("bloomIsEnable", 0),
        ("colorBleachBypass", float(bleach_bypass)),
        ("colorContrast2", 1.0),
        ("colorFade", float(faded_blacks)),
        ("colorHighlights", float(highlight_rolloff)),
        ("colorPostSat", float(subtractive_sat)),
        ("colorRichness", 1.0),
        ("colorSourceTint", 0.0),
        ("colourBlend", 1.0 if has_color_work else 0.0),
        ("effectsBlend", 1.0 if has_motion_fx else 0.0),
        ("filmGateIsEnable", 0),
        ("filmLookBlend", eff_look_blend),
        ("filmLookCore", core_enum),
        ("flickerAmount", float(flicker)),
        ("flickerIsEnable", flicker_on),
        ("flickerRate", 0.50),
        ("gateWeaveAmount", float(gate_weave)),
        ("gateWeaveIsEnable", weave_on),
        ("gateWeaveRate", 0.50),
        ("globalPreset", "GlobalPresetCustom" if has_color_work else "GlobalPresetCleanSlate"),
        ("grainIsEnable", 0),
        ("halationIsEnable", 0),
        ("resolvefxVersion", "1.4"),
        ("splitAmount", float(split_amount)),
        ("splitAngle", float(split_angle)),
        ("splitIsEnable", split_on),
        ("splitIsProtectNeutrals", 1),
        ("splitPivot", float(split_pivot)),
        ("splitToneMode", "SplitModeNatural"),
        ("vignetteIsEnable", 0),
    ]
    return NodeSpec(
        label="LOOK",
        enabled=enabled,
        ofx_plugin_id=OFX_PLUGIN_FILM_LOOK,
        ofx_params=params,
        ofx_flags=(0, 0),
    )


def compute_aspect_crop(
    target_aspect: float,
    source_aspect: float = 16.0 / 9.0,
) -> tuple[float, float, float, float]:
    """Return `(cropT, cropB, cropL, cropR)` normalized crop amounts for a target ratio."""
    if target_aspect <= 0.0 or source_aspect <= 0.0:
        return (0.0, 0.0, 0.0, 0.0)
    if target_aspect > source_aspect + 1e-4:
        v = max(0.0, min(0.45, (1.0 - (source_aspect / target_aspect)) / 2.0))
        v = round(v, 5)
        return (v, v, 0.0, 0.0)
    if target_aspect < source_aspect - 1e-4:
        h = max(0.0, min(0.45, (1.0 - (target_aspect / source_aspect)) / 2.0))
        h = round(h, 5)
        return (0.0, 0.0, h, h)
    return (0.0, 0.0, 0.0, 0.0)


def make_ratio_spec(
    enabled: bool = True,
    *,
    aspect: str = "2.39",
    edge_softness: float = 0.0,
    source_aspect: float = 16.0 / 9.0,
) -> NodeSpec:
    """Create a verified native ResolveFX Transform (`1.4`) `RATIO` aspect matte NodeSpec."""
    target_ratio = ASPECT_RATIO_BY_ID.get(aspect, 2.39)
    crop_t, crop_b, crop_l, crop_r = compute_aspect_crop(target_ratio, source_aspect)
    return NodeSpec(
        label="RATIO",
        enabled=enabled,
        ofx_plugin_id=OFX_PLUGIN_TRANSFORM,
        ofx_params=[
            ("cropB", crop_b),
            ("cropL", crop_l),
            ("cropR", crop_r),
            ("cropT", crop_t),
            ("edgeSoftness", float(edge_softness)),
            ("isCrop", 1),
            ("resolvefxVersion", "1.4"),
        ],
        ofx_flags=(0, 0),
    )


def make_vignette_spec(
    enabled: bool = True,
    *,
    size: float | None = None,
    softness: float | None = None,
    transparency: float | None = None,
) -> NodeSpec:
    """Create a verified native ResolveFX Vignette (`1.2`) NodeSpec."""
    params: list[tuple[str, str | int | float]] = [("resolvefxVersion", "1.2")]
    if size is not None:
        params.append(("size", float(size)))
    if softness is not None:
        params.append(("softness", float(softness)))
    if transparency is not None:
        params.append(("transparency", float(transparency)))
    return NodeSpec(
        label="VIGNETTE",
        enabled=enabled,
        ofx_plugin_id=OFX_PLUGIN_VIGNETTE,
        ofx_params=params,
        ofx_flags=(1, 1),
    )


def verify_lossless_roundtrip(drx_path: Path) -> bool:
    """Verify `parse_fields -> serialize_fields` reproduces Body bytes identically."""
    xml = drx_path.read_text(encoding="utf-8")
    pb = decode_clip_body(xml)
    rebuilt = serialize_fields(parse_fields(pb))
    return pb == rebuilt

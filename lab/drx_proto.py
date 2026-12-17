"""Lossless DaVinci Resolve 20.3.2+ .drx Protobuf wire codec and safe node merger.

Every tag, param ID, and ResolveFX identifier in this module was verified
directly against real `.drx` exports captured from DaVinci Resolve Studio
20.3.2.9 in `lab/drx_diff.py`.

Zero DCTL, zero LUTs, zero external dependencies (uses Python 3.14 stdlib
`compression.zstd`).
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

# Canonical Nodecraft-managed labels in strict DWG color-science order.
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

# Verified Resolve 20.3.2 Corrector parameter IDs (node.f9.f1.f6.f2.f3[*]).
PARAM_SATURATION = 100663301        # f32 (entry.f2.f1)
PARAM_SLOPE_R = 100663325           # f32 (entry.f2.f1)
PARAM_SLOPE_G = 100663326           # f32 (entry.f2.f1)
PARAM_SLOPE_B = 100663327           # f32 (entry.f2.f1)
PARAM_RGB_MIXER_MODE = 2248147110   # varint (entry.f2.f2): 4 = Monochrome
PARAM_PIVOT = 2248147136            # f32 (entry.f2.f1)
PARAM_CONTRAST = 2248147137         # f32 (entry.f2.f1)
PARAM_HIGHLIGHTS = 2248147216       # f32 (entry.f2.f1)
PARAM_SHADOWS = 2248147217          # f32 (entry.f2.f1)
PARAM_TEMP = 2248147221             # f32 (entry.f2.f1)
PARAM_TINT = 2248147222             # f32 (entry.f2.f1)
PARAM_COLOR_SLICE_SAT = 2248148486  # nested message (entry.f2.f24.f1[0..6])

# Verified Resolve 20.3.2 Node metadata IDs (node.f10.f1[*]).
META_NODE_ENABLED = 3221225473      # {f2: 2} enabled, {f2: 0} disabled
META_OFX_PLUGIN_ID = 3221225545     # {f5: str}
META_OFX_INSTANCE_ID = 3221225566   # {f5: str}
META_OFX_FLAG_A = 3221225571        # {f4: varint}
META_OFX_PARAMS = 3221225607        # {f21: OfxParamBag}
META_OFX_FLAG_B = 3221225682        # {f4: varint}
META_COLOR_SLICE_ACTIVE = 3221225692  # {f4: 1}

OFX_MAGIC_VER = 5195353
NODE_TYPE_CORRECTOR = 44
NODE_DEFAULT_ORDER_BYTES = bytes.fromhex("0304050612")
NODE_SPACING_X = 256
NODE_DEFAULT_X = 190
NODE_DEFAULT_Y = 180


@dataclass
class RawField:
    """Single lossless Protobuf wire field."""

    field_no: int
    wire_type: int
    value: int | bytes  # varint int for wire 0; raw bytes for wire 1/2/5


def encode_varint(val: int) -> bytes:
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
    """Parse one Protobuf message level without touching nested payload bytes."""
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
    """Serialize RawField list back to exact Protobuf wire bytes."""
    out = bytearray()
    for f in fields:
        out.extend(encode_varint((f.field_no << 3) | f.wire_type))
        if f.wire_type == 0:
            assert isinstance(f.value, int)
            out.extend(encode_varint(f.value))
        elif f.wire_type == 2:
            assert isinstance(f.value, (bytes, bytearray))
            out.extend(encode_varint(len(f.value)))
            out.extend(f.value)
        elif f.wire_type in (1, 5):
            assert isinstance(f.value, (bytes, bytearray))
            out.extend(f.value)
        else:
            raise ValueError(f"Unsupported wire type {f.wire_type}")
    return bytes(out)


def _varint_field(field_no: int, val: int) -> RawField:
    return RawField(field_no, 0, val)


def _f32_field(field_no: int, val: float) -> RawField:
    return RawField(field_no, 5, struct.pack("<f", float(val)))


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


@dataclass
class NodeSpec:
    """Declarative native node specification for safe merging into a .drx graph."""

    label: str
    float_params: dict[int, float] = field(default_factory=dict)
    int_params: dict[int, int] = field(default_factory=dict)
    enabled: bool = True
    ofx_plugin_id: str | None = None
    ofx_params: list[tuple[str, str | int]] = field(default_factory=list)
    ofx_flags: tuple[int, int] = (0, 0)  # (flag_a, flag_b)


def _encode_param_entry(param_id: int, value: float | int) -> RawField:
    if isinstance(value, bool):
        val_msg = [_varint_field(2, int(value))]
    elif isinstance(value, int):
        val_msg = [_varint_field(2, value)]
    else:
        val_msg = [_f32_field(1, float(value))]
    return _msg_field(3, [_varint_field(1, param_id), _msg_field(2, val_msg)])


def _upsert_node_params(
    existing_f9_bytes: bytes | None,
    float_params: dict[int, float],
    int_params: dict[int, int],
) -> bytes:
    """Update specific param IDs inside node.f9 while preserving all other params."""
    f9_fields = parse_fields(existing_f9_bytes) if existing_f9_bytes else []
    if not any(f.field_no == 2 for f in f9_fields):
        f9_fields.append(_bytes_field(2, NODE_DEFAULT_ORDER_BYTES))

    if not float_params and not int_params:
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
        param_map[pid] = _encode_param_entry(pid, float(fval))
    for pid, ival in int_params.items():
        param_map[pid] = _encode_param_entry(pid, int(ival))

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
    """Update node.f10 metadata (enabled flag and optional native ResolveFX block)."""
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

    # Enabled/disabled flag: 2 = enabled, 0 = disabled
    meta_map[META_NODE_ENABLED] = _msg_field(
        1,
        [
            _varint_field(1, META_NODE_ENABLED),
            _msg_field(2, [_varint_field(2, 2 if spec.enabled else 0)]),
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
            if isinstance(pval, int):
                pv_msg = [_varint_field(3, pval)]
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
        nfields = _set_or_replace(nfields, _str_field(6, spec.label))
        nfields = _set_or_replace(nfields, _bytes_field(9, f9_bytes))
        nfields = _set_or_replace(nfields, _bytes_field(10, f10_bytes))
        nfields = _set_or_replace(nfields, _varint_field(12, rev))
        nfields.sort(key=lambda x: x.field_no)
        return serialize_fields(nfields)

    f9_bytes = _upsert_node_params(None, spec.float_params, spec.int_params)
    f10_bytes = _upsert_node_meta(None, node_id, spec)
    nfields = [
        _varint_field(1, node_id),
        _varint_field(2, ordinal),
        _varint_field(4, pos_x),
        _varint_field(5, pos_y),
        _str_field(6, spec.label),
        _varint_field(7, 1),
        _varint_field(8, NODE_TYPE_CORRECTOR),
        _bytes_field(9, f9_bytes),
        _bytes_field(10, f10_bytes),
        _varint_field(12, rev),
    ]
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


CLIP_BODY_RE = re.compile(
    r"(<pClipFullVer>.*?<ListMgt::LmVersion\b[^>]*>.*?<HasCorrection>)(.*?)(</HasCorrection>.*?<Body>)(.*?)(</Body>.*?</ListMgt::LmVersion>.*?</pClipFullVer>)",
    re.DOTALL,
)
DBID_ATTR_RE = re.compile(r'DbId="[0-9a-fA-F-]+"')
CLIP_THUMBS_RE = re.compile(r"<ClipThumbnails>.*?</ClipThumbnails>|<ClipThumbnails/>", re.DOTALL)


def decode_clip_body(drx_xml: str) -> bytes:
    """Extract and decompress `pClipFullVer/.../Body` from raw .drx XML."""
    m = CLIP_BODY_RE.search(drx_xml)
    if not m:
        raise ValueError("Could not locate <pClipFullVer> <Body> inside .drx XML.")
    raw = bytes.fromhex(m.group(4).strip())
    if len(raw) < 5 or raw[0] != ZSTD_PREFIX or raw[1:5] != ZSTD_MAGIC:
        raise ValueError(f"Unexpected <Body> header: {raw[:8].hex()}")
    return zstd.decompress(raw[1:])


def replace_clip_body(drx_xml: str, pb_bytes: bytes, has_correction: bool = True) -> str:
    """Surgically replace `pClipFullVer` Body/HasCorrection, refresh DbIds, clear ClipThumbnails."""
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
    """Merge Nodecraft NodeSpecs into a .drx graph while preserving all user nodes.

    Existing nodes whose label is NOT in `MANAGED_LABELS` are preserved intact
    (along with all internal edges between them). Nodecraft nodes are ordered
    strictly by `MANAGED_ORDER`, placed to the right of user nodes, and wired
    serially from the tail user node.

    When `keep_missing_managed=True`, existing managed nodes omitted from
    `specs` are retained in place alongside updated/new specs.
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
            f3 = _get_first(pf, 3)
            if f3 and f3.wire_type == 2 and isinstance(f3.value, bytes):
                for cf in parse_fields(f3.value):
                    if cf.field_no in (1, 3, 4) and cf.wire_type == 0 and isinstance(cf.value, int):
                        max_id = max(max_id, cf.value)
        elif gf.field_no in (1, 12):
            if gf.field_no == 12 and isinstance(gf.value, int):
                old_rev = max(old_rev, gf.value // 2)
        else:
            other_graph_fields.append(gf)

    # Separate user nodes vs existing Nodecraft-managed nodes
    user_nodes: list[tuple[int, str, int, int, bytes]] = []
    existing_nc: dict[str, tuple[int, bytes]] = {}
    for nid, label, nx, ny, raw_bytes in existing_nodes:
        if label in MANAGED_LABELS:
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

    user_tail_id: int | None = None
    start_x = NODE_DEFAULT_X
    start_y = NODE_DEFAULT_Y
    if user_nodes:
        tails = [n for n in user_nodes if n[0] not in user_sources] or user_nodes
        tail = max(tails, key=lambda n: (n[2], n[0]))
        user_tail_id = tail[0]
        max_user_x = max(n[2] for n in user_nodes)
        start_x = max_user_x + NODE_SPACING_X
        start_y = tail[3]

    spec_by_label: dict[str, NodeSpec | None] = {s.label: s for s in specs}
    if keep_missing_managed:
        for lbl in existing_nc:
            if lbl not in spec_by_label:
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

    final_edges: list[RawField] = list(preserved_user_edges)
    chain: list[int] = ([] if user_tail_id is None else [user_tail_id]) + nc_ids
    for a, b in zip(chain, chain[1:]):
        final_edges.append(_make_edge(a, b, next_id))
        next_id += 1

    total_nodes = len(final_node_fields)
    if total_nodes == 0:
        raise ValueError("Resulting node graph would be empty.")

    # Always allocate port IDs strictly after all node IDs (node_ids < in_id < out_id).
    in_id = next_id
    next_id += 1
    out_id = next_id
    next_id += 1

    head_id = user_nodes[0][0] if user_nodes else nc_ids[0]
    tail_id = nc_ids[-1] if nc_ids else user_nodes[-1][0]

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

    selected_id = nc_ids[0] if nc_ids else user_nodes[0][0]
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


def rename_node_in_drx(source_drx_xml: str, target_ordinal: int, new_label: str) -> str:
    """Rename a node by 1-based ordinal (used in tests for creating named user nodes)."""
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
    """Decode every node's label, enable state, scalar params, and OFX metadata from .drx."""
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

        f9 = _get_first(nf, 9)
        if f9 and isinstance(f9.value, bytes):
            f1 = _get_first(parse_fields(f9.value), 1)
            if f1 and isinstance(f1.value, bytes):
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
                            if f32_f and f32_f.wire_type == 5 and isinstance(f32_f.value, bytes):
                                float_params[pid] = round(struct.unpack("<f", f32_f.value)[0], 5)
                            elif var_f and var_f.wire_type == 0 and isinstance(var_f.value, int):
                                int_params[pid] = var_f.value

        enabled = True
        ofx_plugin_id: str | None = None
        ofx_params: dict[str, str | int] = {}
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
                                sv = _get_first(pvv, 5)
                                iv = _get_first(pvv, 3)
                                if sv and isinstance(sv.value, bytes):
                                    ofx_params[pname] = sv.value.decode("utf-8", errors="replace")
                                elif iv and isinstance(iv.value, int):
                                    ofx_params[pname] = iv.value

        nodes_out.append(
            {
                "id": _get_varint(nf, 1, 0),
                "ordinal": _get_varint(nf, 2, 0),
                "x": _get_varint(nf, 4, 0),
                "y": _get_varint(nf, 5, 0),
                "label": _get_str(nf, 6, ""),
                "enabled": enabled,
                "float_params": float_params,
                "int_params": int_params,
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
) -> NodeSpec:
    """Create a verified native ResolveFX Color Space Transform NodeSpec."""
    return NodeSpec(
        label=label,
        ofx_plugin_id="com.blackmagicdesign.resolvefx.colorspacetransformv2",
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


def verify_lossless_roundtrip(drx_path: Path) -> bool:
    """Verify parse_fields -> serialize_fields reproduces Body bytes identically."""
    xml = drx_path.read_text(encoding="utf-8")
    pb = decode_clip_body(xml)
    rebuilt = serialize_fields(parse_fields(pb))
    return pb == rebuilt

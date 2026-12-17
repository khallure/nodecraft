"""Gate 2: Real DaVinci Resolve .drx XML, Zstd, Protobuf & Binary Blob Diff Lab.

Zero-guesswork inspection and diff tool for real `.drx` files exported directly
from DaVinci Resolve Studio 20.3.2+.

Handles Resolve 20.3.2 `.drx` structure:
- XML tags containing `::` (e.g. `<Gallery::GyStill>`, `<ListMgt::LmVersion>`).
- `FieldsBlob` binary payloads.
- `<Body>` hex blobs (`0x81` prefix + Zstandard frame -> Protobuf wire message).
- Generic binary/hex/base64 diffing and recursive Protobuf wire tree decoding.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import difflib
import json
import math
import re
import struct
import xml.etree.ElementTree as ET
from compression import zstd
from dataclasses import dataclass
from pathlib import Path
from typing import Any

HEX_RE = re.compile(r"^[0-9a-fA-F]+$")
B64_RE = re.compile(r"^[A-Za-z0-9+/=\s]+$")
COLON_MARKER = "__NC_COLON__"
ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"


@dataclass(frozen=True)
class BlobDecoded:
    encoding: str
    raw_bytes: bytes
    wrapper: str = "raw"


def parse_resolve_xml(path: Path) -> ET.Element:
    """Parse Resolve .drx XML, escaping `Namespace::Tag` colons safely."""
    raw = path.read_text(encoding="utf-8")
    sanitized = re.sub(
        r"<(/?)([A-Za-z_][\w.-]*)::([A-Za-z_][\w.-]*)",
        rf"<\1\2{COLON_MARKER}\3",
        raw,
    )
    return ET.fromstring(sanitized)


def restore_tag(tag: str) -> str:
    """Restore escaped `::` in XML tag names for display."""
    return tag.replace(COLON_MARKER, "::")


def try_decode_blob(text: str) -> BlobDecoded | None:
    """Detect hex/base64 binary blobs and unwrap 0x81+zstd if present."""
    stripped = text.strip()
    if len(stripped) < 8:
        return None

    compact = "".join(stripped.split())
    raw_bytes: bytes | None = None
    encoding = ""

    if len(compact) % 2 == 0 and HEX_RE.match(compact):
        try:
            raw_bytes = bytes.fromhex(compact)
            encoding = "hex"
        except ValueError:
            raw_bytes = None
    elif len(compact) >= 24 and len(compact) % 4 == 0 and B64_RE.match(compact):
        try:
            decoded = base64.b64decode(compact, validate=True)
            non_printable = sum(1 for b in decoded if b < 9 or (13 < b < 32) or b > 126)
            if non_printable > 0:
                raw_bytes = decoded
                encoding = "base64"
        except (binascii.Error, ValueError):
            raw_bytes = None

    if raw_bytes is None:
        return None

    # Resolve 20.3.2 <Body> uses 0x81 followed by Zstandard frame
    if len(raw_bytes) >= 5 and raw_bytes[0] == 0x81 and raw_bytes[1:5] == ZSTD_MAGIC:
        try:
            return BlobDecoded(encoding, zstd.decompress(raw_bytes[1:]), wrapper="0x81+zstd")
        except Exception:
            pass
    if raw_bytes.startswith(ZSTD_MAGIC):
        try:
            return BlobDecoded(encoding, zstd.decompress(raw_bytes), wrapper="zstd")
        except Exception:
            pass

    return BlobDecoded(encoding, raw_bytes, wrapper="raw")


def _read_varint(buf: bytes, pos: int) -> tuple[int, int]:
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
            raise ValueError("varint overflow")
    raise ValueError("truncated varint")


def _is_plausible_text(data: bytes) -> str | None:
    if not data:
        return None
    if all(32 <= b <= 126 or b in (9, 10, 13) for b in data):
        try:
            return data.decode("ascii")
        except UnicodeDecodeError:
            return None
    try:
        txt = data.decode("utf-8")
        if txt and all(ch.isprintable() or ch in "\r\n\t" for ch in txt):
            return txt
    except UnicodeDecodeError:
        pass
    return None


def decode_protobuf_wire(buf: bytes, depth: int = 0) -> list[dict[str, Any]] | None:
    """Best-effort recursive Protobuf wire decoder (returns None if invalid wire bytes)."""
    if not buf or depth > 12:
        return None
    pos = 0
    fields: list[dict[str, Any]] = []
    try:
        while pos < len(buf):
            tag, pos = _read_varint(buf, pos)
            field_no = tag >> 3
            wire_type = tag & 0x07
            if field_no <= 0 or field_no > 536870911:
                return None

            entry: dict[str, Any] = {"field": field_no, "wire": wire_type}
            if wire_type == 0:  # varint
                val, pos = _read_varint(buf, pos)
                entry["varint"] = val
                if val > 0x7FFFFFFF and val >= 0xFFFFFFFF00000000:
                    entry["i32_signed"] = val - (1 << 64)
            elif wire_type == 1:  # 64-bit
                if pos + 8 > len(buf):
                    return None
                chunk = buf[pos : pos + 8]
                pos += 8
                f64 = struct.unpack("<d", chunk)[0]
                u64 = struct.unpack("<Q", chunk)[0]
                entry["u64"] = u64
                if math.isfinite(f64):
                    entry["f64"] = round(f64, 6)
                entry["hex"] = chunk.hex()
            elif wire_type == 2:  # length-delimited
                length, pos = _read_varint(buf, pos)
                if length < 0 or pos + length > len(buf):
                    return None
                chunk = buf[pos : pos + length]
                pos += length
                entry["len"] = length
                sub = decode_protobuf_wire(chunk, depth + 1) if length >= 2 else None
                txt = _is_plausible_text(chunk)
                if sub is not None:
                    entry["msg"] = sub
                elif txt is not None:
                    entry["str"] = txt
                else:
                    entry["hex"] = chunk.hex()
            elif wire_type == 5:  # 32-bit
                if pos + 4 > len(buf):
                    return None
                chunk = buf[pos : pos + 4]
                pos += 4
                f32 = struct.unpack("<f", chunk)[0]
                i32 = struct.unpack("<i", chunk)[0]
                entry["i32"] = i32
                if math.isfinite(f32):
                    entry["f32"] = round(f32, 6)
                entry["hex"] = chunk.hex()
            else:
                return None
            fields.append(entry)
    except ValueError:
        return None
    return fields


def flatten_pb_paths(fields: list[dict[str, Any]], prefix: str = "") -> list[tuple[str, Any]]:
    """Flatten decoded protobuf fields into index-tagged path/value pairs for clean diffing."""
    items: list[tuple[str, Any]] = []
    seen: dict[int, int] = {}
    for f in fields:
        fno = f["field"]
        idx = seen.get(fno, 0)
        seen[fno] = idx + 1
        path = f"{prefix}.{fno}[{idx}]" if prefix else f"f{fno}[{idx}]"
        if "msg" in f:
            items.extend(flatten_pb_paths(f["msg"], path))
        elif "str" in f:
            items.append((path, {"str": f["str"]}))
        elif "f32" in f:
            items.append((path, {"f32": f["f32"], "hex": f["hex"]}))
        elif "f64" in f:
            items.append((path, {"f64": f["f64"], "hex": f["hex"]}))
        elif "varint" in f:
            items.append((path, {"varint": f["varint"]}))
        else:
            items.append((path, {"hex": f.get("hex", ""), "len": f.get("len")}))
    return items


def diff_protobuf(a: bytes, b: bytes) -> dict[str, Any] | None:
    """Decode and diff two protobuf payloads structurally when both parse cleanly."""
    pb_a = decode_protobuf_wire(a)
    pb_b = decode_protobuf_wire(b)
    if pb_a is None or pb_b is None:
        return None

    flat_a = flatten_pb_paths(pb_a)
    flat_b = flatten_pb_paths(pb_b)
    dict_a = dict(flat_a)
    dict_b = dict(flat_b)

    added = [{"path": k, "val": dict_b[k]} for k in dict_b if k not in dict_a]
    removed = [{"path": k, "val": dict_a[k]} for k in dict_a if k not in dict_b]
    changed = [
        {"path": k, "a": dict_a[k], "b": dict_b[k]}
        for k in dict_a
        if k in dict_b and dict_a[k] != dict_b[k]
    ]
    return {
        "pb_decoded": True,
        "len_a": len(a),
        "len_b": len(b),
        "added": added,
        "removed": removed,
        "changed": changed,
        "tree_a": pb_a,
        "tree_b": pb_b,
    }


def extract_nearby_strings(data: bytes, start: int, end: int, radius: int = 96) -> dict[str, list[str]]:
    """Extract readable ASCII and UTF-16BE/LE tokens near a byte range."""
    lo = max(0, start - radius)
    hi = min(len(data), end + radius)
    window = data[lo:hi]

    ascii_hits = [
        m.group(0).decode("ascii", errors="ignore")
        for m in re.finditer(rb"[A-Za-z0-9_.:/\-]{3,}", window)
    ]

    utf16be_hits = []
    for m in re.finditer(rb"(?:\x00[\x20-\x7e]){3,}", window):
        try:
            utf16be_hits.append(m.group(0).decode("utf-16-be"))
        except UnicodeDecodeError:
            pass

    utf16le_hits = []
    for m in re.finditer(rb"(?:[\x20-\x7e]\x00){3,}", window):
        try:
            utf16le_hits.append(m.group(0).decode("utf-16-le"))
        except UnicodeDecodeError:
            pass

    return {
        "ascii": ascii_hits[:12],
        "utf16be": utf16be_hits[:12],
        "utf16le": utf16le_hits[:12],
    }


def interpret_numeric(chunk: bytes) -> dict[str, Any]:
    """Decode small byte slice into numeric interpretations."""
    out: dict[str, Any] = {"hex": chunk.hex()}
    if len(chunk) == 4:
        out["f32_be"] = round(struct.unpack(">f", chunk)[0], 6)
        out["f32_le"] = round(struct.unpack("<f", chunk)[0], 6)
        out["i32_be"] = struct.unpack(">i", chunk)[0]
        out["i32_le"] = struct.unpack("<i", chunk)[0]
    elif len(chunk) == 8:
        out["f64_be"] = round(struct.unpack(">d", chunk)[0], 6)
        out["f64_le"] = round(struct.unpack("<d", chunk)[0], 6)
    elif len(chunk) == 1:
        out["u8"] = chunk[0]
    elif len(chunk) == 2:
        out["i16_be"] = struct.unpack(">h", chunk)[0]
        out["i16_le"] = struct.unpack("<h", chunk)[0]
    return out


def diff_binary_blobs(a: bytes, b: bytes, max_regions: int = 30) -> dict[str, Any]:
    """Compare two binary blobs (preferring protobuf diff if valid wire bytes)."""
    pb_diff = diff_protobuf(a, b)
    if pb_diff is not None:
        return pb_diff

    result: dict[str, Any] = {
        "pb_decoded": False,
        "len_a": len(a),
        "len_b": len(b),
        "same_length": len(a) == len(b),
        "regions": [],
    }

    if len(a) == len(b):
        diffs: list[tuple[int, int]] = []
        i = 0
        n = len(a)
        while i < n:
            if a[i] != b[i]:
                start = i
                while i < n:
                    if a[i] != b[i]:
                        i += 1
                    elif i + 1 < n and a[i + 1] != b[i + 1]:
                        i += 1
                    elif i + 2 < n and a[i + 2] != b[i + 2]:
                        i += 1
                    else:
                        break
                diffs.append((start, i))
            else:
                i += 1

        result["total_regions"] = len(diffs)
        for start, end in diffs[:max_regions]:
            span_a = a[start:end]
            span_b = b[start:end]
            region: dict[str, Any] = {
                "offset": f"0x{start:04x}..0x{end:04x}",
                "length": end - start,
                "a": interpret_numeric(span_a),
                "b": interpret_numeric(span_b),
                "nearby_strings_b": extract_nearby_strings(b, start, end),
            }
            if 1 <= (end - start) <= 8:
                for width, fmt_be, fmt_le, label_be, label_le in (
                    (4, ">f", "<f", "f32_be", "f32_le"),
                    (8, ">d", "<d", "f64_be", "f64_le"),
                ):
                    for fmt, label in ((fmt_be, label_be), (fmt_le, label_le)):
                        for shift in range(0, width - (end - start) + 1):
                            s = start - shift
                            e = s + width
                            if s >= 0 and e <= n:
                                val_a = struct.unpack(fmt, a[s:e])[0]
                                val_b = struct.unpack(fmt, b[s:e])[0]
                                if (
                                    math.isfinite(val_a)
                                    and math.isfinite(val_b)
                                    and abs(val_a) < 1e7
                                    and abs(val_b) < 1e7
                                    and (val_a != 0.0 or val_b != 0.0)
                                    and (abs(val_a) == 0.0 or abs(val_a) > 1e-6)
                                    and (abs(val_b) == 0.0 or abs(val_b) > 1e-6)
                                ):
                                    region.setdefault("candidate_floats", []).append(
                                        {
                                            "window": f"0x{s:04x}..0x{e:04x}",
                                            "type": label,
                                            "a": round(val_a, 6),
                                            "b": round(val_b, 6),
                                        }
                                    )
                                    break
            result["regions"].append(region)
    else:
        sm = difflib.SequenceMatcher(a=a, b=b, autojunk=False)
        opcodes = [op for op in sm.get_opcodes() if op[0] != "equal"]
        result["total_regions"] = len(opcodes)
        for tag, i1, i2, j1, j2 in opcodes[:max_regions]:
            region = {
                "op": tag,
                "a_range": f"0x{i1:04x}..0x{i2:04x} ({i2 - i1}B)",
                "b_range": f"0x{j1:04x}..0x{j2:04x} ({j2 - j1}B)",
                "a_preview": a[i1 : min(i2, i1 + 64)].hex(),
                "b_preview": b[j1 : min(j2, j1 + 64)].hex(),
                "nearby_strings_a": extract_nearby_strings(a, i1, i2),
                "nearby_strings_b": extract_nearby_strings(b, j1, j2),
            }
            result["regions"].append(region)

    return result


def build_xpath_map(root: ET.Element) -> dict[str, ET.Element]:
    """Assign stable indexed XPath keys using restored Resolve tag names."""
    mapping: dict[str, ET.Element] = {}

    def walk(elem: ET.Element, path: str) -> None:
        mapping[path] = elem
        counts: dict[str, int] = {}
        for child in elem:
            tag = restore_tag(child.tag)
            counts[tag] = counts.get(tag, 0) + 1
            walk(child, f"{path}/{tag}[{counts[tag]}]")

    walk(root, f"/{restore_tag(root.tag)}[1]")
    return mapping


def summarize_element(elem: ET.Element) -> dict[str, Any]:
    """Return compact metadata summary of an XML element."""
    text = (elem.text or "").strip()
    blob = try_decode_blob(text)
    summary: dict[str, Any] = {"tag": restore_tag(elem.tag), "attrib": dict(elem.attrib)}
    if blob:
        pb = decode_protobuf_wire(blob.raw_bytes)
        summary["blob"] = {
            "encoding": blob.encoding,
            "wrapper": blob.wrapper,
            "byte_length": len(blob.raw_bytes),
            "protobuf": pb if pb is not None else None,
            "strings": extract_nearby_strings(blob.raw_bytes, 0, min(len(blob.raw_bytes), 512), radius=512),
        }
    elif text:
        summary["text"] = text[:200] + ("..." if len(text) > 200 else "")
    summary["child_tags"] = [restore_tag(c.tag) for c in elem]
    return summary


def diff_drx(path_a: Path, path_b: Path) -> dict[str, Any]:
    """Compare two .drx files and report XML, protobuf, and binary blob differences."""
    root_a = parse_resolve_xml(path_a)
    root_b = parse_resolve_xml(path_b)

    map_a = build_xpath_map(root_a)
    map_b = build_xpath_map(root_b)

    keys_a = set(map_a.keys())
    keys_b = set(map_b.keys())

    added = sorted(keys_b - keys_a)
    removed = sorted(keys_a - keys_b)
    common = sorted(keys_a & keys_b)

    attrib_diffs: list[dict[str, Any]] = []
    text_diffs: list[dict[str, Any]] = []
    blob_diffs: list[dict[str, Any]] = []

    for xp in common:
        ea = map_a[xp]
        eb = map_b[xp]
        if ea.attrib != eb.attrib:
            attrib_diffs.append({"xpath": xp, "a": dict(ea.attrib), "b": dict(eb.attrib)})

        ta = (ea.text or "").strip()
        tb = (eb.text or "").strip()
        if ta != tb:
            # Skip noisy JPEG thumbnail Buffer byte-diffs
            if restore_tag(ea.tag) == "Buffer" and "/Vsr[1]/" in xp:
                text_diffs.append(
                    {
                        "xpath": xp,
                        "a": f"<JPEG Buffer {len(ta)//2}B>",
                        "b": f"<JPEG Buffer {len(tb)//2}B>",
                    }
                )
                continue

            ba = try_decode_blob(ta)
            bb = try_decode_blob(tb)
            if ba and bb:
                blob_diffs.append(
                    {
                        "xpath": xp,
                        "encoding": f"{ba.encoding}({ba.wrapper})->{bb.encoding}({bb.wrapper})",
                        "diff": diff_binary_blobs(ba.raw_bytes, bb.raw_bytes),
                    }
                )
            else:
                text_diffs.append(
                    {
                        "xpath": xp,
                        "a": ta[:240] + ("..." if len(ta) > 240 else ""),
                        "b": tb[:240] + ("..." if len(tb) > 240 else ""),
                    }
                )

    return {
        "file_a": path_a.name,
        "file_b": path_b.name,
        "root_tags": [restore_tag(root_a.tag), restore_tag(root_b.tag)],
        "counts": {
            "elements_a": len(map_a),
            "elements_b": len(map_b),
            "added": len(added),
            "removed": len(removed),
            "attrib_diffs": len(attrib_diffs),
            "text_diffs": len(text_diffs),
            "blob_diffs": len(blob_diffs),
        },
        "added": [{"xpath": xp, "summary": summarize_element(map_b[xp])} for xp in added[:60]],
        "removed": [{"xpath": xp, "summary": summarize_element(map_a[xp])} for xp in removed[:60]],
        "attrib_diffs": attrib_diffs,
        "text_diffs": text_diffs,
        "blob_diffs": blob_diffs,
    }


def inspect_drx(path: Path) -> dict[str, Any]:
    """Print structural outline of a single .drx XML file, decoding zstd/protobuf blobs."""
    root = parse_resolve_xml(path)
    xpath_map = build_xpath_map(root)

    tag_counts: dict[str, int] = {}
    blobs: list[dict[str, Any]] = []
    interesting_text: list[dict[str, Any]] = []

    for xp, elem in xpath_map.items():
        tag = restore_tag(elem.tag)
        tag_counts[tag] = tag_counts.get(tag, 0) + 1
        text = (elem.text or "").strip()
        if not text:
            continue
        if tag == "Buffer" and "/Vsr[1]/" in xp:
            interesting_text.append({"xpath": xp, "text": f"<JPEG Buffer {len(text)//2}B>"})
            continue
        blob = try_decode_blob(text)
        if blob:
            pb = decode_protobuf_wire(blob.raw_bytes)
            blobs.append(
                {
                    "xpath": xp,
                    "encoding": blob.encoding,
                    "wrapper": blob.wrapper,
                    "bytes": len(blob.raw_bytes),
                    "protobuf": pb if pb is not None else None,
                    "strings_sample": extract_nearby_strings(
                        blob.raw_bytes, 0, min(len(blob.raw_bytes), 256), radius=256
                    ),
                }
            )
        elif len(text) <= 180:
            interesting_text.append({"xpath": xp, "text": text})

    return {
        "file": path.name,
        "root_tag": restore_tag(root.tag),
        "root_attrib": dict(root.attrib),
        "total_elements": len(xpath_map),
        "tag_counts": dict(sorted(tag_counts.items())),
        "blob_count": len(blobs),
        "blobs": blobs[:40],
        "sample_text_nodes": interesting_text[:80],
    }


def print_human_diff(report: dict[str, Any]) -> None:
    """Render concise human-readable diff summary to stdout."""
    c = report["counts"]
    print(f"=== DRX DIFF: {report['file_a']} -> {report['file_b']} ===")
    print(
        f"Elements: {c['elements_a']} -> {c['elements_b']} | "
        f"+{c['added']} -{c['removed']} | "
        f"attrib:{c['attrib_diffs']} text:{c['text_diffs']} blob:{c['blob_diffs']}"
    )

    if report["added"]:
        print("\n[Added Elements]")
        for item in report["added"][:25]:
            print(f"  + {item['xpath']}  ({item['summary'].get('text', item['summary'].get('child_tags', ''))})")

    if report["removed"]:
        print("\n[Removed Elements]")
        for item in report["removed"][:25]:
            print(f"  - {item['xpath']}")

    if report["attrib_diffs"]:
        print("\n[Attribute Diffs]")
        for item in report["attrib_diffs"][:25]:
            print(f"  ~ {item['xpath']}: {item['a']} -> {item['b']}")

    if report["text_diffs"]:
        print("\n[Text Diffs]")
        for item in report["text_diffs"]:
            print(f"  * {item['xpath']}")
            print(f"      A: {item['a']}")
            print(f"      B: {item['b']}")

    if report["blob_diffs"]:
        print("\n[Binary / Protobuf Blob Diffs]")
        for item in report["blob_diffs"]:
            d = item["diff"]
            if d.get("pb_decoded"):
                print(
                    f"  # {item['xpath']} ({item['encoding']}, PROTOBUF {d['len_a']}B -> {d['len_b']}B)"
                )
                for ch in d["changed"][:40]:
                    print(f"      ~ {ch['path']}: {ch['a']} -> {ch['b']}")
                for ad in d["added"][:60]:
                    print(f"      + {ad['path']}: {ad['val']}")
                for rm in d["removed"][:40]:
                    print(f"      - {rm['path']}: {rm['val']}")
                continue

            print(
                f"  # {item['xpath']} ({item['encoding']}, "
                f"{d['len_a']}B -> {d['len_b']}B, regions={d.get('total_regions', 0)})"
            )
            for reg in d["regions"][:15]:
                if d["same_length"]:
                    print(f"      @ {reg['offset']} ({reg['length']}B): A={reg['a']} -> B={reg['b']}")
                    if reg.get("candidate_floats"):
                        print(f"        candidates: {reg['candidate_floats']}")
                    strings = reg.get("nearby_strings_b", {})
                    hits = strings.get("utf16be") or strings.get("utf16le") or strings.get("ascii")
                    if hits:
                        print(f"        nearby: {hits[:8]}")
                else:
                    print(f"      [{reg['op']}] A={reg['a_range']} -> B={reg['b_range']}")
                    strings = reg.get("nearby_strings_b", {})
                    hits = strings.get("utf16be") or strings.get("utf16le") or strings.get("ascii")
                    if hits:
                        print(f"        nearby_b: {hits[:8]}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect and diff DaVinci Resolve .drx files.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_inspect = sub.add_parser("inspect", help="Inspect XML structure and blobs of a single .drx")
    p_inspect.add_argument("file", type=Path)
    p_inspect.add_argument("--json-out", type=Path, default=None)

    p_diff = sub.add_parser("diff", help="Diff two .drx files (baseline vs modified)")
    p_diff.add_argument("baseline", type=Path)
    p_diff.add_argument("modified", type=Path)
    p_diff.add_argument("--json-out", type=Path, default=None)

    p_batch = sub.add_parser("batch", help="Diff all .drx files in a folder against a baseline .drx")
    p_batch.add_argument("baseline", type=Path)
    p_batch.add_argument("folder", type=Path)
    p_batch.add_argument("--json-out", type=Path, default=None)

    args = parser.parse_args()

    if args.cmd == "inspect":
        report = inspect_drx(args.file)
        if args.json_out:
            args.json_out.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps(report, indent=2))
        return 0

    if args.cmd == "diff":
        report = diff_drx(args.baseline, args.modified)
        if args.json_out:
            args.json_out.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print_human_diff(report)
        return 0

    if args.cmd == "batch":
        reports = {}
        for candidate in sorted(args.folder.glob("*.drx")):
            if candidate.resolve() == args.baseline.resolve():
                continue
            rep = diff_drx(args.baseline, candidate)
            reports[candidate.name] = rep
            print_human_diff(rep)
            print()
        if args.json_out:
            args.json_out.write_text(json.dumps(reports, indent=2), encoding="utf-8")
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())

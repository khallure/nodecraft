"""Pure-Python camera LOG metadata auto-detection and flat-LOG pixel heuristics.

Detects camera LOG profiles (e.g., Panasonic V-Log, Sony S-Log3, ARRI LogC3/4,
Canon C-Log2/3, Apple Log, Blackmagic Gen 5, Fujifilm F-Log/2, RED Log3G10,
DJI D-Log, Nikon N-Log) from Resolve clip properties and QuickTime/MP4/MXF
metadata atoms without scanning video payloads or shelling out to binaries.
"""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nodecraft.engine.presets import CAMERA_PROFILE_BY_ID

_METADATA_ATOMS = frozenset({b"moov", b"meta", b"udta", b"uuid", b"XMP_"})
_QUICKTIME_EXTS = frozenset({".mov", ".mp4", ".m4v", ".qt"})

_XML_MANUFACTURER_RE = re.compile(r"<Manufacturer>\s*([^<]+?)\s*</Manufacturer>", re.IGNORECASE)
_XML_MODEL_RE = re.compile(r"<ModelName>\s*([^<]+?)\s*</ModelName>", re.IGNORECASE)
_XML_GAMMA_RE = re.compile(r"<CaptureGamma>\s*([^<]+?)\s*</CaptureGamma>", re.IGNORECASE)
_XML_GAMUT_RE = re.compile(r"<CaptureGamut>\s*([^<]+?)\s*</CaptureGamut>", re.IGNORECASE)


@dataclass(frozen=True)
class CameraDetectionResult:
    """Result of automatic camera LOG profile detection."""

    profile_id: str | None = None
    camera_label: str = ""
    source: str = "none"

    @property
    def is_log(self) -> bool:
        return bool(self.profile_id and self.profile_id != "rec709")


def extract_mov_moov_metadata_bytes(
    file_path: Path,
    max_bytes: int = 4 * 1024 * 1024,
) -> bytes:
    """Walk top-level QuickTime/ISO-BMFF atoms in O(1) seek steps, skipping `mdat`."""
    try:
        size = file_path.stat().st_size
    except OSError:
        return b""

    collected = bytearray()
    try:
        with file_path.open("rb") as fh:
            pos = 0
            while pos + 8 <= size and len(collected) < max_bytes:
                fh.seek(pos)
                hdr = fh.read(8)
                if len(hdr) < 8:
                    break
                atom_size, atom_type = struct.unpack(">I4s", hdr)
                header_len = 8
                if atom_size == 1:
                    ext = fh.read(8)
                    if len(ext) < 8:
                        break
                    atom_size = struct.unpack(">Q", ext)[0]
                    header_len = 16
                elif atom_size == 0:
                    atom_size = size - pos

                if atom_size < header_len:
                    break

                if atom_type in _METADATA_ATOMS:
                    payload_size = atom_size - header_len
                    remaining = max_bytes - len(collected)
                    to_read = min(payload_size, remaining)
                    if to_read > 0:
                        collected.extend(fh.read(to_read))

                pos += atom_size
    except OSError:
        return bytes(collected)
    return bytes(collected)


def _extract_mxf_metadata_bytes(file_path: Path, chunk_bytes: int = 512 * 1024) -> bytes:
    """Read header and footer chunks from an MXF container cleanly."""
    try:
        size = file_path.stat().st_size
        with file_path.open("rb") as fh:
            head = fh.read(chunk_bytes)
            if size <= chunk_bytes:
                return head
            tail_offset = max(chunk_bytes, size - chunk_bytes)
            fh.seek(tail_offset)
            tail = fh.read(chunk_bytes)
            return head + b"\n" + tail
    except OSError:
        return b""


def _build_camera_label(
    text: str,
    profile_id: str,
    fallback_suffix: str,
) -> str:
    m_mfg = _XML_MANUFACTURER_RE.search(text)
    m_mdl = _XML_MODEL_RE.search(text)
    m_gam = _XML_GAMMA_RE.search(text)
    m_gmt = _XML_GAMUT_RE.search(text)

    parts: list[str] = []
    if m_mfg:
        parts.append(m_mfg.group(1).strip())
    if m_mdl:
        mdl = m_mdl.group(1).strip()
        if not parts or mdl.lower() not in parts[0].lower():
            parts.append(mdl)

    gamma_txt = m_gam.group(1).strip() if m_gam else ""
    gamut_txt = m_gmt.group(1).strip() if m_gmt else ""
    if gamma_txt and gamut_txt:
        suffix = f"{gamma_txt} / {gamut_txt}"
    elif gamma_txt:
        suffix = gamma_txt
    else:
        suffix = fallback_suffix

    if parts:
        return f"{' '.join(parts)} ({suffix})"

    prof = CAMERA_PROFILE_BY_ID.get(profile_id)
    return prof.display_name if prof is not None else suffix


def detect_camera_profile_from_metadata_text(
    text: str,
    *,
    source: str = "file_metadata",
) -> CameraDetectionResult:
    """Parse camera LOG XML/property markers into a verified Nodecraft profile ID."""
    if not text:
        return CameraDetectionResult()

    norm = text.lower()
    m_gam = _XML_GAMMA_RE.search(text)
    m_gmt = _XML_GAMUT_RE.search(text)
    gamma_val = m_gam.group(1).strip().lower() if m_gam else ""
    gamut_val = m_gmt.group(1).strip().lower() if m_gmt else ""

    profile_id: str | None = None
    fallback_suffix = ""

    # 1. Panasonic V-Log / V-Gamut
    if (
        "v-log" in gamma_val
        or "vlog" in gamma_val
        or "v-gamut" in gamut_val
        or re.search(r"\bv[- ]?log\b", norm)
        or re.search(r"\bv[- ]?gamut\b", norm)
        or "panasonic_vlog" in norm
    ):
        profile_id = "panasonic_vlog"
        fallback_suffix = "V-Log / V-Gamut"

    # 2. Sony S-Log3 (S-Gamut3.Cine vs S-Gamut3)
    elif (
        "s-log3" in norm
        or "slog3" in norm
        or "s-gamut3" in norm
        or "sgamut3" in norm
    ):
        if "cine" in norm or "sgamut3cine" in norm or "s-gamut3.cine" in norm:
            profile_id = "sony_slog3_cine"
            fallback_suffix = "S-Log3 / S-Gamut3.Cine"
        else:
            profile_id = "sony_slog3"
            fallback_suffix = "S-Log3 / S-Gamut3"

    # 3. ARRI LogC4 / LogC3
    elif (
        "logc4" in norm
        or "log c4" in norm
        or "arri wide gamut 4" in norm
        or "arri_logc4" in norm
    ):
        profile_id = "arri_logc4"
        fallback_suffix = "ARRI LogC4"
    elif (
        re.search(r"\blog[- ]?c(?:3)?\b", norm)
        or "alexa" in norm
        or "arri_logc3" in norm
    ):
        profile_id = "arri_logc3"
        fallback_suffix = "ARRI LogC3"

    # 4. Canon Log 2 / Canon Log 3
    elif re.search(r"\b(?:canon\s*log\s*2|c[- ]?log\s*2)\b", norm):
        profile_id = "canon_clog2"
        fallback_suffix = "Canon Log 2"
    elif re.search(r"\b(?:canon\s*log\s*3|c[- ]?log\s*3)\b", norm):
        profile_id = "canon_clog3"
        fallback_suffix = "Canon Log 3"

    # 5. Apple Log
    elif "apple log" in norm or "applelog" in norm or "apple_log" in norm:
        profile_id = "apple_log"
        fallback_suffix = "Apple Log / Rec.2020"

    # 6. Fujifilm F-Log2 / F-Log
    elif re.search(r"\bf[- ]?log\s*2\b", norm):
        if "f-gamut c" in norm or "fgamut_c" in norm or "f-gamut-c" in norm or "fgamutc" in norm:
            profile_id = "fuji_flog2_c"
            fallback_suffix = "F-Log2 / F-Gamut C"
        else:
            profile_id = "fuji_flog2"
            fallback_suffix = "F-Log2 / Rec.2020"
    elif re.search(r"\bf[- ]?log\b", norm):
        profile_id = "fuji_flog"
        fallback_suffix = "F-Log / Rec.2020"

    # 7. Blackmagic Film Gen 5
    elif (
        "blackmagic film gen 5" in norm
        or "bmd film gen 5" in norm
        or "bmdfilm" in norm
        or ("gen 5" in norm and ("blackmagic" in norm or "bmd" in norm))
    ):
        profile_id = "bmd_gen5"
        fallback_suffix = "Blackmagic Film Gen 5"

    # 8. RED Log3G10 / REDWideGamutRGB
    elif "log3g10" in norm or "redwidegamutrgb" in norm or "red_log3g10" in norm:
        profile_id = "red_log3g10"
        fallback_suffix = "RED Log3G10"

    # 9. DJI D-Log / D-Gamut
    elif re.search(r"\bd[- ]?log\b", norm) or re.search(r"\bd[- ]?gamut\b", norm):
        profile_id = "dji_dlog"
        fallback_suffix = "DJI D-Log"

    # 10. Nikon N-Log
    elif re.search(r"\bn[- ]?log\b", norm):
        profile_id = "nikon_nlog"
        fallback_suffix = "Nikon N-Log"

    if profile_id is None or profile_id not in CAMERA_PROFILE_BY_ID:
        return CameraDetectionResult()

    label = _build_camera_label(text, profile_id, fallback_suffix)
    return CameraDetectionResult(profile_id=profile_id, camera_label=label, source=source)


def detect_camera_profile_from_file(file_path: Path | str) -> CameraDetectionResult:
    """Detect camera LOG profile directly from a media file's container metadata."""
    try:
        path = Path(file_path)
        if not path.is_file():
            return CameraDetectionResult()
    except OSError:
        return CameraDetectionResult()

    ext = path.suffix.lower()
    if ext == ".braw":
        prof = CAMERA_PROFILE_BY_ID["bmd_gen5"]
        return CameraDetectionResult("bmd_gen5", prof.display_name, "file_metadata")
    if ext == ".r3d":
        prof = CAMERA_PROFILE_BY_ID["red_log3g10"]
        return CameraDetectionResult("red_log3g10", prof.display_name, "file_metadata")

    if ext in _QUICKTIME_EXTS:
        raw = extract_mov_moov_metadata_bytes(path)
    elif ext == ".mxf":
        raw = _extract_mxf_metadata_bytes(path)
    else:
        raw = _extract_mxf_metadata_bytes(path, chunk_bytes=256 * 1024)

    if not raw:
        return CameraDetectionResult()

    text = raw.decode("latin-1", errors="ignore")
    return detect_camera_profile_from_metadata_text(text, source="file_metadata")


def detect_camera_profile_from_clip_properties(
    props: dict[str, Any] | None,
) -> CameraDetectionResult:
    """Inspect Resolve MediaPoolItem clip properties and fall back to source file atoms."""
    if not isinstance(props, dict) or not props:
        return CameraDetectionResult()

    prop_keys = (
        "Input Color Space",
        "Color Space",
        "Gamma",
        "Camera #",
        "Camera Type",
        "Clip Name",
    )
    snippets: list[str] = []
    for key in prop_keys:
        val = props.get(key)
        if val is not None:
            txt = str(val).strip()
            if txt:
                snippets.append(txt)

    if snippets:
        joined = " | ".join(snippets)
        from_props = detect_camera_profile_from_metadata_text(
            joined,
            source="clip_property",
        )
        if from_props.is_log:
            return from_props

    file_path = props.get("File Path") or props.get("Proxy Media Path")
    if file_path:
        from_file = detect_camera_profile_from_file(str(file_path))
        if from_file.is_log:
            return from_file

    return CameraDetectionResult()


def detect_flat_log_frame(stats: Any) -> bool:
    """Heuristic safety check for un-transformed flat LOG frames in ImageStats."""
    try:
        span = float(stats.p90_L) - float(stats.p10_L)
        p05 = float(stats.p05_L)
        p95 = float(stats.p95_L)
        p75_c = float(stats.p75_C)
    except (AttributeError, TypeError, ValueError):
        return False

    return (
        span < 0.30
        and p05 > 0.25
        and p95 < 0.86
        and p75_c < 0.042
    )

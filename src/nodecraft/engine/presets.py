"""Verified Camera CST preset catalog and cross-platform JSON user preset store.

Every Color Space and Gamma enum string in `CAMERA_PROFILES` and `OUTPUT_PROFILES`
was round-trip verified directly against DaVinci Resolve Studio 20.3.2.9 `.drx`
exports.
"""

from __future__ import annotations

import json
import os
import platform
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from nodecraft.engine.state import GradeState

PRESET_SCHEMA_VERSION = "1.0"
SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._ -]+")


@dataclass(frozen=True)
class CameraProfile:
    """Verified input camera color space / gamma mapping into DWG / Intermediate."""

    id: str
    display_name: str
    input_color_space: str | None  # None means skip CST IN (Rec.709 footage)
    input_gamma: str | None
    do_fwd_ootf: int = 0
    do_inv_ootf: int = 0

    @property
    def skips_cst_in(self) -> bool:
        return self.input_color_space is None or self.input_gamma is None


@dataclass(frozen=True)
class OutputProfile:
    """Verified DWG / Intermediate -> display delivery CST OUT mapping."""

    id: str
    display_name: str
    output_color_space: str
    output_gamma: str
    do_fwd_ootf: int = 1
    do_inv_ootf: int = 0


# All 15 LOG enum pairs verified via live Resolve 20.3.2.9 ApplyGradeFromDRX + ExportStills readback.
CAMERA_PROFILES: tuple[CameraProfile, ...] = (
    CameraProfile("rec709", "Rec.709 (Skip CST IN)", None, None),
    CameraProfile(
        "sony_slog3_cine",
        "Sony S-Log3 / S-Gamut3.Cine",
        "SGAMUT3CINE_COLORSPACE",
        "SONY_SLOG3_GAMMA",
    ),
    CameraProfile(
        "sony_slog3",
        "Sony S-Log3 / S-Gamut3",
        "SGAMUT3_COLORSPACE",
        "SONY_SLOG3_GAMMA",
    ),
    CameraProfile(
        "arri_logc3",
        "ARRI LogC3 / Wide Gamut 3",
        "ALEXA3_COLORSPACE",
        "LOGC_EI800_GAMMA",
    ),
    CameraProfile(
        "arri_logc4",
        "ARRI LogC4 / Wide Gamut 4",
        "ARRI_LOGC4_COLORSPACE",
        "LOGC4_EI800_GAMMA",
    ),
    CameraProfile(
        "canon_clog2",
        "Canon Log 2 / Cinema Gamut",
        "CANONLOG2_COLORSPACE",
        "CANONLOG2_GAMMA",
    ),
    CameraProfile(
        "canon_clog3",
        "Canon Log 3 / Cinema Gamut",
        "CANONLOG2_COLORSPACE",
        "CANONLOG3_GAMMA",
    ),
    CameraProfile(
        "panasonic_vlog",
        "Panasonic V-Log / V-Gamut",
        "VLOG_COLORSPACE",
        "PANASONIC_VLOG_GAMMA",
    ),
    CameraProfile(
        "apple_log",
        "Apple Log / Rec.2020",
        "REC2020_COLORSPACE",
        "APPLE_LOG_GAMMA",
    ),
    CameraProfile(
        "bmd_gen5",
        "Blackmagic Film Gen 5 / Wide Gamut",
        "BMDVIDEOV5_COLORSPACE",
        "BMDFILMV5_GAMMA",
    ),
    CameraProfile(
        "fuji_flog",
        "Fujifilm F-Log / Rec.2020",
        "REC2020_COLORSPACE",
        "FLOG_OETF_GAMMA",
    ),
    CameraProfile(
        "fuji_flog2",
        "Fujifilm F-Log2 / Rec.2020",
        "REC2020_COLORSPACE",
        "FLOG2_OETF_GAMMA",
    ),
    CameraProfile(
        "fuji_flog2_c",
        "Fujifilm F-Log2 / F-Gamut C",
        "FGAMUT_C_COLORSPACE",
        "FLOG2_OETF_GAMMA",
    ),
    CameraProfile(
        "red_log3g10",
        "RED Log3G10 / REDWideGamutRGB",
        "RWG_COLORSPACE",
        "RED_LOG3G10_GAMMA",
    ),
    CameraProfile(
        "dji_dlog",
        "DJI D-Log / D-Gamut",
        "DGAMUT_COLORSPACE",
        "DJI_DLOG_GAMMA",
    ),
    CameraProfile(
        "nikon_nlog",
        "Nikon N-Log / Rec.2020",
        "REC2020_COLORSPACE",
        "NLOG_OETF_GAMMA",
    ),
)

CAMERA_PROFILE_BY_ID: dict[str, CameraProfile] = {p.id: p for p in CAMERA_PROFILES}

OUTPUT_PROFILES: tuple[OutputProfile, ...] = (
    OutputProfile(
        "rec709_g24",
        "Rec.709 / Gamma 2.4",
        "REC709_COLORSPACE",
        "TWOPOINTFOUR_GAMMA",
        do_fwd_ootf=1,
        do_inv_ootf=0,
    ),
    OutputProfile(
        "rec709_g22",
        "Rec.709 / Gamma 2.2",
        "REC709_COLORSPACE",
        "TWOPOINTTWO_GAMMA",
        do_fwd_ootf=1,
        do_inv_ootf=0,
    ),
    OutputProfile(
        "rec709_a",
        "Rec.709 / Rec.709-A (macOS)",
        "REC709_COLORSPACE",
        "REC709_APPLE_GAMMA",
        do_fwd_ootf=1,
        do_inv_ootf=0,
    ),
)

OUTPUT_PROFILE_BY_ID: dict[str, OutputProfile] = {p.id: p for p in OUTPUT_PROFILES}


def get_camera_profile(profile_id: str) -> CameraProfile:
    """Look up a verified CameraProfile by ID, falling back safely to Rec.709."""
    return CAMERA_PROFILE_BY_ID.get(profile_id, CAMERA_PROFILE_BY_ID["rec709"])


def get_output_profile(profile_id: str) -> OutputProfile:
    """Look up a verified OutputProfile by ID, falling back safely to Rec.709 2.4."""
    return OUTPUT_PROFILE_BY_ID.get(profile_id, OUTPUT_PROFILE_BY_ID["rec709_g24"])


def find_camera_profile_by_enums(input_cs: str | None, input_gamma: str | None) -> str:
    """Reverse-lookup a CameraProfile ID from Resolve `.drx` CST enums."""
    if not input_cs or not input_gamma:
        return "rec709"
    for p in CAMERA_PROFILES:
        if p.input_color_space == input_cs and p.input_gamma == input_gamma:
            return p.id
    return "rec709"


def find_output_profile_by_enums(output_cs: str | None, output_gamma: str | None) -> str:
    """Reverse-lookup an OutputProfile ID from Resolve `.drx` CST OUT enums."""
    if not output_cs or not output_gamma:
        return "rec709_g24"
    for p in OUTPUT_PROFILES:
        if p.output_color_space == output_cs and p.output_gamma == output_gamma:
            return p.id
    return "rec709_g24"


def default_presets_dir() -> Path:
    """Return cross-platform user config directory for Nodecraft JSON presets."""
    env_override = os.environ.get("NODECRAFT_PRESETS_DIR")
    if env_override:
        return Path(env_override).expanduser()

    system = platform.system()
    if system == "Windows":
        appdata = os.environ.get("APPDATA")
        base = Path(appdata) if appdata else (Path.home() / "AppData" / "Roaming")
        return base / "Nodecraft" / "presets"
    if system == "Darwin":
        return Path.home() / "Library" / "Application Support" / "Nodecraft" / "presets"

    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else (Path.home() / ".config")
    return base / "nodecraft" / "presets"


def _sanitize_preset_slug(name: str) -> str:
    cleaned = SAFE_NAME_RE.sub("", name.strip()).strip(" ._-")
    if not cleaned:
        raise ValueError("Preset name must contain at least one letter or digit.")
    return re.sub(r"\s+", "_", cleaned)[:64]


@dataclass(frozen=True)
class PresetMeta:
    """Lightweight preset listing record."""

    name: str
    slug: str
    path: Path
    updated_at: str
    description: str = ""


class PresetStore:
    """Cross-platform JSON user preset persistence."""

    def __init__(self, directory: Path | None = None) -> None:
        self.directory = Path(directory) if directory is not None else default_presets_dir()

    def ensure_dir(self) -> Path:
        self.directory.mkdir(parents=True, exist_ok=True)
        return self.directory

    def _path_for_name(self, name: str) -> tuple[str, Path]:
        slug = _sanitize_preset_slug(name)
        return slug, self.directory / f"{slug}.json"

    def list_presets(self) -> list[PresetMeta]:
        if not self.directory.exists():
            return []
        entries: list[PresetMeta] = []
        for path in sorted(self.directory.glob("*.json")):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(raw, dict) or "state" not in raw:
                    continue
                entries.append(
                    PresetMeta(
                        name=str(raw.get("name") or path.stem),
                        slug=path.stem,
                        path=path,
                        updated_at=str(raw.get("updated_at") or ""),
                        description=str(raw.get("description") or ""),
                    )
                )
            except (OSError, ValueError, TypeError):
                continue
        entries.sort(key=lambda m: m.name.lower())
        return entries

    def save_preset(self, name: str, state: GradeState, description: str = "") -> PresetMeta:
        display_name = name.strip()
        if not display_name:
            raise ValueError("Preset name cannot be empty.")
        slug, target = self._path_for_name(display_name)
        self.ensure_dir()
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        payload: dict[str, Any] = {
            "schema_version": PRESET_SCHEMA_VERSION,
            "name": display_name,
            "description": description.strip(),
            "updated_at": now,
            "state": state.clamped().to_dict(),
        }
        tmp_path = target.with_suffix(".json.tmp")
        tmp_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        tmp_path.replace(target)
        return PresetMeta(
            name=display_name,
            slug=slug,
            path=target,
            updated_at=now,
            description=description.strip(),
        )

    def load_preset(self, name_or_slug: str) -> GradeState:
        target = self._resolve_existing(name_or_slug)
        raw = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or not isinstance(raw.get("state"), dict):
            raise ValueError(f"Invalid Nodecraft preset file: {target.name}")
        return GradeState.from_dict(raw["state"])

    def delete_preset(self, name_or_slug: str) -> bool:
        try:
            target = self._resolve_existing(name_or_slug)
        except FileNotFoundError:
            return False
        target.unlink(missing_ok=True)
        return True

    def _resolve_existing(self, name_or_slug: str) -> Path:
        direct = self.directory / f"{name_or_slug}.json"
        if direct.is_file():
            return direct
        slug, slug_path = self._path_for_name(name_or_slug)
        if slug_path.is_file():
            return slug_path
        for meta in self.list_presets():
            if meta.name.lower() == name_or_slug.strip().lower() or meta.slug == slug:
                return meta.path
        raise FileNotFoundError(f"Preset not found: {name_or_slug!r}")

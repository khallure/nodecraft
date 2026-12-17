"""Unit tests for Fase 0: Camera LOG auto-detection and LOG-safe CST source capture."""

from __future__ import annotations

import struct
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

import _bootstrap  # noqa: F401
from nodecraft.engine.camera_detect import (
    detect_camera_profile_from_clip_properties,
    detect_camera_profile_from_file,
    detect_flat_log_frame,
    extract_mov_moov_metadata_bytes,
)
from nodecraft.engine.drx_engine import read_node_params
from nodecraft.engine.matcher import analyze_image, match_reference_to_grade
from nodecraft.engine.resolve_bridge import CST_LABELS, ResolveBridge
from nodecraft.engine.state import ColorManagementState

REPO_ROOT = Path(__file__).resolve().parents[1]
LAB_BASELINE_DRX = REPO_ROOT / "lab" / "exports" / "00_baseline.drx"
TEST_VLOG_MOV = REPO_ROOT / "GRADING TEST" / "QWELL" / "P1055548.MOV"


def _qt_atom(atom_type: bytes, payload: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(payload), atom_type) + payload


def _build_temp_mov(path: Path, metadata_payload: bytes, *, moov_after_mdat: bool = False) -> Path:
    ftyp = _qt_atom(b"ftyp", b"qt  \x00\x00\x00\x00qt  ")
    moov = _qt_atom(b"moov", _qt_atom(b"udta", metadata_payload))
    # 512 KB dummy video payload inside mdat so atom skipping is genuinely exercised
    mdat = _qt_atom(b"mdat", b"\x00" * (512 * 1024))
    blob = ftyp + (mdat + moov if moov_after_mdat else moov + mdat)
    path.write_bytes(blob)
    return path


class _MockAlbum:
    def __init__(self, drx_text: str) -> None:
        self._drx_text = drx_text

    def ExportStills(self, stills: list[Any], folder: str, prefix: str, fmt: str) -> bool:
        out = Path(folder) / f"{prefix}.0000.{fmt}"
        out.write_text(self._drx_text, encoding="utf-8")
        return True

    def DeleteStills(self, stills: list[Any]) -> bool:
        return True


class _MockGallery:
    def __init__(self, album: _MockAlbum) -> None:
        self._album = album

    def GetCurrentStillAlbum(self) -> _MockAlbum:
        return self._album


class _MockGraph:
    def __init__(self, labels: list[str], album: _MockAlbum) -> None:
        self.labels = list(labels)
        self.album = album
        self.enabled_calls: list[tuple[int, str, bool]] = []
        self.applied_drx_paths: list[str] = []

    def GetNumNodes(self) -> int:
        return len(self.labels)

    def GetNodeLabel(self, idx: int) -> str:
        return self.labels[idx - 1]

    def GetToolsInNode(self, idx: int) -> list[str]:
        return []

    def SetNodeEnabled(self, idx: int, enabled: bool) -> bool:
        self.enabled_calls.append((idx, self.labels[idx - 1], bool(enabled)))
        return True

    def ApplyGradeFromDRX(self, path: str, _grade_mode: int) -> bool:
        self.applied_drx_paths.append(path)
        xml = Path(path).read_text(encoding="utf-8")
        self.album._drx_text = xml
        decoded = read_node_params(xml)
        self.labels = [str(n.get("label") or f"Node {i + 1}") for i, n in enumerate(decoded)]
        return True


class _MockMediaPoolItem:
    def __init__(self, props: dict[str, str]) -> None:
        self._props = props

    def GetClipProperty(self) -> dict[str, str]:
        return dict(self._props)


class _MockItem:
    def __init__(self, graph: _MockGraph, props: dict[str, str] | None = None) -> None:
        self._graph = graph
        self._mpi = _MockMediaPoolItem(props or {})

    def GetName(self) -> str:
        return "P1055548.MOV"

    def GetNodeGraph(self) -> _MockGraph:
        return self._graph

    def GetMediaPoolItem(self) -> _MockMediaPoolItem:
        return self._mpi


class _MockTimeline:
    def __init__(self, item: _MockItem) -> None:
        self._item = item

    def GetName(self) -> str:
        return "Timeline 1"

    def GetCurrentVideoItem(self) -> _MockItem:
        return self._item

    def GrabStill(self) -> object:
        return object()


class _MockProject:
    def __init__(self, tl: _MockTimeline, gallery: _MockGallery) -> None:
        self._tl = tl
        self._gallery = gallery

    def GetName(self) -> str:
        return "MockLogProj"

    def GetCurrentTimeline(self) -> _MockTimeline:
        return self._tl

    def GetGallery(self) -> _MockGallery:
        return self._gallery

    def ExportCurrentFrameAsStill(self, file_path: str) -> bool:
        Image.new("RGB", (64, 36), (112, 128, 120)).save(file_path, format="JPEG")
        return True


class _MockPM:
    def __init__(self, proj: _MockProject) -> None:
        self._proj = proj

    def GetCurrentProject(self) -> _MockProject:
        return self._proj


class _MockResolve:
    def __init__(self, proj: _MockProject) -> None:
        self._pm = _MockPM(proj)

    def GetProjectManager(self) -> _MockPM:
        return self._pm


class CameraDetectAndLogBridgeTests(unittest.TestCase):
    def test_quicktime_atom_walker_handles_head_and_tail_moov(self) -> None:
        cases = [
            (
                "panasonic_vlog",
                False,
                b"<Manufacturer>Panasonic</Manufacturer><ModelName>DC-GH7</ModelName>"
                b"<CaptureGamma>V-Log</CaptureGamma><CaptureGamut>V-Gamut</CaptureGamut>",
                "DC-GH7",
            ),
            (
                "sony_slog3_cine",
                True,
                b"<Gamma>S-Log3</Gamma><Gamut>S-Gamut3.Cine</Gamut>",
                "S-Log3",
            ),
            (
                "arri_logc4",
                True,
                b"<ColorSpace>ARRI Wide Gamut 4</ColorSpace><Transfer>LogC4</Transfer>",
                "LogC4",
            ),
            (
                "canon_clog3",
                False,
                b"<Camera>Canon</Camera><Gamma>Canon Log 3</Gamma>",
                "Canon Log 3",
            ),
            (
                "apple_log",
                True,
                b"com.apple.quicktime.camera.colorTransfer=Apple Log",
                "Apple Log",
            ),
        ]
        with tempfile.TemporaryDirectory(prefix="nc_cam_detect_") as tmp:
            for idx, (expected_id, tail_moov, payload, label_sub) in enumerate(cases):
                mov_path = _build_temp_mov(
                    Path(tmp) / f"clip_{idx}.mov",
                    payload,
                    moov_after_mdat=tail_moov,
                )
                moov_bytes = extract_mov_moov_metadata_bytes(mov_path)
                self.assertGreater(len(moov_bytes), 0)
                self.assertNotIn(b"\x00" * 100000, moov_bytes)

                res = detect_camera_profile_from_file(mov_path)
                self.assertTrue(res.is_log)
                self.assertEqual(res.profile_id, expected_id)
                self.assertIn(label_sub, res.camera_label)

            rec_mov = _build_temp_mov(
                Path(tmp) / "rec709.mov",
                b"<CaptureGamma>Rec.709</CaptureGamma><CaptureGamut>BT.709</CaptureGamut>",
                moov_after_mdat=False,
            )
            rec_res = detect_camera_profile_from_file(rec_mov)
            self.assertFalse(rec_res.is_log)
            self.assertIsNone(rec_res.profile_id)

    def test_real_qwell_gh7_vlog_file_if_present(self) -> None:
        if not TEST_VLOG_MOV.is_file():
            self.skipTest("Local QWELL test footage not present in workspace.")
        t0 = time.perf_counter()
        res = detect_camera_profile_from_file(TEST_VLOG_MOV)
        elapsed = time.perf_counter() - t0
        self.assertEqual(res.profile_id, "panasonic_vlog")
        self.assertIn("DC-GH7", res.camera_label)
        self.assertTrue(res.is_log)
        self.assertLess(elapsed, 0.2)

    def test_detect_flat_log_frame_and_matcher_warning(self) -> None:
        # Synthetic flat V-Log-like image: compressed luma ~0.35..0.55 and low chroma
        xx = np.linspace(0.35, 0.54, 160, dtype=np.float64)
        flat_rgb = np.broadcast_to(xx[None, :, None], (90, 160, 3)).copy()
        flat_rgb[..., 1] += 0.015
        flat_stats = analyze_image(flat_rgb)
        self.assertTrue(detect_flat_log_frame(flat_stats))

        # Synthetic normal full-range Rec.709 image
        yy_x = np.linspace(0.03, 0.96, 160, dtype=np.float64)
        rec_rgb = np.broadcast_to(yy_x[None, :, None], (90, 160, 3)).copy()
        rec_rgb[0:45, 0:80] = [0.18, 0.52, 0.85]
        rec_rgb[45:90, 80:160] = [0.82, 0.42, 0.22]
        rec_stats = analyze_image(rec_rgb)
        self.assertFalse(detect_flat_log_frame(rec_stats))

        warn_res = match_reference_to_grade(
            flat_rgb,
            rec_rgb,
            base_color_management=ColorManagementState(input_profile="rec709"),
        )
        self.assertTrue(
            any("flat LOG footage" in line for line in warn_res.diagnostics.summary_lines)
        )

        ok_res = match_reference_to_grade(
            flat_rgb,
            rec_rgb,
            base_color_management=ColorManagementState(
                input_profile="panasonic_vlog",
                output_cst_enabled=True,
            ),
        )
        self.assertFalse(
            any("flat LOG footage" in line for line in ok_res.diagnostics.summary_lines)
        )

    def test_bridge_bypass_and_source_capture_preserve_cst_nodes(self) -> None:
        drx_text = LAB_BASELINE_DRX.read_text(encoding="utf-8") if LAB_BASELINE_DRX.is_file() else ""
        album = _MockAlbum(drx_text)
        labels = ["CST IN", "BASE", "TONE", "COLOR", "LOOK", "CST OUT", "GRAIN"]
        graph = _MockGraph(labels, album)
        props = {
            "Input Color Space": "Rec.709 (Scene)",
            "File Path": str(TEST_VLOG_MOV),
        }
        item = _MockItem(graph, props=props)
        proj = _MockProject(_MockTimeline(item), _MockGallery(album))
        bridge = ResolveBridge(
            resolve_provider=lambda: _MockResolve(proj),
            grab_settle_s=0.0,
            grab_retry_s=0.0,
            apply_settle_s=0.0,
        )

        # 1. Explicit exclude_labels skips CST IN & CST OUT
        _snap, affected = bridge.set_nodecraft_bypass(True, exclude_labels=CST_LABELS)
        self.assertEqual(affected, ["BASE", "TONE", "COLOR", "LOOK", "GRAIN"])
        self.assertTrue(
            all(lbl not in CST_LABELS for _idx, lbl, state in graph.enabled_calls if state is False)
        )

        # 2. capture_source_frame_for_matching never disables CST IN or CST OUT
        graph.enabled_calls.clear()
        restore_map = {lbl: True for lbl in labels}
        snap2, img = bridge.capture_source_frame_for_matching(
            bypass_existing_nodecraft=True,
            preserve_cst=True,
            required_cm=ColorManagementState(
                input_profile="panasonic_vlog",
                output_cst_enabled=True,
            ),
            restore_enabled_map=restore_map,
            settle_s=0.0,
        )
        self.assertEqual(img.size, (64, 36))
        self.assertEqual(snap2.managed_labels, labels)

        disabled_labels = [lbl for _idx, lbl, en in graph.enabled_calls if en is False]
        self.assertEqual(disabled_labels, ["BASE", "TONE", "COLOR", "LOOK", "GRAIN"])
        self.assertNotIn("CST IN", disabled_labels)
        self.assertNotIn("CST OUT", disabled_labels)

        restored_labels = [lbl for _idx, lbl, en in graph.enabled_calls if en is True]
        for creative in ("BASE", "TONE", "COLOR", "LOOK", "GRAIN"):
            self.assertIn(creative, restored_labels)

        # 3. detect_active_clip_camera reads clip properties (and file fallback if needed)
        props_sony = {"Input Color Space": "Sony S-Gamut3.Cine/S-Log3"}
        det_prop = detect_camera_profile_from_clip_properties(props_sony)
        self.assertEqual(det_prop.profile_id, "sony_slog3_cine")
        self.assertEqual(det_prop.source, "clip_property")

        det_active = bridge.detect_active_clip_camera()
        if TEST_VLOG_MOV.is_file():
            self.assertEqual(det_active.profile_id, "panasonic_vlog")
            self.assertEqual(det_active.source, "file_metadata")

    def test_capture_source_inserts_missing_cst_when_required(self) -> None:
        if not LAB_BASELINE_DRX.is_file():
            self.skipTest("lab/exports/00_baseline.drx not available.")
        album = _MockAlbum(LAB_BASELINE_DRX.read_text(encoding="utf-8"))
        graph = _MockGraph(["Node 1"], album)
        item = _MockItem(graph)
        proj = _MockProject(_MockTimeline(item), _MockGallery(album))
        bridge = ResolveBridge(
            resolve_provider=lambda: _MockResolve(proj),
            grab_settle_s=0.0,
            grab_retry_s=0.0,
            apply_settle_s=0.0,
        )

        snap, img = bridge.capture_source_frame_for_matching(
            bypass_existing_nodecraft=True,
            preserve_cst=True,
            required_cm=ColorManagementState(
                input_profile="panasonic_vlog",
                output_cst_enabled=True,
            ),
            settle_s=0.0,
        )
        self.assertEqual(img.size, (64, 36))
        self.assertEqual(len(graph.applied_drx_paths), 1)
        self.assertIn("CST IN", snap.label_index_map)
        self.assertIn("CST OUT", snap.label_index_map)
        # No CST node was ever disabled
        self.assertEqual([c for c in graph.enabled_calls if c[2] is False], [])


if __name__ == "__main__":
    unittest.main()

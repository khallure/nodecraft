"""Unit tests for JSON PresetStore, ResolveBridge error paths, and PySide6 panel."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from typing import Any

import _bootstrap  # noqa: F401
from nodecraft.engine.presets import PresetStore
from nodecraft.engine.resolve_bridge import (
    GalleryClosedError,
    ResolveBridge,
    ResolveUnavailableError,
)
from nodecraft.engine.state import (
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
    ToneState,
    VignetteState,
)


class _FakeAlbum:
    def __init__(self, export_ok: bool = False) -> None:
        self.export_ok = export_ok
        self.deleted: list[Any] = []

    def ExportStills(self, stills: list[Any], folder: str, prefix: str, fmt: str) -> bool:
        return self.export_ok

    def DeleteStills(self, stills: list[Any]) -> bool:
        self.deleted.extend(stills)
        return True


class _FakeGallery:
    def __init__(self, album: _FakeAlbum) -> None:
        self._album = album

    def GetCurrentStillAlbum(self) -> _FakeAlbum:
        return self._album


class _FakeGraph:
    def __init__(self, labels: list[str]) -> None:
        self.labels = labels
        self.enabled_calls: list[tuple[int, bool]] = []

    def GetNumNodes(self) -> int:
        return len(self.labels)

    def GetNodeLabel(self, idx: int) -> str:
        return self.labels[idx - 1]

    def GetToolsInNode(self, idx: int) -> list[str]:
        return []

    def SetNodeEnabled(self, idx: int, enabled: bool) -> bool:
        self.enabled_calls.append((idx, enabled))
        return True


class _FakeItem:
    def __init__(self, graph: _FakeGraph) -> None:
        self._graph = graph
        self.cdl_calls: list[dict[str, str]] = []

    def GetName(self) -> str:
        return "clip_01.mov"

    def GetNodeGraph(self) -> _FakeGraph:
        return self._graph

    def SetCDL(self, cdl: dict[str, str]) -> bool:
        self.cdl_calls.append(cdl)
        return set(cdl.keys()) == {"NodeIndex", "Slope", "Offset", "Power", "Saturation"}


class _FakeTimeline:
    def __init__(self, item: _FakeItem) -> None:
        self._item = item

    def GetName(self) -> str:
        return "Main"

    def GetCurrentVideoItem(self) -> _FakeItem:
        return self._item

    def GrabStill(self) -> object:
        return object()


class _FakeProject:
    def __init__(self, tl: _FakeTimeline, gallery: _FakeGallery) -> None:
        self._tl = tl
        self._gallery = gallery

    def GetName(self) -> str:
        return "TestProj"

    def GetCurrentTimeline(self) -> _FakeTimeline:
        return self._tl

    def GetGallery(self) -> _FakeGallery:
        return self._gallery

    def ExportCurrentFrameAsStill(self, file_path: str) -> bool:
        Path(file_path).write_bytes(b"\xff\xd8\xff\xe0MOCKJPEG\xff\xd9")
        return True


class _FakePM:
    def __init__(self, project: _FakeProject) -> None:
        self._project = project

    def GetCurrentProject(self) -> _FakeProject:
        return self._project


class _FakeResolve:
    def __init__(self, project: _FakeProject) -> None:
        self._pm = _FakePM(project)

    def GetProjectManager(self) -> _FakePM:
        return self._pm

    def GetVersionString(self) -> str:
        return "20.3.2.9"


class PresetStoreAndBridgeTests(unittest.TestCase):
    def test_preset_save_list_load_delete_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory(prefix="nc_presets_test_") as tmp:
            store = PresetStore(Path(tmp))
            self.assertEqual(store.list_presets(), [])

            state = GradeState(
                color_management=ColorManagementState(
                    input_profile="panasonic_vlog",
                    output_cst_enabled=True,
                    output_profile="rec709_a",
                ),
                base=BaseState(exposure_ev=-0.35, saturation=1.08, temp=180.0, tint=-4.5),
                tone=ToneState(contrast=1.15, pivot=0.45, highlights=-12.0, shadows=8.0),
                color_slice=ColorSliceState(
                    enabled=True,
                    bands={
                        "Red": ColorSliceBandState(hue=0.05, sat=1.10, density=0.15),
                        "Blue": ColorSliceBandState(hue=-0.04, sat=0.90, density=0.10),
                    },
                ),
                bw=BwState(enabled=False),
                film=FilmFxState(
                    halation=HalationState(enabled=True, strength=0.60, spread=0.40, threshold=0.25),
                    glow=GlowState(enabled=True, gain=0.65, spread=0.70, threshold=0.70, opacity=0.55),
                    grain=GrainState(enabled=True, strength=0.28, size=0.50, texture=0.65),
                    vignette=VignetteState(enabled=True, size=0.58, softness=0.62, opacity=0.75),
                ),
            )
            meta = store.save_preset("Warm Documentary 01", state, description="V-Log DWG base")
            self.assertTrue(meta.path.is_file())

            listed = store.list_presets()
            self.assertEqual(len(listed), 1)
            self.assertEqual(listed[0].name, "Warm Documentary 01")

            loaded = store.load_preset("Warm Documentary 01")
            self.assertEqual(loaded.to_dict(), state.clamped().to_dict())

            self.assertTrue(store.delete_preset("Warm Documentary 01"))
            self.assertFalse(store.delete_preset("Warm Documentary 01"))
            self.assertEqual(store.list_presets(), [])

    def test_bridge_gallery_closed_error_still_cleanup_and_jpeg_export(self) -> None:
        album = _FakeAlbum(export_ok=False)
        graph = _FakeGraph(["USER_MANUAL", "BASE", "BW"])
        item = _FakeItem(graph)
        project = _FakeProject(_FakeTimeline(item), _FakeGallery(album))
        bridge = ResolveBridge(
            resolve_provider=lambda: _FakeResolve(project),
            grab_settle_s=0.0,
            grab_retry_s=0.0,
            apply_settle_s=0.0,
        )

        # Live SetCDL sends all 5 required keys and never touches Gallery.
        bridge.set_base_cdl_live(0.5, 1.1)
        self.assertEqual(len(item.cdl_calls), 1)
        self.assertEqual(item.cdl_calls[0]["NodeIndex"], "2")
        self.assertEqual(item.cdl_calls[0]["Saturation"], "1.1000")

        # Instant SetNodeEnabled works directly without Gallery.
        bridge.set_module_enabled_live("BW", False)
        self.assertEqual(graph.enabled_calls, [(3, False)])

        # ExportCurrentFrameAsStill writes non-empty JPEG.
        with tempfile.TemporaryDirectory(prefix="nc_jpeg_test_") as tmp:
            saved = bridge.export_current_frame_jpeg(Path(tmp) / "frame_still")
            self.assertEqual(saved.suffix, ".jpg")
            self.assertTrue(saved.is_file() and saved.stat().st_size > 0)

        # Collapsed Gallery raises GalleryClosedError AND still deletes temp still.
        with self.assertRaises(GalleryClosedError):
            bridge.export_clip_drx()
        self.assertEqual(len(album.deleted), 1)

    def test_bridge_offline_error(self) -> None:
        bridge = ResolveBridge(resolve_provider=lambda: None)
        with self.assertRaises(ResolveUnavailableError):
            bridge.inspect_clip()

    def test_pyside6_main_window_offline_sanity(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6 import QtWidgets
        from nodecraft.ui.main_window import NodecraftMainWindow

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        self.assertIsNotNone(app)
        with tempfile.TemporaryDirectory(prefix="nc_ui_test_") as tmp:
            store = PresetStore(Path(tmp))
            bridge = ResolveBridge(resolve_provider=lambda: None)
            win = NodecraftMainWindow(bridge=bridge, preset_store=store, connect_on_start=False)
            demo = GradeState(
                color_management=ColorManagementState(
                    input_profile="sony_slog3_cine",
                    output_cst_enabled=True,
                ),
                base=BaseState(exposure_ev=0.5, saturation=1.1, temp=220.0, tint=6.0),
                tone=ToneState(contrast=1.18, pivot=0.42, highlights=-15.0, shadows=14.0),
                color_slice=ColorSliceState(
                    enabled=True,
                    bands={"Red": ColorSliceBandState(hue=0.10, sat=1.18, density=0.20)},
                ),
                film=FilmFxState(
                    halation=HalationState(enabled=True, strength=0.60),
                    grain=GrainState(enabled=True, strength=0.30),
                ),
            )
            win.apply_state_to_ui(demo)
            self.assertEqual(win.exp_slider.readout.text(), "+0.50")
            self.assertEqual(win.temp_slider.readout.text(), "+220")
            self.assertTrue(win.hal_check.isChecked())
            self.assertTrue(win.grain_check.isChecked())

            # Save preset directly from panel UI and verify combo updates.
            win.preset_name_edit.setText("UI Test Look")
            win._on_save_preset()
            self.assertEqual(win.preset_combo.currentText(), "UI Test Look")
            win.close()


if __name__ == "__main__":
    unittest.main()

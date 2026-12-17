"""Gate 4: 3-Control PySide6 Live Prototype for Nodecraft.

Controls 100% native DaVinci Resolve Color Page nodes:
1. Exposure  (-2.00 to +2.00 EV) -> live SetCDL Slope on native `BASE` node.
2. WB Temp   (-1000 to +1000)    -> debounced (150ms) .drx merge on `BASE` node.
3. BW Toggle (Monochrome)        -> instant SetNodeEnabled on native `BW` node
                                    (or .drx insertion on first activation).

Existing manual user nodes are preserved intact on every update.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from PySide6 import QtCore, QtGui, QtWidgets

from drx_proto import (
    PARAM_RGB_MIXER_MODE,
    PARAM_TEMP,
    NodeSpec,
    merge_nodecraft_nodes,
    rename_node_in_drx,
)
from runtime_check import load_resolve_module

DARK_STYLESHEET = """
QWidget {
    background-color: #1c1c1f;
    color: #d8d8de;
    font-family: "Segoe UI", "Inter", "SF Pro Text", sans-serif;
    font-size: 12px;
}
QFrame#Card {
    background-color: #242428;
    border: 1px solid #323238;
    border-radius: 8px;
}
QLabel#BrandTitle {
    font-size: 15px;
    font-weight: 600;
    color: #f0f0f5;
    letter-spacing: 0.4px;
}
QLabel#Badge {
    background-color: #2d2d33;
    color: #9e9ea8;
    border: 1px solid #3b3b44;
    border-radius: 4px;
    padding: 2px 7px;
    font-size: 10px;
}
QLabel#Muted {
    color: #8f8f99;
    font-size: 11px;
}
QLabel#ValueReadout {
    color: #e6e6ec;
    font-weight: 600;
    min-width: 58px;
}
QPushButton {
    background-color: #2d2d33;
    border: 1px solid #3e3e46;
    border-radius: 5px;
    padding: 4px 10px;
    color: #d8d8de;
}
QPushButton:hover {
    background-color: #36363e;
    border-color: #50505b;
}
QPushButton:pressed {
    background-color: #26262b;
}
QPushButton#ResetBtn {
    padding: 3px 0px;
}
QSlider::groove:horizontal {
    height: 4px;
    background: #35353d;
    border-radius: 2px;
}
QSlider::sub-page:horizontal {
    background: #4e80c8;
    border-radius: 2px;
}
QSlider::handle:horizontal {
    background: #d8d8de;
    border: 1px solid #4e80c8;
    width: 14px;
    height: 14px;
    margin: -5px 0;
    border-radius: 7px;
}
QCheckBox {
    spacing: 8px;
    font-weight: 500;
}
QCheckBox::indicator {
    width: 16px;
    height: 16px;
    border-radius: 4px;
    border: 1px solid #494954;
    background: #1c1c1f;
}
QCheckBox::indicator:checked {
    background: #4e80c8;
    border-color: #4e80c8;
}
"""


class ResolveBridge:
    """Thin, safe Resolve 20.3.2+ bridge for the 3-control prototype."""

    def __init__(self) -> None:
        self._dvr = load_resolve_module()
        self.resolve: Any = None
        self.connect()

    def connect(self) -> bool:
        self.resolve = self._dvr.scriptapp("Resolve")
        return self.resolve is not None

    def get_active_handles(self) -> tuple[Any, Any, Any, Any]:
        """Return (project, timeline, item, graph) or raise RuntimeError."""
        if self.resolve is None and not self.connect():
            raise RuntimeError("DaVinci Resolve Studio is not reachable.")
        pm = self.resolve.GetProjectManager()
        project = pm.GetCurrentProject() if pm else None
        if project is None:
            raise RuntimeError("No active Resolve project.")
        timeline = project.GetCurrentTimeline()
        if timeline is None:
            raise RuntimeError("No active Resolve timeline.")
        item = timeline.GetCurrentVideoItem()
        if item is None:
            raise RuntimeError("Move playhead over a clip on the Color page.")
        graph = item.GetNodeGraph()
        if graph is None:
            raise RuntimeError("Active clip has no node graph.")
        return project, timeline, item, graph

    def inspect_nodes(self) -> tuple[str, list[str], dict[str, int]]:
        """Return (clip_name, ordered_labels, label_to_1based_index)."""
        _proj, _tl, item, graph = self.get_active_handles()
        count = graph.GetNumNodes() or 0
        labels: list[str] = []
        index_map: dict[str, int] = {}
        for idx in range(1, count + 1):
            lbl = graph.GetNodeLabel(idx) or ""
            labels.append(lbl or f"Node {idx}")
            if lbl:
                index_map[lbl] = idx
        return item.GetName(), labels, index_map

    def export_clip_drx_text(self, project: Any, timeline: Any, out_dir: Path) -> str:
        """Grab temporary still, export .drx into out_dir, and delete still."""
        gallery = project.GetGallery()
        album = gallery.GetCurrentStillAlbum()
        if album is None:
            albums = gallery.GetGalleryStillAlbums()
            if not albums:
                raise RuntimeError("No Gallery Still album available.")
            album = albums[0]
            gallery.SetCurrentStillAlbum(album)

        still = timeline.GrabStill()
        if still is None:
            raise RuntimeError("GrabStill() returned None. Ensure Color page is active.")

        ok = False
        try:
            for attempt in range(2):
                time.sleep(0.2 if attempt == 0 else 0.45)
                ok = bool(album.ExportStills([still], str(out_dir), "nc_tmp", "drx"))
                if ok:
                    break
        finally:
            album.DeleteStills([still])

        if not ok:
            raise RuntimeError(
                "ExportStills returned False. Open the Gallery panel in Resolve to enable .drx sync."
            )

        drx_files = sorted(out_dir.glob("nc_tmp*.drx"), key=lambda p: p.stat().st_mtime, reverse=True)
        if not drx_files:
            raise RuntimeError("ExportStills succeeded but produced no .drx file.")
        return drx_files[0].read_text(encoding="utf-8")

    def merge_and_apply(self, specs: list[NodeSpec], keep_missing_managed: bool = True) -> list[str]:
        """Export current clip .drx, merge native specs, apply via ApplyGradeFromDRX."""
        project, timeline, item, _graph = self.get_active_handles()
        with tempfile.TemporaryDirectory(prefix="nodecraft_") as tmp:
            tmp_dir = Path(tmp)
            src_xml = self.export_clip_drx_text(project, timeline, tmp_dir)
            merged_xml, _summary = merge_nodecraft_nodes(
                src_xml,
                specs,
                keep_missing_managed=keep_missing_managed,
            )
            merged_path = tmp_dir / "nc_merged.drx"
            merged_path.write_text(merged_xml, encoding="utf-8")
            graph = item.GetNodeGraph()
            if not graph.ApplyGradeFromDRX(str(merged_path), 0):
                raise RuntimeError("ApplyGradeFromDRX returned False.")
        time.sleep(0.25)
        _clip, labels, _idx = self.inspect_nodes()
        return labels

    def set_exposure_ev(self, stops: float) -> None:
        """Apply live Exposure via SetCDL Slope on native BASE node (creating BASE if missing)."""
        _proj, _tl, item, _graph = self.get_active_handles()
        _clip, _labels, idx_map = self.inspect_nodes()
        if "BASE" not in idx_map:
            self.merge_and_apply([NodeSpec(label="BASE")], keep_missing_managed=True)
            _proj, _tl, item, _graph = self.get_active_handles()
            _clip, _labels, idx_map = self.inspect_nodes()

        base_idx = idx_map["BASE"]
        gain = max(0.05, min(8.0, 2.0 ** stops))
        slope_str = f"{gain:.4f} {gain:.4f} {gain:.4f}"
        ok = item.SetCDL(
            {
                "NodeIndex": str(base_idx),
                "Slope": slope_str,
                "Offset": "0.0 0.0 0.0",
                "Power": "1.0 1.0 1.0",
                "Saturation": "1.0",
            }
        )
        if not ok:
            raise RuntimeError(f"SetCDL failed on BASE node {base_idx}.")

    def set_wb_temp(self, temp: float) -> list[str]:
        """Update native BASE node Temp via debounced .drx merge."""
        return self.merge_and_apply(
            [NodeSpec(label="BASE", float_params={PARAM_TEMP: float(temp)})],
            keep_missing_managed=True,
        )

    def set_bw_enabled(self, enabled: bool) -> list[str]:
        """Toggle native BW node via instant SetNodeEnabled, or create it if absent."""
        _proj, _tl, _item, graph = self.get_active_handles()
        _clip, labels, idx_map = self.inspect_nodes()
        if "BW" in idx_map:
            if not graph.SetNodeEnabled(idx_map["BW"], bool(enabled)):
                raise RuntimeError("SetNodeEnabled failed for BW node.")
            return labels
        if enabled:
            return self.merge_and_apply(
                [NodeSpec(label="BW", int_params={PARAM_RGB_MIXER_MODE: 4}, enabled=True)],
                keep_missing_managed=True,
            )
        return labels

    def seed_demo_user_node(self) -> None:
        """Reset clip and seed a manual USER_MANUAL node with CDL for Gate 4 demo."""
        project, timeline, item, graph = self.get_active_handles()
        graph.ResetAllGrades()
        item.SetCDL(
            {
                "NodeIndex": "1",
                "Slope": "1.08 1.00 0.96",
                "Offset": "0.0 0.0 0.0",
                "Power": "1.0 1.0 1.0",
                "Saturation": "1.12",
            }
        )
        with tempfile.TemporaryDirectory(prefix="nodecraft_demo_") as tmp:
            tmp_dir = Path(tmp)
            xml = self.export_clip_drx_text(project, timeline, tmp_dir)
            labeled = rename_node_in_drx(xml, target_ordinal=1, new_label="USER_MANUAL")
            p = tmp_dir / "demo_user.drx"
            p.write_text(labeled, encoding="utf-8")
            graph = item.GetNodeGraph()
            graph.ApplyGradeFromDRX(str(p), 0)
        time.sleep(0.25)


class NodecraftPrototypeWindow(QtWidgets.QWidget):
    """Floating 3-control PySide6 prototype panel."""

    def __init__(self, bridge: ResolveBridge) -> None:
        super().__init__()
        self.bridge = bridge
        self.setWindowTitle("Nodecraft — Prototype Lab")
        self.setFixedWidth(348)
        self.setWindowFlags(
            QtCore.Qt.WindowType.Window
            | QtCore.Qt.WindowType.WindowStaysOnTopHint
        )
        self.setStyleSheet(DARK_STYLESHEET)

        self._wb_timer = QtCore.QTimer(self)
        self._wb_timer.setSingleShot(True)
        self._wb_timer.setInterval(150)
        self._wb_timer.timeout.connect(self._apply_wb_temp)

        self._build_ui()
        self.refresh_state()

    def _build_ui(self) -> None:
        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 12)
        root.setSpacing(10)

        # Header
        header = QtWidgets.QHBoxLayout()
        title = QtWidgets.QLabel("Nodecraft")
        title.setObjectName("BrandTitle")
        badge = QtWidgets.QLabel("Prototype Lab")
        badge.setObjectName("Badge")
        self.conn_label = QtWidgets.QLabel("● Checking")
        self.conn_label.setObjectName("Muted")
        refresh_btn = QtWidgets.QPushButton("Refresh")
        refresh_btn.clicked.connect(self.refresh_state)

        header.addWidget(title)
        header.addWidget(badge)
        header.addStretch(1)
        header.addWidget(self.conn_label)
        header.addWidget(refresh_btn)
        root.addLayout(header)

        # Clip & Native Node Strip
        info_card = QtWidgets.QFrame()
        info_card.setObjectName("Card")
        info_lay = QtWidgets.QVBoxLayout(info_card)
        info_lay.setContentsMargins(10, 8, 10, 8)
        info_lay.setSpacing(3)
        self.clip_label = QtWidgets.QLabel("Clip: —")
        self.nodes_label = QtWidgets.QLabel("Nodes: —")
        self.nodes_label.setObjectName("Muted")
        self.nodes_label.setWordWrap(True)
        info_lay.addWidget(self.clip_label)
        info_lay.addWidget(self.nodes_label)
        root.addWidget(info_card)

        # Controls Card
        ctrl_card = QtWidgets.QFrame()
        ctrl_card.setObjectName("Card")
        ctrl_lay = QtWidgets.QVBoxLayout(ctrl_card)
        ctrl_lay.setContentsMargins(12, 12, 12, 12)
        ctrl_lay.setSpacing(12)

        # 1. Exposure (-2.00 to +2.00 EV, scaled x100)
        exp_row = QtWidgets.QHBoxLayout()
        exp_title = QtWidgets.QLabel("Exposure (EV)")
        exp_mode = QtWidgets.QLabel("Live CDL")
        exp_mode.setObjectName("Badge")
        self.exp_val = QtWidgets.QLabel("+0.00")
        self.exp_val.setObjectName("ValueReadout")
        self.exp_val.setAlignment(QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter)
        exp_reset = self._make_reset_button("Reset Exposure to 0.00 EV", lambda: self.exp_slider.setValue(0))
        exp_row.addWidget(exp_title)
        exp_row.addWidget(exp_mode)
        exp_row.addStretch(1)
        exp_row.addWidget(self.exp_val)
        exp_row.addWidget(exp_reset)
        ctrl_lay.addLayout(exp_row)

        self.exp_slider = QtWidgets.QSlider(QtCore.Qt.Orientation.Horizontal)
        self.exp_slider.setRange(-200, 200)
        self.exp_slider.setValue(0)
        self.exp_slider.valueChanged.connect(self._on_exposure_changed)
        ctrl_lay.addWidget(self.exp_slider)

        # 2. WB Temp (-1000 to +1000, debounced 150ms)
        wb_row = QtWidgets.QHBoxLayout()
        wb_title = QtWidgets.QLabel("WB Temp")
        wb_mode = QtWidgets.QLabel("150ms .drx")
        wb_mode.setObjectName("Badge")
        self.wb_val = QtWidgets.QLabel("0")
        self.wb_val.setObjectName("ValueReadout")
        self.wb_val.setAlignment(QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter)
        wb_reset = self._make_reset_button("Reset WB Temp to 0", self._reset_wb)
        wb_row.addWidget(wb_title)
        wb_row.addWidget(wb_mode)
        wb_row.addStretch(1)
        wb_row.addWidget(self.wb_val)
        wb_row.addWidget(wb_reset)
        ctrl_lay.addLayout(wb_row)

        self.wb_slider = QtWidgets.QSlider(QtCore.Qt.Orientation.Horizontal)
        self.wb_slider.setRange(-1000, 1000)
        self.wb_slider.setValue(0)
        self.wb_slider.valueChanged.connect(self._on_wb_slider_moved)
        self.wb_slider.sliderReleased.connect(self._apply_wb_temp)
        ctrl_lay.addWidget(self.wb_slider)

        # 3. BW Toggle (RGB Mixer Monochrome)
        bw_row = QtWidgets.QHBoxLayout()
        self.bw_check = QtWidgets.QCheckBox("BW Monochrome (RGB Mixer)")
        self.bw_check.toggled.connect(self._on_bw_toggled)
        bw_mode = QtWidgets.QLabel("Instant Node")
        bw_mode.setObjectName("Badge")
        bw_row.addWidget(self.bw_check)
        bw_row.addStretch(1)
        bw_row.addWidget(bw_mode)
        ctrl_lay.addLayout(bw_row)

        root.addWidget(ctrl_card)

        # Footer Status
        self.status_label = QtWidgets.QLabel("Ready — 100% Native Resolve Nodes")
        self.status_label.setObjectName("Muted")
        self.status_label.setWordWrap(True)
        root.addWidget(self.status_label)

    def _make_reset_button(self, tooltip: str, on_click: Any) -> QtWidgets.QPushButton:
        """Create a compact parameter-reset button without horizontal text clipping."""
        btn = QtWidgets.QPushButton("0")
        btn.setObjectName("ResetBtn")
        btn.setFixedWidth(28)
        btn.setToolTip(tooltip)
        btn.clicked.connect(on_click)
        return btn

    def _set_status(self, text: str, error: bool = False) -> None:
        self.status_label.setText(text)
        self.status_label.setStyleSheet(
            "color: #d9826c; font-size: 11px;" if error else "color: #8f8f99; font-size: 11px;"
        )

    def refresh_state(self) -> None:
        try:
            clip_name, labels, _idx = self.bridge.inspect_nodes()
            self.conn_label.setText("● Connected")
            self.conn_label.setStyleSheet("color: #6bc48d; font-size: 11px;")
            self.clip_label.setText(f"Clip: {clip_name}")
            self.nodes_label.setText(f"Native Nodes ({len(labels)}): " + " -> ".join(labels))
            self._set_status("Synced with DaVinci Resolve Studio.")
        except Exception as exc:
            self.conn_label.setText("● Offline")
            self.conn_label.setStyleSheet("color: #d9826c; font-size: 11px;")
            self._set_status(str(exc), error=True)

    def _on_exposure_changed(self, raw_val: int) -> None:
        stops = raw_val / 100.0
        self.exp_val.setText(f"{stops:+.2f}")
        try:
            self.bridge.set_exposure_ev(stops)
            _clip, labels, _idx = self.bridge.inspect_nodes()
            self.nodes_label.setText(f"Native Nodes ({len(labels)}): " + " -> ".join(labels))
            self._set_status(f"BASE Exposure -> {stops:+.2f} EV (live CDL)")
        except Exception as exc:
            self._set_status(str(exc), error=True)

    def _on_wb_slider_moved(self, val: int) -> None:
        self.wb_val.setText(f"{val:+d}" if val != 0 else "0")
        self._wb_timer.start()

    def _reset_wb(self) -> None:
        self.wb_slider.setValue(0)
        self._wb_timer.stop()
        self._apply_wb_temp()

    def _apply_wb_temp(self) -> None:
        if self._wb_timer.isActive():
            self._wb_timer.stop()
        temp = float(self.wb_slider.value())
        try:
            labels = self.bridge.set_wb_temp(temp)
            self.nodes_label.setText(f"Native Nodes ({len(labels)}): " + " -> ".join(labels))
            self._set_status(f"BASE WB Temp -> {int(temp):+d} (.drx merge)")
        except Exception as exc:
            self._set_status(str(exc), error=True)

    def _on_bw_toggled(self, checked: bool) -> None:
        try:
            labels = self.bridge.set_bw_enabled(checked)
            self.nodes_label.setText(f"Native Nodes ({len(labels)}): " + " -> ".join(labels))
            state = "ON" if checked else "OFF"
            self._set_status(f"BW Monochrome -> {state} (native RGB Mixer)")
        except Exception as exc:
            self._set_status(str(exc), error=True)

    def run_demo_sequence(self) -> None:
        """Apply a deterministic 3-control sequence for Gate 4 verification."""
        self.move(36, 130)
        self.bridge.seed_demo_user_node()
        self.refresh_state()
        self.exp_slider.setValue(50)       # +0.50 EV live CDL -> creates BASE
        self.wb_slider.setValue(350)       # +350 Temp
        self._apply_wb_temp()
        self.bw_check.setChecked(True)     # Inserts native BW node
        clip_name, labels, idx_map = self.bridge.inspect_nodes()
        print(f"DEMO_CLIP={clip_name}", flush=True)
        print(f"DEMO_NODES={labels}", flush=True)
        print(f"DEMO_INDICES={idx_map}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Nodecraft Gate 4 3-Control PySide6 Prototype")
    parser.add_argument("--demo-mode", action="store_true", help="Seed user node & apply 3 controls")
    parser.add_argument("--auto-close-ms", type=int, default=0, help="Auto-close window after ms")
    args = parser.parse_args()

    app = QtWidgets.QApplication(sys.argv)
    bridge = ResolveBridge()
    win = NodecraftPrototypeWindow(bridge)
    win.show()

    if args.demo_mode:
        QtCore.QTimer.singleShot(150, win.run_demo_sequence)

    if args.auto_close_ms > 0:
        QtCore.QTimer.singleShot(args.auto_close_ms, app.quit)

    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())

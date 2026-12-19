"""Main floating PySide6 panel for Nodecraft v1.1 (100% Native Resolve Nodes)."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from PIL import Image
from PySide6 import QtCore, QtWidgets

from nodecraft import __version__
from nodecraft.engine.camera_detect import CameraDetectionResult
from nodecraft.engine.color_picker import ColorPickResult
from nodecraft.engine.dag_matcher import DagMatchResult, refine_dag_match_live
from nodecraft.engine.drx_engine import (
    ASPECT_RATIO_PRESETS,
    COLOR_SLICE_ORDER,
    FILM_GRAIN_STOCK_PRESETS,
    FILM_LOOK_CORE_PRESETS,
)
from nodecraft.engine.looks import BUILTIN_LOOKS, apply_builtin_look, get_builtin_look
from nodecraft.engine.presets import (
    CAMERA_PROFILES,
    OUTPUT_PROFILES,
    PresetStore,
)
from nodecraft.engine.resolve_bridge import (
    CST_LABELS,
    ClipSnapshot,
    GalleryClosedError,
    ResolveBridge,
)
from nodecraft.engine.state import (
    DEFAULT_PIVOT,
    ColorSliceBandState,
    GradeState,
)
from nodecraft.ui.color_shifter_widget import ColorShifterWidget
from nodecraft.ui.match_panel import MatchToolsPanel
from nodecraft.ui.theme import NODECRAFT_QSS, SLICE_ACCENT_COLORS
from nodecraft.ui.widgets import (
    ChevronComboBox,
    CollapsibleSection,
    NodeStripWidget,
    ParameterSlider,
)

DEBOUNCE_MS = 150


class NodecraftMainWindow(QtWidgets.QWidget):
    """Floating dark-neutral DaVinci Resolve Studio grading panel."""

    def __init__(
        self,
        bridge: ResolveBridge | None = None,
        preset_store: PresetStore | None = None,
        *,
        connect_on_start: bool = True,
    ) -> None:
        super().__init__()
        self.bridge = bridge or ResolveBridge()
        self.preset_store = preset_store or PresetStore()
        self.state = GradeState()
        self._active_slice = COLOR_SLICE_ORDER[0]
        self._existing_managed: set[str] = set()
        self._syncing_ui = False
        self._bypass_active = False
        self._active_builtin_look_id: str | None = None
        self._last_match_camera_note = ""

        self.setWindowTitle("Nodecraft — Native Node Grading")
        self.setMinimumWidth(372)
        self.resize(396, 820)
        self.setWindowFlags(
            QtCore.Qt.WindowType.Window
            | QtCore.Qt.WindowType.WindowStaysOnTopHint
        )
        self.setStyleSheet(NODECRAFT_QSS)

        self._drx_timer = QtCore.QTimer(self)
        self._drx_timer.setSingleShot(True)
        self._drx_timer.setInterval(DEBOUNCE_MS)
        self._drx_timer.timeout.connect(self._apply_drx_state)

        self._build_ui()
        self._refresh_preset_combo()
        if connect_on_start:
            self.refresh_clip(hydrate_from_drx=False)
        else:
            self._set_connection_badge(False, "Offline preview")

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Sticky Header Bar
        header_bar = QtWidgets.QFrame()
        header_bar.setObjectName("HeaderBar")
        header_lay = QtWidgets.QHBoxLayout(header_bar)
        header_lay.setContentsMargins(12, 9, 12, 9)
        header_lay.setSpacing(6)

        title = QtWidgets.QLabel("Nodecraft")
        title.setObjectName("BrandTitle")
        ver = QtWidgets.QLabel(f"v{__version__.split('-')[0]}")
        ver.setObjectName("VersionPill")
        self.conn_label = QtWidgets.QLabel("● Checking")
        self.conn_label.setObjectName("Muted")

        self.pin_btn = QtWidgets.QPushButton("Pin")
        self.pin_btn.setObjectName("PinBtn")
        self.pin_btn.setCheckable(True)
        self.pin_btn.setChecked(True)
        self.pin_btn.setToolTip("Keep panel floating above DaVinci Resolve")
        self.pin_btn.toggled.connect(self._on_pin_toggled)

        self.refresh_btn = QtWidgets.QPushButton("Refresh")
        self.refresh_btn.setToolTip("Inspect active clip and native node tree")
        self.refresh_btn.clicked.connect(lambda: self.refresh_clip(hydrate_from_drx=False))

        self.reset_nc_btn = QtWidgets.QPushButton("Reset")
        self.reset_nc_btn.setObjectName("DangerBtn")
        self.reset_nc_btn.setToolTip("Remove Nodecraft nodes while preserving manual user nodes")
        self.reset_nc_btn.clicked.connect(self.reset_nodecraft)

        header_lay.addWidget(title)
        header_lay.addWidget(ver)
        header_lay.addStretch(1)
        header_lay.addWidget(self.conn_label)
        header_lay.addWidget(self.pin_btn)
        header_lay.addWidget(self.refresh_btn)
        header_lay.addWidget(self.reset_nc_btn)
        root.addWidget(header_bar)

        # Active Clip & Node Strip Card (sticky under header)
        clip_wrap = QtWidgets.QWidget()
        clip_wrap_lay = QtWidgets.QVBoxLayout(clip_wrap)
        clip_wrap_lay.setContentsMargins(10, 8, 10, 4)
        clip_wrap_lay.setSpacing(0)

        clip_card = QtWidgets.QFrame()
        clip_card.setObjectName("ClipCard")
        clip_lay = QtWidgets.QVBoxLayout(clip_card)
        clip_lay.setContentsMargins(10, 7, 10, 7)
        clip_lay.setSpacing(5)

        clip_top = QtWidgets.QHBoxLayout()
        clip_top.setContentsMargins(0, 0, 0, 0)
        clip_top.setSpacing(5)
        self.clip_label = QtWidgets.QLabel("Clip: —")
        self.clip_label.setObjectName("ClipName")

        self.bypass_btn = QtWidgets.QPushButton("B/A")
        self.bypass_btn.setObjectName("BypassBtn")
        self.bypass_btn.setCheckable(True)
        self.bypass_btn.setToolTip(
            "Instant Before / After bypass across Nodecraft nodes only (preserves manual user nodes)"
        )
        self.bypass_btn.toggled.connect(self._on_bypass_toggled)

        self.read_clip_btn = QtWidgets.QPushButton("Sync from Clip")
        self.read_clip_btn.setToolTip("Read existing Nodecraft node settings from active clip")
        self.read_clip_btn.clicked.connect(lambda: self.refresh_clip(hydrate_from_drx=True))
        clip_top.addWidget(self.clip_label, 1)
        clip_top.addWidget(self.bypass_btn)
        clip_top.addWidget(self.read_clip_btn)
        clip_lay.addLayout(clip_top)

        self.node_strip = NodeStripWidget()
        clip_lay.addWidget(self.node_strip)

        clip_wrap_lay.addWidget(clip_card)
        root.addWidget(clip_wrap)

        # Clean Segmented Tab Switcher (Grade | Match & Tools)
        tab_wrap = QtWidgets.QWidget()
        tab_wrap_lay = QtWidgets.QVBoxLayout(tab_wrap)
        tab_wrap_lay.setContentsMargins(10, 2, 10, 4)
        tab_wrap_lay.setSpacing(0)

        tab_bar = QtWidgets.QFrame()
        tab_bar.setObjectName("TabBar")
        tab_lay = QtWidgets.QHBoxLayout(tab_bar)
        tab_lay.setContentsMargins(3, 3, 3, 3)
        tab_lay.setSpacing(3)

        self.tab_group = QtWidgets.QButtonGroup(self)
        self.tab_group.setExclusive(True)

        self.grade_tab_btn = QtWidgets.QPushButton("Grade")
        self.grade_tab_btn.setObjectName("TabBtn")
        self.grade_tab_btn.setCheckable(True)
        self.grade_tab_btn.setChecked(True)
        self.grade_tab_btn.clicked.connect(lambda: self.set_active_tab(0))

        self.match_tab_btn = QtWidgets.QPushButton("Match && Tools")
        self.match_tab_btn.setObjectName("TabBtn")
        self.match_tab_btn.setCheckable(True)
        self.match_tab_btn.clicked.connect(lambda: self.set_active_tab(1))

        self.tab_group.addButton(self.grade_tab_btn)
        self.tab_group.addButton(self.match_tab_btn)
        tab_lay.addWidget(self.grade_tab_btn, 1)
        tab_lay.addWidget(self.match_tab_btn, 1)
        tab_wrap_lay.addWidget(tab_bar)
        root.addWidget(tab_wrap)

        # Stacked Tab Pages (0: Grade, 1: Match & Tools)
        self.tab_stack = QtWidgets.QStackedWidget()

        # Page 0: Scrollable Grade Sections Area
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QtWidgets.QWidget()
        self.sections_lay = QtWidgets.QVBoxLayout(content)
        self.sections_lay.setContentsMargins(10, 4, 10, 10)
        self.sections_lay.setSpacing(8)

        self._build_color_mgmt_section()
        self._build_builtin_looks_section()
        self._build_base_section()
        self._build_tone_section()
        self._build_color_slice_section()
        self._build_film_bw_section()
        self._build_presets_export_section()

        self.sections_lay.addStretch(1)
        scroll.setWidget(content)
        self.tab_stack.addWidget(scroll)

        # Page 1: Offline Reference Matcher, 8-Color Palette & Before/After Split
        self.match_panel = MatchToolsPanel(
            grab_source_cb=self._grab_source_frame_for_match,
            grab_live_frame_cb=self._grab_live_frame_for_palette,
            grab_before_after_cb=self._grab_before_after_for_split,
            get_color_mgmt_cb=lambda: self.state.color_management.clamped(),
        )
        self.match_panel.apply_match_requested.connect(self._on_apply_matched_state)
        self.match_panel.apply_dag_requested.connect(self._on_apply_matched_dag)
        self.match_panel.refine_dag_requested.connect(self._on_refine_matched_dag)
        self.match_panel.status_message.connect(self._on_match_panel_status)
        self.tab_stack.addWidget(self.match_panel)

        root.addWidget(self.tab_stack, 1)

        # Sticky Footer Status Bar
        footer = QtWidgets.QFrame()
        footer.setObjectName("FooterBar")
        footer_lay = QtWidgets.QHBoxLayout(footer)
        footer_lay.setContentsMargins(12, 6, 12, 6)
        self.status_label = QtWidgets.QLabel("Ready — 100% Native Resolve Nodes")
        self.status_label.setObjectName("Muted")
        self.status_label.setWordWrap(True)
        footer_lay.addWidget(self.status_label)
        root.addWidget(footer)

    def _build_color_mgmt_section(self) -> None:
        sec = CollapsibleSection("COLOR MANAGEMENT (DWG PIPELINE)", expanded=True)
        lay = sec.body_layout

        in_row = QtWidgets.QHBoxLayout()
        in_lbl = QtWidgets.QLabel("Input Camera")
        in_lbl.setObjectName("ParamLabel")
        self.input_combo = ChevronComboBox()
        for prof in CAMERA_PROFILES:
            self.input_combo.addItem(prof.display_name, prof.id)
        self.input_combo.currentIndexChanged.connect(self._on_input_profile_changed)
        in_row.addWidget(in_lbl)
        in_row.addWidget(self.input_combo, 1)
        lay.addLayout(in_row)

        out_row = QtWidgets.QHBoxLayout()
        self.cst_out_check = QtWidgets.QCheckBox("CST OUT")
        self.cst_out_check.setToolTip("Convert DaVinci Wide Gamut / Intermediate to display")
        self.cst_out_check.toggled.connect(self._on_cst_out_changed)
        self.output_combo = ChevronComboBox()
        for oprof in OUTPUT_PROFILES:
            self.output_combo.addItem(oprof.display_name, oprof.id)
        self.output_combo.currentIndexChanged.connect(self._on_output_profile_changed)
        out_row.addWidget(self.cst_out_check)
        out_row.addWidget(self.output_combo, 1)
        lay.addLayout(out_row)

        self.sections_lay.addWidget(sec)

    def _build_builtin_looks_section(self) -> None:
        sec = CollapsibleSection("BUILT-IN LOOKS (NATIVE NODES)", expanded=True)
        lay = sec.body_layout

        pick_row = QtWidgets.QHBoxLayout()
        pick_row.setSpacing(6)
        self.look_combo = ChevronComboBox()
        for lk in BUILTIN_LOOKS:
            self.look_combo.addItem(f"{lk.name}  ({lk.category})", lk.id)
        self.look_combo.currentIndexChanged.connect(self._on_look_combo_changed)

        self.apply_look_btn = QtWidgets.QPushButton("Apply Look")
        self.apply_look_btn.setObjectName("PrimaryBtn")
        self.apply_look_btn.setToolTip(
            "Build this curated look using 100% native Resolve nodes while keeping your Camera CST"
        )
        self.apply_look_btn.clicked.connect(self._on_apply_builtin_look)

        pick_row.addWidget(self.look_combo, 1)
        pick_row.addWidget(self.apply_look_btn)
        lay.addLayout(pick_row)

        self.look_desc_label = QtWidgets.QLabel(BUILTIN_LOOKS[0].description)
        self.look_desc_label.setObjectName("Muted")
        self.look_desc_label.setWordWrap(True)
        self.look_desc_label.setStyleSheet("font-size: 10px; color: #9c9ca8;")
        lay.addWidget(self.look_desc_label)

        self.look_intensity_slider = ParameterSlider(
            "Look Intensity",
            minimum=0.0,
            maximum=1.0,
            default=1.0,
            scale=100,
            fmt=lambda v: f"{int(round(v * 100))}%",
        )
        self.look_intensity_slider.value_changed.connect(self._on_look_intensity_changed)
        self.look_intensity_slider.committed.connect(lambda _v: self._flush_drx_now())
        lay.addWidget(self.look_intensity_slider)

        self.sections_lay.addWidget(sec)

    def _build_base_section(self) -> None:
        sec = CollapsibleSection("BASE (EXPOSURE & WHITE BALANCE)", expanded=True)
        lay = sec.body_layout

        self.exp_slider = ParameterSlider(
            "Exposure (EV)",
            minimum=-3.0,
            maximum=3.0,
            default=0.0,
            scale=100,
            fmt=lambda v: f"{v:+.2f}",
            mode_tag="Live CDL",
        )
        self.exp_slider.value_changed.connect(self._on_base_cdl_live)
        lay.addWidget(self.exp_slider)

        self.sat_slider = ParameterSlider(
            "Saturation",
            minimum=0.0,
            maximum=2.0,
            default=1.0,
            scale=100,
            fmt=lambda v: f"{v:.2f}",
            mode_tag="Live CDL",
        )
        self.sat_slider.value_changed.connect(self._on_base_cdl_live)
        lay.addWidget(self.sat_slider)

        self.temp_slider = ParameterSlider(
            "WB Temp",
            minimum=-1000.0,
            maximum=1000.0,
            default=0.0,
            scale=1,
            fmt=lambda v: f"{int(round(v)):+d}" if round(v) != 0 else "0",
        )
        self.temp_slider.value_changed.connect(self._on_temp_changed)
        self.temp_slider.committed.connect(lambda _v: self._flush_drx_now())
        lay.addWidget(self.temp_slider)

        self.tint_slider = ParameterSlider(
            "WB Tint",
            minimum=-100.0,
            maximum=100.0,
            default=0.0,
            scale=2,
            fmt=lambda v: f"{v:+.1f}" if abs(v) > 1e-4 else "0.0",
        )
        self.tint_slider.value_changed.connect(self._on_tint_changed)
        self.tint_slider.committed.connect(lambda _v: self._flush_drx_now())
        lay.addWidget(self.tint_slider)

        self.sections_lay.addWidget(sec)

    def _build_tone_section(self) -> None:
        sec = CollapsibleSection("TONE (CONTRAST & RANGE)", expanded=True)
        lay = sec.body_layout

        self.contrast_slider = ParameterSlider(
            "Contrast",
            minimum=0.0,
            maximum=2.0,
            default=1.0,
            scale=100,
            fmt=lambda v: f"{v:.2f}",
        )
        self.contrast_slider.value_changed.connect(self._on_contrast_changed)
        self.contrast_slider.committed.connect(lambda _v: self._flush_drx_now())
        lay.addWidget(self.contrast_slider)

        self.pivot_slider = ParameterSlider(
            "Pivot",
            minimum=0.0,
            maximum=1.0,
            default=DEFAULT_PIVOT,
            scale=1000,
            fmt=lambda v: f"{v:.3f}",
        )
        self.pivot_slider.value_changed.connect(self._on_pivot_changed)
        self.pivot_slider.committed.connect(lambda _v: self._flush_drx_now())
        lay.addWidget(self.pivot_slider)

        self.highs_slider = ParameterSlider(
            "Highlights",
            minimum=-100.0,
            maximum=100.0,
            default=0.0,
            scale=1,
            fmt=lambda v: f"{int(round(v)):+d}" if round(v) != 0 else "0",
        )
        self.highs_slider.value_changed.connect(self._on_highlights_changed)
        self.highs_slider.committed.connect(lambda _v: self._flush_drx_now())
        lay.addWidget(self.highs_slider)

        self.shadows_slider = ParameterSlider(
            "Shadows",
            minimum=-100.0,
            maximum=100.0,
            default=0.0,
            scale=1,
            fmt=lambda v: f"{int(round(v)):+d}" if round(v) != 0 else "0",
        )
        self.shadows_slider.value_changed.connect(self._on_shadows_changed)
        self.shadows_slider.committed.connect(lambda _v: self._flush_drx_now())
        lay.addWidget(self.shadows_slider)

        self.sections_lay.addWidget(sec)

    def _build_color_slice_section(self) -> None:
        hdr_tools = QtWidgets.QWidget()
        hdr_tools_lay = QtWidgets.QHBoxLayout(hdr_tools)
        hdr_tools_lay.setContentsMargins(0, 0, 0, 0)
        hdr_tools_lay.setSpacing(6)

        self.pick_color_btn = QtWidgets.QPushButton("Pick")
        self.pick_color_btn.setObjectName("PinBtn")
        self.pick_color_btn.setCheckable(True)
        self.pick_color_btn.setToolTip(
            "Open interactive Eyedropper Color Shifter to click any color on the clip frame"
        )
        self.pick_color_btn.toggled.connect(self._on_pick_color_toggled)

        self.color_enable_check = QtWidgets.QCheckBox("Enable")
        self.color_enable_check.toggled.connect(self._on_color_slice_toggled)

        hdr_tools_lay.addWidget(self.pick_color_btn)
        hdr_tools_lay.addWidget(self.color_enable_check)

        sec = CollapsibleSection(
            "COLOR SLICE (7-BAND)",
            expanded=True,
            header_right=hdr_tools,
        )
        lay = sec.body_layout

        # Expandable Eyedropper Color Shifter (collapsed until user clicks Pick)
        self.color_shifter = ColorShifterWidget(
            grab_frame_cb=self._grab_live_frame_for_palette,
        )
        self.color_shifter.color_picked.connect(self._on_eyedropper_color_picked)
        self.color_shifter.status_message.connect(
            lambda msg, is_err: self._set_status(msg, error=is_err)
        )
        self.color_shifter.setVisible(False)
        lay.addWidget(self.color_shifter)

        # 7-Band pill selector
        pill_row = QtWidgets.QHBoxLayout()
        pill_row.setSpacing(3)
        self.slice_group = QtWidgets.QButtonGroup(self)
        self.slice_group.setExclusive(True)
        self.slice_buttons: dict[str, QtWidgets.QPushButton] = {}
        for name in COLOR_SLICE_ORDER:
            btn = QtWidgets.QPushButton(name[:3] if name != "Skin" else "Skin")
            btn.setObjectName("SlicePill")
            btn.setCheckable(True)
            btn.setToolTip(f"Edit {name} slice")
            accent = SLICE_ACCENT_COLORS.get(name, "#4a82c9")
            btn.setStyleSheet(
                f"QPushButton#SlicePill {{ border-bottom: 2px solid {accent}; }}"
                f"QPushButton#SlicePill:checked {{ background-color: #2b384c; border: 1px solid {accent}; border-bottom: 2px solid {accent}; color: #f2f5fa; }}"
            )
            btn.clicked.connect(lambda _checked, n=name: self._select_color_slice_band(n))
            self.slice_group.addButton(btn)
            self.slice_buttons[name] = btn
            pill_row.addWidget(btn, 1)
        self.slice_buttons[self._active_slice].setChecked(True)
        lay.addLayout(pill_row)

        self.slice_center_slider = ParameterSlider(
            "Red Center",
            minimum=-0.5,
            maximum=0.5,
            default=0.0,
            scale=200,
            fmt=lambda v: f"{v:+.3f}" if abs(v) > 1e-4 else "0.000",
        )
        self.slice_center_slider.value_changed.connect(self._on_slice_center_changed)
        self.slice_center_slider.committed.connect(lambda _v: self._flush_drx_now())
        lay.addWidget(self.slice_center_slider)

        self.slice_hue_slider = ParameterSlider(
            "Red Hue",
            minimum=-0.5,
            maximum=0.5,
            default=0.0,
            scale=200,
            fmt=lambda v: f"{v:+.3f}" if abs(v) > 1e-4 else "0.000",
        )
        self.slice_hue_slider.value_changed.connect(self._on_slice_hue_changed)
        self.slice_hue_slider.committed.connect(lambda _v: self._flush_drx_now())
        lay.addWidget(self.slice_hue_slider)

        self.slice_sat_slider = ParameterSlider(
            "Red Saturation",
            minimum=0.0,
            maximum=2.0,
            default=1.0,
            scale=100,
            fmt=lambda v: f"{v:.2f}",
        )
        self.slice_sat_slider.value_changed.connect(self._on_slice_sat_changed)
        self.slice_sat_slider.committed.connect(lambda _v: self._flush_drx_now())
        lay.addWidget(self.slice_sat_slider)

        self.slice_den_slider = ParameterSlider(
            "Red Density",
            minimum=-1.0,
            maximum=1.0,
            default=0.0,
            scale=100,
            fmt=lambda v: f"{v:+.2f}" if abs(v) > 1e-4 else "0.00",
        )
        self.slice_den_slider.value_changed.connect(self._on_slice_den_changed)
        self.slice_den_slider.committed.connect(lambda _v: self._flush_drx_now())
        lay.addWidget(self.slice_den_slider)

        # Dedicated native SKIN protection sub-module (Color Slice Skin band node)
        skin_box, self.skin_check, skin_body = self._make_fx_submodule(
            "Skin Protection (SKIN Node)",
            "Post-Color",
            self._on_skin_toggled,
        )
        self.skin_hue_slider = ParameterSlider(
            "Skin Hue",
            minimum=-0.5,
            maximum=0.5,
            default=0.0,
            scale=200,
            fmt=lambda v: f"{v:+.3f}" if abs(v) > 1e-4 else "0.000",
        )
        self.skin_hue_slider.value_changed.connect(lambda _v: self._on_skin_param())
        self.skin_hue_slider.committed.connect(lambda _v: self._flush_drx_now())

        self.skin_sat_slider = ParameterSlider(
            "Skin Saturation",
            minimum=0.0,
            maximum=2.0,
            default=1.0,
            scale=100,
            fmt=lambda v: f"{v:.2f}",
        )
        self.skin_sat_slider.value_changed.connect(lambda _v: self._on_skin_param())
        self.skin_sat_slider.committed.connect(lambda _v: self._flush_drx_now())

        self.skin_den_slider = ParameterSlider(
            "Skin Density",
            minimum=-1.0,
            maximum=1.0,
            default=0.0,
            scale=100,
            fmt=lambda v: f"{v:+.2f}" if abs(v) > 1e-4 else "0.00",
        )
        self.skin_den_slider.value_changed.connect(lambda _v: self._on_skin_param())
        self.skin_den_slider.committed.connect(lambda _v: self._flush_drx_now())

        for s in (self.skin_hue_slider, self.skin_sat_slider, self.skin_den_slider):
            skin_body.addWidget(s)
        self._skin_body_widget = skin_body.parentWidget()
        self._skin_body_widget.setVisible(False)
        lay.addWidget(skin_box)

        self._update_slice_controls_enabled(False)
        self.sections_lay.addWidget(sec)

    def _build_film_bw_section(self) -> None:
        sec = CollapsibleSection("BW & FILM MODULES (RESOLVE FX)", expanded=True)
        lay = sec.body_layout

        # BW Monochrome row
        bw_box = QtWidgets.QFrame()
        bw_box.setObjectName("SubModule")
        bw_lay = QtWidgets.QHBoxLayout(bw_box)
        bw_lay.setContentsMargins(9, 7, 9, 7)
        self.bw_check = QtWidgets.QCheckBox("BW Monochrome (RGB Mixer)")
        self.bw_check.toggled.connect(self._on_bw_toggled)
        bw_tag = QtWidgets.QLabel("Instant")
        bw_tag.setObjectName("ModeTag")
        bw_lay.addWidget(self.bw_check)
        bw_lay.addStretch(1)
        bw_lay.addWidget(bw_tag)
        lay.addWidget(bw_box)

        # LOOK (Film Look Creator: Bleach Bypass, Faded Blacks, Highlight Roll-Off, Analog Motion)
        look_box, self.look_fx_check, look_body = self._make_fx_submodule(
            "Film Character (LOOK Node)",
            "Pre-CST",
            self._on_look_fx_toggled,
        )
        core_row = QtWidgets.QHBoxLayout()
        core_lbl = QtWidgets.QLabel("Print Core")
        core_lbl.setObjectName("ParamLabel")
        self.look_core_combo = ChevronComboBox()
        for cid, clabel, _cenum in FILM_LOOK_CORE_PRESETS:
            self.look_core_combo.addItem(clabel, cid)
        self.look_core_combo.currentIndexChanged.connect(self._on_look_core_changed)
        core_row.addWidget(core_lbl)
        core_row.addWidget(self.look_core_combo, 1)
        look_body.addLayout(core_row)

        self.look_blend_slider = self._make_fx_slider(
            "Print Blend", 0.0, 1.0, 0.0, 100, self._on_look_fx_param
        )
        self.look_bleach_slider = self._make_fx_slider(
            "Bleach Bypass", 0.0, 1.0, 0.0, 100, self._on_look_fx_param
        )
        self.look_fade_slider = self._make_fx_slider(
            "Faded Blacks", 0.0, 1.0, 0.0, 100, self._on_look_fx_param
        )
        self.look_rolloff_slider = self._make_fx_slider(
            "Highlight Roll-Off", 0.0, 1.0, 0.0, 100, self._on_look_fx_param
        )
        self.look_subsat_slider = self._make_fx_slider(
            "Subtractive Sat", 0.0, 2.0, 1.0, 100, self._on_look_fx_param
        )
        self.look_split_amt_slider = self._make_fx_slider(
            "Split Tone", 0.0, 1.0, 0.0, 100, self._on_look_fx_param
        )
        self.look_split_angle_slider = ParameterSlider(
            "Split Hue (°)",
            minimum=0.0,
            maximum=360.0,
            default=20.0,
            scale=1,
            fmt=lambda v: f"{int(round(v))}°",
        )
        self.look_split_angle_slider.value_changed.connect(lambda _v: self._on_look_fx_param())
        self.look_split_angle_slider.committed.connect(lambda _v: self._flush_drx_now())
        self.look_weave_slider = self._make_fx_slider(
            "Gate Weave", 0.0, 1.0, 0.0, 100, self._on_look_fx_param
        )
        self.look_flicker_slider = self._make_fx_slider(
            "Flicker", 0.0, 1.0, 0.0, 100, self._on_look_fx_param
        )
        for s in (
            self.look_blend_slider,
            self.look_bleach_slider,
            self.look_fade_slider,
            self.look_rolloff_slider,
            self.look_subsat_slider,
            self.look_split_amt_slider,
            self.look_split_angle_slider,
            self.look_weave_slider,
            self.look_flicker_slider,
        ):
            look_body.addWidget(s)
        self.look_blend_slider.set_controls_enabled(False)
        self._look_body_widget = look_body.parentWidget()
        self._look_body_widget.setVisible(False)
        lay.addWidget(look_box)

        # HALATION sub-module
        hal_box, self.hal_check, hal_body = self._make_fx_submodule(
            "Halation",
            "Pre-CST",
            self._on_halation_toggled,
        )
        self.hal_strength = self._make_fx_slider(
            "Strength", 0.0, 1.0, 0.50, 100, self._on_halation_param
        )
        self.hal_spread = self._make_fx_slider(
            "Spread", 0.0, 1.0, 0.333, 100, self._on_halation_param
        )
        self.hal_thresh = self._make_fx_slider(
            "Threshold", 0.0, 1.0, 0.20, 100, self._on_halation_param
        )
        for s in (self.hal_strength, self.hal_spread, self.hal_thresh):
            hal_body.addWidget(s)
        self._hal_body_widget = hal_body.parentWidget()
        self._hal_body_widget.setVisible(False)
        lay.addWidget(hal_box)

        # GLOW sub-module
        glow_box, self.glow_check, glow_body = self._make_fx_submodule(
            "Glow",
            "Pre-CST",
            self._on_glow_toggled,
        )
        self.glow_gain = self._make_fx_slider(
            "Gain", 0.0, 2.0, 0.50, 100, self._on_glow_param
        )
        self.glow_spread = self._make_fx_slider(
            "Spread", 0.0, 2.0, 0.50, 100, self._on_glow_param
        )
        self.glow_thresh = self._make_fx_slider(
            "Threshold", 0.0, 1.0, 0.75, 100, self._on_glow_param
        )
        self.glow_opacity = self._make_fx_slider(
            "Opacity", 0.0, 1.0, 0.50, 100, self._on_glow_param
        )
        for s in (self.glow_gain, self.glow_spread, self.glow_thresh, self.glow_opacity):
            glow_body.addWidget(s)
        self._glow_body_widget = glow_body.parentWidget()
        self._glow_body_widget.setVisible(False)
        lay.addWidget(glow_box)

        # GRAIN sub-module (with native Film Grain 3.2 stock presets)
        grain_box, self.grain_check, grain_body = self._make_fx_submodule(
            "Film Grain",
            "Post-CST",
            self._on_grain_toggled,
        )
        stock_row = QtWidgets.QHBoxLayout()
        stock_lbl = QtWidgets.QLabel("Film Stock")
        stock_lbl.setObjectName("ParamLabel")
        self.grain_stock_combo = ChevronComboBox()
        for gid, glabel, _genum in FILM_GRAIN_STOCK_PRESETS:
            self.grain_stock_combo.addItem(glabel, gid)
        self.grain_stock_combo.currentIndexChanged.connect(self._on_grain_stock_changed)
        stock_row.addWidget(stock_lbl)
        stock_row.addWidget(self.grain_stock_combo, 1)
        grain_body.addLayout(stock_row)

        self.grain_strength = self._make_fx_slider(
            "Strength", 0.0, 1.0, 0.15, 100, self._on_grain_param
        )
        self.grain_size = self._make_fx_slider(
            "Size", 0.0, 1.0, 0.66, 100, self._on_grain_param
        )
        self.grain_texture = self._make_fx_slider(
            "Texture", 0.0, 1.0, 0.70, 100, self._on_grain_param
        )
        for s in (self.grain_strength, self.grain_size, self.grain_texture):
            grain_body.addWidget(s)
        self._grain_body_widget = grain_body.parentWidget()
        self._grain_body_widget.setVisible(False)
        lay.addWidget(grain_box)

        # VIGNETTE sub-module
        vig_box, self.vig_check, vig_body = self._make_fx_submodule(
            "Vignette",
            "Post-CST",
            self._on_vignette_toggled,
        )
        self.vig_size = self._make_fx_slider(
            "Size", 0.125, 1.0, 0.50, 100, self._on_vignette_param
        )
        self.vig_softness = self._make_fx_slider(
            "Softness", 0.0, 1.0, 0.50, 100, self._on_vignette_param
        )
        self.vig_opacity = self._make_fx_slider(
            "Opacity", 0.0, 1.0, 0.70, 100, self._on_vignette_param
        )
        for s in (self.vig_size, self.vig_softness, self.vig_opacity):
            vig_body.addWidget(s)
        self._vig_body_widget = vig_body.parentWidget()
        self._vig_body_widget.setVisible(False)
        lay.addWidget(vig_box)

        # RATIO sub-module (native Transform aspect matte)
        ratio_box, self.ratio_check, ratio_body = self._make_fx_submodule(
            "Aspect Matte (RATIO Node)",
            "Post-CST",
            self._on_ratio_toggled,
        )
        rat_row = QtWidgets.QHBoxLayout()
        rat_lbl = QtWidgets.QLabel("Framing")
        rat_lbl.setObjectName("ParamLabel")
        self.ratio_combo = ChevronComboBox()
        for aid, alabel, _aval in ASPECT_RATIO_PRESETS:
            self.ratio_combo.addItem(alabel, aid)
        self.ratio_combo.currentIndexChanged.connect(self._on_ratio_aspect_changed)
        rat_row.addWidget(rat_lbl)
        rat_row.addWidget(self.ratio_combo, 1)
        ratio_body.addLayout(rat_row)

        self.ratio_softness = self._make_fx_slider(
            "Edge Softness", 0.0, 1.0, 0.0, 100, self._on_ratio_param
        )
        ratio_body.addWidget(self.ratio_softness)
        self._ratio_body_widget = ratio_body.parentWidget()
        self._ratio_body_widget.setVisible(False)
        lay.addWidget(ratio_box)

        self.sections_lay.addWidget(sec)

    def _make_fx_submodule(
        self,
        title: str,
        stage_tag: str,
        on_toggle: Callable[[bool], None],
    ) -> tuple[QtWidgets.QFrame, QtWidgets.QCheckBox, QtWidgets.QVBoxLayout]:
        box = QtWidgets.QFrame()
        box.setObjectName("SubModule")
        outer = QtWidgets.QVBoxLayout(box)
        outer.setContentsMargins(9, 7, 9, 7)
        outer.setSpacing(6)

        hdr = QtWidgets.QHBoxLayout()
        hdr.setContentsMargins(0, 0, 0, 0)
        chk = QtWidgets.QCheckBox(title)
        chk.toggled.connect(on_toggle)
        tag = QtWidgets.QLabel(stage_tag)
        tag.setObjectName("ModeTag")
        hdr.addWidget(chk)
        hdr.addStretch(1)
        hdr.addWidget(tag)
        outer.addLayout(hdr)

        body = QtWidgets.QWidget()
        body_lay = QtWidgets.QVBoxLayout(body)
        body_lay.setContentsMargins(0, 4, 0, 2)
        body_lay.setSpacing(7)
        outer.addWidget(body)
        return box, chk, body_lay

    def _make_fx_slider(
        self,
        label: str,
        lo: float,
        hi: float,
        default: float,
        scale: int,
        callback: Callable[[], None],
    ) -> ParameterSlider:
        s = ParameterSlider(
            label,
            minimum=lo,
            maximum=hi,
            default=default,
            scale=scale,
            fmt=lambda v: f"{v:.2f}",
        )
        s.value_changed.connect(lambda _v: callback())
        s.committed.connect(lambda _v: self._flush_drx_now())
        return s

    def _build_presets_export_section(self) -> None:
        sec = CollapsibleSection("PRESETS & STILL EXPORT", expanded=True)
        lay = sec.body_layout

        load_row = QtWidgets.QHBoxLayout()
        load_row.setSpacing(5)
        self.preset_combo = ChevronComboBox()
        self.load_preset_btn = QtWidgets.QPushButton("Load")
        self.load_preset_btn.clicked.connect(self._on_load_preset)
        self.del_preset_btn = QtWidgets.QPushButton("Delete")
        self.del_preset_btn.setObjectName("DangerBtn")
        self.del_preset_btn.clicked.connect(self._on_delete_preset)
        load_row.addWidget(self.preset_combo, 1)
        load_row.addWidget(self.load_preset_btn)
        load_row.addWidget(self.del_preset_btn)
        lay.addLayout(load_row)

        save_row = QtWidgets.QHBoxLayout()
        save_row.setSpacing(5)
        self.preset_name_edit = QtWidgets.QLineEdit()
        self.preset_name_edit.setPlaceholderText("New preset name...")
        self.save_preset_btn = QtWidgets.QPushButton("Save JSON")
        self.save_preset_btn.setObjectName("PrimaryBtn")
        self.save_preset_btn.clicked.connect(self._on_save_preset)
        save_row.addWidget(self.preset_name_edit, 1)
        save_row.addWidget(self.save_preset_btn)
        lay.addLayout(save_row)

        self.export_jpeg_btn = QtWidgets.QPushButton("Export JPEG Still...")
        self.export_jpeg_btn.setToolTip("Export current Color Page frame as JPEG via Resolve API")
        self.export_jpeg_btn.clicked.connect(self._on_export_jpeg)
        lay.addWidget(self.export_jpeg_btn)

        self.sections_lay.addWidget(sec)

    # ------------------------------------------------------------------
    # State <-> UI Synchronization
    # ------------------------------------------------------------------

    def _set_status(self, message: str, *, error: bool = False) -> None:
        self.status_label.setText(message)
        color = "#df826e" if error else "#8b8b96"
        self.status_label.setStyleSheet(f"color: {color}; font-size: 11px;")

    def _set_connection_badge(self, connected: bool, detail: str = "") -> None:
        if connected:
            self.conn_label.setText("● Connected")
            self.conn_label.setStyleSheet("color: #62b884; font-size: 11px; font-weight: 600;")
        else:
            self.conn_label.setText("● Offline")
            self.conn_label.setStyleSheet("color: #df826e; font-size: 11px; font-weight: 600;")
        if detail:
            self._set_status(detail, error=not connected)

    def _apply_snapshot_to_ui(self, snap: ClipSnapshot) -> None:
        self._existing_managed = set(snap.managed_labels)
        self.clip_label.setText(f"Clip: {snap.clip_name}")
        self.node_strip.set_nodes(snap.nodes)
        self._set_connection_badge(True)

    def apply_state_to_ui(self, state: GradeState) -> None:
        """Populate every UI widget from `state` without emitting Resolve updates."""
        s = state.clamped()
        self.state = s
        self._syncing_ui = True
        try:
            in_idx = self.input_combo.findData(s.color_management.input_profile)
            if in_idx >= 0:
                self.input_combo.setCurrentIndex(in_idx)
            self.cst_out_check.setChecked(s.color_management.output_cst_enabled)
            out_idx = self.output_combo.findData(s.color_management.output_profile)
            if out_idx >= 0:
                self.output_combo.setCurrentIndex(out_idx)

            self.exp_slider.set_value_silently(s.base.exposure_ev)
            self.sat_slider.set_value_silently(s.base.saturation)
            self.temp_slider.set_value_silently(s.base.temp)
            self.tint_slider.set_value_silently(s.base.tint)

            self.contrast_slider.set_value_silently(s.tone.contrast)
            self.pivot_slider.set_value_silently(s.tone.pivot)
            self.highs_slider.set_value_silently(s.tone.highlights)
            self.shadows_slider.set_value_silently(s.tone.shadows)

            self.color_enable_check.setChecked(s.color_slice.enabled)
            self._update_slice_controls_enabled(s.color_slice.enabled)
            self._load_active_slice_into_sliders()

            self.skin_check.setChecked(s.skin.enabled)
            self._skin_body_widget.setVisible(s.skin.enabled)
            self.skin_hue_slider.set_value_silently(s.skin.hue)
            self.skin_sat_slider.set_value_silently(s.skin.sat)
            self.skin_den_slider.set_value_silently(s.skin.density)

            self.bw_check.setChecked(s.bw.enabled)

            self.look_fx_check.setChecked(s.look.enabled)
            self._look_body_widget.setVisible(s.look.enabled)
            core_idx = self.look_core_combo.findData(s.look.core_look)
            if core_idx >= 0:
                self.look_core_combo.setCurrentIndex(core_idx)
            self.look_blend_slider.set_controls_enabled(s.look.core_look != "clean")
            self.look_blend_slider.set_value_silently(s.look.look_blend)
            self.look_bleach_slider.set_value_silently(s.look.bleach_bypass)
            self.look_fade_slider.set_value_silently(s.look.faded_blacks)
            self.look_rolloff_slider.set_value_silently(s.look.highlight_rolloff)
            self.look_subsat_slider.set_value_silently(s.look.subtractive_sat)
            self.look_split_amt_slider.set_value_silently(s.look.split_amount)
            self.look_split_angle_slider.set_value_silently(s.look.split_angle)
            self.look_weave_slider.set_value_silently(s.look.gate_weave)
            self.look_flicker_slider.set_value_silently(s.look.flicker)

            self.hal_check.setChecked(s.film.halation.enabled)
            self._hal_body_widget.setVisible(s.film.halation.enabled)
            self.hal_strength.set_value_silently(s.film.halation.strength)
            self.hal_spread.set_value_silently(s.film.halation.spread)
            self.hal_thresh.set_value_silently(s.film.halation.threshold)

            self.glow_check.setChecked(s.film.glow.enabled)
            self._glow_body_widget.setVisible(s.film.glow.enabled)
            self.glow_gain.set_value_silently(s.film.glow.gain)
            self.glow_spread.set_value_silently(s.film.glow.spread)
            self.glow_thresh.set_value_silently(s.film.glow.threshold)
            self.glow_opacity.set_value_silently(s.film.glow.opacity)

            self.grain_check.setChecked(s.film.grain.enabled)
            self._grain_body_widget.setVisible(s.film.grain.enabled)
            gs_idx = self.grain_stock_combo.findData(s.film.grain.stock_preset)
            if gs_idx >= 0:
                self.grain_stock_combo.setCurrentIndex(gs_idx)
            is_custom_grain = s.film.grain.stock_preset == "custom"
            self._update_grain_custom_sliders_enabled(is_custom_grain)
            self.grain_strength.set_value_silently(s.film.grain.strength)
            self.grain_size.set_value_silently(s.film.grain.size)
            self.grain_texture.set_value_silently(s.film.grain.texture)

            self.vig_check.setChecked(s.film.vignette.enabled)
            self._vig_body_widget.setVisible(s.film.vignette.enabled)
            self.vig_size.set_value_silently(s.film.vignette.size)
            self.vig_softness.set_value_silently(s.film.vignette.softness)
            self.vig_opacity.set_value_silently(s.film.vignette.opacity)

            self.ratio_check.setChecked(s.ratio.enabled)
            self._ratio_body_widget.setVisible(s.ratio.enabled)
            rat_idx = self.ratio_combo.findData(s.ratio.aspect)
            if rat_idx >= 0:
                self.ratio_combo.setCurrentIndex(rat_idx)
            self.ratio_softness.set_value_silently(s.ratio.edge_softness)
        finally:
            self._syncing_ui = False

    def _load_active_slice_into_sliders(self) -> None:
        name = self._active_slice
        band: ColorSliceBandState = self.state.color_slice.band(name)
        self.slice_center_slider.title_label.setText(f"{name} Center")
        self.slice_hue_slider.title_label.setText(f"{name} Hue")
        self.slice_sat_slider.title_label.setText(f"{name} Saturation")
        self.slice_den_slider.title_label.setText(f"{name} Density")
        self.slice_center_slider.set_value_silently(band.center)
        self.slice_hue_slider.set_value_silently(band.hue)
        self.slice_sat_slider.set_value_silently(band.sat)
        self.slice_den_slider.set_value_silently(band.density)
        self._refresh_slice_pill_dots()

    def _refresh_slice_pill_dots(self) -> None:
        for name, btn in self.slice_buttons.items():
            short = name[:3] if name != "Skin" else "Skin"
            edited = self.state.color_slice.band(name).is_non_neutral()
            btn.setText(f"{short}•" if edited else short)

    def _update_slice_controls_enabled(self, enabled: bool) -> None:
        self.slice_center_slider.set_controls_enabled(enabled)
        self.slice_hue_slider.set_controls_enabled(enabled)
        self.slice_sat_slider.set_controls_enabled(enabled)
        self.slice_den_slider.set_controls_enabled(enabled)

    def _update_grain_custom_sliders_enabled(self, enabled: bool) -> None:
        for s in (self.grain_strength, self.grain_size, self.grain_texture):
            s.set_controls_enabled(enabled)

    # ------------------------------------------------------------------
    # Resolve Sync Actions
    # ------------------------------------------------------------------

    def set_active_tab(self, index: int) -> None:
        """Switch between `0 = Grade` and `1 = Match & Tools` tabs cleanly."""
        idx = 1 if int(index) == 1 else 0
        self.tab_stack.setCurrentIndex(idx)
        self.grade_tab_btn.setChecked(idx == 0)
        self.match_tab_btn.setChecked(idx == 1)

    def _set_bypass_ui_silently(self, bypassed: bool) -> None:
        self._bypass_active = bool(bypassed)
        prev = self._syncing_ui
        self._syncing_ui = True
        try:
            self.bypass_btn.setChecked(self._bypass_active)
            self.bypass_btn.setText("Before" if self._bypass_active else "B/A")
        finally:
            self._syncing_ui = prev

    def _on_bypass_toggled(self, checked: bool) -> None:
        if self._syncing_ui:
            return
        try:
            snap, affected = self.bridge.set_nodecraft_bypass(
                bool(checked),
                restore_enabled_map=self.state.managed_enabled_map(),
                exclude_labels=CST_LABELS,
            )
            self._apply_snapshot_to_ui(snap)
            if not affected:
                self._set_bypass_ui_silently(False)
                self._set_status("No creative Nodecraft nodes on clip yet to bypass.")
                return
            self._bypass_active = bool(checked)
            self.bypass_btn.setText("Before" if checked else "B/A")
            if checked:
                self._set_status(
                    f"BEFORE — bypassed {len(affected)} creative Nodecraft nodes (CST & user nodes preserved)."
                )
            else:
                self._set_status(f"AFTER — restored {len(affected)} creative Nodecraft nodes.")
        except Exception as exc:
            self._set_bypass_ui_silently(False)
            self._set_status(str(exc), error=True)

    def _on_pin_toggled(self, pinned: bool) -> None:
        flags = self.windowFlags()
        if pinned:
            flags |= QtCore.Qt.WindowType.WindowStaysOnTopHint
        else:
            flags &= ~QtCore.Qt.WindowType.WindowStaysOnTopHint
        pos = self.pos()
        self.setWindowFlags(flags)
        self.move(pos)
        self.show()

    def _auto_detect_camera_if_unconfigured(
        self,
        snap: ClipSnapshot,
    ) -> CameraDetectionResult:
        """Auto-select Camera Input CST + Output CST when an unconfigured LOG clip is detected."""
        if (
            self.state.color_management.input_profile != "rec709"
            or "CST IN" in snap.label_index_map
        ):
            return CameraDetectionResult()

        detected = self.bridge.detect_active_clip_camera()
        if not detected.is_log or not detected.profile_id:
            return CameraDetectionResult()

        self.state.color_management.input_profile = detected.profile_id
        self.state.color_management.output_cst_enabled = True
        self._syncing_ui = True
        try:
            in_idx = self.input_combo.findData(detected.profile_id)
            if in_idx >= 0:
                self.input_combo.setCurrentIndex(in_idx)
            self.cst_out_check.setChecked(True)
        finally:
            self._syncing_ui = False
        return detected

    def refresh_clip(self, *, hydrate_from_drx: bool = False) -> None:
        try:
            if hydrate_from_drx:
                snap, decoded = self.bridge.read_clip_grade_state()
                self._apply_snapshot_to_ui(snap)
                self.apply_state_to_ui(decoded)
                noun = "node" if len(snap.nodes) == 1 else "nodes"
                self._set_status(
                    f"Synced sliders from {snap.clip_name} ({len(snap.nodes)} native {noun})."
                )
            else:
                snap = self.bridge.inspect_clip()
                self._apply_snapshot_to_ui(snap)
                detected = (
                    self._auto_detect_camera_if_unconfigured(snap)
                    if not snap.managed_labels
                    else CameraDetectionResult()
                )
                noun = "node" if len(snap.nodes) == 1 else "nodes"
                if detected.is_log:
                    self._set_status(
                        f"Connected to {snap.project_name} ({len(snap.nodes)} native {noun}) — "
                        f"auto-detected {detected.camera_label}."
                    )
                else:
                    self._set_status(
                        f"Connected to {snap.project_name} — {len(snap.nodes)} native {noun}."
                    )
        except GalleryClosedError as exc:
            self._set_status(str(exc), error=True)
        except Exception as exc:
            self._set_connection_badge(False, str(exc))

    def _schedule_drx_sync(self) -> None:
        if not self._syncing_ui:
            self._drx_timer.start()

    def _flush_drx_now(self) -> None:
        if self._drx_timer.isActive():
            self._drx_timer.stop()
        if not self._syncing_ui:
            self._apply_drx_state()

    def _apply_drx_state(self) -> None:
        if self._drx_timer.isActive():
            self._drx_timer.stop()
        try:
            if self._bypass_active:
                self._set_bypass_ui_silently(False)
            snap = self.bridge.apply_state(
                self.state,
                preserve_disabled_labels=self._disabled_managed_to_preserve(),
            )
            self._apply_snapshot_to_ui(snap)
            self._set_status(f"Synced native nodes ({len(snap.nodes)}): {snap.strip_text}")
        except GalleryClosedError as exc:
            self._set_status(str(exc), error=True)
        except Exception as exc:
            self._set_status(str(exc), error=True)

    def _disabled_managed_to_preserve(self) -> set[str]:
        """Keep already-created toggleable nodes in graph when bypassed for instant toggling."""
        toggleable = {
            "COLOR",
            "SKIN",
            "BW",
            "LOOK",
            "HALATION",
            "GLOW",
            "GRAIN",
            "VIGNETTE",
            "RATIO",
        }
        return self._existing_managed & toggleable

    def reset_nodecraft(self) -> None:
        if self._drx_timer.isActive():
            self._drx_timer.stop()
        try:
            self._active_builtin_look_id = None
            self._set_bypass_ui_silently(False)
            snap = self.bridge.reset_nodecraft()
            self._apply_snapshot_to_ui(snap)
            self.apply_state_to_ui(GradeState())
            self._set_status(
                f"Nodecraft reset complete — preserved user nodes: {', '.join(snap.user_labels) or 'none'}."
            )
        except GalleryClosedError as exc:
            self._set_status(str(exc), error=True)
        except Exception as exc:
            self._set_status(str(exc), error=True)

    # ------------------------------------------------------------------
    # Control Callbacks
    # ------------------------------------------------------------------

    def _on_input_profile_changed(self, _index: int) -> None:
        if self._syncing_ui:
            return
        prof_id = str(self.input_combo.currentData() or "rec709")
        self.state.color_management.input_profile = prof_id
        # Auto-pair CST OUT for LOG inputs; auto-clear for Rec.709 (still manually overridable)
        is_log = prof_id != "rec709"
        self.state.color_management.output_cst_enabled = is_log
        self._syncing_ui = True
        try:
            self.cst_out_check.setChecked(is_log)
        finally:
            self._syncing_ui = False
        self._flush_drx_now()

    def _on_cst_out_changed(self, checked: bool) -> None:
        if self._syncing_ui:
            return
        self.state.color_management.output_cst_enabled = bool(checked)
        self._flush_drx_now()

    def _on_output_profile_changed(self, _index: int) -> None:
        if self._syncing_ui:
            return
        self.state.color_management.output_profile = str(
            self.output_combo.currentData() or "rec709_g24"
        )
        if self.state.color_management.output_cst_enabled:
            self._flush_drx_now()

    def _on_base_cdl_live(self, _val: float) -> None:
        if self._syncing_ui:
            return
        self.state.base.exposure_ev = self.exp_slider.value()
        self.state.base.saturation = self.sat_slider.value()
        try:
            snap = self.bridge.set_base_cdl_live(
                self.state.base.exposure_ev,
                self.state.base.saturation,
                state_for_bootstrap=self.state,
            )
            self._apply_snapshot_to_ui(snap)
            self._set_status(
                f"BASE live CDL — Exp {self.state.base.exposure_ev:+.2f} EV, "
                f"Sat {self.state.base.saturation:.2f}"
            )
        except GalleryClosedError as exc:
            self._set_status(str(exc), error=True)
        except Exception as exc:
            self._set_status(str(exc), error=True)

    def _on_temp_changed(self, val: float) -> None:
        if self._syncing_ui:
            return
        self.state.base.temp = val
        self._schedule_drx_sync()

    def _on_tint_changed(self, val: float) -> None:
        if self._syncing_ui:
            return
        self.state.base.tint = val
        self._schedule_drx_sync()

    def _on_contrast_changed(self, val: float) -> None:
        if self._syncing_ui:
            return
        self.state.tone.contrast = val
        self._schedule_drx_sync()

    def _on_pivot_changed(self, val: float) -> None:
        if self._syncing_ui:
            return
        self.state.tone.pivot = val
        self._schedule_drx_sync()

    def _on_highlights_changed(self, val: float) -> None:
        if self._syncing_ui:
            return
        self.state.tone.highlights = val
        self._schedule_drx_sync()

    def _on_shadows_changed(self, val: float) -> None:
        if self._syncing_ui:
            return
        self.state.tone.shadows = val
        self._schedule_drx_sync()

    def _on_look_combo_changed(self, _index: int) -> None:
        look_id = str(self.look_combo.currentData() or "")
        if not look_id:
            return
        try:
            lk = get_builtin_look(look_id)
            self.look_desc_label.setText(lk.description)
        except KeyError:
            pass

    def _on_apply_builtin_look(self) -> None:
        look_id = str(self.look_combo.currentData() or "")
        if not look_id:
            return
        try:
            intensity = self.look_intensity_slider.value()
            if intensity <= 0.01:
                intensity = 1.0
                self.look_intensity_slider.set_value_silently(1.0)
            self._active_builtin_look_id = look_id
            lk = get_builtin_look(look_id)
            new_state = apply_builtin_look(
                look_id,
                base_color_management=self.state.color_management,
                intensity=intensity,
                preserve_ratio=self.state.ratio,
            )
            self.apply_state_to_ui(new_state)
            self._flush_drx_now()
            self._set_status(
                f"Applied built-in look '{lk.name}' ({int(round(intensity * 100))}%) as native nodes."
            )
        except Exception as exc:
            self._set_status(str(exc), error=True)

    def _on_look_intensity_changed(self, val: float) -> None:
        if self._syncing_ui or not self._active_builtin_look_id:
            return
        try:
            new_state = apply_builtin_look(
                self._active_builtin_look_id,
                base_color_management=self.state.color_management,
                intensity=val,
                preserve_ratio=self.state.ratio,
            )
            self.apply_state_to_ui(new_state)
            self._schedule_drx_sync()
        except Exception as exc:
            self._set_status(str(exc), error=True)

    def _on_pick_color_toggled(self, checked: bool) -> None:
        self.color_shifter.setVisible(bool(checked))
        if checked and not self.color_shifter.has_frame():
            self.color_shifter.grab_live_frame()

    def _on_eyedropper_color_picked(self, res: object) -> None:
        if not isinstance(res, ColorPickResult):
            return
        if res.is_achromatic:
            self._set_status(
                f"Sampled neutral gray {res.hex_code} — adjust WB Temp/Tint or Tone instead."
            )
            return

        self._active_slice = res.band_name
        self.state.color_slice.enabled = True
        self.state.color_slice.band(res.band_name).center = res.center_offset

        self._syncing_ui = True
        try:
            if res.band_name in self.slice_buttons:
                self.slice_buttons[res.band_name].setChecked(True)
            self.color_enable_check.setChecked(True)
            self._update_slice_controls_enabled(True)
            self._load_active_slice_into_sliders()
        finally:
            self._syncing_ui = False

        self._flush_drx_now()
        sign = "+" if res.center_offset >= 0 else ""
        self._set_status(
            f"Targeted {res.band_name} (Center {sign}{res.center_offset:.3f}) from {res.hex_code}."
        )

    def _select_color_slice_band(self, name: str) -> None:
        self._active_slice = name
        self._load_active_slice_into_sliders()

    def _on_color_slice_toggled(self, checked: bool) -> None:
        self._update_slice_controls_enabled(checked)
        if self._syncing_ui:
            return
        self.state.color_slice.enabled = bool(checked)
        self._toggle_native_module("COLOR", checked)

    def _on_slice_center_changed(self, val: float) -> None:
        if self._syncing_ui:
            return
        self.state.color_slice.band(self._active_slice).center = val
        self._refresh_slice_pill_dots()
        self._schedule_drx_sync()

    def _on_slice_hue_changed(self, val: float) -> None:
        if self._syncing_ui:
            return
        self.state.color_slice.band(self._active_slice).hue = val
        self._refresh_slice_pill_dots()
        self._schedule_drx_sync()

    def _on_slice_sat_changed(self, val: float) -> None:
        if self._syncing_ui:
            return
        self.state.color_slice.band(self._active_slice).sat = val
        self._refresh_slice_pill_dots()
        self._schedule_drx_sync()

    def _on_slice_den_changed(self, val: float) -> None:
        if self._syncing_ui:
            return
        self.state.color_slice.band(self._active_slice).density = val
        self._refresh_slice_pill_dots()
        self._schedule_drx_sync()

    def _on_skin_toggled(self, checked: bool) -> None:
        self._skin_body_widget.setVisible(checked)
        if self._syncing_ui:
            return
        self.state.skin.enabled = bool(checked)
        self._toggle_native_module("SKIN", checked)

    def _on_skin_param(self) -> None:
        if self._syncing_ui:
            return
        self.state.skin.hue = self.skin_hue_slider.value()
        self.state.skin.sat = self.skin_sat_slider.value()
        self.state.skin.density = self.skin_den_slider.value()
        self._schedule_drx_sync()

    def _on_bw_toggled(self, checked: bool) -> None:
        if self._syncing_ui:
            return
        self.state.bw.enabled = bool(checked)
        self._toggle_native_module("BW", checked)

    def _on_look_fx_toggled(self, checked: bool) -> None:
        self._look_body_widget.setVisible(checked)
        if self._syncing_ui:
            return
        self.state.look.enabled = bool(checked)
        self._toggle_native_module("LOOK", checked)

    def _on_look_core_changed(self, _index: int) -> None:
        core_id = str(self.look_core_combo.currentData() or "clean")
        is_print = core_id != "clean"
        self.look_blend_slider.set_controls_enabled(is_print)
        if self._syncing_ui:
            return
        self.state.look.core_look = core_id
        if is_print and self.state.look.look_blend <= 1e-4:
            self.state.look.look_blend = 0.45
            self.look_blend_slider.set_value_silently(0.45)
        elif not is_print:
            self.state.look.look_blend = 0.0
            self.look_blend_slider.set_value_silently(0.0)
        self._flush_drx_now()

    def _on_look_fx_param(self) -> None:
        if self._syncing_ui:
            return
        self.state.look.look_blend = self.look_blend_slider.value()
        self.state.look.bleach_bypass = self.look_bleach_slider.value()
        self.state.look.faded_blacks = self.look_fade_slider.value()
        self.state.look.highlight_rolloff = self.look_rolloff_slider.value()
        self.state.look.subtractive_sat = self.look_subsat_slider.value()
        self.state.look.split_amount = self.look_split_amt_slider.value()
        self.state.look.split_angle = self.look_split_angle_slider.value()
        self.state.look.gate_weave = self.look_weave_slider.value()
        self.state.look.flicker = self.look_flicker_slider.value()
        self._schedule_drx_sync()

    def _on_halation_toggled(self, checked: bool) -> None:
        self._hal_body_widget.setVisible(checked)
        if self._syncing_ui:
            return
        self.state.film.halation.enabled = bool(checked)
        self._toggle_native_module("HALATION", checked)

    def _on_halation_param(self) -> None:
        if self._syncing_ui:
            return
        self.state.film.halation.strength = self.hal_strength.value()
        self.state.film.halation.spread = self.hal_spread.value()
        self.state.film.halation.threshold = self.hal_thresh.value()
        self._schedule_drx_sync()

    def _on_glow_toggled(self, checked: bool) -> None:
        self._glow_body_widget.setVisible(checked)
        if self._syncing_ui:
            return
        self.state.film.glow.enabled = bool(checked)
        self._toggle_native_module("GLOW", checked)

    def _on_glow_param(self) -> None:
        if self._syncing_ui:
            return
        self.state.film.glow.gain = self.glow_gain.value()
        self.state.film.glow.spread = self.glow_spread.value()
        self.state.film.glow.threshold = self.glow_thresh.value()
        self.state.film.glow.opacity = self.glow_opacity.value()
        self._schedule_drx_sync()

    def _on_grain_toggled(self, checked: bool) -> None:
        self._grain_body_widget.setVisible(checked)
        if self._syncing_ui:
            return
        self.state.film.grain.enabled = bool(checked)
        self._toggle_native_module("GRAIN", checked)

    def _on_grain_stock_changed(self, _index: int) -> None:
        stock_id = str(self.grain_stock_combo.currentData() or "custom")
        self._update_grain_custom_sliders_enabled(stock_id == "custom")
        if self._syncing_ui:
            return
        self.state.film.grain.stock_preset = stock_id
        self._flush_drx_now()

    def _on_grain_param(self) -> None:
        if self._syncing_ui:
            return
        self.state.film.grain.stock_preset = "custom"
        self.state.film.grain.strength = self.grain_strength.value()
        self.state.film.grain.size = self.grain_size.value()
        self.state.film.grain.texture = self.grain_texture.value()
        self._schedule_drx_sync()

    def _on_vignette_toggled(self, checked: bool) -> None:
        self._vig_body_widget.setVisible(checked)
        if self._syncing_ui:
            return
        self.state.film.vignette.enabled = bool(checked)
        self._toggle_native_module("VIGNETTE", checked)

    def _on_vignette_param(self) -> None:
        if self._syncing_ui:
            return
        self.state.film.vignette.size = self.vig_size.value()
        self.state.film.vignette.softness = self.vig_softness.value()
        self.state.film.vignette.opacity = self.vig_opacity.value()
        self._schedule_drx_sync()

    def _on_ratio_toggled(self, checked: bool) -> None:
        self._ratio_body_widget.setVisible(checked)
        if self._syncing_ui:
            return
        self.state.ratio.enabled = bool(checked)
        self._toggle_native_module("RATIO", checked)

    def _on_ratio_aspect_changed(self, _index: int) -> None:
        if self._syncing_ui:
            return
        self.state.ratio.aspect = str(self.ratio_combo.currentData() or "2.39")
        self._flush_drx_now()

    def _on_ratio_param(self) -> None:
        if self._syncing_ui:
            return
        self.state.ratio.edge_softness = self.ratio_softness.value()
        self._schedule_drx_sync()

    def _toggle_native_module(self, label: str, enabled: bool) -> None:
        try:
            snap = self.bridge.set_module_enabled_live(
                label,
                enabled,
                state_for_insert=self.state,
                preserve_disabled_labels=self._disabled_managed_to_preserve(),
            )
            self._apply_snapshot_to_ui(snap)
            self._set_status(f"{label} -> {'ON' if enabled else 'OFF'} (native Resolve node)")
        except GalleryClosedError as exc:
            self._set_status(str(exc), error=True)
        except Exception as exc:
            self._set_status(str(exc), error=True)

    # ------------------------------------------------------------------
    # Presets & Still Export
    # ------------------------------------------------------------------

    def _refresh_preset_combo(self, select_name: str | None = None) -> None:
        self.preset_combo.clear()
        presets = self.preset_store.list_presets()
        if not presets:
            self.preset_combo.addItem("(No saved presets)", "")
            self.load_preset_btn.setEnabled(False)
            self.del_preset_btn.setEnabled(False)
            return
        for meta in presets:
            self.preset_combo.addItem(meta.name, meta.slug)
        self.load_preset_btn.setEnabled(True)
        self.del_preset_btn.setEnabled(True)
        if select_name:
            idx = self.preset_combo.findText(select_name)
            if idx >= 0:
                self.preset_combo.setCurrentIndex(idx)

    def _on_save_preset(self) -> None:
        name = self.preset_name_edit.text().strip()
        if not name:
            self._set_status("Enter a preset name before saving.", error=True)
            return
        try:
            meta = self.preset_store.save_preset(name, self.state)
            self.preset_name_edit.clear()
            self._refresh_preset_combo(select_name=meta.name)
            self._set_status(f"Saved JSON preset '{meta.name}'.")
        except Exception as exc:
            self._set_status(str(exc), error=True)

    def _on_load_preset(self) -> None:
        slug = str(self.preset_combo.currentData() or "")
        if not slug:
            return
        try:
            loaded = self.preset_store.load_preset(slug)
            self.apply_state_to_ui(loaded)
            self._flush_drx_now()
            self._set_status(f"Loaded preset '{self.preset_combo.currentText()}'.")
        except Exception as exc:
            self._set_status(str(exc), error=True)

    def _on_delete_preset(self) -> None:
        slug = str(self.preset_combo.currentData() or "")
        name = self.preset_combo.currentText()
        if not slug:
            return
        if self.preset_store.delete_preset(slug):
            self._refresh_preset_combo()
            self._set_status(f"Deleted preset '{name}'.")

    def _on_export_jpeg(self) -> None:
        default_name = "nodecraft_still.jpg"
        clip_txt = self.clip_label.text().replace("Clip:", "").strip()
        if clip_txt and clip_txt != "—":
            stem = Path(clip_txt).stem
            if stem:
                default_name = f"{stem}_grade.jpg"
        default_dir = Path.home() / "Pictures"
        if not default_dir.exists():
            default_dir = Path.home()
        path_str, _flt = QtWidgets.QFileDialog.getSaveFileName(
            self,
            "Export Current Frame as JPEG Still",
            str(default_dir / default_name),
            "JPEG Image (*.jpg *.jpeg)",
        )
        if not path_str:
            return
        try:
            saved = self.bridge.export_current_frame_jpeg(Path(path_str))
            kb = saved.stat().st_size / 1024.0
            self._set_status(f"Exported JPEG still: {saved.name} ({kb:.1f} KB)")
        except Exception as exc:
            self._set_status(str(exc), error=True)

    # ------------------------------------------------------------------
    # Match & Tools Bridge Callbacks
    # ------------------------------------------------------------------

    def _on_match_panel_status(self, msg: str, is_err: bool) -> None:
        if (
            not is_err
            and self._last_match_camera_note
            and msg.startswith("Captured source clip frame")
        ):
            note = self._last_match_camera_note
            self._last_match_camera_note = ""
            self._set_status(f"{msg} — {note}", error=False)
            return
        self._set_status(msg, error=is_err)

    def _grab_source_frame_for_match(self) -> tuple[Image.Image, str]:
        pre_snap = self.bridge.inspect_clip()
        # A newly opened panel has neutral settings even when the clip already
        # contains a camera transform. Read that transform before choosing a graph.
        if "CST IN" in pre_snap.label_index_map and not self.state.color_management.is_active():
            _, existing = self.bridge.read_clip_grade_state()
            if not existing.color_management.needs_cst_in():
                raise ValueError("Select the camera input on the Grade tab before matching.")
            synced = self.state.clamped()
            synced.color_management = existing.color_management
            self.apply_state_to_ui(synced)
        detected = self._auto_detect_camera_if_unconfigured(pre_snap)
        snap, img = self.bridge.capture_source_frame_for_matching(
            bypass_existing_nodecraft=True,
            preserve_cst=True,
            required_cm=self.state.color_management,
            restore_enabled_map=self.state.managed_enabled_map(),
        )
        self._apply_snapshot_to_ui(snap)
        if detected.is_log:
            self._last_match_camera_note = (
                f"Auto-detected {detected.camera_label} (CST IN & CST OUT active)"
            )
            self._set_status(
                f"Auto-detected {detected.camera_label} — keeping CST IN & CST OUT active for matching."
            )
        else:
            self._last_match_camera_note = ""
        return img, snap.clip_name

    def _grab_live_frame_for_palette(self) -> tuple[Image.Image, str]:
        snap, img = self.bridge.capture_current_frame_image()
        self._apply_snapshot_to_ui(snap)
        return img, snap.clip_name

    def _grab_before_after_for_split(self) -> tuple[Image.Image, Image.Image, str]:
        if self._bypass_active:
            # Ensure we capture AFTER with Nodecraft enabled before running B/A capture
            self.bridge.set_nodecraft_bypass(
                False,
                restore_enabled_map=self.state.managed_enabled_map(),
                exclude_labels=CST_LABELS,
            )
            self._set_bypass_ui_silently(False)
        snap, before_img, after_img = self.bridge.capture_before_after_frames(
            restore_enabled_map=self.state.managed_enabled_map(),
            exclude_labels=CST_LABELS,
        )
        self._apply_snapshot_to_ui(snap)
        return before_img, after_img, snap.clip_name

    def _on_apply_matched_state(self, matched_state: object) -> None:
        if not isinstance(matched_state, GradeState):
            return
        self.apply_state_to_ui(matched_state)
        self._flush_drx_now()

    def _on_apply_matched_dag(self, dag_result: object) -> None:
        if not isinstance(dag_result, DagMatchResult):
            return
        if self._drx_timer.isActive():
            self._drx_timer.stop()
        try:
            if self._bypass_active:
                self._set_bypass_ui_silently(False)
            snap = self.bridge.apply_dag(dag_result.dag, preserve_user_nodes=True)
            self._apply_snapshot_to_ui(snap)
            self.apply_state_to_ui(dag_result.grade_state)
            self._set_status(
                f"Applied Pro DAG ({dag_result.diagnostics.topology_tag}, {len(snap.nodes)} native nodes)."
            )
        except GalleryClosedError as exc:
            self._set_status(str(exc), error=True)
        except Exception as exc:
            self._set_status(str(exc), error=True)

    def _on_refine_matched_dag(self, payload: object) -> None:
        if not isinstance(payload, dict):
            return
        ref_img = payload.get("reference_image")
        if ref_img is None:
            self._set_status("Load a Reference Still before running 2-Pass Live Refine.", error=True)
            return
        if self._drx_timer.isActive():
            self._drx_timer.stop()
        try:
            if self._bypass_active:
                self._set_bypass_ui_silently(False)
            self._set_status("Running 2-Pass Live Closed-Loop Calibration in Resolve...")
            QtWidgets.QApplication.processEvents()
            refine_res = refine_dag_match_live(
                self.bridge,
                ref_img,
                source_image=payload.get("source_image"),
                base_color_management=self.state.color_management.clamped(),
                strength=float(payload.get("strength", 0.75)),
                skin_protect=float(payload.get("skin_protect", 0.65)),
                adaptive_portrait=bool(payload.get("adaptive_portrait", True)),
                include_adaptive_fx=bool(payload.get("include_adaptive_fx", True)),
                source_label=str(payload.get("source_label", "")),
                reference_label=str(payload.get("reference_label", "")),
                preserve_user_nodes=True,
            )
            self._apply_snapshot_to_ui(refine_res.snapshot)
            self.apply_state_to_ui(refine_res.final_match.grade_state)
            self.match_panel.update_live_refine_diagnostics(refine_res)
            self._set_status(refine_res.summary_text())
        except GalleryClosedError as exc:
            self._set_status(str(exc), error=True)
        except Exception as exc:
            self._set_status(str(exc), error=True)

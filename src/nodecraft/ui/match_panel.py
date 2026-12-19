"""Offline Reference Matcher, 8-Color Palette & Before/After Split UI panel."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Callable

from PIL import Image
from PySide6 import QtCore, QtGui, QtWidgets

from nodecraft.engine.dag_matcher import (
    DagMatchResult,
    LiveRefineResult,
    rescale_dag_match,
    synthesize_dag_match,
)
from nodecraft.engine.matcher import MatchResult, blend_grade_state, match_reference_to_grade
from nodecraft.engine.palette import (
    ColorPalette,
    export_before_after_side_by_side,
    export_before_after_wipe_gif,
    export_palette_card,
    extract_palette,
    load_pil_rgb,
)
from nodecraft.engine.state import ColorManagementState, GradeState
from nodecraft.ui.widgets import ChevronComboBox, CollapsibleSection, ParameterSlider


def pil_to_qpixmap(img: Image.Image, target_w: int, target_h: int) -> QtGui.QPixmap:
    """Convert a PIL Image to an aspect-fitted `QPixmap` cleanly with no file I/O."""
    rgb = load_pil_rgb(img)
    w, h = rgb.size
    if w <= 0 or h <= 0:
        return QtGui.QPixmap()
    scale = min(target_w / float(w), target_h / float(h))
    nw = max(1, int(round(w * scale)))
    nh = max(1, int(round(h * scale)))
    resized = rgb.resize((nw, nh), Image.Resampling.BILINEAR)
    raw = resized.tobytes("raw", "RGB")
    qimg = QtGui.QImage(raw, nw, nh, nw * 3, QtGui.QImage.Format.Format_RGB888).copy()
    return QtGui.QPixmap.fromImage(qimg)


class _ThumbnailCard(QtWidgets.QFrame):
    """Compact 16:9 image preview slot with caption label."""

    def __init__(self, placeholder: str, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("ThumbFrame")
        self._placeholder = placeholder
        self._image: Image.Image | None = None

        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.setSpacing(3)

        self.preview = QtWidgets.QLabel(placeholder)
        self.preview.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.preview.setFixedHeight(88)
        self.preview.setStyleSheet("color: #777785; font-size: 10px; background: #121216; border-radius: 3px;")
        lay.addWidget(self.preview)

        self.caption = QtWidgets.QLabel("—")
        self.caption.setObjectName("Muted")
        self.caption.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.caption.setStyleSheet("font-size: 10px; color: #9c9ca8;")
        lay.addWidget(self.caption)

    def set_image(self, img: Image.Image | None, caption: str = "") -> None:
        self._image = img
        if img is None:
            self.preview.setPixmap(QtGui.QPixmap())
            self.preview.setText(self._placeholder)
            self.caption.setText("—")
            return
        w = max(140, self.preview.width() or 154)
        h = max(78, self.preview.height() or 88)
        self.preview.setText("")
        self.preview.setPixmap(pil_to_qpixmap(img, w, h))
        short_cap = Path(caption).name if caption else f"{img.size[0]}x{img.size[1]}"
        if len(short_cap) > 22:
            short_cap = short_cap[:19] + "..."
        self.caption.setText(short_cap)
        self.caption.setToolTip(caption or f"{img.size[0]}x{img.size[1]}")


class PaletteStripWidget(QtWidgets.QWidget):
    """8-swatch perceptual palette grid with one-click HEX copy."""

    hex_copied = QtCore.Signal(str)

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._palette: ColorPalette | None = None

        grid = QtWidgets.QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(4)
        grid.setVerticalSpacing(3)

        self._tiles: list[QtWidgets.QPushButton] = []
        self._labels: list[QtWidgets.QLabel] = []
        for idx in range(8):
            tile = QtWidgets.QPushButton()
            tile.setObjectName("SwatchTile")
            tile.setFixedHeight(32)
            tile.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            tile.setEnabled(False)
            tile.clicked.connect(lambda _checked, i=idx: self._copy_swatch(i))
            grid.addWidget(tile, 0, idx)
            self._tiles.append(tile)

            lbl = QtWidgets.QLabel("—")
            lbl.setObjectName("SwatchHex")
            lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            grid.addWidget(lbl, 1, idx)
            self._labels.append(lbl)

    def set_palette(self, palette: ColorPalette | None) -> None:
        self._palette = palette
        if palette is None or not palette.swatches:
            for tile, lbl in zip(self._tiles, self._labels):
                tile.setEnabled(False)
                tile.setStyleSheet("background-color: #1c1c22; border: 1px solid #2e2e38; border-radius: 4px;")
                tile.setToolTip("No palette extracted yet")
                lbl.setText("—")
            return

        for idx in range(8):
            tile = self._tiles[idx]
            lbl = self._labels[idx]
            if idx < len(palette.swatches):
                sw = palette.swatches[idx]
                tile.setEnabled(True)
                tile.setStyleSheet(
                    f"QPushButton#SwatchTile {{ background-color: {sw.hex}; border: 1px solid #3c3c48; border-radius: 4px; }}"
                    f"QPushButton#SwatchTile:hover {{ border: 1px solid #f0f0f8; }}"
                )
                tile.setToolTip(
                    f"{sw.hex}  ({sw.coverage_pct:.1f}% coverage)\n"
                    f"RGB {sw.rgb[0]}, {sw.rgb[1]}, {sw.rgb[2]} — click to copy HEX"
                )
                lbl.setText(sw.hex[1:])
                lbl.setToolTip(f"{sw.hex} ({sw.coverage_pct:.1f}%)")
            else:
                tile.setEnabled(False)
                lbl.setText("—")

    def _copy_swatch(self, index: int) -> None:
        if self._palette is None or index >= len(self._palette.swatches):
            return
        hex_code = self._palette.swatches[index].hex
        clipboard = QtWidgets.QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(hex_code)
        self.hex_copied.emit(hex_code)


class SplitCompareWidget(QtWidgets.QWidget):
    """Interactive draggable & animatable Before / After vertical split-wipe preview."""

    ratio_changed = QtCore.Signal(float)

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(176)
        self.setMinimumWidth(280)
        self.setCursor(QtCore.Qt.CursorShape.SplitHCursor)
        self._before_img: Image.Image | None = None
        self._after_img: Image.Image | None = None
        self._before_pm = QtGui.QPixmap()
        self._after_pm = QtGui.QPixmap()
        self._ratio = 0.50
        self._dragging = False
        self._anim_phase = 0.0

        self._anim_timer = QtCore.QTimer(self)
        self._anim_timer.setInterval(25)  # ~40 FPS smooth wipe
        self._anim_timer.timeout.connect(self._tick_animation)

    def has_frames(self) -> bool:
        return self._before_img is not None and self._after_img is not None

    def set_frames(self, before: Image.Image | None, after: Image.Image | None) -> None:
        self._before_img = before
        self._after_img = after
        self._rebuild_pixmaps()
        self.update()

    def set_ratio(self, ratio: float) -> None:
        clamped = max(0.0, min(1.0, float(ratio)))
        if abs(clamped - self._ratio) > 1e-4:
            self._ratio = clamped
            self.ratio_changed.emit(self._ratio)
            self.update()

    def ratio(self) -> float:
        return self._ratio

    def is_animating(self) -> bool:
        return self._anim_timer.isActive()

    def set_animating(self, active: bool) -> None:
        if active and self.has_frames():
            # Start phase smoothly from current wipe position
            norm = max(-1.0, min(1.0, (0.5 - self._ratio) / 0.44))
            self._anim_phase = math.acos(norm)
            self._anim_timer.start()
        else:
            self._anim_timer.stop()

    def _tick_animation(self) -> None:
        self._anim_phase = (self._anim_phase + 0.075) % (2.0 * math.pi)
        self.set_ratio(0.5 - 0.44 * math.cos(self._anim_phase))

    def _rebuild_pixmaps(self) -> None:
        w = max(280, self.width() - 2)
        h = max(140, self.height() - 2)
        if self._before_img is not None and self._after_img is not None:
            self._before_pm = pil_to_qpixmap(self._before_img, w, h)
            self._after_pm = pil_to_qpixmap(self._after_img, w, h)
        else:
            self._before_pm = QtGui.QPixmap()
            self._after_pm = QtGui.QPixmap()

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        if self.has_frames():
            self._rebuild_pixmaps()

    def _update_ratio_from_pos(self, x: float) -> None:
        rect = self._image_rect()
        if rect.width() <= 0:
            return
        self.set_ratio((x - rect.left()) / float(rect.width()))

    def _image_rect(self) -> QtCore.QRect:
        if self._after_pm.isNull():
            return self.rect().adjusted(1, 1, -1, -1)
        pw = self._after_pm.width()
        ph = self._after_pm.height()
        ox = (self.width() - pw) // 2
        oy = (self.height() - ph) // 2
        return QtCore.QRect(ox, oy, pw, ph)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton and self.has_frames():
            self._dragging = True
            self.set_animating(False)
            self._update_ratio_from_pos(event.position().x())
            event.accept()

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        if self._dragging and self.has_frames():
            self._update_ratio_from_pos(event.position().x())
            event.accept()

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        if self._dragging:
            self._dragging = False
            event.accept()

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        frame_rect = self.rect().adjusted(0, 0, -1, -1)
        painter.fillRect(frame_rect, QtGui.QColor("#121216"))
        painter.setPen(QtGui.QPen(QtGui.QColor("#2f2f38"), 1))
        painter.drawRoundedRect(frame_rect, 5, 5)

        if not self.has_frames() or self._after_pm.isNull() or self._before_pm.isNull():
            painter.setPen(QtGui.QColor("#7e7e8c"))
            painter.drawText(
                frame_rect,
                QtCore.Qt.AlignmentFlag.AlignCenter,
                "Click 'Capture B/A Frames' to compare Before & After",
            )
            painter.end()
            return

        img_rect = self._image_rect()
        split_x = img_rect.left() + int(round(img_rect.width() * self._ratio))

        # Draw AFTER full image, then clip left side for BEFORE
        painter.drawPixmap(img_rect.topLeft(), self._after_pm)
        left_w = max(0, split_x - img_rect.left())
        if left_w > 0:
            painter.save()
            painter.setClipRect(QtCore.QRect(img_rect.left(), img_rect.top(), left_w, img_rect.height()))
            painter.drawPixmap(img_rect.topLeft(), self._before_pm)
            painter.restore()

        # Crisp wipe divider line + center grip handle
        painter.setPen(QtGui.QPen(QtGui.QColor("#ececf4"), 1.6))
        painter.drawLine(split_x, img_rect.top(), split_x, img_rect.bottom())

        cy = img_rect.center().y()
        painter.setBrush(QtGui.QColor("#202026"))
        painter.setPen(QtGui.QPen(QtGui.QColor("#dcdce6"), 1.2))
        painter.drawEllipse(QtCore.QPoint(split_x, cy), 9, 9)
        painter.setPen(QtGui.QColor("#ececf4"))
        painter.drawText(
            QtCore.QRect(split_x - 9, cy - 9, 18, 18),
            QtCore.Qt.AlignmentFlag.AlignCenter,
            "↔",
        )

        # Corner badges
        font = painter.font()
        font.setPointSize(8)
        font.setBold(True)
        painter.setFont(font)
        for text, rect in (
            ("BEFORE", QtCore.QRect(img_rect.left() + 8, img_rect.top() + 8, 56, 19)),
            ("AFTER", QtCore.QRect(img_rect.right() - 58, img_rect.top() + 8, 50, 19)),
        ):
            painter.setBrush(QtGui.QColor(18, 18, 22, 210))
            painter.setPen(QtGui.QPen(QtGui.QColor("#484856"), 1))
            painter.drawRoundedRect(rect, 3, 3)
            painter.setPen(QtGui.QColor("#e4e4ee"))
            painter.drawText(rect, QtCore.Qt.AlignmentFlag.AlignCenter, text)

        painter.end()


class MatchToolsPanel(QtWidgets.QWidget):
    """Scrollable `Match & Tools` tab for Reference Matcher, 8-Color Palette, and B/A Split."""

    apply_match_requested = QtCore.Signal(object)   # emits GradeState (Classic Serial mode)
    apply_dag_requested = QtCore.Signal(object)     # emits DagMatchResult (Pro Adaptive DAG 1-pass)
    refine_dag_requested = QtCore.Signal(object)    # emits dict payload (Pro Adaptive DAG 2-pass live)
    status_message = QtCore.Signal(str, bool)       # (message, is_error)

    def __init__(
        self,
        *,
        grab_source_cb: Callable[[], tuple[Image.Image, str]],
        grab_live_frame_cb: Callable[[], tuple[Image.Image, str]],
        grab_before_after_cb: Callable[[], tuple[Image.Image, Image.Image, str]],
        get_color_mgmt_cb: Callable[[], ColorManagementState],
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._grab_source_cb = grab_source_cb
        self._grab_live_frame_cb = grab_live_frame_cb
        self._grab_before_after_cb = grab_before_after_cb
        self._get_color_mgmt_cb = get_color_mgmt_cb

        self._source_img: Image.Image | None = None
        self._source_label = ""
        self._ref_img: Image.Image | None = None
        self._ref_label = ""
        self._last_match: MatchResult | None = None
        self._last_dag_match: DagMatchResult | None = None
        self._last_refine: LiveRefineResult | None = None

        self._palette_img: Image.Image | None = None
        self._palette_label = ""
        self._current_palette: ColorPalette | None = None

        self._before_img: Image.Image | None = None
        self._after_img: Image.Image | None = None
        self._split_clip_label = ""

        self._build_ui()

    def _build_ui(self) -> None:
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        content = QtWidgets.QWidget()
        self.sections_lay = QtWidgets.QVBoxLayout(content)
        self.sections_lay.setContentsMargins(10, 4, 10, 10)
        self.sections_lay.setSpacing(8)

        self._build_matcher_section()
        self._build_palette_section()
        self._build_split_section()

        self.sections_lay.addStretch(1)
        scroll.setWidget(content)
        outer.addWidget(scroll, 1)

    # ------------------------------------------------------------------
    # Section 1: Offline Reference Color Matcher (OkLab)
    # ------------------------------------------------------------------

    def _build_matcher_section(self) -> None:
        sec = CollapsibleSection("OFFLINE REFERENCE MATCHER (OKLAB)", expanded=True)
        lay = sec.body_layout

        # Dual thumbnails (Source vs Reference)
        thumb_row = QtWidgets.QHBoxLayout()
        thumb_row.setSpacing(6)
        self.source_thumb = _ThumbnailCard("Source Clip Frame")
        self.ref_thumb = _ThumbnailCard("Reference Still")
        thumb_row.addWidget(self.source_thumb, 1)
        thumb_row.addWidget(self.ref_thumb, 1)
        lay.addLayout(thumb_row)

        # Capture / Load row
        pick_row = QtWidgets.QHBoxLayout()
        pick_row.setSpacing(6)
        self.grab_src_btn = QtWidgets.QPushButton("Grab Clip Frame")
        self.grab_src_btn.setToolTip(
            "Capture current Resolve clip frame (keeps CST IN & CST OUT active, bypasses creative nodes)"
        )
        self.grab_src_btn.clicked.connect(self.grab_source_frame)

        self.load_ref_btn = QtWidgets.QPushButton("Load Reference...")
        self.load_ref_btn.setToolTip("Load a local reference still (.jpg, .png, .tif, .webp)")
        self.load_ref_btn.clicked.connect(self._on_browse_reference)

        pick_row.addWidget(self.grab_src_btn, 1)
        pick_row.addWidget(self.load_ref_btn, 1)
        lay.addLayout(pick_row)

        # Match Mode selector (Pro Adaptive DAG default vs Classic Serial)
        mode_row = QtWidgets.QHBoxLayout()
        mode_row.setSpacing(6)
        mode_lbl = QtWidgets.QLabel("Match Mode")
        mode_lbl.setObjectName("ParamLabel")
        self.match_mode_combo = ChevronComboBox()
        self.match_mode_combo.addItem("Pro Adaptive DAG", "dag")
        self.match_mode_combo.addItem("Classic Serial", "serial")
        self.match_mode_combo.setToolTip(
            "Pro Adaptive DAG builds multi-branch Resolve graphs (Parallel/Layer Mixers, Blue Key, Curves); "
            "Classic Serial uses the linear Grade tab stack."
        )
        self.match_mode_combo.currentIndexChanged.connect(self._on_match_mode_changed)
        mode_row.addWidget(mode_lbl)
        mode_row.addWidget(self.match_mode_combo, 1)
        lay.addLayout(mode_row)

        # Match controls
        self.strength_slider = ParameterSlider(
            "Match Strength",
            minimum=0.0,
            maximum=1.0,
            default=0.75,
            scale=100,
            fmt=lambda v: f"{int(round(v * 100))}%",
        )
        self.strength_slider.value_changed.connect(self._on_strength_changed)
        lay.addWidget(self.strength_slider)

        self.skin_protect_slider = ParameterSlider(
            "Skin Protection",
            minimum=0.0,
            maximum=1.0,
            default=0.65,
            scale=100,
            fmt=lambda v: f"{int(round(v * 100))}%",
        )
        self.skin_protect_slider.committed.connect(lambda _v: self._reanalyze_if_ready())
        lay.addWidget(self.skin_protect_slider)

        self.portrait_check = QtWidgets.QCheckBox("Adaptive portrait lighting")
        self.portrait_check.setChecked(True)
        self.portrait_check.setToolTip(
            "Separate skin, light and background for bright outdoor footage and warm, dark portraits. "
            "Requires camera and output transforms and Skin Protection above zero. "
            "Uses native color and brightness keys without tracking."
        )
        self.portrait_check.toggled.connect(lambda _c: self._reanalyze_if_ready())
        lay.addWidget(self.portrait_check)

        self.adaptive_fx_check = QtWidgets.QCheckBox("Include adaptive Film FX suggestions")
        self.adaptive_fx_check.setChecked(True)
        self.adaptive_fx_check.setToolTip(
            "Allow matcher to suggest subtle native Film Look, Halation, Glow, Grain, or Vignette nodes"
        )
        self.adaptive_fx_check.toggled.connect(lambda _c: self._reanalyze_if_ready())
        lay.addWidget(self.adaptive_fx_check)

        self.live_refine_check = QtWidgets.QCheckBox("2-Pass Live Refine (closed-loop)")
        self.live_refine_check.setChecked(True)
        self.live_refine_check.setToolTip(
            "Measure Resolve's live rendered Pass 1 frame and run a damped Pass 2 calibration "
            "with automatic no-regression safety guard"
        )
        self.live_refine_check.toggled.connect(self._update_apply_button_label)
        lay.addWidget(self.live_refine_check)

        # Analyze & Apply row
        act_row = QtWidgets.QHBoxLayout()
        act_row.setSpacing(6)
        self.analyze_btn = QtWidgets.QPushButton("Analyze")
        self.analyze_btn.setToolTip("Run local deterministic OkLab analysis without changing Resolve yet")
        self.analyze_btn.clicked.connect(self.run_analysis)

        self.apply_match_btn = QtWidgets.QPushButton("Apply && 2-Pass Refine")
        self.apply_match_btn.setObjectName("PrimaryBtn")
        self.apply_match_btn.setEnabled(False)
        self.apply_match_btn.setToolTip("Write matched parameters into real editable Resolve Color Page nodes")
        self.apply_match_btn.clicked.connect(self.apply_current_match)

        act_row.addWidget(self.analyze_btn, 1)
        act_row.addWidget(self.apply_match_btn, 2)
        lay.addLayout(act_row)

        # Compact diagnostics summary box
        diag_box = QtWidgets.QFrame()
        diag_box.setObjectName("DiagBox")
        diag_lay = QtWidgets.QVBoxLayout(diag_box)
        diag_lay.setContentsMargins(8, 7, 8, 7)
        diag_lay.setSpacing(4)

        self.diag_nodes_lbl = QtWidgets.QLabel("Planned nodes: —")
        self.diag_nodes_lbl.setStyleSheet("color: #9dc2f0; font-size: 11px; font-weight: 600;")
        self.diag_nodes_lbl.setWordWrap(True)
        diag_lay.addWidget(self.diag_nodes_lbl)

        self.diag_body_lbl = QtWidgets.QLabel(
            "Grab the active clip frame and load any local reference still to compute a deterministic OkLab match."
        )
        self.diag_body_lbl.setObjectName("Muted")
        self.diag_body_lbl.setWordWrap(True)
        diag_lay.addWidget(self.diag_body_lbl)

        lay.addWidget(diag_box)
        self.sections_lay.addWidget(sec)

    # ------------------------------------------------------------------
    # Section 2: 8-Color Dominant Palette (OkLab)
    # ------------------------------------------------------------------

    def _build_palette_section(self) -> None:
        sec = CollapsibleSection("8-COLOR DOMINANT PALETTE (OKLAB)", expanded=True)
        lay = sec.body_layout

        src_row = QtWidgets.QHBoxLayout()
        src_row.setSpacing(5)
        self.pal_live_btn = QtWidgets.QPushButton("From Live Clip")
        self.pal_live_btn.setToolTip("Extract 8 perceptual OkLab swatches from active Resolve frame")
        self.pal_live_btn.clicked.connect(self.extract_palette_from_live_clip)

        self.pal_ref_btn = QtWidgets.QPushButton("From Reference")
        self.pal_ref_btn.setToolTip("Extract 8 perceptual OkLab swatches from loaded Reference Still")
        self.pal_ref_btn.clicked.connect(self.extract_palette_from_reference)

        self.pal_sort_combo = ChevronComboBox()
        self.pal_sort_combo.addItem("Luma", "luminance")
        self.pal_sort_combo.addItem("Area", "dominance")
        self.pal_sort_combo.addItem("Hue", "hue")
        self.pal_sort_combo.setFixedWidth(84)
        self.pal_sort_combo.currentIndexChanged.connect(self._on_palette_sort_changed)

        src_row.addWidget(self.pal_live_btn, 1)
        src_row.addWidget(self.pal_ref_btn, 1)
        src_row.addWidget(self.pal_sort_combo)
        lay.addLayout(src_row)

        self.palette_strip = PaletteStripWidget()
        self.palette_strip.hex_copied.connect(
            lambda hx: self.status_message.emit(f"Copied swatch {hx} to clipboard.", False)
        )
        lay.addWidget(self.palette_strip)

        pal_act = QtWidgets.QHBoxLayout()
        pal_act.setSpacing(6)
        self.copy_hex_btn = QtWidgets.QPushButton("Copy 8 HEX")
        self.copy_hex_btn.setEnabled(False)
        self.copy_hex_btn.clicked.connect(self.copy_all_hex_codes)

        self.export_pal_btn = QtWidgets.QPushButton("Export Palette PNG...")
        self.export_pal_btn.setEnabled(False)
        self.export_pal_btn.clicked.connect(self._on_export_palette_png)

        pal_act.addWidget(self.copy_hex_btn, 1)
        pal_act.addWidget(self.export_pal_btn, 1)
        lay.addLayout(pal_act)

        self.sections_lay.addWidget(sec)

    # ------------------------------------------------------------------
    # Section 3: Before / After Split Comparison
    # ------------------------------------------------------------------

    def _build_split_section(self) -> None:
        sec = CollapsibleSection("BEFORE / AFTER SPLIT COMPARISON", expanded=True)
        lay = sec.body_layout

        self.split_widget = SplitCompareWidget()
        self.split_widget.ratio_changed.connect(self._on_split_widget_ratio)
        lay.addWidget(self.split_widget)

        self.wipe_slider = ParameterSlider(
            "Wipe Position",
            minimum=0.0,
            maximum=1.0,
            default=0.50,
            scale=100,
            fmt=lambda v: f"{int(round(v * 100))}%",
        )
        self.wipe_slider.value_changed.connect(self._on_wipe_slider_changed)
        lay.addWidget(self.wipe_slider)

        row1 = QtWidgets.QHBoxLayout()
        row1.setSpacing(6)
        self.capture_ba_btn = QtWidgets.QPushButton("Capture B/A Frames")
        self.capture_ba_btn.setToolTip(
            "Capture real Before (Nodecraft bypassed) and After (graded) frames from Resolve"
        )
        self.capture_ba_btn.clicked.connect(self.capture_before_after)

        self.anim_wipe_btn = QtWidgets.QPushButton("Animate Wipe")
        self.anim_wipe_btn.setCheckable(True)
        self.anim_wipe_btn.setEnabled(False)
        self.anim_wipe_btn.toggled.connect(self._on_animate_toggled)

        row1.addWidget(self.capture_ba_btn, 2)
        row1.addWidget(self.anim_wipe_btn, 1)
        lay.addLayout(row1)

        row2 = QtWidgets.QHBoxLayout()
        row2.setSpacing(6)
        self.export_sbs_btn = QtWidgets.QPushButton("Export Side-by-Side PNG...")
        self.export_sbs_btn.setEnabled(False)
        self.export_sbs_btn.clicked.connect(self._on_export_side_by_side)

        self.export_gif_btn = QtWidgets.QPushButton("Export Wipe GIF...")
        self.export_gif_btn.setEnabled(False)
        self.export_gif_btn.clicked.connect(self._on_export_wipe_gif)

        row2.addWidget(self.export_sbs_btn, 1)
        row2.addWidget(self.export_gif_btn, 1)
        lay.addLayout(row2)

        self.sections_lay.addWidget(sec)

    # ------------------------------------------------------------------
    # Public Programmatic Helpers (also used in tests & automation)
    # ------------------------------------------------------------------

    def set_source_image(self, img: Image.Image, label: str = "Source") -> None:
        self._source_img = load_pil_rgb(img)
        self._source_label = label
        self.source_thumb.set_image(self._source_img, label)

    def set_reference_image(self, img: Image.Image, label: str = "Reference") -> None:
        self._ref_img = load_pil_rgb(img)
        self._ref_label = label
        self.ref_thumb.set_image(self._ref_img, label)

    def set_before_after_images(
        self,
        before: Image.Image,
        after: Image.Image,
        label: str = "Compare",
    ) -> None:
        self._before_img = load_pil_rgb(before)
        self._after_img = load_pil_rgb(after)
        self._split_clip_label = label
        self.split_widget.set_frames(self._before_img, self._after_img)
        self.anim_wipe_btn.setEnabled(True)
        self.export_sbs_btn.setEnabled(True)
        self.export_gif_btn.setEnabled(True)

    # ------------------------------------------------------------------
    # Reference Matcher Actions
    # ------------------------------------------------------------------

    def grab_source_frame(self) -> None:
        try:
            img, label = self._grab_source_cb()
            self.set_source_image(img, label)
            self.status_message.emit(f"Captured source clip frame ({img.size[0]}x{img.size[1]}).", False)
            if self._ref_img is not None:
                self.run_analysis()
        except Exception as exc:
            self.status_message.emit(str(exc), True)

    def _on_browse_reference(self) -> None:
        start_dir = Path.home() / "Pictures"
        if not start_dir.exists():
            start_dir = Path.home()
        path_str, _flt = QtWidgets.QFileDialog.getOpenFileName(
            self,
            "Select Reference Still",
            str(start_dir),
            "Images (*.jpg *.jpeg *.png *.tif *.tiff *.webp *.bmp)",
        )
        if not path_str:
            return
        self.load_reference_file(Path(path_str))

    def load_reference_file(self, path: Path) -> None:
        try:
            img = load_pil_rgb(path)
            self.set_reference_image(img, path.name)
            # Also refresh palette preview from the newly loaded reference if palette is empty
            if self._current_palette is None:
                self._extract_and_display_palette(img, path.name)
            self.status_message.emit(f"Loaded reference still: {path.name}", False)
            if self._source_img is not None:
                self.run_analysis()
        except Exception as exc:
            self.status_message.emit(f"Failed to load reference: {exc}", True)

    def match_mode(self) -> str:
        """Return active Reference Matcher mode: `'dag'` (Pro Adaptive DAG) or `'serial'`."""
        return str(self.match_mode_combo.currentData() or "dag")

    def set_match_mode(self, mode: str) -> None:
        idx = self.match_mode_combo.findData(str(mode).strip().lower())
        if idx >= 0:
            self.match_mode_combo.setCurrentIndex(idx)

    def _update_apply_button_label(self) -> None:
        is_dag = self.match_mode() == "dag"
        self.portrait_check.setEnabled(is_dag)
        self.live_refine_check.setEnabled(is_dag)
        if is_dag and self.live_refine_check.isChecked():
            self.apply_match_btn.setText("Apply && 2-Pass Refine")
        else:
            self.apply_match_btn.setText("Apply Native Nodes")

    def _on_match_mode_changed(self, _index: int) -> None:
        self._update_apply_button_label()
        self._reanalyze_if_ready()

    def _reanalyze_if_ready(self) -> None:
        has_prev = (self._last_match is not None) or (self._last_dag_match is not None)
        if self._source_img is not None and self._ref_img is not None and has_prev:
            self.run_analysis()

    def run_analysis(self) -> DagMatchResult | MatchResult | None:
        if self._source_img is None:
            try:
                img, label = self._grab_source_cb()
                self.set_source_image(img, label)
            except Exception as exc:
                self.status_message.emit(f"Grab a source frame first ({exc}).", True)
                return None
        if self._ref_img is None:
            self.status_message.emit("Load a Reference Still before analyzing.", True)
            return None

        try:
            if self.match_mode() == "dag":
                dag_res = synthesize_dag_match(
                    self._source_img,
                    self._ref_img,
                    base_color_management=self._get_color_mgmt_cb(),
                    strength=self.strength_slider.value(),
                    skin_protect=self.skin_protect_slider.value(),
                    adaptive_portrait=self.portrait_check.isChecked(),
                    include_adaptive_fx=self.adaptive_fx_check.isChecked(),
                    source_label=self._source_label,
                    reference_label=self._ref_label,
                )
                self._last_dag_match = dag_res
                self._last_match = None
                self._last_refine = None
                self._render_dag_diagnostics(dag_res)
                self.apply_match_btn.setEnabled(True)
                self._palette_img = self._ref_img
                self._palette_label = self._ref_label
                self._extract_and_display_palette(self._ref_img, self._ref_label)
                self.status_message.emit(
                    f"Analyzed Pro DAG ({dag_res.diagnostics.topology_tag}) — "
                    f"{dag_res.diagnostics.node_count} native nodes ready.",
                    False,
                )
                return dag_res

            result = match_reference_to_grade(
                self._source_img,
                self._ref_img,
                strength=self.strength_slider.value(),
                skin_protect=self.skin_protect_slider.value(),
                include_adaptive_fx=self.adaptive_fx_check.isChecked(),
                base_color_management=self._get_color_mgmt_cb(),
                source_label=self._source_label,
                reference_label=self._ref_label,
            )
            self._last_match = result
            self._last_dag_match = None
            self._last_refine = None
            self._render_diagnostics(result)
            self.apply_match_btn.setEnabled(True)
            # Update palette view to show reference palette immediately
            self._palette_img = self._ref_img
            self._palette_label = self._ref_label
            self._extract_and_display_palette(self._ref_img, self._ref_label)
            self.status_message.emit(
                f"Analyzed match — {len(result.diagnostics.planned_nodes)} native nodes ready.",
                False,
            )
            return result
        except Exception as exc:
            self.status_message.emit(f"Analysis failed: {exc}", True)
            return None

    def _on_strength_changed(self, val: float) -> None:
        if self.match_mode() == "dag" and self._last_dag_match is not None:
            rescaled = rescale_dag_match(
                self._last_dag_match,
                val,
                base_color_management=self._get_color_mgmt_cb(),
            )
            self._last_dag_match = rescaled
            self._render_dag_diagnostics(rescaled, strength_pct=int(round(val * 100)))
            return

        if self._last_match is None:
            return
        blended = blend_grade_state(
            self._last_match.full_state,
            val,
            base_color_management=self._get_color_mgmt_cb(),
        )
        from nodecraft.engine.drx_engine import COLOR_SLICE_ORDER
        from nodecraft.engine.planner import plan_node_specs

        d = self._last_match.diagnostics
        planned = tuple(sp.label for sp in plan_node_specs(blended))
        self.diag_nodes_lbl.setText(
            f"Planned nodes ({int(round(val * 100))}%): {' · '.join(planned) or 'Neutral'}"
        )
        lines: list[str] = [
            f"Luma P50 {d.source_luma_p50:.2f} → {d.reference_luma_p50:.2f}  |  "
            f"Chroma {d.source_chroma_p75:.3f} → {d.reference_chroma_p75:.3f}  |  "
            f"Skin {d.source_skin_pct:.1f}%"
        ]
        if blended.bw.enabled:
            lines.append("Monochrome reference detected — enabled native BW (RGB Mixer) node.")
        else:
            lines.append(
                f"Chromatic match: WB Temp {blended.base.temp:+.0f}, Tint {blended.base.tint:+.1f}, "
                f"Sat {blended.base.saturation:.2f}."
            )
        lines.append(
            f"Tone: Exp {blended.base.exposure_ev:+.2f} EV, Contrast {blended.tone.contrast:.2f}, "
            f"Hi {blended.tone.highlights:+.0f}, Sh {blended.tone.shadows:+.0f}."
        )
        if blended.color_slice.enabled:
            active_bands = [
                n for n in COLOR_SLICE_ORDER if blended.color_slice.band(n).is_non_neutral()
            ]
            lines.append(f"Color Slice active on: {', '.join(active_bands)}.")
        if blended.skin.enabled:
            lines.append(
                f"Skin Protection active ({d.source_skin_pct:.1f}% skin detected) — added native SKIN node."
            )
        self.diag_body_lbl.setText("\n".join(lines))

    def _render_dag_diagnostics(
        self,
        result: DagMatchResult,
        *,
        strength_pct: int | None = None,
        extra_line: str = "",
    ) -> None:
        d = result.diagnostics
        nodes_txt = " · ".join(d.planned_nodes) if d.planned_nodes else "Neutral"
        self.diag_nodes_lbl.setToolTip(nodes_txt)
        if result.plan.portrait_light is not None:
            self.diag_nodes_lbl.setText(f"{d.topology_tag}   ·   {d.node_count} nodes")
            lines = [
                f"Strength {d.strength:.0%}   ·   Skin mix {result.plan.skin_key_gain:.0%}",
                "Row 2 controls skin balance and subject light.",
                "Color and brightness keys only. No tracking.",
            ]
            if extra_line:
                lines.append(extra_line)
            self.diag_body_lbl.setText("\n".join(lines))
            return
        if strength_pct is not None:
            self.diag_nodes_lbl.setText(f"DAG ({d.topology_tag}, {strength_pct}%): {nodes_txt}")
        else:
            self.diag_nodes_lbl.setText(f"DAG ({d.topology_tag}): {nodes_txt}")
        header = (
            f"Luma P50 {d.source_luma_p50:.2f} → {d.reference_luma_p50:.2f}  |  "
            f"Chroma {d.source_chroma_p75:.3f} → {d.reference_chroma_p75:.3f}  |  "
            f"Skin {d.source_skin_pct:.1f}%"
        )
        lines = [header, *d.summary_lines]
        if extra_line:
            lines.append(extra_line)
        self.diag_body_lbl.setText("\n".join(lines))

    def _render_diagnostics(self, result: MatchResult) -> None:
        d = result.diagnostics
        nodes_txt = " · ".join(d.planned_nodes) if d.planned_nodes else "Neutral"
        self.diag_nodes_lbl.setText(f"Planned nodes: {nodes_txt}")
        header = (
            f"Luma P50 {d.source_luma_p50:.2f} → {d.reference_luma_p50:.2f}  |  "
            f"Chroma {d.source_chroma_p75:.3f} → {d.reference_chroma_p75:.3f}  |  "
            f"Skin {d.source_skin_pct:.1f}%"
        )
        body = "\n".join([header, *d.summary_lines])
        self.diag_body_lbl.setText(body)

    def update_live_refine_diagnostics(self, refine_res: LiveRefineResult) -> None:
        """Display 2-Pass Closed-Loop convergence metrics and refresh B/A compare frames."""
        self._last_refine = refine_res
        self._last_dag_match = refine_res.final_match
        self._render_dag_diagnostics(
            refine_res.final_match,
            extra_line=refine_res.summary_text(),
        )
        self.set_before_after_images(
            refine_res.source_image,
            refine_res.final_image,
            refine_res.snapshot.clip_name or self._source_label or "Match",
        )

    def current_matched_state(self) -> GradeState | None:
        if self._last_match is not None:
            return blend_grade_state(
                self._last_match.full_state,
                self.strength_slider.value(),
                base_color_management=self._get_color_mgmt_cb(),
            )
        if self._last_dag_match is not None:
            return self._last_dag_match.grade_state
        return None

    def current_dag_match(self) -> DagMatchResult | None:
        if self._last_dag_match is None:
            return None
        return rescale_dag_match(
            self._last_dag_match,
            self.strength_slider.value(),
            base_color_management=self._get_color_mgmt_cb(),
        )

    def apply_current_match(self) -> None:
        if self.match_mode() == "dag":
            dag_res = self.current_dag_match()
            if dag_res is None:
                analyzed = self.run_analysis()
                if not isinstance(analyzed, DagMatchResult):
                    return
                dag_res = analyzed

            if self.live_refine_check.isChecked():
                self.refine_dag_requested.emit(
                    {
                        "source_image": self._source_img,
                        "reference_image": self._ref_img,
                        "strength": self.strength_slider.value(),
                        "skin_protect": self.skin_protect_slider.value(),
                        "adaptive_portrait": self.portrait_check.isChecked(),
                        "include_adaptive_fx": self.adaptive_fx_check.isChecked(),
                        "source_label": self._source_label,
                        "reference_label": self._ref_label,
                    }
                )
            else:
                self.apply_dag_requested.emit(dag_res)
            return

        state = self.current_matched_state()
        if state is None:
            res = self.run_analysis()
            if not isinstance(res, MatchResult):
                return
            state = res.grade_state
        self.apply_match_requested.emit(state)

    # ------------------------------------------------------------------
    # Palette Actions
    # ------------------------------------------------------------------

    def _extract_and_display_palette(self, img: Image.Image, label: str) -> ColorPalette:
        sort_mode = str(self.pal_sort_combo.currentData() or "luminance")
        palette = extract_palette(img, num_colors=8, sort_by=sort_mode, source_label=label)
        self._palette_img = img
        self._palette_label = label
        self._current_palette = palette
        self.palette_strip.set_palette(palette)
        self.copy_hex_btn.setEnabled(True)
        self.export_pal_btn.setEnabled(True)
        return palette

    def extract_palette_from_live_clip(self) -> None:
        try:
            img, label = self._grab_live_frame_cb()
            pal = self._extract_and_display_palette(img, label)
            self.status_message.emit(f"Extracted 8-color palette from {label}: {pal.hex_text}", False)
        except Exception as exc:
            self.status_message.emit(str(exc), True)

    def extract_palette_from_reference(self) -> None:
        if self._ref_img is None:
            self._on_browse_reference()
            return
        pal = self._extract_and_display_palette(self._ref_img, self._ref_label or "Reference")
        self.status_message.emit(f"Extracted 8-color palette from reference: {pal.hex_text}", False)

    def _on_palette_sort_changed(self, _index: int) -> None:
        if self._palette_img is not None:
            self._extract_and_display_palette(self._palette_img, self._palette_label)

    def copy_all_hex_codes(self) -> None:
        if self._current_palette is None:
            return
        text = self._current_palette.hex_text
        clipboard = QtWidgets.QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(text)
        self.status_message.emit(f"Copied 8 HEX codes: {text}", False)

    def _on_export_palette_png(self) -> None:
        if self._palette_img is None or self._current_palette is None:
            return
        stem = Path(self._palette_label).stem if self._palette_label else "nodecraft"
        default_dir = Path.home() / "Pictures"
        if not default_dir.exists():
            default_dir = Path.home()
        path_str, _flt = QtWidgets.QFileDialog.getSaveFileName(
            self,
            "Export 8-Color Palette Card (PNG)",
            str(default_dir / f"{stem}_palette.png"),
            "PNG Image (*.png)",
        )
        if not path_str:
            return
        try:
            saved = export_palette_card(
                self._palette_img,
                self._current_palette,
                Path(path_str),
                title=stem,
            )
            kb = saved.stat().st_size / 1024.0
            self.status_message.emit(f"Exported palette card: {saved.name} ({kb:.1f} KB)", False)
        except Exception as exc:
            self.status_message.emit(f"Palette export failed: {exc}", True)

    # ------------------------------------------------------------------
    # Before / After Split Actions
    # ------------------------------------------------------------------

    def capture_before_after(self) -> None:
        try:
            before, after, label = self._grab_before_after_cb()
            self.set_before_after_images(before, after, label)
            self.status_message.emit(
                f"Captured live Before / After frames for {label}. Drag divider or click Animate.",
                False,
            )
        except Exception as exc:
            self.status_message.emit(str(exc), True)

    def _on_split_widget_ratio(self, ratio: float) -> None:
        self.wipe_slider.set_value_silently(ratio)

    def _on_wipe_slider_changed(self, val: float) -> None:
        if self.split_widget.is_animating():
            self.split_widget.set_animating(False)
            self.anim_wipe_btn.setChecked(False)
        self.split_widget.set_ratio(val)

    def _on_animate_toggled(self, checked: bool) -> None:
        self.split_widget.set_animating(checked)
        self.anim_wipe_btn.setText("Pause Wipe" if checked else "Animate Wipe")

    def _on_export_side_by_side(self) -> None:
        if self._before_img is None or self._after_img is None:
            return
        stem = Path(self._split_clip_label).stem if self._split_clip_label else "nodecraft"
        default_dir = Path.home() / "Pictures"
        if not default_dir.exists():
            default_dir = Path.home()
        path_str, _flt = QtWidgets.QFileDialog.getSaveFileName(
            self,
            "Export Side-by-Side Comparison (PNG)",
            str(default_dir / f"{stem}_before_after.png"),
            "PNG Image (*.png)",
        )
        if not path_str:
            return
        try:
            saved = export_before_after_side_by_side(
                self._before_img,
                self._after_img,
                Path(path_str),
                title=f"{stem} — Before / After",
            )
            kb = saved.stat().st_size / 1024.0
            self.status_message.emit(f"Exported comparison PNG: {saved.name} ({kb:.1f} KB)", False)
        except Exception as exc:
            self.status_message.emit(f"Export failed: {exc}", True)

    def _on_export_wipe_gif(self) -> None:
        if self._before_img is None or self._after_img is None:
            return
        stem = Path(self._split_clip_label).stem if self._split_clip_label else "nodecraft"
        default_dir = Path.home() / "Pictures"
        if not default_dir.exists():
            default_dir = Path.home()
        path_str, _flt = QtWidgets.QFileDialog.getSaveFileName(
            self,
            "Export Animated Before / After Wipe (GIF)",
            str(default_dir / f"{stem}_wipe.gif"),
            "Animated GIF (*.gif)",
        )
        if not path_str:
            return
        try:
            saved = export_before_after_wipe_gif(self._before_img, self._after_img, Path(path_str))
            kb = saved.stat().st_size / 1024.0
            self.status_message.emit(f"Exported animated wipe GIF: {saved.name} ({kb:.1f} KB)", False)
        except Exception as exc:
            self.status_message.emit(f"GIF export failed: {exc}", True)

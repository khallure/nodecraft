"""Interactive Eyedropper Color Shifter widget targeting Resolve's ColorSlice.

Captures the active Resolve Color Page frame and lets the colorist click any
color on the frame to automatically select the matching ColorSlice band and
center Resolve's `Center` slider (`param 2248148487`) onto that exact hue.
"""

from __future__ import annotations

from typing import Callable

from PIL import Image
from PySide6 import QtCore, QtGui, QtWidgets

from nodecraft.engine.color_picker import ColorPickResult, pick_color_from_image
from nodecraft.engine.palette import load_pil_rgb
from nodecraft.ui.match_panel import pil_to_qpixmap


class _FrameSamplerCanvas(QtWidgets.QWidget):
    """Clickable 16:9 frame preview with live hover readout and picked marker."""

    hovered = QtCore.Signal(object)  # ColorPickResult | None
    picked = QtCore.Signal(object)   # ColorPickResult

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(164)
        self.setMouseTracking(True)
        self.setCursor(QtCore.Qt.CursorShape.CrossCursor)

        self._image: Image.Image | None = None
        self._pixmap = QtGui.QPixmap()
        self._hover_norm: tuple[float, float] | None = None
        self._picked_norm: tuple[float, float] | None = None
        self._picked_rgb: tuple[int, int, int] | None = None

    def set_frame(self, img: Image.Image | None) -> None:
        if img is None:
            self._image = None
            self._pixmap = QtGui.QPixmap()
            self._picked_norm = None
            self._picked_rgb = None
            self.update()
            return
        self._image = load_pil_rgb(img)
        self._rebuild_pixmap()
        self.update()

    def has_frame(self) -> bool:
        return self._image is not None

    def _image_rect(self) -> QtCore.QRect:
        if self._pixmap.isNull():
            return self.rect().adjusted(4, 4, -4, -4)
        pw = self._pixmap.width()
        ph = self._pixmap.height()
        ox = (self.width() - pw) // 2
        oy = (self.height() - ph) // 2
        return QtCore.QRect(ox, oy, pw, ph)

    def _rebuild_pixmap(self) -> None:
        if self._image is None:
            self._pixmap = QtGui.QPixmap()
            return
        w = max(120, self.width() - 8)
        h = max(80, self.height() - 8)
        self._pixmap = pil_to_qpixmap(self._image, w, h)

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        self._rebuild_pixmap()

    def _pos_to_norm(self, pos: QtCore.QPointF) -> tuple[float, float] | None:
        if self._image is None or self._pixmap.isNull():
            return None
        r = self._image_rect()
        if r.width() <= 1 or r.height() <= 1:
            return None
        if not r.contains(int(pos.x()), int(pos.y())):
            return None
        xn = max(0.0, min(1.0, (pos.x() - r.left()) / float(r.width() - 1)))
        yn = max(0.0, min(1.0, (pos.y() - r.top()) / float(r.height() - 1)))
        return (xn, yn)

    def pick_at(self, x_norm: float, y_norm: float) -> ColorPickResult | None:
        """Programmatically sample normalized `(x_norm, y_norm)` and emit `picked`."""
        if self._image is None:
            return None
        xn = max(0.0, min(1.0, float(x_norm)))
        yn = max(0.0, min(1.0, float(y_norm)))
        res = pick_color_from_image(self._image, xn, yn)
        self._picked_norm = (xn, yn)
        self._picked_rgb = res.rgb
        self.update()
        self.picked.emit(res)
        return res

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        norm = self._pos_to_norm(event.position())
        self._hover_norm = norm
        if norm is not None and self._image is not None:
            res = pick_color_from_image(self._image, norm[0], norm[1])
            self.hovered.emit(res)
        else:
            self.hovered.emit(None)
        self.update()

    def leaveEvent(self, event: QtCore.QEvent) -> None:
        self._hover_norm = None
        self.hovered.emit(None)
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            norm = self._pos_to_norm(event.position())
            if norm is not None:
                self.pick_at(norm[0], norm[1])
                event.accept()
                return
        super().mousePressEvent(event)

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        frame_rect = self.rect().adjusted(0, 0, -1, -1)
        painter.fillRect(frame_rect, QtGui.QColor("#121216"))
        painter.setPen(QtGui.QPen(QtGui.QColor("#2f2f38"), 1))
        painter.drawRoundedRect(frame_rect, 5, 5)

        if self._image is None or self._pixmap.isNull():
            painter.setPen(QtGui.QColor("#7e7e8c"))
            painter.drawText(
                frame_rect,
                QtCore.Qt.AlignmentFlag.AlignCenter,
                "Click 'Grab Clip Frame' then click any color to target ColorSlice",
            )
            painter.end()
            return

        r = self._image_rect()
        painter.drawPixmap(r.topLeft(), self._pixmap)

        # Draw picked target marker ring
        if self._picked_norm is not None:
            px = r.left() + int(round(self._picked_norm[0] * (r.width() - 1)))
            py = r.top() + int(round(self._picked_norm[1] * (r.height() - 1)))
            if self._picked_rgb is not None:
                fill_c = QtGui.QColor(*self._picked_rgb)
                painter.setBrush(fill_c)
            else:
                painter.setBrush(QtCore.Qt.BrushStyle.NoBrush)
            painter.setPen(QtGui.QPen(QtGui.QColor("#111116"), 3.0))
            painter.drawEllipse(QtCore.QPoint(px, py), 8, 8)
            painter.setPen(QtGui.QPen(QtGui.QColor("#f5f5fa"), 1.6))
            painter.drawEllipse(QtCore.QPoint(px, py), 8, 8)

        # Draw live subtle hover crosshair
        if self._hover_norm is not None:
            hx = r.left() + int(round(self._hover_norm[0] * (r.width() - 1)))
            hy = r.top() + int(round(self._hover_norm[1] * (r.height() - 1)))
            painter.setPen(QtGui.QPen(QtGui.QColor(240, 240, 248, 170), 1.0))
            painter.drawLine(hx - 10, hy, hx - 3, hy)
            painter.drawLine(hx + 3, hy, hx + 10, hy)
            painter.drawLine(hx, hy - 10, hx, hy - 3)
            painter.drawLine(hx, hy + 3, hx, hy + 10)

        painter.end()


class ColorShifterWidget(QtWidgets.QFrame):
    """Inline eyedropper sampler panel embedded inside the Color Slice section."""

    color_picked = QtCore.Signal(object)     # ColorPickResult
    status_message = QtCore.Signal(str, bool)

    def __init__(
        self,
        grab_frame_cb: Callable[[], tuple[Image.Image, str]],
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("SubModule")
        self._grab_frame_cb = grab_frame_cb
        self._last_pick: ColorPickResult | None = None

        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(8, 7, 8, 7)
        lay.setSpacing(6)

        top = QtWidgets.QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(6)

        self.grab_btn = QtWidgets.QPushButton("Grab Clip Frame")
        self.grab_btn.setToolTip("Capture current Resolve frame for eyedropper sampling")
        self.grab_btn.clicked.connect(self.grab_live_frame)

        self.swatch_box = QtWidgets.QFrame()
        self.swatch_box.setFixedSize(20, 20)
        self.swatch_box.setStyleSheet(
            "background-color: #1c1c22; border: 1px solid #444452; border-radius: 4px;"
        )

        self.readout_label = QtWidgets.QLabel("Click any color on the frame")
        self.readout_label.setObjectName("Muted")
        self.readout_label.setStyleSheet("font-size: 10px; color: #a8a8b6;")

        top.addWidget(self.grab_btn)
        top.addWidget(self.swatch_box)
        top.addWidget(self.readout_label, 1)
        lay.addLayout(top)

        self.canvas = _FrameSamplerCanvas()
        self.canvas.hovered.connect(self._on_hovered)
        self.canvas.picked.connect(self._on_picked)
        lay.addWidget(self.canvas)

    def set_frame(self, img: Image.Image) -> None:
        self.canvas.set_frame(img)

    def has_frame(self) -> bool:
        return self.canvas.has_frame()

    def grab_live_frame(self) -> bool:
        try:
            img, clip_name = self._grab_frame_cb()
            self.canvas.set_frame(img)
            self.readout_label.setText(f"{clip_name} — click a color to target")
            return True
        except Exception as exc:
            self.status_message.emit(str(exc), True)
            return False

    def _render_readout(self, res: ColorPickResult | None) -> None:
        if res is None:
            if self._last_pick is not None:
                res = self._last_pick
            else:
                return
        self.swatch_box.setStyleSheet(
            f"background-color: {res.hex_code}; border: 1px solid #6c6c7c; border-radius: 4px;"
        )
        self.readout_label.setText(res.summary_text)

    def _on_hovered(self, res: object) -> None:
        if isinstance(res, ColorPickResult):
            self._render_readout(res)
        elif self._last_pick is not None:
            self._render_readout(self._last_pick)

    def _on_picked(self, res: object) -> None:
        if not isinstance(res, ColorPickResult):
            return
        self._last_pick = res
        self._render_readout(res)
        self.color_picked.emit(res)

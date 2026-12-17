"""Reusable precision grading widgets for the Nodecraft PySide6 panel."""

from __future__ import annotations

from typing import Callable

from PySide6 import QtCore, QtGui, QtWidgets

from nodecraft.engine.resolve_bridge import NodeInfo


class ChevronComboBox(QtWidgets.QComboBox):
    """QComboBox with a crisp DPI-independent vector chevron arrow."""

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        super().paintEvent(event)
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        color = QtGui.QColor("#a6a6b2" if self.isEnabled() else "#5b5b66")
        pen = QtGui.QPen(color, 1.4, QtCore.Qt.PenStyle.SolidLine, QtCore.Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(QtCore.Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        cx = self.width() - 11.5
        cy = self.height() / 2.0 + 1.0
        path = QtGui.QPainterPath()
        path.moveTo(cx - 3.5, cy - 2.0)
        path.lineTo(cx, cy + 1.8)
        path.lineTo(cx + 3.5, cy - 2.0)
        painter.drawPath(path)
        painter.end()


class _DoubleClickResetSlider(QtWidgets.QSlider):
    """Horizontal QSlider that emits `reset_requested` on double-click."""

    reset_requested = QtCore.Signal()

    def mouseDoubleClickEvent(self, event: QtGui.QMouseEvent) -> None:
        self.reset_requested.emit()
        event.accept()


class ParameterSlider(QtWidgets.QWidget):
    """Labeled floating-point grading slider with readout and non-clipped reset button."""

    value_changed = QtCore.Signal(float)
    committed = QtCore.Signal(float)

    def __init__(
        self,
        label: str,
        *,
        minimum: float,
        maximum: float,
        default: float,
        scale: int = 100,
        fmt: Callable[[float], str] | None = None,
        mode_tag: str | None = None,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._min = float(minimum)
        self._max = float(maximum)
        self._default = float(default)
        self._scale = int(scale)
        self._fmt = fmt or (lambda v: f"{v:.2f}")
        self._suppress = False

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)

        top = QtWidgets.QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(6)

        self.title_label = QtWidgets.QLabel(label)
        self.title_label.setObjectName("ParamLabel")
        top.addWidget(self.title_label)

        if mode_tag:
            tag = QtWidgets.QLabel(mode_tag)
            tag.setObjectName("ModeTag")
            top.addWidget(tag)

        top.addStretch(1)

        self.readout = QtWidgets.QLabel(self._fmt(self._default))
        self.readout.setObjectName("ValueReadout")
        self.readout.setAlignment(
            QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter
        )
        top.addWidget(self.readout)

        self.reset_btn = QtWidgets.QPushButton("0")
        self.reset_btn.setObjectName("ResetBtn")
        self.reset_btn.setFixedSize(24, 20)
        self.reset_btn.setToolTip(f"Reset {label} to {self._fmt(self._default)}")
        self.reset_btn.clicked.connect(self.reset_to_default)
        top.addWidget(self.reset_btn)
        layout.addLayout(top)

        self.slider = _DoubleClickResetSlider(QtCore.Qt.Orientation.Horizontal)
        self.slider.setRange(round(self._min * self._scale), round(self._max * self._scale))
        self.slider.setValue(round(self._default * self._scale))
        self.slider.setSingleStep(1)
        self.slider.valueChanged.connect(self._on_slider_changed)
        self.slider.sliderReleased.connect(self._on_slider_released)
        self.slider.reset_requested.connect(self.reset_to_default)
        layout.addWidget(self.slider)

    def value(self) -> float:
        return self.slider.value() / self._scale

    def set_value_silently(self, val: float) -> None:
        clamped = max(self._min, min(self._max, float(val)))
        self._suppress = True
        try:
            self.slider.setValue(round(clamped * self._scale))
            self.readout.setText(self._fmt(clamped))
        finally:
            self._suppress = False

    def reset_to_default(self) -> None:
        self.set_value_silently(self._default)
        self.value_changed.emit(self._default)
        self.committed.emit(self._default)

    def set_controls_enabled(self, enabled: bool) -> None:
        self.slider.setEnabled(enabled)
        self.reset_btn.setEnabled(enabled)

    def _on_slider_changed(self, raw: int) -> None:
        val = raw / self._scale
        self.readout.setText(self._fmt(val))
        if not self._suppress:
            self.value_changed.emit(val)

    def _on_slider_released(self) -> None:
        if not self._suppress:
            self.committed.emit(self.value())


class CollapsibleSection(QtWidgets.QFrame):
    """Calm, studio-styled collapsible panel section with optional right header widget."""

    def __init__(
        self,
        title: str,
        *,
        expanded: bool = True,
        header_right: QtWidgets.QWidget | None = None,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("SectionCard")
        self._title = title
        self._expanded = expanded

        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(10, 8, 10, 8)
        outer.setSpacing(8)

        hdr = QtWidgets.QHBoxLayout()
        hdr.setContentsMargins(0, 0, 0, 0)
        hdr.setSpacing(6)

        self.toggle_btn = QtWidgets.QPushButton()
        self.toggle_btn.setObjectName("CollapseBtn")
        self.toggle_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.toggle_btn.clicked.connect(self.toggle)
        hdr.addWidget(self.toggle_btn, 1)

        if header_right is not None:
            hdr.addWidget(header_right)
        outer.addLayout(hdr)

        self.body_widget = QtWidgets.QWidget()
        self.body_layout = QtWidgets.QVBoxLayout(self.body_widget)
        self.body_layout.setContentsMargins(0, 2, 0, 2)
        self.body_layout.setSpacing(9)
        outer.addWidget(self.body_widget)

        self.set_expanded(expanded)

    def toggle(self) -> None:
        self.set_expanded(not self._expanded)

    def set_expanded(self, expanded: bool) -> None:
        self._expanded = bool(expanded)
        prefix = "▾ " if self._expanded else "▸ "
        # Escape '&' so Qt does not strip it as a keyboard mnemonic.
        safe_title = self._title.replace("&", "&&")
        self.toggle_btn.setText(prefix + safe_title)
        self.body_widget.setVisible(self._expanded)


class FlowLayout(QtWidgets.QLayout):
    """Simple wrapping flow layout for native node pills."""

    def __init__(
        self,
        parent: QtWidgets.QWidget | None = None,
        h_spacing: int = 4,
        v_spacing: int = 4,
    ) -> None:
        super().__init__(parent)
        self._items: list[QtWidgets.QLayoutItem] = []
        self._h_space = h_spacing
        self._v_space = v_spacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item: QtWidgets.QLayoutItem) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QtWidgets.QLayoutItem | None:
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index: int) -> QtWidgets.QLayoutItem | None:
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self) -> QtCore.Qt.Orientation:
        return QtCore.Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._do_layout(QtCore.QRect(0, 0, width, 0), dry_run=True)

    def setGeometry(self, rect: QtCore.QRect) -> None:
        super().setGeometry(rect)
        self._do_layout(rect, dry_run=False)

    def sizeHint(self) -> QtCore.QSize:
        return self.minimumSize()

    def minimumSize(self) -> QtCore.QSize:
        size = QtCore.QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        size += QtCore.QSize(m.left() + m.right(), m.top() + m.bottom())
        return size

    def _do_layout(self, rect: QtCore.QRect, dry_run: bool) -> int:
        m = self.contentsMargins()
        eff = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x = eff.x()
        y = eff.y()
        line_height = 0
        for item in self._items:
            sz = item.sizeHint()
            next_x = x + sz.width() + self._h_space
            if next_x - self._h_space > eff.right() and line_height > 0:
                x = eff.x()
                y += line_height + self._v_space
                next_x = x + sz.width() + self._h_space
                line_height = 0
            if not dry_run:
                item.setGeometry(QtCore.QRect(QtCore.QPoint(x, y), sz))
            x = next_x
            line_height = max(line_height, sz.height())
        return y + line_height - rect.y() + m.bottom()


class NodeStripWidget(QtWidgets.QWidget):
    """Visual pill strip showing active clip's ordered native Resolve nodes."""

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._flow = FlowLayout(self, h_spacing=4, v_spacing=4)
        self.set_nodes(())

    def set_nodes(self, nodes: tuple[NodeInfo, ...]) -> None:
        while self._flow.count():
            item = self._flow.takeAt(0)
            if item is not None and item.widget() is not None:
                item.widget().deleteLater()

        if not nodes:
            empty = QtWidgets.QLabel("No active node graph")
            empty.setObjectName("Muted")
            self._flow.addWidget(empty)
            self.updateGeometry()
            return

        for idx, node in enumerate(nodes):
            if idx > 0:
                arrow = QtWidgets.QLabel("→")
                arrow.setObjectName("NodeArrow")
                self._flow.addWidget(arrow)
            pill = QtWidgets.QLabel(node.display_label)
            pill.setObjectName("NodePillManaged" if node.is_managed else "NodePillUser")
            if node.tools:
                pill.setToolTip(f"Node {node.index}: " + ", ".join(node.tools))
            else:
                pill.setToolTip(f"Node {node.index}: Native Corrector")
            self._flow.addWidget(pill)
        self.updateGeometry()

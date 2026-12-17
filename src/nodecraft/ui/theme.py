"""Dark-neutral DaVinci Resolve Studio aligned QSS stylesheet for Nodecraft."""

from __future__ import annotations

SLICE_ACCENT_COLORS: dict[str, str] = {
    "Red": "#c95b5b",
    "Skin": "#c98f66",
    "Yellow": "#c7b154",
    "Green": "#5ca86e",
    "Cyan": "#4fa6b3",
    "Blue": "#5684c7",
    "Magenta": "#b564a6",
}

NODECRAFT_QSS = """
QWidget {
    background-color: #19191c;
    color: #d7d7dd;
    font-family: "Segoe UI", "SF Pro Text", "Inter", sans-serif;
    font-size: 12px;
}

QScrollArea {
    background-color: transparent;
    border: none;
}
QScrollArea > QWidget > QWidget {
    background-color: transparent;
}

QScrollBar:vertical {
    background: #19191c;
    width: 7px;
    margin: 2px 0 2px 0;
}
QScrollBar::handle:vertical {
    background: #36363e;
    min-height: 28px;
    border-radius: 3px;
}
QScrollBar::handle:vertical:hover {
    background: #4a4a55;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
    background: none;
    height: 0px;
}

QFrame#HeaderBar {
    background-color: #1f1f24;
    border-bottom: 1px solid #2c2c33;
}
QFrame#ClipCard {
    background-color: #212126;
    border: 1px solid #2e2e35;
    border-radius: 6px;
}
QFrame#SectionCard {
    background-color: #212126;
    border: 1px solid #2d2d34;
    border-radius: 6px;
}
QFrame#SubModule {
    background-color: #1c1c21;
    border: 1px solid #2b2b32;
    border-radius: 5px;
}
QFrame#FooterBar {
    background-color: #161619;
    border-top: 1px solid #2a2a31;
}

QLabel {
    background-color: transparent;
}
QLabel#BrandTitle {
    font-size: 14px;
    font-weight: 700;
    color: #f2f2f7;
    letter-spacing: 0.3px;
}
QLabel#VersionPill {
    background-color: #292930;
    color: #93939f;
    border: 1px solid #35353f;
    border-radius: 4px;
    padding: 1px 6px;
    font-size: 10px;
    font-weight: 600;
}
QLabel#SectionTitle {
    font-size: 11px;
    font-weight: 700;
    color: #b4b4c0;
    letter-spacing: 0.7px;
}
QLabel#Muted {
    color: #8b8b96;
    font-size: 11px;
}
QLabel#ClipName {
    color: #ebebf2;
    font-weight: 600;
    font-size: 12px;
}
QLabel#ParamLabel {
    color: #ceced6;
    font-size: 12px;
}
QLabel#ModeTag {
    background-color: #263140;
    color: #8bb4e6;
    border: 1px solid #32445c;
    border-radius: 3px;
    padding: 0px 5px;
    font-size: 10px;
    font-weight: 600;
}
QLabel#ValueReadout {
    color: #ededf3;
    font-weight: 600;
    font-size: 11px;
    min-width: 50px;
}

QLabel#NodePillUser {
    background-color: #2c2c34;
    color: #c8c8d2;
    border: 1px solid #3c3c46;
    border-radius: 4px;
    padding: 2px 6px;
    font-size: 10px;
    font-weight: 600;
}
QLabel#NodePillManaged {
    background-color: #243347;
    color: #a9ccf5;
    border: 1px solid #355075;
    border-radius: 4px;
    padding: 2px 6px;
    font-size: 10px;
    font-weight: 600;
}
QLabel#NodeArrow {
    color: #63636e;
    font-size: 10px;
}

QPushButton {
    background-color: #292930;
    border: 1px solid #393943;
    border-radius: 4px;
    padding: 4px 9px;
    color: #d7d7dd;
    font-weight: 500;
}
QPushButton:hover {
    background-color: #32323b;
    border-color: #4b4b57;
}
QPushButton:pressed {
    background-color: #222228;
}
QPushButton:disabled {
    color: #62626d;
    background-color: #222227;
    border-color: #2c2c33;
}
QPushButton#PrimaryBtn {
    background-color: #335c91;
    border: 1px solid #4879b8;
    color: #f3f7fc;
    font-weight: 600;
}
QPushButton#PrimaryBtn:hover {
    background-color: #3d6ca8;
}
QPushButton#DangerBtn {
    background-color: #2b2325;
    border: 1px solid #4e3439;
    color: #e09a8f;
}
QPushButton#DangerBtn:hover {
    background-color: #3b2a2d;
    border-color: #6c454c;
}
QPushButton#ResetBtn {
    background-color: #26262d;
    border: 1px solid #35353f;
    border-radius: 4px;
    padding: 2px 0px;
    color: #a5a5b2;
    font-size: 11px;
}
QPushButton#ResetBtn:hover {
    background-color: #32323c;
    color: #ebebf2;
}
QPushButton#CollapseBtn {
    background-color: transparent;
    border: none;
    padding: 2px 0px;
    text-align: left;
    color: #b8b8c4;
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 0.7px;
}
QPushButton#CollapseBtn:hover {
    color: #f0f0f5;
}
QPushButton#PinBtn {
    padding: 3px 7px;
    font-size: 11px;
}
QPushButton#PinBtn:checked {
    background-color: #293c57;
    border-color: #4a7ec2;
    color: #c8e0ff;
}
QPushButton#SlicePill {
    background-color: #25252b;
    border: 1px solid #34343e;
    border-radius: 4px;
    padding: 3px 4px;
    font-size: 10px;
    font-weight: 600;
    color: #b5b5c0;
}
QPushButton#SlicePill:hover {
    background-color: #2e2e37;
    color: #ebebf2;
}
QPushButton#SlicePill:checked {
    background-color: #2c3e58;
    border-color: #5487cc;
    color: #f0f5fc;
}

QComboBox, QLineEdit {
    background-color: #17171a;
    border: 1px solid #34343d;
    border-radius: 4px;
    padding: 4px 8px;
    color: #e4e4ec;
    selection-background-color: #3d6ca8;
}
QComboBox:hover, QLineEdit:hover {
    border-color: #484854;
}
QComboBox:focus, QLineEdit:focus {
    border-color: #4a82c9;
}
QComboBox::drop-down {
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: 22px;
    border-left: 1px solid #2b2b33;
    border-top-right-radius: 4px;
    border-bottom-right-radius: 4px;
}
QComboBox::down-arrow {
    image: none;
    width: 0px;
    height: 0px;
    border: none;
}
QComboBox QAbstractItemView {
    background-color: #1f1f24;
    border: 1px solid #3c3c47;
    color: #e2e2ea;
    selection-background-color: #315482;
    outline: none;
}

QSlider::groove:horizontal {
    height: 4px;
    background: #313139;
    border-radius: 2px;
}
QSlider::sub-page:horizontal {
    background: #4a82c9;
    border-radius: 2px;
}
QSlider::handle:horizontal {
    background: #dcdce4;
    border: 1px solid #4a82c9;
    width: 13px;
    height: 13px;
    margin: -5px 0;
    border-radius: 6px;
}
QSlider::handle:horizontal:hover {
    background: #ffffff;
}
QSlider::groove:horizontal:disabled {
    background: #26262c;
}
QSlider::sub-page:horizontal:disabled {
    background: #333c4a;
}
QSlider::handle:horizontal:disabled {
    background: #5c5c66;
    border-color: #4a4a54;
}

QCheckBox {
    spacing: 7px;
    color: #d7d7dd;
    background-color: transparent;
}
QCheckBox::indicator {
    width: 15px;
    height: 15px;
    border-radius: 3px;
    border: 1px solid #484854;
    background: #17171a;
}
QCheckBox::indicator:hover {
    border-color: #638fc7;
}
QCheckBox::indicator:checked {
    background: #4a82c9;
    border-color: #5b93db;
}

QFrame#TabBar {
    background-color: #16161a;
    border: 1px solid #2c2c34;
    border-radius: 5px;
}
QPushButton#TabBtn {
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 4px;
    padding: 5px 10px;
    color: #9a9aa6;
    font-size: 11px;
    font-weight: 600;
}
QPushButton#TabBtn:hover {
    color: #e4e4ec;
    background-color: #232329;
}
QPushButton#TabBtn:checked {
    background-color: #273852;
    border: 1px solid #416799;
    color: #eef4fc;
}

QPushButton#BypassBtn {
    background-color: #25252c;
    border: 1px solid #383844;
    border-radius: 4px;
    padding: 4px 8px;
    color: #cfcfe0;
    font-size: 11px;
    font-weight: 600;
}
QPushButton#BypassBtn:hover {
    background-color: #30303a;
    border-color: #4d4d5c;
}
QPushButton#BypassBtn:checked {
    background-color: #4a351f;
    border: 1px solid #c48a47;
    color: #ffe2bd;
}

QFrame#ThumbFrame {
    background-color: #141418;
    border: 1px solid #2e2e37;
    border-radius: 5px;
}
QFrame#DiagBox {
    background-color: #18181d;
    border: 1px solid #2c2c35;
    border-radius: 5px;
}
QPushButton#SwatchTile {
    border: 1px solid #353540;
    border-radius: 4px;
    padding: 0px;
}
QPushButton#SwatchTile:hover {
    border: 1px solid #d4d4e0;
}
QLabel#SwatchHex {
    color: #b8b8c4;
    font-size: 9px;
    font-weight: 600;
}
"""

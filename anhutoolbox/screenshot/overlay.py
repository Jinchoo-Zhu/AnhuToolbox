"""Frozen-desktop capture overlay with selection and annotation editing."""

from __future__ import annotations

import copy
import os
import time
from collections.abc import Mapping
from math import atan2, degrees, hypot

from PySide6.QtCore import (
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QSignalBlocker,
    QSize,
    QTimer,
    Qt,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QIcon,
    QImage,
    QKeyEvent,
    QKeySequence,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
    QTransform,
)
from PySide6.QtWidgets import (
    QButtonGroup,
    QColorDialog,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..ui.styles import _find_assets_dir
from ..ui.ui_tokens import (
    COLOR_BORDER,
    COLOR_DANGER,
    COLOR_DANGER_BORDER,
    COLOR_DANGER_SOFT,
    COLOR_PRIMARY,
    COLOR_PRIMARY_BORDER,
    COLOR_PRIMARY_SOFT,
    COLOR_SUCCESS,
    COLOR_SUCCESS_BORDER,
    COLOR_SUCCESS_HOVER,
    COLOR_SUCCESS_SOFT,
    COLOR_SURFACE,
    COLOR_SURFACE_HOVER,
    COLOR_SURFACE_SUBTLE,
    COLOR_TEXT,
    COLOR_TEXT_MUTED,
    COLOR_TEXT_SECONDARY,
)
from .annotation import (
    Annotation,
    DEFAULT_COLORS,
    compose_selection,
    paint_annotations,
)
from .hotkeys import HotkeyParseError
from .models import (
    DEFAULT_ANNOTATION_TOOL,
    AnnotationTool,
    CaptureIntent,
    CaptureResult,
    normalize_annotation_tool,
)
from .monitors import (
    DesktopFrame,
    logical_point_to_physical,
    physical_rect_to_logical,
)
from .shortcut_config import EDITOR_SHORTCUTS, normalize_shortcut
from .uia_snap import UiaControlTarget, WindowsUiaSnapService
from .window_snap import SnapTarget, WindowSnapProvider


_HANDLE_SIZE = 9
_ANNOTATION_HANDLE_SIZE = 8
_ANNOTATION_ROTATE_HANDLE = 8
_ANNOTATION_ROTATE_DISTANCE = 24
_SELECTION_ROTATE_DISTANCE = 28
_MIN_SELECTION = 8
_MIN_ANNOTATION_SIZE = 6
_MAGNIFIER_SIZE = 116
_HOVER_LOOKUP_INTERVAL_MS = 32
_CAPTURE_TOOL_ICON_SIZE = 18
_CAPTURE_HISTORY_ICON_SIZE = 22
_CAPTURE_ACTION_ICON_SIZE = 16
_CAPTURE_CLOSE_ICON_SIZE = 15
_CAPTURE_CONFIRM_ICON_SIZE = 21
_HANDLE_SIGNS = (
    (-1, -1),
    (0, -1),
    (1, -1),
    (1, 0),
    (1, 1),
    (0, 1),
    (-1, 1),
    (-1, 0),
)
_RESIZE_CURSORS = (
    Qt.CursorShape.SizeFDiagCursor,
    Qt.CursorShape.SizeVerCursor,
    Qt.CursorShape.SizeBDiagCursor,
    Qt.CursorShape.SizeHorCursor,
    Qt.CursorShape.SizeFDiagCursor,
    Qt.CursorShape.SizeVerCursor,
    Qt.CursorShape.SizeBDiagCursor,
    Qt.CursorShape.SizeHorCursor,
)

_EDITOR_INTENT_ACTIONS = {
    "copy": CaptureIntent.COPY,
    "save": CaptureIntent.SAVE,
    "pin": CaptureIntent.PIN,
    "ocr": CaptureIntent.OCR,
    "ocr_copy": CaptureIntent.OCR_COPY,
    "long": CaptureIntent.LONG,
    "record": CaptureIntent.RECORD,
    "gif": CaptureIntent.RECORD_GIF,
}
_EDITOR_TOOL_ACTIONS = {
    "rect": AnnotationTool.RECTANGLE,
    "ellipse": AnnotationTool.ELLIPSE,
    "line": AnnotationTool.LINE,
    "arrow": AnnotationTool.ARROW,
    "pen": AnnotationTool.PEN,
    "marker": AnnotationTool.MARKER,
    "mosaic": AnnotationTool.MOSAIC,
    "text": AnnotationTool.TEXT,
    "number": AnnotationTool.NUMBER,
    "spotlight": AnnotationTool.SPOTLIGHT,
    "lens": AnnotationTool.LENS,
}


def _screenshot_asset_path(filename: str) -> str:
    return os.path.join(_find_assets_dir(), "screenshot", filename)


def _capture_state_icon(
    name: str,
    *,
    size: int = _CAPTURE_TOOL_ICON_SIZE,
) -> QIcon:
    """Build a QIcon with normal, hover/selected and disabled artwork."""

    base_path = _screenshot_asset_path(f"{name}.svg")
    if not os.path.isfile(base_path):
        return QIcon()
    active_path = _screenshot_asset_path(f"{name}_active.svg")
    disabled_path = _screenshot_asset_path(f"{name}_disabled.svg")
    if not os.path.isfile(active_path):
        active_path = base_path
    if not os.path.isfile(disabled_path):
        disabled_path = base_path
    icon = QIcon()
    icon_size = QSize(size, size)
    for path, mode, state in (
        (base_path, QIcon.Mode.Normal, QIcon.State.Off),
        (active_path, QIcon.Mode.Normal, QIcon.State.On),
        (active_path, QIcon.Mode.Active, QIcon.State.Off),
        (active_path, QIcon.Mode.Active, QIcon.State.On),
        (disabled_path, QIcon.Mode.Disabled, QIcon.State.Off),
        (disabled_path, QIcon.Mode.Disabled, QIcon.State.On),
    ):
        icon.addFile(path, icon_size, mode, state)
    return icon


def _capture_single_icon(
    filename: str,
    *,
    size: int = _CAPTURE_ACTION_ICON_SIZE,
) -> QIcon:
    path = _screenshot_asset_path(filename)
    if not os.path.isfile(path):
        return QIcon()
    icon = QIcon()
    icon.addFile(path, QSize(size, size))
    return icon


_NUDGE_KEYS = {
    Qt.Key.Key_Left: (-1, 0),
    Qt.Key.Key_Right: (1, 0),
    Qt.Key.Key_Up: (0, -1),
    Qt.Key.Key_Down: (0, 1),
    Qt.Key.Key_A: (-1, 0),
    Qt.Key.Key_D: (1, 0),
    Qt.Key.Key_W: (0, -1),
    Qt.Key.Key_S: (0, 1),
}


def _editor_shortcut_sequences(
    overrides: Mapping[str, str] | None,
) -> dict[str, str]:
    sequences = {
        spec.action: spec.default
        for spec in EDITOR_SHORTCUTS
    }
    if overrides is not None:
        for action, sequence in overrides.items():
            if action in sequences:
                sequences[action] = str(sequence or "")
    return sequences


def _compile_editor_shortcuts(
    sequences: Mapping[str, str],
) -> dict[tuple[int, int], str]:
    """Compile persisted editor bindings into normalized key lookups."""

    compiled: dict[tuple[int, int], str] = {}
    for spec in EDITOR_SHORTCUTS:
        sequence = sequences[spec.action].strip()
        if not sequence:
            continue
        try:
            key = normalize_shortcut(sequence, editor=True)
        except (HotkeyParseError, TypeError, ValueError):
            continue
        compiled.setdefault(key, spec.action)
    return compiled


def _rect_from_points(first: QPointF, second: QPointF) -> QRect:
    return QRectF(first, second).normalized().toAlignedRect()


def _rotate_point_about(
    point: QPointF,
    center: QPointF,
    degrees_value: float,
) -> QPointF:
    if abs(degrees_value) < 0.0001:
        return QPointF(point)
    transform = QTransform()
    transform.translate(center.x(), center.y())
    transform.rotate(degrees_value)
    transform.translate(-center.x(), -center.y())
    return transform.map(point)


def _rotate_offset(point: QPointF, degrees_value: float) -> QPointF:
    return _rotate_point_about(
        point,
        QPointF(0.0, 0.0),
        degrees_value,
    )


def _normalize_angle(angle: float) -> float:
    value = float(angle) % 360.0
    return value - 360.0 if value > 180.0 else value


def _snap_rotation(angle: float, modifiers) -> float:
    angle = _normalize_angle(angle)
    if modifiers & Qt.KeyboardModifier.ShiftModifier:
        return _normalize_angle(round(angle / 15.0) * 15.0)
    quarter = round(angle / 90.0) * 90.0
    if abs(angle - quarter) <= 5.0:
        return _normalize_angle(quarter)
    return angle


def _rect_handle_point(rect: QRectF, handle: int) -> QPointF:
    center = rect.center()
    horizontal = (
        rect.left(),
        center.x(),
        rect.right(),
        rect.right(),
        rect.right(),
        center.x(),
        rect.left(),
        rect.left(),
    )[handle]
    vertical = (
        rect.top(),
        rect.top(),
        rect.top(),
        center.y(),
        rect.bottom(),
        rect.bottom(),
        rect.bottom(),
        center.y(),
    )[handle]
    return QPointF(horizontal, vertical)


def _resize_rotated_rect(
    original: QRectF,
    degrees_value: float,
    handle: int,
    cursor: QPointF,
    minimum: float,
) -> QRectF:
    """Resize a rotated box while keeping the opposite handle anchored."""

    original = QRectF(original).normalized()
    center = original.center()
    signs_x, signs_y = _HANDLE_SIGNS[handle]
    opposite = (handle + 4) % 8
    fixed = _rotate_point_about(
        _rect_handle_point(original, opposite),
        center,
        degrees_value,
    )
    axis_x = _rotate_offset(QPointF(1.0, 0.0), degrees_value)
    axis_y = _rotate_offset(QPointF(0.0, 1.0), degrees_value)
    delta = cursor - fixed
    width = original.width()
    height = original.height()
    if signs_x:
        projected_width = signs_x * (
            delta.x() * axis_x.x() + delta.y() * axis_x.y()
        )
        width = max(float(minimum), projected_width)
    if signs_y:
        projected_height = signs_y * (
            delta.x() * axis_y.x() + delta.y() * axis_y.y()
        )
        height = max(float(minimum), projected_height)
    new_center = (
        fixed
        + axis_x * (signs_x * width / 2.0)
        + axis_y * (signs_y * height / 2.0)
    )
    return QRectF(
        new_center.x() - width / 2.0,
        new_center.y() - height / 2.0,
        width,
        height,
    )


def _annotation_local_point(
    annotation: Annotation,
    point: QPointF,
) -> QPointF:
    center = annotation.geometry_bounds().center()
    return _rotate_point_about(point, center, -annotation.rotation)


def _annotation_display_point(
    annotation: Annotation,
    point: QPointF,
) -> QPointF:
    center = annotation.geometry_bounds().center()
    return _rotate_point_about(point, center, annotation.rotation)


def _annotation_bounds_polygon(annotation: Annotation) -> QPolygonF:
    bounds = annotation.geometry_bounds()
    center = bounds.center()
    points = [
        bounds.topLeft(),
        bounds.topRight(),
        bounds.bottomRight(),
        bounds.bottomLeft(),
    ]
    if abs(annotation.rotation) < 0.0001:
        return QPolygonF(points)
    return QPolygonF([
        _rotate_point_about(point, center, annotation.rotation)
        for point in points
    ])


def _rotated_rect_corners(
    rect: QRectF,
    degrees_value: float,
) -> tuple[QPointF, QPointF, QPointF, QPointF]:
    rect = QRectF(rect).normalized()
    corners = (
        rect.topLeft(),
        rect.topRight(),
        rect.bottomRight(),
        rect.bottomLeft(),
    )
    if abs(degrees_value) < 0.0001:
        return corners
    center = rect.center()
    return tuple(
        _rotate_point_about(point, center, degrees_value)
        for point in corners
    )


def _magnifier_sample_count(zoom: int, size: int = _MAGNIFIER_SIZE) -> int:
    """Return an odd source-pixel width that matches the requested zoom."""

    zoom = max(2, min(24, int(zoom)))
    sample = max(5, min(51, int(size / zoom)))
    if sample % 2 == 0:
        sample -= 1
    return max(5, min(51, sample))


class CaptureTextEdit(QPlainTextEdit):
    commit_requested = Signal()
    cancel_requested = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._commit_timer = QTimer(self)
        self._commit_timer.setSingleShot(True)
        self._commit_timer.timeout.connect(self.commit_requested.emit)

    def apply_annotation_style(
        self,
        annotation: Annotation,
        *,
        scale: float = 1.0,
    ) -> None:
        """Match the live editor pixel-for-pixel with the painted text box."""

        scale = max(0.1, float(scale))
        font = annotation._text_font()
        font.setPointSizeF(max(1.0, font.pointSizeF() * scale))
        self.setFont(font)
        self.document().setDocumentMargin(
            annotation.text_padding() * scale)
        foreground = QColor(annotation.color).name()
        background = (
            QColor(annotation.background_color).name()
            if annotation.background_color else "transparent"
        )
        radius = max(
            1, int(round(annotation.text_corner_radius() * scale)))
        selection_background = (
            "rgba(255, 255, 255, 90)"
            if annotation.background_color
            else COLOR_PRIMARY_SOFT
        )
        self.setStyleSheet(
            f"""
            QPlainTextEdit#CaptureTextEditor {{
                color: {foreground};
                background: {background};
                border: none;
                border-radius: {radius}px;
                padding: 0;
                selection-background-color: {selection_background};
                selection-color: {foreground};
                placeholder-text-color: {foreground};
            }}
            QPlainTextEdit#CaptureTextEditor > QWidget {{
                background: transparent;
                border: none;
            }}
            """
        )

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.cancel_requested.emit()
            event.accept()
            return
        if (
            event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
            and event.modifiers()
            & (Qt.KeyboardModifier.ControlModifier
               | Qt.KeyboardModifier.MetaModifier)
        ):
            self.commit_requested.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def focusOutEvent(self, event) -> None:
        super().focusOutEvent(event)
        self._commit_timer.start(0)


class CaptureToolbar(QFrame):
    tool_changed = Signal(str)
    image_action = Signal(str)
    annotation_action = Signal(str)
    color_changed = Signal(str)
    background_color_changed = Signal(str)
    text_color_changed = Signal(str)
    width_changed = Signal(int)
    font_changed = Signal(int)
    fill_changed = Signal(bool)
    line_style_changed = Signal(str)

    _TOOLS = (
        (AnnotationTool.RECTANGLE, "□", "矩形"),
        (AnnotationTool.ELLIPSE, "○", "椭圆"),
        (AnnotationTool.STAR, "★", "星形"),
        (AnnotationTool.LINE, "╱", "直线"),
        (AnnotationTool.ARROW, "↗", "箭头"),
        (AnnotationTool.PEN, "✎", "画笔"),
        (AnnotationTool.MARKER, "▤", "荧光笔"),
        (AnnotationTool.MOSAIC, "▦", "马赛克"),
        (AnnotationTool.TEXT, "T", "文字"),
        (AnnotationTool.NUMBER, "①", "序号"),
        (AnnotationTool.SPOTLIGHT, "◉", "聚光灯"),
        (AnnotationTool.LENS, "◎", "放大镜"),
    )

    def __init__(self, color: str, width: int, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("CaptureToolbar")
        self.setStyleSheet(
            f"""
            QFrame#CaptureToolbar {{
                background: {COLOR_SURFACE};
                border: 1px solid {COLOR_BORDER};
                border-radius: 10px;
            }}
            QFrame#CaptureToolbar QToolButton {{
                color: {COLOR_TEXT_SECONDARY};
                background: transparent;
                border: 1px solid transparent;
                border-radius: 6px;
                min-width: 28px;
                min-height: 28px;
                padding: 0;
                font-size: 15px;
            }}
            QFrame#CaptureToolbar QToolButton:hover {{
                color: {COLOR_PRIMARY};
                background: {COLOR_SURFACE_HOVER};
                border-color: {COLOR_PRIMARY_BORDER};
            }}
            QFrame#CaptureToolbar QToolButton:checked {{
                color: {COLOR_PRIMARY};
                background: {COLOR_PRIMARY_SOFT};
                border-color: {COLOR_PRIMARY_BORDER};
                font-weight: 600;
            }}
            QFrame#CaptureToolbar QToolButton:disabled {{
                color: {COLOR_TEXT_MUTED};
                background: transparent;
                border-color: transparent;
            }}
            QFrame#CaptureToolbar QToolButton#CaptureFillButton {{
                color: {COLOR_TEXT};
                background: {COLOR_SURFACE_SUBTLE};
                border: 1px solid {COLOR_BORDER};
                border-radius: 6px;
                min-width: 38px;
                min-height: 26px;
                padding: 0 6px;
                font-size: 12px;
            }}
            QFrame#CaptureToolbar QToolButton#CaptureFillButton:hover {{
                background: {COLOR_SURFACE_HOVER};
                border-color: {COLOR_PRIMARY_BORDER};
            }}
            QFrame#CaptureToolbar QToolButton#CaptureFillButton:pressed,
            QFrame#CaptureToolbar QToolButton#CaptureFillButton:checked {{
                color: {COLOR_PRIMARY};
                background: {COLOR_PRIMARY_SOFT};
                border-color: {COLOR_PRIMARY_BORDER};
            }}
            QFrame#CaptureToolbar QFrame#CaptureSeparator {{
                background: {COLOR_BORDER};
                border: none;
            }}
            QFrame#CaptureToolbar QPushButton {{
                color: {COLOR_TEXT};
                background: {COLOR_SURFACE_SUBTLE};
                border: 1px solid {COLOR_BORDER};
                border-radius: 6px;
                min-height: 26px;
                padding: 0 6px;
                font-size: 12px;
            }}
            QFrame#CaptureToolbar QPushButton:hover {{
                background: {COLOR_SURFACE_HOVER};
                border-color: {COLOR_PRIMARY_BORDER};
            }}
            QFrame#CaptureToolbar QPushButton:pressed {{
                background: {COLOR_PRIMARY_SOFT};
                border-color: {COLOR_PRIMARY_BORDER};
            }}
            QFrame#CaptureToolbar QPushButton:disabled {{
                color: {COLOR_TEXT_MUTED};
                background: {COLOR_SURFACE_SUBTLE};
                border-color: {COLOR_BORDER};
            }}
            QFrame#CaptureToolbar QPushButton#CaptureCloseButton {{
                color: {COLOR_DANGER};
                background: transparent;
                border-color: transparent;
                padding: 0;
                font-size: 18px;
                font-weight: 600;
            }}
            QFrame#CaptureToolbar QPushButton#CaptureCloseButton:hover {{
                color: {COLOR_DANGER};
                background: {COLOR_DANGER_SOFT};
                border-color: {COLOR_DANGER_BORDER};
            }}
            QFrame#CaptureToolbar QPushButton#CaptureConfirmButton {{
                color: {COLOR_SUCCESS};
                background: transparent;
                border-color: transparent;
                padding: 0;
                font-size: 18px;
                font-weight: 700;
            }}
            QFrame#CaptureToolbar QPushButton#CaptureConfirmButton:hover {{
                color: {COLOR_SUCCESS_HOVER};
                background: {COLOR_SUCCESS_SOFT};
                border-color: {COLOR_SUCCESS_BORDER};
            }}
            QFrame#CaptureToolbar QComboBox {{
                color: {COLOR_TEXT};
                background: {COLOR_SURFACE};
                border: 1px solid {COLOR_BORDER};
                border-radius: 6px;
                min-height: 26px;
                min-width: 46px;
                padding: 0 4px;
                font-size: 12px;
            }}
            QFrame#CaptureToolbar QComboBox:hover {{
                border-color: {COLOR_PRIMARY_BORDER};
            }}
            QFrame#CaptureToolbar QComboBox QAbstractItemView {{
                color: {COLOR_TEXT};
                background: {COLOR_SURFACE};
                border: 1px solid {COLOR_BORDER};
                outline: 0;
                selection-color: {COLOR_TEXT};
                selection-background-color: {COLOR_PRIMARY_SOFT};
            }}
            QFrame#CaptureToolbar QLabel {{
                color: {COLOR_TEXT_SECONDARY};
                background: transparent;
                font-size: 12px;
            }}
            """
        )
        self._tool_group = QButtonGroup(self)
        self._tool_group.setExclusive(True)
        self._tool_buttons: dict[AnnotationTool, QToolButton] = {}
        self._current_tool = DEFAULT_ANNOTATION_TOOL
        self._default_color = QColor(color)
        self._default_filled = False
        self._default_line_style = "solid"

        root = QVBoxLayout(self)
        root.setContentsMargins(5, 4, 5, 4)
        root.setSpacing(4)
        tool_row = QHBoxLayout()
        tool_row.setSpacing(2)
        for index, (tool, label, tip) in enumerate(self._TOOLS):
            button = QToolButton(self)
            icon = _capture_state_icon(
                f"capture_tool_{tool.value}")
            if icon.isNull():
                button.setText(label)
            else:
                button.setIcon(icon)
                button.setIconSize(
                    QSize(_CAPTURE_TOOL_ICON_SIZE,
                          _CAPTURE_TOOL_ICON_SIZE)
                )
                button.setToolButtonStyle(
                    Qt.ToolButtonStyle.ToolButtonIconOnly)
            button.setToolTip(tip)
            button.setCheckable(True)
            button.setAutoRaise(False)
            button.clicked.connect(
                lambda _checked=False, value=tool.value:
                self.tool_changed.emit(value)
            )
            self._tool_group.addButton(button, index)
            self._tool_buttons[tool] = button
            tool_row.addWidget(button)
        self._tool_buttons[DEFAULT_ANNOTATION_TOOL].setChecked(True)

        tool_row.addSpacing(5)
        self.undo_button = self._icon_button(
            "capture_undo",
            "撤销",
            "↶",
            icon_size=_CAPTURE_HISTORY_ICON_SIZE,
        )
        self.redo_button = self._icon_button(
            "capture_redo", "重做", "↷")
        self.undo_button.clicked.connect(
            lambda: self.annotation_action.emit("undo"))
        self.redo_button.clicked.connect(
            lambda: self.annotation_action.emit("redo"))
        for button in (
            self.undo_button,
            self.redo_button,
        ):
            tool_row.addWidget(button)
        tool_row.addStretch(1)
        root.addLayout(tool_row)

        property_row = QHBoxLayout()
        property_row.setSpacing(4)
        self.color_button = QPushButton(self)
        self.color_button.setFixedSize(30, 28)
        self.color_button.setToolTip("标注颜色")
        self._set_color_button(color)
        self.color_button.clicked.connect(self._choose_color)
        property_row.addWidget(self.color_button)

        self.text_background_label = QLabel("背景", self)
        property_row.addWidget(self.text_background_label)
        self.text_background_button = QPushButton(self)
        self.text_background_button.setFixedSize(30, 28)
        self.text_background_button.setToolTip("文字背景颜色")
        self._text_background_color = QColor(color)
        self._default_text_background_color = QColor(color)
        self._set_text_background_button(color)
        self.text_background_button.clicked.connect(
            self._choose_text_background_color)
        property_row.addWidget(self.text_background_button)

        self.text_color_label = QLabel("文字", self)
        property_row.addWidget(self.text_color_label)
        self.text_color_button = QPushButton(self)
        self.text_color_button.setFixedSize(30, 28)
        self.text_color_button.setToolTip("文字颜色")
        self._text_color = QColor("#FFFFFF")
        self._default_text_color = QColor("#FFFFFF")
        self._set_text_color_button("#FFFFFF")
        self.text_color_button.clicked.connect(self._choose_text_color)
        property_row.addWidget(self.text_color_button)

        self.width_combo = QComboBox(self)
        self._default_width = max(1, min(40, int(width)))
        self._default_font_size = 24
        for value in sorted(
            set(range(2, 13)) | {self._default_width}
        ):
            self.width_combo.addItem(f"{value}px", value)
        self.width_combo.setCurrentIndex(self.width_combo.findData(
            self._default_width))
        self.width_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.width_combo.setMinimumContentsLength(2)
        self.width_combo.currentIndexChanged.connect(
            self._on_width_combo_changed
        )
        property_row.addWidget(self.width_combo)

        self.font_combo = QComboBox(self)
        for value in range(10, 41, 2):
            self.font_combo.addItem(f"{value}号", value)
        self.font_combo.setCurrentIndex(self.font_combo.findData(24))
        self.font_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.font_combo.setMinimumContentsLength(2)
        self.font_combo.currentIndexChanged.connect(
            self._on_font_combo_changed)
        property_row.addWidget(self.font_combo)

        self.style_combo = QComboBox(self)
        self.style_combo.addItem("实线", "solid")
        self.style_combo.addItem("虚线", "dash")
        self.style_combo.addItem("点线", "dot")
        self.style_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.style_combo.setMinimumContentsLength(2)
        self.style_combo.currentIndexChanged.connect(
            self._on_style_combo_changed)
        property_row.addWidget(self.style_combo)

        self.fill_button = self._small_button("填充", "填充图形")
        self.fill_button.setObjectName("CaptureFillButton")
        self.fill_button.setCheckable(True)
        self.fill_button.toggled.connect(self._on_fill_toggled)
        property_row.addWidget(self.fill_button)
        property_row.addWidget(self._separator())

        self._image_action_buttons: dict[str, tuple[QPushButton, str]] = {}
        for action, label, tip in (
            ("rotate", "旋转", "顺时针旋转选区 90°"),
            ("long", "长截图", "滚动长截图"),
            ("record", "录屏", "录制选区"),
            ("ocr", "识别文字", "识别文字"),
            ("pin", "贴图", "贴到桌面"),
            ("save", "保存", "保存"),
            ("copy", "复制", "复制"),
        ):
            button = QPushButton(label, self)
            button.setToolTip(tip)
            button.clicked.connect(
                lambda _checked=False, value=action:
                self.image_action.emit(value)
            )
            property_row.addWidget(button)
            self._image_action_buttons[action] = (button, tip)
        property_row.addWidget(self._separator())
        self.close_button = QPushButton(self)
        self.close_button.setObjectName("CaptureCloseButton")
        self.close_button.setFixedSize(30, 28)
        self.close_button.setToolTip("取消 Esc")
        close_icon = _capture_single_icon(
            "capture_close.svg",
            size=_CAPTURE_CLOSE_ICON_SIZE,
        )
        if close_icon.isNull():
            self.close_button.setText("×")
        else:
            self.close_button.setIcon(close_icon)
            self.close_button.setIconSize(
                QSize(_CAPTURE_CLOSE_ICON_SIZE,
                      _CAPTURE_CLOSE_ICON_SIZE)
            )
        self.close_button.clicked.connect(
            lambda: self.image_action.emit("cancel"))
        property_row.addWidget(self.close_button)
        self.confirm_button = QPushButton(self)
        self.confirm_button.setObjectName("CaptureConfirmButton")
        self.confirm_button.setFixedSize(30, 28)
        self.confirm_button.setToolTip("完成并复制（Enter）")
        confirm_icon = _capture_single_icon(
            "capture_confirm.svg",
            size=_CAPTURE_CONFIRM_ICON_SIZE,
        )
        if confirm_icon.isNull():
            self.confirm_button.setText("✓")
        else:
            self.confirm_button.setIcon(confirm_icon)
            self.confirm_button.setIconSize(
                QSize(_CAPTURE_CONFIRM_ICON_SIZE,
                      _CAPTURE_CONFIRM_ICON_SIZE)
            )
        self.confirm_button.clicked.connect(
            lambda: self.image_action.emit("complete"))
        property_row.addWidget(self.confirm_button)
        property_row.addStretch(1)
        root.addLayout(property_row)
        self._update_property_visibility(DEFAULT_ANNOTATION_TOOL)

    def set_shortcut_hints(
        self,
        bindings: Mapping[str, str],
    ) -> None:
        """Keep action tooltips in sync with the configured editor keys."""

        def with_hint(tooltip: str, action: str) -> str:
            shortcut = str(bindings.get(action, "") or "").strip()
            return f"{tooltip}  {shortcut}" if shortcut else tooltip

        self.undo_button.setToolTip(with_hint("撤销", "undo"))
        self.redo_button.setToolTip(with_hint("重做", "redo"))
        for action, (button, tooltip) in self._image_action_buttons.items():
            button.setToolTip(with_hint(tooltip, action))

    def set_feature_availability(
        self,
        *,
        rotate_selection: bool,
        ocr_enabled: bool,
    ) -> None:
        """Reflect settings that disable selected image actions."""

        self._image_action_buttons["rotate"][0].setEnabled(
            bool(rotate_selection),
        )
        self._image_action_buttons["ocr"][0].setEnabled(bool(ocr_enabled))

    def _on_width_combo_changed(self, _index: int) -> None:
        value = self.width_combo.currentData()
        if value is None:
            return
        width = max(1, min(40, int(value)))
        self._default_width = width
        self.width_changed.emit(width)

    def _on_font_combo_changed(self, _index: int) -> None:
        value = self.font_combo.currentData()
        if value is None:
            return
        size = int(value)
        self._default_font_size = size
        self.font_changed.emit(size)

    def _on_style_combo_changed(self, _index: int) -> None:
        style = str(self.style_combo.currentData() or "solid")
        self._default_line_style = style
        self.line_style_changed.emit(style)

    def _on_fill_toggled(self, checked: bool) -> None:
        self._default_filled = bool(checked)
        self.fill_changed.emit(self._default_filled)

    def _ensure_width_choice(self, width: int) -> int:
        """Keep a configured 1-40px width visible in the toolbar combo."""

        value = max(1, min(40, int(width)))
        index = self.width_combo.findData(value)
        if index >= 0:
            return index
        values = {
            int(self.width_combo.itemData(i))
            for i in range(self.width_combo.count())
            if self.width_combo.itemData(i) is not None
        }
        values.add(value)
        blocker = QSignalBlocker(self.width_combo)
        self.width_combo.clear()
        for item in sorted(values):
            self.width_combo.addItem(f"{item}px", item)
        self.width_combo.setCurrentIndex(self.width_combo.findData(value))
        del blocker
        return self.width_combo.findData(value)

    def set_width_value(self, width: int) -> None:
        blocker = QSignalBlocker(self.width_combo)
        self.width_combo.setCurrentIndex(
            self._ensure_width_choice(width))
        del blocker

    def _small_button(self, text: str, tooltip: str) -> QToolButton:
        button = QToolButton(self)
        button.setText(text)
        button.setToolTip(tooltip)
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        if len(text) > 1:
            button.setMinimumWidth(38)
        return button

    def _separator(self) -> QFrame:
        separator = QFrame(self)
        separator.setObjectName("CaptureSeparator")
        separator.setFrameShape(QFrame.Shape.NoFrame)
        separator.setFixedSize(1, 18)
        return separator

    def _icon_button(
        self,
        icon_name: str,
        tooltip: str,
        fallback_text: str,
        *,
        icon_size: int = _CAPTURE_TOOL_ICON_SIZE,
    ) -> QToolButton:
        button = QToolButton(self)
        button.setToolTip(tooltip)
        icon = _capture_state_icon(icon_name, size=icon_size)
        if icon.isNull():
            button.setText(fallback_text)
        else:
            button.setIcon(icon)
            button.setIconSize(
                QSize(icon_size, icon_size)
            )
            button.setToolButtonStyle(
                Qt.ToolButtonStyle.ToolButtonIconOnly)
        return button

    def _paint_color_swatch(self, color: str) -> None:
        self._color = QColor(color)
        self.color_button.setStyleSheet(
            f"QPushButton {{ background: {self._color.name()}; "
            f"border: 2px solid {COLOR_BORDER}; border-radius: 5px; }}"
        )

    def _set_color_button(self, color: str) -> None:
        self._default_color = QColor(color)
        self._paint_color_swatch(color)

    def _set_text_background_button(self, color: str) -> None:
        if not color:
            self._text_background_color = QColor()
            self.text_background_button.setStyleSheet(
                f"QPushButton {{ background: transparent; "
                f"border: 2px dashed {COLOR_BORDER}; border-radius: 5px; }}"
            )
            return
        self._text_background_color = QColor(color)
        self.text_background_button.setStyleSheet(
            f"QPushButton {{ background: {self._text_background_color.name()}; "
            f"border: 2px solid {COLOR_BORDER}; border-radius: 5px; }}"
        )

    def _set_text_color_button(self, color: str) -> None:
        self._text_color = QColor(color)
        self.text_color_button.setStyleSheet(
            f"QPushButton {{ background: {self._text_color.name()}; "
            f"border: 2px solid {COLOR_BORDER}; border-radius: 5px; }}"
        )

    def set_default_text_colors(
        self,
        text_color: str,
        background_color: str,
    ) -> None:
        self._default_text_color = QColor(text_color)
        self._default_text_background_color = QColor(background_color)

    def _choose_color(self) -> None:
        chosen = QColorDialog.getColor(
            self._color, self, "选择标注颜色")
        if chosen.isValid():
            self._set_color_button(chosen.name())
            self.color_changed.emit(chosen.name())

    def _choose_text_background_color(self) -> None:
        initial = self._text_background_color
        if not initial.isValid():
            initial = QColor(DEFAULT_COLORS[0])
        chosen = QColorDialog.getColor(
            initial, self, "选择文字背景颜色")
        if chosen.isValid():
            self._set_text_background_button(chosen.name())
            self.background_color_changed.emit(chosen.name())

    def _choose_text_color(self) -> None:
        chosen = QColorDialog.getColor(
            self._text_color, self, "选择文字颜色")
        if chosen.isValid():
            self._set_text_color_button(chosen.name())
            self.text_color_changed.emit(chosen.name())

    def set_tool(
        self,
        tool: AnnotationTool | str | None,
    ) -> None:
        if tool is None or (
            isinstance(tool, str) and not tool.strip()
        ):
            self._current_tool = None
            self._tool_group.setExclusive(False)
            for button in self._tool_buttons.values():
                button.setChecked(False)
            self._tool_group.setExclusive(True)
            self._update_property_visibility(None)
            return
        tool = normalize_annotation_tool(tool)
        self._current_tool = tool
        button = self._tool_buttons.get(tool)
        if button is not None:
            button.setChecked(True)
        self._update_property_visibility(tool)

    def set_annotation_selected(
        self,
        annotation: Annotation | None,
        *,
        has_undo: bool,
        has_redo: bool,
    ) -> None:
        self.undo_button.setEnabled(has_undo)
        self.redo_button.setEnabled(has_redo)
        if annotation is None:
            self._set_text_color_button(
                self._default_text_color.name())
            self._set_text_background_button(
                self._default_text_background_color.name())
            self._paint_color_swatch(self._default_color.name())
            with (
                QSignalBlocker(self.width_combo),
                QSignalBlocker(self.font_combo),
                QSignalBlocker(self.style_combo),
                QSignalBlocker(self.fill_button),
            ):
                self.width_combo.setCurrentIndex(
                    self._ensure_width_choice(self._default_width))
                font_index = self.font_combo.findData(
                    self._default_font_size)
                if font_index >= 0:
                    self.font_combo.setCurrentIndex(font_index)
                style_index = self.style_combo.findData(
                    self._default_line_style)
                if style_index >= 0:
                    self.style_combo.setCurrentIndex(style_index)
                self.fill_button.setChecked(self._default_filled)
            self._update_property_visibility(self._current_tool)
            return
        if annotation.tool is AnnotationTool.TEXT:
            self._set_text_color_button(annotation.color)
            self._set_text_background_button(
                annotation.background_color)
        else:
            self._paint_color_swatch(annotation.color)
        with (
            QSignalBlocker(self.width_combo),
            QSignalBlocker(self.font_combo),
            QSignalBlocker(self.style_combo),
            QSignalBlocker(self.fill_button),
        ):
            width_index = self._ensure_width_choice(annotation.width)
            self.width_combo.setCurrentIndex(width_index)
            font_index = self.font_combo.findData(annotation.font_size)
            if font_index >= 0:
                self.font_combo.setCurrentIndex(font_index)
            style_index = self.style_combo.findData(annotation.line_style)
            if style_index >= 0:
                self.style_combo.setCurrentIndex(style_index)
            self.fill_button.setChecked(annotation.filled)
        self._update_property_visibility(annotation.tool)

    def _update_property_visibility(
        self,
        tool: AnnotationTool | None,
    ) -> None:
        shape_tools = {
            AnnotationTool.RECTANGLE,
            AnnotationTool.ELLIPSE,
            AnnotationTool.STAR,
        }
        line_tools = {
            AnnotationTool.LINE,
            AnnotationTool.ARROW,
        }
        is_text = tool is AnnotationTool.TEXT
        self.color_button.setVisible(not is_text)
        self.text_background_label.setVisible(is_text)
        self.text_background_button.setVisible(is_text)
        self.text_color_label.setVisible(is_text)
        self.text_color_button.setVisible(is_text)
        self.width_combo.setVisible(not is_text)
        self.fill_button.setVisible(tool in shape_tools)
        self.font_combo.setVisible(is_text)
        self.style_combo.setVisible(
            tool in line_tools | {
                AnnotationTool.RECTANGLE,
                AnnotationTool.ELLIPSE,
                AnnotationTool.STAR,
            }
        )


class CaptureSizeDialog(QDialog):
    """Editable pixel dimensions for the current capture selection."""

    def __init__(
        self,
        width: int,
        height: int,
        maximum_width: int,
        maximum_height: int,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("CaptureSizeDialog")
        self.setWindowTitle("调整选区尺寸")

        self._width = QSpinBox(self)
        self._width.setRange(
            _MIN_SELECTION,
            max(_MIN_SELECTION, int(maximum_width)),
        )
        self._width.setValue(
            max(_MIN_SELECTION, min(int(width), self._width.maximum())),
        )
        self._width.setSuffix(" px")
        self._height = QSpinBox(self)
        self._height.setRange(
            _MIN_SELECTION,
            max(_MIN_SELECTION, int(maximum_height)),
        )
        self._height.setValue(
            max(_MIN_SELECTION, min(int(height), self._height.maximum())),
        )
        self._height.setSuffix(" px")

        form = QFormLayout()
        form.addRow("宽度", self._width)
        form.addRow("高度", self._height)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        buttons.button(
            QDialogButtonBox.StandardButton.Ok,
        ).setText("应用")
        buttons.button(
            QDialogButtonBox.StandardButton.Cancel,
        ).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(buttons)

    def selected_size(self) -> QSize:
        return QSize(self._width.value(), self._height.value())


class CaptureOverlay(QWidget):
    completed = Signal(object)
    canceled = Signal()
    tool_remembered = Signal(str)

    def __init__(
        self,
        frame: DesktopFrame,
        *,
        snap_provider: WindowSnapProvider | None = None,
        uia_service: WindowsUiaSnapService | None = None,
        editor_shortcuts: Mapping[str, str] | None = None,
        remember_tools: bool = False,
        initial_tool: str | AnnotationTool | None = None,
        start_without_tool: bool = False,
        uia_debounce_ms: int = 60,
        default_color: str = DEFAULT_COLORS[0],
        default_width: int = 4,
        magnifier_zoom: int = 10,
        auto_copy_on_double_click: bool = True,
        rotate_selection: bool = True,
        ocr_enabled: bool = True,
        uniform_arrow: bool = False,
        text_bold: bool = True,
        text_italic: bool = False,
        text_shadow: bool = True,
        text_outline: bool = False,
        detect_mode: str = "controls",
        exit_ask_mode: str = "never",
        application_name: str = "",
        quick_intent: CaptureIntent | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._frame = frame
        self._image = frame.image
        self._monitors = frame.monitors
        self._snap_provider = snap_provider
        self._base_hover_target: SnapTarget | None = None
        self._uia_service = uia_service
        self._uia_debounce_ms = int(uia_debounce_ms)
        self._uia_request_global: QPoint | None = None
        self._uia_pending_token = 0
        self._uia_pending_base: SnapTarget | None = None
        self._uia_pending_cursor: QPoint | None = None
        self._uia_stopped = False
        self._uia_timer: QTimer | None = None
        if self._uia_service is not None:
            self._uia_service.resolved.connect(self._on_uia_resolved)
            self._uia_timer = QTimer(self)
            self._uia_timer.setSingleShot(True)
            self._uia_timer.timeout.connect(self._dispatch_uia_lookup)
        self._hover_lookup_timer = QTimer(self)
        self._hover_lookup_timer.setSingleShot(True)
        self._hover_lookup_timer.timeout.connect(self._deferred_hover_lookup)
        self._hover_last_lookup_at = 0.0
        self._hover_last_point: QPoint | None = None
        self._hover_pending_point: QPoint | None = None
        self._editor_shortcut_text = _editor_shortcut_sequences(
            editor_shortcuts,
        )
        self._editor_shortcuts = _compile_editor_shortcuts(
            self._editor_shortcut_text,
        )
        self._remember_tools = bool(remember_tools)
        self._magnifier_zoom = max(2, min(24, int(magnifier_zoom)))
        self._auto_copy_on_double_click = bool(auto_copy_on_double_click)
        self._rotate_selection = bool(rotate_selection)
        self._ocr_enabled = bool(ocr_enabled)
        self._uniform_arrow = bool(uniform_arrow)
        self._text_bold = bool(text_bold)
        self._text_italic = bool(text_italic)
        self._text_shadow = bool(text_shadow)
        self._text_outline = bool(text_outline)
        self._detect_mode = (
            str(detect_mode)
            if str(detect_mode) in {"controls", "windows", "elements"}
            else "controls"
        )
        raw_exit_ask_mode = str(exit_ask_mode).strip().lower()
        self._exit_ask_mode = (
            "right"
            if raw_exit_ask_mode in {"right", "both"}
            else "never"
        )
        self._application_name = str(application_name or "")
        self._quick_intent = quick_intent
        self.setObjectName("ScreenshotCaptureOverlay")
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setGeometry(frame.geometry)
        self._selection = QRect()
        self._selection_rotation = 0.0
        self._discarded_selection_state = None
        self._hover_target: SnapTarget | None = None
        self._operation = ""
        self._sampling_color = False
        self._press_point = QPoint()
        self._cursor_point = QPoint()
        self._start_point = QPointF()
        self._selection_before_drag = QRect()
        self._selection_rotation_before_drag = 0.0
        self._selection_rotation_start_angle = 0.0
        self._selection_rotation_changed = False
        self._selection_move_started = False
        self._selection_resize_started = False
        self._annotations_before_selection_move: list[Annotation] = []
        self._annotations: list[Annotation] = []
        self._undo_stack: list[tuple[list[Annotation], QRect, float]] = []
        self._redo_stack: list[tuple[list[Annotation], QRect, float]] = []
        self._active_annotation: Annotation | None = None
        self._selected_annotation: Annotation | None = None
        self._dragged_annotation_points: list[QPointF] = []
        self._annotation_drag_original: Annotation | None = None
        self._annotation_resize_handle: int | None = None
        self._annotation_resize_original: Annotation | None = None
        self._annotation_resize_bounds = QRectF()
        self._annotation_rotate_original: Annotation | None = None
        self._annotation_rotate_center = QPointF()
        self._annotation_rotate_start_angle = 0.0
        self._annotation_drag_checkpointed = False
        self._tool: AnnotationTool | None = DEFAULT_ANNOTATION_TOOL
        self._color = default_color
        self._text_color = "#FFFFFF"
        self._text_background_color = default_color
        self._width = max(1, int(default_width))
        self._font_size = 24
        self._filled = False
        self._line_style = "solid"
        self._number_next = 1
        self._text_editor: CaptureTextEdit | None = None
        self._editing_text_original: Annotation | None = None
        self._editing_text_index: int | None = None
        self._completed = False
        self._toolbar = CaptureToolbar(
            self._color, self._width, self)
        self._toolbar.set_default_text_colors(
            self._text_color,
            self._text_background_color,
        )
        self._toolbar.hide()
        self._toolbar.tool_changed.connect(self._on_tool_changed)
        self._toolbar.image_action.connect(self._on_image_action)
        self._toolbar.annotation_action.connect(
            self._on_annotation_action)
        self._toolbar.color_changed.connect(self._on_color_changed)
        self._toolbar.background_color_changed.connect(
            self._on_text_background_changed)
        self._toolbar.text_color_changed.connect(
            self._on_text_color_changed)
        self._toolbar.width_changed.connect(self._on_width_changed)
        self._toolbar.font_changed.connect(self._on_font_changed)
        self._toolbar.fill_changed.connect(self._on_fill_changed)
        self._toolbar.line_style_changed.connect(
            self._on_line_style_changed)
        self._toolbar.adjustSize()
        self._toolbar.set_annotation_selected(
            None, has_undo=False, has_redo=False)
        self._toolbar.set_shortcut_hints(self._editor_shortcut_text)
        self._toolbar.set_feature_availability(
            rotate_selection=self._rotate_selection,
            ocr_enabled=self._ocr_enabled,
        )
        if start_without_tool:
            self._tool = None
            self._toolbar.set_tool(None)
        elif initial_tool is not None:
            self._activate_tool(
                normalize_annotation_tool(initial_tool),
                remember=False,
            )

    @property
    def selection(self) -> QRect:
        return QRect(self._selection)

    @property
    def selection_rotation(self) -> float:
        return float(self._selection_rotation)

    @property
    def annotations(self) -> tuple[Annotation, ...]:
        return tuple(self._annotations)

    @property
    def active_tool(self) -> AnnotationTool | None:
        return self._tool

    def show_overlay(self) -> None:
        self.show()
        self.raise_()
        self.activateWindow()
        self.setFocus(Qt.FocusReason.ActiveWindowFocusReason)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        local_cursor = self.mapFromGlobal(QCursor.pos())
        if self.rect().contains(local_cursor):
            self._cursor_point = local_cursor
        self._hover_last_lookup_at = 0.0
        self._hover_last_point = None
        if not self._selection.isValid():
            self._refresh_hover()
            self.update()

    def _point(self, event: QMouseEvent) -> QPoint:
        point = event.position().toPoint()
        return QPoint(
            max(0, min(self.width() - 1, point.x())),
            max(0, min(self.height() - 1, point.y())),
        )

    def _refresh_hover(self) -> None:
        self._cancel_uia_lookup()
        if self._sampling_color:
            self._hover_lookup_timer.stop()
            self._hover_pending_point = None
            self._base_hover_target = None
            self._hover_target = None
            self.setCursor(Qt.CursorShape.CrossCursor)
            return
        if self._selection.isValid():
            self._hover_lookup_timer.stop()
            self._hover_pending_point = None
            self._base_hover_target = None
            self._hover_target = None
            self._update_hover_cursor(self._cursor_point)
            return
        if self._snap_provider is None:
            self._hover_lookup_timer.stop()
            self._hover_pending_point = None
            self._base_hover_target = None
            self._hover_target = None
            self._update_hover_cursor(self._cursor_point)
            return
        now = time.monotonic()
        elapsed_ms = (
            (now - self._hover_last_lookup_at) * 1000.0
            if self._hover_last_lookup_at
            else 1e9
        )
        if (
            elapsed_ms < _HOVER_LOOKUP_INTERVAL_MS
            and self._hover_last_point is not None
        ):
            self._hover_pending_point = QPoint(self._cursor_point)
            if not self._hover_lookup_timer.isActive():
                remaining = max(
                    1, int(_HOVER_LOOKUP_INTERVAL_MS - elapsed_ms))
                self._hover_lookup_timer.start(remaining)
            if (
                self._hover_last_point == self._cursor_point
                and self._base_hover_target is not None
            ):
                self._schedule_uia_lookup(
                    self.mapToGlobal(self._cursor_point),
                    self._base_hover_target,
                )
            return
        self._perform_hover_lookup()

    def _perform_hover_lookup(self) -> None:
        provider = self._snap_provider
        if (
            provider is None
            or self._selection.isValid()
            or self._sampling_color
        ):
            return
        self._hover_pending_point = None
        global_point = self.mapToGlobal(self._cursor_point)
        try:
            target = provider.target_at(
                global_point,
                self._monitors,
                detect_mode=self._detect_mode,
            )
        except (OSError, RuntimeError, ValueError):
            target = None
        if target is not None:
            target = SnapTarget(
                target.window_id,
                target.title,
                target.rect.translated(-self._frame.geometry.topLeft()),
                target.kind,
            )
        self._base_hover_target = target
        self._hover_target = target
        self._hover_last_lookup_at = time.monotonic()
        self._hover_last_point = QPoint(self._cursor_point)
        self._schedule_uia_lookup(global_point, target)

    def _schedule_uia_lookup(
        self,
        global_point: QPoint,
        target: SnapTarget | None,
    ) -> None:
        if (
            target is not None
            and target.window_id
            and self._detect_mode == "elements"
            and self._uia_service is not None
            and self._uia_timer is not None
        ):
            self._uia_request_global = QPoint(global_point)
            self._uia_pending_cursor = QPoint(self._cursor_point)
            if self._uia_debounce_ms >= 0:
                self._uia_timer.start(self._uia_debounce_ms)

    def _deferred_hover_lookup(self) -> None:
        if (
            self._completed
            or self._selection.isValid()
            or self._sampling_color
            or self._snap_provider is None
        ):
            self._hover_pending_point = None
            return
        old_target = self._hover_target
        self._perform_hover_lookup()
        if old_target != self._hover_target:
            self._update_regions(
                self._hover_target_paint_rect(old_target),
                self._hover_target_paint_rect(self._hover_target),
            )

    def _cancel_uia_lookup(self) -> None:
        if self._uia_timer is not None:
            self._uia_timer.stop()
        self._uia_request_global = None
        self._uia_pending_token = 0
        self._uia_pending_base = None
        self._uia_pending_cursor = None

    def _dispatch_uia_lookup(self) -> None:
        service = self._uia_service
        base = self._base_hover_target
        global_point = self._uia_request_global
        if (
            self._uia_stopped
            or service is None
            or base is None
            or global_point is None
            or self._selection.isValid()
            or self._sampling_color
            or self.mapToGlobal(self._cursor_point) != global_point
        ):
            return
        token = service.lookup(
            logical_point_to_physical(self._monitors, global_point),
            root_hwnd=base.window_id,
        )
        token = int(token or 0)
        if token <= 0:
            return
        self._uia_pending_token = token
        self._uia_pending_base = base
        self._uia_pending_cursor = QPoint(self._cursor_point)

    def _on_uia_resolved(
        self,
        token: int,
        result: UiaControlTarget | None,
    ) -> None:
        if token != self._uia_pending_token:
            return
        base = self._uia_pending_base
        cursor = self._uia_pending_cursor
        self._uia_pending_token = 0
        self._uia_pending_base = None
        self._uia_pending_cursor = None
        if (
            result is None
            or self._detect_mode != "elements"
            or base is None
            or cursor is None
            or self._selection.isValid()
            or self._sampling_color
            or self._base_hover_target is not base
            or self._cursor_point != cursor
            or result.rect.isEmpty()
        ):
            return
        try:
            logical_rect = physical_rect_to_logical(
                self._monitors,
                result.rect,
            ).translated(-self._frame.geometry.topLeft())
        except (TypeError, ValueError):
            return
        candidate = logical_rect.intersected(base.rect)
        if (
            not candidate.isValid()
            or not candidate.contains(self._cursor_point)
            or candidate.width() * candidate.height()
            >= base.rect.width() * base.rect.height()
        ):
            return
        title = str(result.name or base.title).strip()
        previous = self._hover_target
        self._hover_target = SnapTarget(
            base.window_id,
            title,
            candidate,
            "control",
        )
        self._update_regions(
            self._hover_target_paint_rect(previous),
            self._hover_target_paint_rect(self._hover_target),
        )

    def _shutdown_uia(self) -> None:
        if self._uia_stopped:
            return
        self._uia_stopped = True
        self._cancel_uia_lookup()
        service = self._uia_service
        self._uia_service = None
        if service is None:
            return
        try:
            service.resolved.disconnect(self._on_uia_resolved)
        except (RuntimeError, TypeError, ValueError):
            pass
        try:
            service.stop()
        except (AttributeError, OSError, RuntimeError, TypeError, ValueError):
            pass
        delete_later = getattr(service, "deleteLater", None)
        if callable(delete_later):
            delete_later()

    def shutdown(self) -> None:
        self._shutdown_uia()

    def _set_selection(self, rect: QRect) -> None:
        rect = rect.normalized().intersected(self.rect())
        self._selection = rect if rect.width() >= 2 and rect.height() >= 2 else QRect()
        if not self._selection.isValid():
            self._selection_rotation = 0.0
        if self._selection.isValid():
            self._position_toolbar()
            self._toolbar.show()
        else:
            self._toolbar.hide()
        self.update()

    def _selection_rectf(self, rect: QRect | None = None) -> QRectF:
        value = self._selection if rect is None else rect
        return QRectF(
            value.x(),
            value.y(),
            value.width(),
            value.height(),
        )

    def _selection_polygon(
        self,
        rect: QRect | None = None,
        rotation: float | None = None,
    ) -> QPolygonF:
        rect_f = self._selection_rectf(rect)
        angle = (
            self._selection_rotation
            if rotation is None
            else float(rotation)
        )
        center = rect_f.center()
        corners = (
            rect_f.topLeft(),
            rect_f.topRight(),
            rect_f.bottomRight(),
            rect_f.bottomLeft(),
        )
        if abs(angle) < 0.0001:
            return QPolygonF(corners)
        return QPolygonF([
            _rotate_point_about(point, center, angle)
            for point in corners
        ])

    def _selection_bounds(
        self,
        rect: QRect | None = None,
        rotation: float | None = None,
    ) -> QRect:
        polygon = self._selection_polygon(rect, rotation)
        if polygon.isEmpty():
            return QRect()
        bounds = polygon.boundingRect()
        return QRect(
            int(bounds.left()),
            int(bounds.top()),
            max(1, int(round(bounds.width()))),
            max(1, int(round(bounds.height()))),
        )

    def _selection_contains(self, point: QPointF) -> bool:
        if not self._selection.isValid():
            return False
        if abs(self._selection_rotation) < 0.0001:
            return self._selection.contains(point.toPoint())
        center = self._selection_rectf().center()
        local = _rotate_point_about(
            point,
            center,
            -self._selection_rotation,
        )
        return self._selection_rectf().contains(local)

    def _selection_local_point(self, point: QPointF) -> QPointF:
        if (
            not self._selection.isValid()
            or abs(self._selection_rotation) < 0.0001
        ):
            return QPointF(point)
        return _rotate_point_about(
            point,
            self._selection_rectf().center(),
            -self._selection_rotation,
        )

    def _point_in_selection(self, point: QPointF) -> bool:
        if not self._selection.isValid():
            return True
        rect = self._selection_rectf()
        local = self._selection_local_point(point)
        epsilon = 0.05
        return (
            rect.left() - epsilon <= local.x() <= rect.right() + epsilon
            and rect.top() - epsilon <= local.y() <= rect.bottom() + epsilon
        )

    def _clamp_point_to_selection(self, point: QPointF) -> QPointF:
        if not self._selection.isValid():
            return QPointF(point)
        rect = self._selection_rectf()
        local = self._selection_local_point(point)
        clamped = QPointF(
            max(rect.left(), min(local.x(), rect.right())),
            max(rect.top(), min(local.y(), rect.bottom())),
        )
        if abs(self._selection_rotation) < 0.0001:
            return clamped
        return _rotate_point_about(
            clamped,
            rect.center(),
            self._selection_rotation,
        )

    def _rotated_local_bounds_inside_selection(
        self,
        bounds: QRectF,
        rotation: float,
    ) -> bool:
        if not self._selection.isValid() or bounds.isNull():
            return True
        return all(
            self._point_in_selection(point)
            for point in _rotated_rect_corners(bounds, rotation)
        )

    def _annotation_inside_selection(
        self,
        annotation: Annotation,
    ) -> bool:
        return self._rotated_local_bounds_inside_selection(
            annotation.rotation_bounds(),
            annotation.rotation,
        )

    def _fit_annotation_in_selection(
        self,
        annotation: Annotation,
    ) -> None:
        if not self._selection.isValid():
            return
        corners = _rotated_rect_corners(
            annotation.rotation_bounds(),
            annotation.rotation,
        )
        if not corners:
            return
        rect = self._selection_rectf()
        local = [self._selection_local_point(point) for point in corners]
        min_x = min(point.x() for point in local)
        max_x = max(point.x() for point in local)
        min_y = min(point.y() for point in local)
        max_y = max(point.y() for point in local)
        dx = 0.0
        dy = 0.0
        if max_x - min_x > rect.width():
            dx = rect.center().x() - (min_x + max_x) / 2.0
        elif min_x < rect.left():
            dx = rect.left() - min_x
        elif max_x > rect.right():
            dx = rect.right() - max_x
        if max_y - min_y > rect.height():
            dy = rect.center().y() - (min_y + max_y) / 2.0
        elif min_y < rect.top():
            dy = rect.top() - min_y
        elif max_y > rect.bottom():
            dy = rect.bottom() - max_y
        if abs(dx) < 0.001 and abs(dy) < 0.001:
            return
        offset = QPointF(dx, dy)
        if abs(self._selection_rotation) >= 0.0001:
            offset = _rotate_point_about(
                offset,
                QPointF(),
                self._selection_rotation,
            )
        annotation.translate(offset)

    def _selection_border_at(
        self,
        point: QPointF,
        *,
        tolerance: float = 7.0,
    ) -> bool:
        if not self._selection.isValid():
            return False
        rect = self._selection_rectf().normalized()
        local = point
        if abs(self._selection_rotation) >= 0.0001:
            local = _rotate_point_about(
                point,
                rect.center(),
                -self._selection_rotation,
            )
        outer = rect.adjusted(
            -tolerance,
            -tolerance,
            tolerance,
            tolerance,
        )
        if not outer.contains(local):
            return False
        inner = rect.adjusted(
            tolerance,
            tolerance,
            -tolerance,
            -tolerance,
        )
        return not inner.isValid() or not inner.contains(local)

    def _clamp_rotated_selection(
        self,
        rect: QRect,
        rotation: float,
    ) -> QRect | None:
        candidate = QRect(rect)
        bounds = self._selection_polygon(candidate, rotation).boundingRect()
        if (
            bounds.width() > self.width()
            or bounds.height() > self.height()
        ):
            return None
        dx = 0.0
        dy = 0.0
        if bounds.left() < 0:
            dx = -bounds.left()
        elif bounds.right() > self.width():
            dx = self.width() - bounds.right()
        if bounds.top() < 0:
            dy = -bounds.top()
        elif bounds.bottom() > self.height():
            dy = self.height() - bounds.bottom()
        if abs(dx) >= 0.0001 or abs(dy) >= 0.0001:
            candidate.translate(int(round(dx)), int(round(dy)))
            bounds = self._selection_polygon(
                candidate,
                rotation,
            ).boundingRect()
            if (
                bounds.left() < -0.5
                or bounds.top() < -0.5
                or bounds.right() > self.width() + 0.5
                or bounds.bottom() > self.height() + 0.5
            ):
                return None
        return candidate

    def _magnifier_target_rect(
        self,
        point: QPoint | None = None,
    ) -> QRect:
        point = self._cursor_point if point is None else point
        if not self.rect().contains(point):
            return QRect()
        size = _MAGNIFIER_SIZE
        x = point.x() + 20
        y = point.y() + 20
        if x + size > self.width() - 8:
            x = point.x() - size - 20
        if y + size + 38 > self.height() - 8:
            y = point.y() - size - 58
        x = max(8, min(x, self.width() - size - 8))
        y = max(8, min(y, self.height() - size - 46))
        return QRect(x, y, size, size)

    def _magnifier_paint_rect(
        self,
        point: QPoint | None = None,
    ) -> QRect:
        target = self._magnifier_target_rect(point)
        if target.isNull():
            return QRect()
        return QRect(
            target.x() - 8,
            target.y() - 8,
            target.width() + 16,
            target.height() + 50,
        ).intersected(self.rect())

    def _selection_chrome_rect(
        self,
        rect: QRect | None = None,
        rotation: float | None = None,
    ) -> QRect:
        selection = self._selection if rect is None else rect
        if not selection.isValid():
            return QRect()
        angle = (
            self._selection_rotation if rotation is None else float(rotation)
        )
        bounds = self._selection_polygon(
            selection,
            angle,
        ).boundingRect()
        return QRectF(
            bounds.left() - 16.0,
            bounds.top() - 42.0,
            bounds.width() + 126.0,
            bounds.height() + 80.0,
        ).toAlignedRect().intersected(self.rect())

    def _hover_target_paint_rect(
        self,
        target: SnapTarget | None,
    ) -> QRect:
        if target is None or not target.rect.isValid():
            return QRect()
        rect = target.rect.adjusted(-6, -6, 6, 6)
        if target.title:
            text = target.title[:60]
            font = QFont("Microsoft YaHei UI", 9)
            metrics = QFontMetrics(font)
            label = QRect(
                target.rect.left(),
                max(4, target.rect.top() - 25),
                metrics.horizontalAdvance(text) + 16,
                22,
            )
            rect = rect.united(label.adjusted(-4, -4, 4, 4))
        return rect.intersected(self.rect())

    def _update_regions(self, *rects: QRect) -> None:
        region = QRect()
        for rect in rects:
            if rect is None or rect.isNull():
                continue
            clipped = rect.intersected(self.rect())
            if clipped.isEmpty():
                continue
            region = clipped if region.isNull() else region.united(clipped)
        if not region.isNull():
            self.update(region)

    def _position_toolbar(self) -> None:
        if not self._selection.isValid():
            self._toolbar.hide()
            return
        old_geometry = QRect(self._toolbar.geometry())
        self._toolbar.adjustSize()
        size = self._toolbar.sizeHint()
        bounds = self._selection_bounds()
        x = bounds.left()
        y = bounds.bottom() + 8
        if y + size.height() > self.height() - 8:
            y = bounds.top() - size.height() - 8
        if y < 8:
            y = min(
                max(8, bounds.top() + 8),
                max(8, self.height() - size.height() - 8),
            )
        x = max(8, min(x, self.width() - size.width() - 8))
        new_geometry = QRect(x, y, size.width(), size.height())
        if new_geometry != old_geometry:
            if self._toolbar.isVisible():
                self.update(old_geometry)
            self._toolbar.setGeometry(new_geometry)
            if self._toolbar.isVisible():
                self.update(new_geometry)
        self._toolbar.raise_()

    def _handle_rects(self) -> list[QRect]:
        rect = self._selection
        if not rect.isValid():
            return []
        half = _HANDLE_SIZE // 2
        if abs(self._selection_rotation) < 0.0001:
            centers = (
                rect.topLeft(),
                QPoint(rect.center().x(), rect.top()),
                rect.topRight(),
                QPoint(rect.right(), rect.center().y()),
                rect.bottomRight(),
                QPoint(rect.center().x(), rect.bottom()),
                rect.bottomLeft(),
                QPoint(rect.left(), rect.center().y()),
            )
            centers = [QPointF(center) for center in centers]
        else:
            rect_f = self._selection_rectf(rect)
            center = rect_f.center()
            centers = [
                _rotate_point_about(
                    _rect_handle_point(rect_f, index),
                    center,
                    self._selection_rotation,
                )
                for index in range(8)
            ]
        return [
            QRect(
                int(round(center.x())) - half,
                int(round(center.y())) - half,
                _HANDLE_SIZE,
                _HANDLE_SIZE,
            )
            for center in centers
        ]

    def _handle_at(self, point: QPoint) -> int | None:
        for index, rect in enumerate(self._handle_rects()):
            if rect.adjusted(-3, -3, 3, 3).contains(point):
                return index
        return None

    def _selection_rotation_handle_point(self) -> QPointF | None:
        if not self._rotate_selection or not self._selection.isValid():
            return None
        rect = self._selection_rectf()
        center = rect.center()
        local = QPointF(
            center.x(),
            rect.top() - _SELECTION_ROTATE_DISTANCE,
        )
        point = _rotate_point_about(
            local,
            center,
            self._selection_rotation,
        )
        if point.y() < 6.0:
            point = _rotate_point_about(
                QPointF(
                    center.x(),
                    rect.bottom() + _SELECTION_ROTATE_DISTANCE,
                ),
                center,
                self._selection_rotation,
            )
        return point

    def _selection_rotation_handle_rect(self) -> QRect:
        point = self._selection_rotation_handle_point()
        if point is None:
            return QRect()
        half = _HANDLE_SIZE // 2
        return QRect(
            int(round(point.x())) - half,
            int(round(point.y())) - half,
            _HANDLE_SIZE,
            _HANDLE_SIZE,
        )

    def _apply_selection_rotation(
        self,
        rotation: float,
        *,
        checkpoint: bool = False,
    ) -> bool:
        if not self._selection.isValid():
            return False
        rotation = _normalize_angle(rotation)
        candidate = self._clamp_rotated_selection(
            self._selection,
            rotation,
        )
        if candidate is None:
            return False
        if (
            candidate == self._selection
            and abs(rotation - self._selection_rotation) < 0.0001
        ):
            return False
        if checkpoint:
            self._checkpoint()
        self._selection = candidate
        self._selection_rotation = rotation
        self._position_toolbar()
        self.update()
        return True

    def rotate_selection_by(self, angle: float) -> bool:
        """Rotate the crop frame clockwise while annotations stay fixed."""

        if not self._rotate_selection:
            return False
        return self._apply_selection_rotation(
            self._selection_rotation + float(angle),
            checkpoint=True,
        )

    def _annotation_at(self, point: QPointF) -> Annotation | None:
        for annotation in reversed(self._annotations):
            if annotation.contains(point):
                return annotation
        return None

    def _annotation_outline_at(
        self,
        point: QPointF,
        *,
        tolerance: float = 6.0,
    ) -> Annotation | None:
        for annotation in reversed(self._annotations):
            if annotation.hit_outline(point, tolerance):
                return annotation
        return None

    def _annotation_index(self, annotation: Annotation | None) -> int:
        if annotation is None:
            return -1
        for index, item in enumerate(self._annotations):
            if item is annotation:
                return index
        return -1

    def _annotation_handle_rects(
        self,
        annotation: Annotation | None = None,
    ) -> list[QRect]:
        annotation = annotation or self._selected_annotation
        if annotation is None or not annotation.resizable_by_box:
            return []
        rect = annotation.rotation_bounds()
        if rect.width() <= 0.0 and rect.height() <= 0.0:
            return []
        geometry = annotation.geometry_bounds()
        half = _ANNOTATION_HANDLE_SIZE // 2
        center = rect.center()
        centers = [
            _rotate_point_about(
                _rect_handle_point(geometry, index),
                center,
                annotation.rotation,
            )
            for index in range(8)
        ]
        return [
            QRect(
                int(round(point.x())) - half,
                int(round(point.y())) - half,
                _ANNOTATION_HANDLE_SIZE,
                _ANNOTATION_HANDLE_SIZE,
            )
            for point in centers
        ]

    def _annotation_handle_at(self, point: QPoint) -> int | None:
        for index, rect in enumerate(self._annotation_handle_rects()):
            if rect.adjusted(-3, -3, 3, 3).contains(point):
                return index
        return None

    def _annotation_rotation_handle_point(
        self,
        annotation: Annotation | None = None,
    ) -> QPointF | None:
        annotation = annotation or self._selected_annotation
        if annotation is None:
            return None
        bounds = annotation.rotation_bounds()
        if bounds.isNull():
            return None
        center = bounds.center()
        local = QPointF(
            center.x(),
            bounds.top() - _ANNOTATION_ROTATE_DISTANCE,
        )
        point = _rotate_point_about(local, center, annotation.rotation)
        if point.y() < 6.0:
            point = _rotate_point_about(
                QPointF(
                    center.x(),
                    bounds.bottom() + _ANNOTATION_ROTATE_DISTANCE,
                ),
                center,
                annotation.rotation,
            )
        return point

    def _annotation_rotation_handle_rect(
        self,
        annotation: Annotation | None = None,
    ) -> QRect:
        point = self._annotation_rotation_handle_point(annotation)
        if point is None:
            return QRect()
        half = _ANNOTATION_HANDLE_SIZE // 2
        return QRect(
            int(round(point.x())) - half,
            int(round(point.y())) - half,
            _ANNOTATION_HANDLE_SIZE,
            _ANNOTATION_HANDLE_SIZE,
        )

    def _annotation_rotation_handle_at(
        self,
        point: QPoint,
    ) -> bool:
        rect = self._annotation_rotation_handle_rect()
        return (
            rect.isValid()
            and rect.adjusted(-4, -4, 4, 4).contains(point)
        )

    @staticmethod
    def _resize_cursor_for_handle(handle: int) -> Qt.CursorShape:
        return _RESIZE_CURSORS[handle % len(_RESIZE_CURSORS)]

    def _update_hover_cursor(self, point: QPoint) -> None:
        if self._sampling_color or not self._selection.isValid():
            self.setCursor(Qt.CursorShape.CrossCursor)
            return
        if self._selected_annotation is not None:
            if self._annotation_rotation_handle_at(point):
                self.setCursor(Qt.CursorShape.PointingHandCursor)
                return
            annotation_handle = self._annotation_handle_at(point)
            if annotation_handle is not None:
                self.setCursor(
                    self._resize_cursor_for_handle(annotation_handle)
                )
                return
        selection_rotation = self._selection_rotation_handle_rect()
        if (
            selection_rotation.isValid()
            and selection_rotation.adjusted(
                -3, -3, 3, 3
            ).contains(point)
        ):
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            return
        selection_handle = self._handle_at(point)
        if selection_handle is not None:
            self.setCursor(
                self._resize_cursor_for_handle(selection_handle)
            )
            return
        local_point = QPointF(point)
        if (
            self._selection_contains(local_point)
            and self._annotation_outline_at(local_point) is not None
        ) or self._selection_border_at(local_point):
            self.setCursor(Qt.CursorShape.SizeAllCursor)
            return
        self.setCursor(Qt.CursorShape.CrossCursor)

    def _resize_selected_annotation(self, point: QPoint) -> None:
        annotation = self._selected_annotation
        original = self._annotation_resize_original
        handle = self._annotation_resize_handle
        if (
            annotation is None
            or original is None
            or handle is None
            or not annotation.resizable_by_box
        ):
            return
        bounds = self._annotation_resize_bounds
        cursor = self._clamp_point_to_selection(QPointF(point))
        target = _resize_rotated_rect(
            bounds,
            original.rotation,
            handle,
            cursor,
            _MIN_ANNOTATION_SIZE,
        )
        if not self._rotated_local_bounds_inside_selection(
            target,
            original.rotation,
        ):
            if not self._rotated_local_bounds_inside_selection(
                bounds,
                original.rotation,
            ):
                return
            start = _rotate_point_about(
                _rect_handle_point(bounds, handle),
                bounds.center(),
                original.rotation,
            )
            low = 0.0
            high = 1.0
            best = QRectF(bounds)
            for _ in range(20):
                ratio = (low + high) / 2.0
                probe = QPointF(
                    start.x() + (cursor.x() - start.x()) * ratio,
                    start.y() + (cursor.y() - start.y()) * ratio,
                )
                candidate = _resize_rotated_rect(
                    bounds,
                    original.rotation,
                    handle,
                    probe,
                    _MIN_ANNOTATION_SIZE,
                )
                if self._rotated_local_bounds_inside_selection(
                    candidate,
                    original.rotation,
                ):
                    low = ratio
                    best = candidate
                else:
                    high = ratio
            target = best
        annotation.points = [
            QPointF(item) for item in original.points
        ]
        annotation._path = None
        annotation.resize_from(
            bounds,
            target,
        )

    def _snapshot_state(self) -> tuple[list[Annotation], QRect, float]:
        return (
            copy.deepcopy(self._annotations),
            QRect(self._selection),
            float(self._selection_rotation),
        )

    def _restore_state(
        self,
        state: tuple[list[Annotation], QRect]
        | tuple[list[Annotation], QRect, float],
    ) -> None:
        annotations, selection = state[0], state[1]
        selection_rotation = state[2] if len(state) >= 3 else 0.0
        self._annotations = annotations
        self._selected_annotation = None
        self._active_annotation = None
        self._selection_rotation = _normalize_angle(selection_rotation)
        self._set_selection(QRect(selection).intersected(self.rect()))

    def _translate_annotations(
        self,
        annotations: list[Annotation],
        delta: QPoint,
    ) -> None:
        offset = QPointF(delta)
        for annotation, original in zip(
            self._annotations, annotations, strict=True):
            annotation.points = [
                point + offset for point in original.points
            ]
            annotation._path = None

    def _move_selection_to(self, moved: QRect) -> QPoint:
        moved = QRect(moved)
        if abs(self._selection_rotation) < 0.0001:
            moved.moveLeft(
                max(0, min(moved.left(), self.width() - moved.width())))
            moved.moveTop(
                max(0, min(moved.top(), self.height() - moved.height())))
        else:
            clamped = self._clamp_rotated_selection(
                moved,
                self._selection_rotation,
            )
            if clamped is None:
                return QPoint()
            moved = clamped
        delta = moved.topLeft() - self._selection.topLeft()
        self._selection = moved
        if not delta.isNull():
            if self._annotations:
                offset = QPointF(delta)
                for annotation in self._annotations:
                    annotation.translate(offset)
        self._position_toolbar()
        self.update()
        return delta

    def _resize_selection(self, point: QPoint) -> None:
        if abs(self._selection_rotation) >= 0.0001:
            target = _resize_rotated_rect(
                self._selection_rectf(self._selection_before_drag),
                self._selection_rotation,
                self._resize_handle,
                QPointF(point),
                _MIN_SELECTION,
            )
            candidate = QRect(
                int(round(target.x())),
                int(round(target.y())),
                max(_MIN_SELECTION, int(round(target.width()))),
                max(_MIN_SELECTION, int(round(target.height()))),
            )
            clamped = self._clamp_rotated_selection(
                candidate,
                self._selection_rotation,
            )
            if clamped is not None:
                self._selection = clamped
                self._position_toolbar()
                self.update()
            return
        rect = QRect(self._selection_before_drag)
        left, top = rect.left(), rect.top()
        right, bottom = rect.right(), rect.bottom()
        handle = self._resize_handle
        if handle in (0, 6, 7):
            left = min(point.x(), right - _MIN_SELECTION)
        if handle in (2, 3, 4):
            right = max(point.x(), left + _MIN_SELECTION)
        if handle in (0, 1, 2):
            top = min(point.y(), bottom - _MIN_SELECTION)
        if handle in (4, 5, 6):
            bottom = max(point.y(), top + _MIN_SELECTION)
        new_rect = QRect(QPoint(left, top), QPoint(right, bottom))
        self._selection = new_rect.intersected(self.rect())
        self._position_toolbar()
        self.update()

    def _begin_selection(self, point: QPoint) -> None:
        previous_state = None
        if (
            self._annotations
            or self._undo_stack
            or self._redo_stack
            or self._selection.isValid()
        ):
            previous_state = (
                self._annotations,
                self._undo_stack,
                self._redo_stack,
                QRect(self._selection),
                float(self._selection_rotation),
                self._selected_annotation,
                self._number_next,
                self._active_annotation,
            )
        self._discarded_selection_state = previous_state
        self._sampling_color = False
        self._cancel_uia_lookup()
        self._hover_lookup_timer.stop()
        self._hover_pending_point = None
        self._base_hover_target = None
        self._hover_target = None
        self._operation = "selecting"
        self._start_point = QPointF(point)
        self._annotations = []
        self._undo_stack = []
        self._redo_stack = []
        self._active_annotation = None
        self._selected_annotation = None
        self._editing_text_original = None
        self._editing_text_index = None
        self._selection_move_started = False
        self._selection_resize_started = False
        self._annotations_before_selection_move = []
        self._selection_rotation = 0.0
        self._selection_rotation_before_drag = 0.0
        self._selection_rotation_start_angle = 0.0
        self._selection_rotation_changed = False
        self._annotation_resize_handle = None
        self._annotation_resize_original = None
        self._annotation_resize_bounds = QRectF()
        self._annotation_drag_original = None
        self._annotation_rotate_original = None
        self._annotation_drag_checkpointed = False
        self._number_next = 1
        self._selection = QRect(point, QSize(1, 1))
        self._toolbar.hide()
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.update()

    def _restore_discarded_selection(self) -> bool:
        state = self._discarded_selection_state
        self._discarded_selection_state = None
        if state is None:
            return False
        (
            annotations,
            undo_stack,
            redo_stack,
            selection,
            rotation,
            selected_annotation,
            number_next,
            active_annotation,
        ) = state
        self._annotations = annotations
        self._undo_stack = undo_stack
        self._redo_stack = redo_stack
        self._selection_rotation = rotation
        self._selected_annotation = selected_annotation
        self._number_next = number_next
        self._active_annotation = active_annotation
        self._set_selection(selection)
        self._sync_annotation_actions()
        return True

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if self._sampling_color:
            point = self._point(event)
            self._cursor_point = point
            if event.button() == Qt.MouseButton.RightButton:
                self._sampling_color = False
                self.setCursor(Qt.CursorShape.CrossCursor)
                self.update()
            elif event.button() == Qt.MouseButton.LeftButton:
                self._sample_color_at(point)
            event.accept()
            return
        if event.button() == Qt.MouseButton.MiddleButton:
            if self._text_editor is None:
                self._complete(CaptureIntent.PIN)
            event.accept()
            return
        if event.button() == Qt.MouseButton.RightButton:
            if self._annotations:
                index = self._annotation_index(self._selected_annotation)
                if index < 0:
                    index = len(self._annotations) - 1
                self._checkpoint()
                self._annotations.pop(index)
                self._selected_annotation = None
                self._sync_annotation_actions()
                self.update()
                return
            self._request_cancel(right_click=True)
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return
        if self._text_editor is not None:
            self._commit_text_editor(self._text_editor)
        point = self._point(event)
        self._cursor_point = point
        self._press_point = point
        self.setFocus(Qt.FocusReason.MouseFocusReason)

        if not self._selection.isValid():
            if self._hover_target is not None:
                self._set_selection(self._hover_target.rect)
                self._operation = "hover_accept"
            else:
                self._begin_selection(point)
            event.accept()
            return

        if (
            self._selected_annotation is not None
            and self._annotation_rotation_handle_at(point)
        ):
            annotation = self._selected_annotation
            center = annotation.rotation_bounds().center()
            self._annotation_drag_checkpointed = False
            self._annotation_rotate_original = copy.deepcopy(annotation)
            self._annotation_rotate_center = center
            self._annotation_rotate_start_angle = degrees(atan2(
                point.y() - center.y(),
                point.x() - center.x(),
            ))
            self._operation = "rotating_annotation"
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return

        if (
            self._selected_annotation is not None
            and self._selected_annotation.resizable_by_box
        ):
            annotation_handle = self._annotation_handle_at(point)
            if annotation_handle is not None:
                self._annotation_drag_checkpointed = False
                self._annotation_resize_handle = annotation_handle
                self._annotation_resize_original = copy.deepcopy(
                    self._selected_annotation)
                self._annotation_drag_original = copy.deepcopy(
                    self._selected_annotation)
                self._annotation_resize_bounds = (
                    self._selected_annotation.geometry_bounds())
                self._operation = "resizing_annotation"
                self.setCursor(
                    self._resize_cursor_for_handle(annotation_handle)
                )
                event.accept()
                return

        selection_rotation_handle = (
            self._selection_rotation_handle_rect()
        )
        if (
            selection_rotation_handle.isValid()
            and selection_rotation_handle.adjusted(
                -3, -3, 3, 3).contains(point)
        ):
            self._selection_before_drag = QRect(self._selection)
            center = self._selection_rectf().center()
            self._selection_rotation_before_drag = self._selection_rotation
            self._selection_rotation_start_angle = degrees(atan2(
                point.y() - center.y(),
                point.x() - center.x(),
            ))
            self._selection_rotation_changed = False
            self._operation = "rotating_selection"
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return

        handle = self._handle_at(point)
        if handle is not None:
            self._selection_before_drag = QRect(self._selection)
            self._selection_resize_started = False
            self._resize_handle = handle
            self._operation = "resizing_selection"
            self.setCursor(self._resize_cursor_for_handle(handle))
            event.accept()
            return

        pointf = QPointF(point)
        if (
            self._selection_contains(pointf)
            or self._selection_border_at(pointf)
        ):
            annotation = (
                self._annotation_outline_at(pointf)
                if self._selection_contains(pointf)
                else None
            )
            if annotation is not None:
                self._annotation_drag_checkpointed = False
                self._selected_annotation = annotation
                self._annotation_drag_original = copy.deepcopy(
                    annotation)
                self._dragged_annotation_points = [
                    QPointF(item) for item in annotation.points]
                display_start = _annotation_display_point(
                    annotation,
                    annotation.start,
                )
                display_end = _annotation_display_point(
                    annotation,
                    annotation.end,
                )
                if (
                    annotation.tool
                    in {AnnotationTool.LINE, AnnotationTool.ARROW}
                    and annotation.points
                    and hypot(
                        display_start.x() - point.x(),
                        display_start.y() - point.y(),
                    ) <= 10
                ):
                    self._operation = "moving_annotation_start"
                elif (
                    annotation.tool
                    in {AnnotationTool.LINE, AnnotationTool.ARROW}
                    and annotation.points
                    and hypot(
                        display_end.x() - point.x(),
                        display_end.y() - point.y(),
                    ) <= 10
                ):
                    self._operation = "moving_annotation_end"
                else:
                    self._operation = "moving_annotation"
                self._sync_annotation_actions()
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
                self.update()
            elif self._selection_border_at(pointf):
                self._selected_annotation = None
                self._selection_before_drag = QRect(self._selection)
                self._selection_move_started = False
                self._annotations_before_selection_move = [
                    copy.deepcopy(item)
                    for item in self._annotations
                ]
                self._operation = "moving_selection"
                self._sync_annotation_actions()
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
            else:
                self.setCursor(Qt.CursorShape.CrossCursor)
                self._begin_annotation(pointf)
            event.accept()
            return

        self._selected_annotation = None
        self._sync_annotation_actions()
        self._operation = "pending_selection"
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.update()
        event.accept()

    def _begin_annotation(self, point: QPointF) -> None:
        if not self._selection_contains(point):
            return
        if self._tool is None:
            return
        if self._text_editor is not None:
            self._commit_text_editor(self._text_editor)
        self._checkpoint()
        if self._tool is AnnotationTool.TEXT:
            self._active_annotation = Annotation(
                tool=self._tool,
                points=[point, point],
                color=self._text_color,
                background_color=self._text_background_color,
                width=self._width,
                font_size=self._font_size,
                bold=self._text_bold,
                italic=self._text_italic,
                shadow=self._text_shadow,
                outline=self._text_outline,
            )
            self._active_annotation.anchor_text_top_left(point)
            self._open_text_editor(annotation=self._active_annotation)
            return
        if self._tool is AnnotationTool.NUMBER:
            self._active_annotation = Annotation(
                tool=self._tool,
                points=[point, point],
                color=self._color,
                width=self._width,
                number=self._number_next,
            )
            self._number_next += 1
            self._annotations.append(self._active_annotation)
            self._redo_stack.clear()
            self._active_annotation = None
            self._sync_annotation_actions()
            self.update()
            return
        self._active_annotation = Annotation(
            tool=self._tool,
            points=[point, point],
            color=self._color,
            width=self._width,
            filled=self._filled,
            line_style=self._line_style,
            text="",
            uniform_arrow=self._uniform_arrow,
        )
        self._operation = "drawing_annotation"

    def _open_text_editor(
        self,
        point: QPoint | None = None,
        *,
        initial_text: str = "",
        original: Annotation | None = None,
        original_index: int | None = None,
        annotation: Annotation | None = None,
    ) -> None:
        if self._text_editor is not None:
            self._commit_text_editor(self._text_editor)
        active = annotation or original or self._active_annotation
        if active is None:
            origin = QPointF(point or QPoint())
            active = Annotation(
                tool=AnnotationTool.TEXT,
                points=[origin, origin],
                color=self._text_color,
                background_color=self._text_background_color,
                width=self._width,
                font_size=self._font_size,
                bold=self._text_bold,
                italic=self._text_italic,
                shadow=self._text_shadow,
                outline=self._text_outline,
            )
            active.anchor_text_top_left(origin)
        self._active_annotation = active
        self._editing_text_original = original
        self._editing_text_index = original_index
        editor = CaptureTextEdit(self)
        editor.setObjectName("CaptureTextEditor")
        editor.apply_annotation_style(active)
        editor.setPlaceholderText("输入文字；Ctrl+Enter 确认，Esc 取消")
        editor.setPlainText(initial_text or active.text)
        editor.commit_requested.connect(self._on_text_commit_requested)
        editor.cancel_requested.connect(self._on_text_cancel_requested)
        editor.textChanged.connect(
            lambda current=editor:
            self._on_text_editor_changed(current))
        self._text_editor = editor
        self._position_text_editor(editor)
        editor.show()
        editor.setFocus(Qt.FocusReason.MouseFocusReason)

    def _position_text_editor(
        self,
        editor: CaptureTextEdit | None = None,
    ) -> None:
        editor = editor or self._text_editor
        active = self._active_annotation
        if editor is None or active is None:
            return
        working_bounds = (
            self._selection_rectf().adjusted(
                2.0, 2.0, -2.0, -2.0)
            if self._selection.isValid()
            else QRectF(self.rect()).adjusted(
                4.0, 4.0, -4.0, -4.0)
        )
        if abs(self._selection_rotation) >= 0.0001:
            self._fit_annotation_in_selection(active)
        else:
            active.translate_text_within(working_bounds)
        bounds = active.text_bubble_rect()
        x = max(0, int(bounds.left()))
        y = max(0, int(bounds.top()))
        width = max(24, int(round(bounds.width())))
        height = max(20, int(round(bounds.height())))
        editor.setGeometry(x, y, width, height)

    def _on_text_editor_changed(
        self,
        editor: CaptureTextEdit,
    ) -> None:
        if editor is not self._text_editor:
            return
        active = self._active_annotation
        if active is None:
            return
        active.text = editor.toPlainText()
        active._path = None
        self._position_text_editor(editor)
        self.update()

    def _on_text_commit_requested(self) -> None:
        editor = self.sender()
        if isinstance(editor, CaptureTextEdit):
            self._commit_text_editor(editor)

    def _on_text_cancel_requested(self) -> None:
        editor = self.sender()
        if isinstance(editor, CaptureTextEdit):
            self._cancel_text_editor(editor)
        self._request_cancel(right_click=False)

    def _commit_text_editor(
        self,
        editor: CaptureTextEdit | None = None,
    ) -> bool:
        if editor is not None and editor is not self._text_editor:
            # A delayed focus-out from a previous editor must never submit
            # whatever editor happens to be open now.
            editor.deleteLater()
            return False
        editor = self._text_editor
        active = self._active_annotation
        original = self._editing_text_original
        original_index = self._editing_text_index
        self._text_editor = None
        self._active_annotation = None
        self._editing_text_original = None
        self._editing_text_index = None
        if editor is None:
            return False
        text = editor.toPlainText().strip()
        editor.deleteLater()
        if not text:
            self._rollback_text_edit()
        elif active is not None:
            active.text = text
            self._fit_annotation_in_selection(active)
            if original is not None and original_index is not None:
                index = max(0, min(original_index, len(self._annotations)))
                self._annotations.insert(index, active)
            else:
                self._annotations.append(active)
            self._selected_annotation = active
            self._redo_stack.clear()
        self._sync_annotation_actions()
        self.update()
        return True

    def _rollback_text_edit(self) -> None:
        if self._undo_stack:
            self._restore_state(self._undo_stack.pop())

    def _cancel_text_editor(
        self,
        editor: CaptureTextEdit | None = None,
    ) -> bool:
        if editor is not None and editor is not self._text_editor:
            editor.deleteLater()
            return False
        if self._text_editor is None:
            return False
        editor = self._text_editor
        self._text_editor = None
        self._active_annotation = None
        self._editing_text_original = None
        self._editing_text_index = None
        editor.deleteLater()
        self._rollback_text_edit()
        self._sync_annotation_actions()
        self.update()
        return True

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        old_cursor = QPoint(self._cursor_point)
        old_selection = QRect(self._selection)
        old_rotation = float(self._selection_rotation)
        old_hover = self._hover_target
        old_operation = self._operation
        point = self._point(event)
        self._cursor_point = point
        delta = point - self._press_point
        selection_point = self._clamp_point_to_selection(
            QPointF(point))
        if self._operation == "hover_accept" and (
            abs(delta.x()) > 3 or abs(delta.y()) > 3
        ):
            self._begin_selection(self._press_point)
        if self._operation == "pending_selection":
            if abs(delta.x()) > 3 or abs(delta.y()) > 3:
                self._begin_selection(self._press_point)
            else:
                self._update_regions(
                    self._magnifier_paint_rect(old_cursor),
                    self._magnifier_paint_rect(point),
                )
                event.accept()
                return
        if self._operation == "selecting":
            self._selection = _rect_from_points(
                self._start_point, QPointF(point)
            ).intersected(self.rect())
        elif self._operation == "rotating_selection":
            base_rect = self._selection_before_drag
            center = self._selection_rectf(base_rect).center()
            current_angle = degrees(atan2(
                point.y() - center.y(),
                point.x() - center.x(),
            ))
            target_angle = _snap_rotation(
                self._selection_rotation_before_drag
                + current_angle
                - self._selection_rotation_start_angle,
                event.modifiers(),
            )
            candidate = self._clamp_rotated_selection(
                base_rect,
                target_angle,
            )
            if candidate is not None and (
                candidate != self._selection
                or abs(
                    target_angle - self._selection_rotation
                ) >= 0.0001
            ):
                if not self._selection_rotation_changed:
                    self._checkpoint()
                self._selection_rotation_changed = True
                self._selection = candidate
                self._selection_rotation = target_angle
                self._position_toolbar()
                self.update()
        elif self._operation == "resizing_selection":
            if point != self._press_point and not self._selection_resize_started:
                self._checkpoint()
                self._selection_resize_started = True
            self._resize_selection(point)
        elif self._operation == "rotating_annotation":
            annotation = self._selected_annotation
            original = self._annotation_rotate_original
            if annotation is not None and original is not None:
                current_angle = degrees(atan2(
                    point.y() - self._annotation_rotate_center.y(),
                    point.x() - self._annotation_rotate_center.x(),
                ))
                target_rotation = _snap_rotation(
                    original.rotation
                    + current_angle
                    - self._annotation_rotate_start_angle,
                    event.modifiers(),
                )
                if (
                    abs(target_rotation - annotation.rotation) >= 0.01
                ):
                    original_inside = (
                        self._rotated_local_bounds_inside_selection(
                            original.rotation_bounds(),
                            original.rotation,
                        )
                    )
                    rotated_inside = (
                        self._rotated_local_bounds_inside_selection(
                            original.rotation_bounds(),
                            target_rotation,
                        )
                    )
                    if not original_inside or rotated_inside:
                        self._ensure_annotation_drag_checkpoint()
                        annotation.rotation = target_rotation
                        annotation._path = None
        elif self._operation == "resizing_annotation":
            if point != self._press_point:
                self._ensure_annotation_drag_checkpoint()
                self._resize_selected_annotation(point)
        elif self._operation == "moving_selection":
            moved = self._selection_before_drag.translated(delta)
            if abs(self._selection_rotation) >= 0.0001:
                clamped = self._clamp_rotated_selection(
                    moved,
                    self._selection_rotation,
                )
                moved = (
                    clamped
                    if clamped is not None
                    else QRect(self._selection)
                )
            else:
                x = max(
                    0,
                    min(moved.x(), self.width() - moved.width()),
                )
                y = max(
                    0,
                    min(moved.y(), self.height() - moved.height()),
                )
                moved.moveTo(x, y)
            if moved != self._selection:
                if not self._selection_move_started:
                    self._checkpoint()
                    self._selection_move_started = True
                self._move_selection_to(moved)
            self._position_toolbar()
        elif self._operation == "moving_annotation":
            annotation = self._selected_annotation
            if annotation is not None and (
                delta.x() != 0 or delta.y() != 0
            ):
                self._ensure_annotation_drag_checkpoint()
                annotation.points = [
                    original + QPointF(delta)
                    for original in self._dragged_annotation_points
                ]
                annotation._path = None
                self._fit_annotation_in_selection(annotation)
        elif self._operation == "moving_annotation_start":
            if (
                self._selected_annotation is not None
                and point != self._press_point
            ):
                self._ensure_annotation_drag_checkpoint()
                annotation = self._selected_annotation
                original = self._annotation_drag_original
                if original is not None:
                    if abs(original.rotation) >= 0.0001:
                        annotation.points = [
                            _annotation_display_point(
                                original,
                                original.start,
                            ),
                            _annotation_display_point(
                                original,
                                original.end,
                            ),
                        ]
                        annotation.rotation = 0.0
                    self._annotation_drag_original = None
                annotation.points[0] = selection_point
                annotation._path = None
        elif self._operation == "moving_annotation_end":
            if (
                self._selected_annotation is not None
                and point != self._press_point
            ):
                self._ensure_annotation_drag_checkpoint()
                annotation = self._selected_annotation
                original = self._annotation_drag_original
                if original is not None:
                    if abs(original.rotation) >= 0.0001:
                        annotation.points = [
                            _annotation_display_point(
                                original,
                                original.start,
                            ),
                            _annotation_display_point(
                                original,
                                original.end,
                            ),
                        ]
                        annotation.rotation = 0.0
                    self._annotation_drag_original = None
                annotation.points[-1] = selection_point
                annotation._path = None
        elif self._operation == "drawing_annotation":
            annotation = self._active_annotation
            if annotation is not None:
                if annotation.tool in {
                    AnnotationTool.PEN,
                    AnnotationTool.MARKER,
                }:
                    if (
                        not annotation.points
                        or hypot(
                            annotation.points[-1].x() - selection_point.x(),
                            annotation.points[-1].y() - selection_point.y(),
                        ) >= 1.5
                    ):
                        annotation.add_point(selection_point)
                else:
                    annotation.end = selection_point
        else:
            self._refresh_hover()
        selection_operations = {
            "pending_selection",
            "selecting",
            "rotating_selection",
            "resizing_selection",
            "moving_selection",
        }
        annotation_operations = {
            "rotating_annotation",
            "resizing_annotation",
            "moving_annotation",
            "moving_annotation_start",
            "moving_annotation_end",
            "drawing_annotation",
        }
        regions = [
            self._magnifier_paint_rect(old_cursor),
            self._magnifier_paint_rect(point),
        ]
        if (
            self._operation in selection_operations
            or old_operation in selection_operations
        ):
            regions.append(self._selection_chrome_rect(old_selection, old_rotation))
            regions.append(self._selection_chrome_rect())
        elif (
            self._operation in annotation_operations
            or old_operation in annotation_operations
        ):
            regions.append(self._selection_chrome_rect())
        elif old_hover != self._hover_target:
            regions.append(self._hover_target_paint_rect(old_hover))
            regions.append(self._hover_target_paint_rect(self._hover_target))
        self._update_regions(*regions)
        event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        point = self._point(event)
        self._cursor_point = point
        was_pending_selection = self._operation == "pending_selection"
        restored_invalid_selection = False
        if self._operation == "pending_selection":
            self._position_toolbar()
            self._toolbar.show()
        elif self._operation == "selecting":
            rect = _rect_from_points(
                self._start_point, QPointF(point)
            ).intersected(self.rect())
            if rect.width() < 3 or rect.height() < 3:
                restored_invalid_selection = True
                if not self._restore_discarded_selection():
                    if self._hover_target is not None:
                        rect = self._hover_target.rect
                    else:
                        rect = QRect()
                    self._discarded_selection_state = None
                    self._set_selection(rect)
            else:
                self._discarded_selection_state = None
                self._set_selection(rect)
        elif self._operation == "hover_accept":
            self._position_toolbar()
            self._toolbar.show()
        elif self._operation == "drawing_annotation":
            annotation = self._active_annotation
            if annotation is not None:
                if annotation.tool in {
                    AnnotationTool.PEN,
                    AnnotationTool.MARKER,
                }:
                    valid = len(annotation.points) >= 2
                else:
                    valid = (
                        abs(annotation.end.x() - annotation.start.x()) >= 3
                        or abs(annotation.end.y() - annotation.start.y()) >= 3
                    )
                if valid:
                    self._annotations.append(annotation)
                    self._selected_annotation = annotation
                    self._redo_stack.clear()
                else:
                    self._undo_stack.pop()
            self._active_annotation = None
            self._sync_annotation_actions()
        elif self._operation == "moving_annotation_end":
            self._redo_stack.clear()
        self._operation = ""
        self._discarded_selection_state = None
        self._annotation_resize_handle = None
        self._annotation_resize_original = None
        self._annotation_rotate_original = None
        self._annotation_drag_original = None
        self._annotation_drag_checkpointed = False
        self._selection_rotation_changed = False
        self._selection_resize_started = False
        self._update_hover_cursor(point)
        self.update()
        if (
            self._quick_intent is not None
            and self._selection.isValid()
            and not was_pending_selection
            and not restored_invalid_selection
        ):
            QTimer.singleShot(
                0, lambda: self._complete(self._quick_intent))
        event.accept()

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        if self._text_editor is not None:
            self._commit_text_editor(self._text_editor)
        point = QPointF(self._point(event))
        annotation = self._annotation_at(point)
        if (
            annotation is not None
            and annotation.tool is AnnotationTool.TEXT
            and self._selection_contains(point)
        ):
            self._checkpoint()
            original_index = self._annotation_index(annotation)
            self._active_annotation = annotation
            self._annotations.pop(original_index)
            self._open_text_editor(
                point.toPoint(),
                initial_text=annotation.text,
                original=annotation,
                original_index=original_index,
            )
            if self._text_editor is not None:
                self._text_editor.selectAll()
            self._selected_annotation = None
            self.update()
            return
        if annotation is not None:
            return
        if self._auto_copy_on_double_click and self._selection_contains(point):
            self._complete(CaptureIntent.COPY)

    def _checkpoint(self) -> None:
        self._undo_stack.append(self._snapshot_state())
        if len(self._undo_stack) > 100:
            self._undo_stack.pop(0)
        self._redo_stack.clear()

    def _ensure_annotation_drag_checkpoint(self) -> None:
        if not self._annotation_drag_checkpointed:
            self._checkpoint()
            self._annotation_drag_checkpointed = True

    def _activate_tool(
        self,
        tool: AnnotationTool,
        *,
        remember: bool,
    ) -> None:
        if self._text_editor is not None:
            self._commit_text_editor(self._text_editor)
        tool = normalize_annotation_tool(tool)
        self._sampling_color = False
        self._tool = tool
        self._selected_annotation = None
        self._sync_annotation_actions()
        self._toolbar.set_tool(tool)
        self._position_toolbar()
        self.setCursor(Qt.CursorShape.CrossCursor)
        if remember and self._remember_tools:
            self.tool_remembered.emit(tool.value)
        self.update()

    def _on_tool_changed(self, value: str) -> None:
        self._activate_tool(normalize_annotation_tool(value), remember=True)

    def _on_color_changed(self, color: str) -> None:
        self._color = color
        annotation = self._selected_annotation
        if (
            annotation is not None
            and annotation.tool is not AnnotationTool.TEXT
        ):
            self._checkpoint()
            annotation.color = color
            self.update()

    def _on_text_color_changed(self, color: str) -> None:
        self._text_color = color
        self._toolbar.set_default_text_colors(
            self._text_color,
            self._text_background_color,
        )
        annotation = self._selected_annotation
        if annotation is not None and annotation.tool is AnnotationTool.TEXT:
            self._checkpoint()
            annotation.color = color
            self.update()
        active = self._active_annotation
        editor = self._text_editor
        if (
            active is not None
            and editor is not None
            and active.tool is AnnotationTool.TEXT
        ):
            active.color = color
            editor.apply_annotation_style(active)
            self._position_text_editor(editor)
            self.update()

    def _on_text_background_changed(self, color: str) -> None:
        self._text_background_color = color
        self._toolbar.set_default_text_colors(
            self._text_color,
            self._text_background_color,
        )
        annotation = self._selected_annotation
        if annotation is not None and annotation.tool is AnnotationTool.TEXT:
            self._checkpoint()
            annotation.background_color = color
            self._fit_annotation_in_selection(annotation)
            self.update()
        active = self._active_annotation
        editor = self._text_editor
        if (
            active is not None
            and editor is not None
            and active.tool is AnnotationTool.TEXT
        ):
            active.background_color = color
            editor.apply_annotation_style(active)
            self._position_text_editor(editor)
            self.update()

    def _on_width_changed(self, width: int) -> None:
        self._width = width
        annotation = self._selected_annotation
        if annotation is not None:
            self._checkpoint()
            annotation.width = width
            self.update()

    def _on_font_changed(self, size: int) -> None:
        self._font_size = size
        annotation = self._selected_annotation
        if annotation is not None and annotation.tool is AnnotationTool.TEXT:
            self._checkpoint()
            annotation.font_size = size
            self._fit_annotation_in_selection(annotation)
            self.update()
        active = self._active_annotation
        editor = self._text_editor
        if (
            active is not None
            and editor is not None
            and active.tool is AnnotationTool.TEXT
        ):
            active.font_size = size
            editor.apply_annotation_style(active)
            self._position_text_editor(editor)
            self.update()

    def _on_fill_changed(self, checked: bool) -> None:
        self._filled = checked
        annotation = self._selected_annotation
        if annotation is not None:
            self._checkpoint()
            annotation.filled = checked
            self.update()

    def _on_line_style_changed(self, style: str) -> None:
        self._line_style = style
        annotation = self._selected_annotation
        if annotation is not None:
            self._checkpoint()
            annotation.line_style = style
            self.update()

    def _sync_annotation_actions(self) -> None:
        self._toolbar.set_annotation_selected(
            self._selected_annotation,
            has_undo=bool(self._undo_stack),
            has_redo=bool(self._redo_stack),
        )
        self._position_toolbar()

    def _on_annotation_action(self, action: str) -> None:
        if action == "undo":
            if not self._undo_stack:
                return
            self._redo_stack.append(self._snapshot_state())
            self._restore_state(self._undo_stack.pop())
        elif action == "redo":
            if not self._redo_stack:
                return
            self._undo_stack.append(self._snapshot_state())
            self._restore_state(self._redo_stack.pop())
        self._sync_annotation_actions()
        self.update()

    def _delete_selected_annotation(self) -> bool:
        annotation = self._selected_annotation
        if annotation is None:
            return False
        self._checkpoint()
        index = self._annotation_index(annotation)
        if index < 0:
            self._undo_stack.pop()
            return False
        self._annotations.pop(index)
        self._selected_annotation = None
        self._sync_annotation_actions()
        self.update()
        return True

    def _on_image_action(self, action: str) -> None:
        if action == "cancel":
            self.cancel()
            return
        if action == "complete":
            self._complete(CaptureIntent.COPY)
            return
        if action == "rotate":
            self.rotate_selection_by(90.0)
            return
        intent = _EDITOR_INTENT_ACTIONS.get(action)
        if intent is not None:
            self._complete(intent)

    def _editor_action_for_event(self, event: QKeyEvent) -> str | None:
        try:
            sequence = QKeySequence(
                event.keyCombination(),
            ).toString(QKeySequence.SequenceFormat.PortableText)
            if not sequence:
                return None
            key = normalize_shortcut(sequence, editor=True)
        except (HotkeyParseError, TypeError, ValueError):
            return None
        return self._editor_shortcuts.get(key)

    def _handle_editor_action(self, action: str | None) -> bool:
        if action is None:
            return False
        intent = _EDITOR_INTENT_ACTIONS.get(action)
        if intent is not None:
            if (
                intent in {CaptureIntent.OCR, CaptureIntent.OCR_COPY}
                and not self._ocr_enabled
            ):
                return False
            if not self._selection.isValid():
                return False
            self._complete(intent)
            return True
        if action in {"undo", "redo"}:
            self._on_annotation_action(action)
            return True
        if action in {"all", "monitor"}:
            self._select_current_monitor()
            return True
        if action == "size":
            if not self._selection.isValid():
                return False
            self.open_size_editor()
            return True
        tool = _EDITOR_TOOL_ACTIONS.get(action)
        if tool is not None:
            if not self._selection.isValid():
                return False
            self._activate_tool(tool, remember=True)
            return True
        if action == "color":
            if not self._selection.isValid():
                return False
            self._toggle_color_sampling()
            return True
        return False

    def _toggle_color_sampling(self) -> bool:
        if not self._selection.isValid():
            return False
        self._sampling_color = not self._sampling_color
        self._cancel_uia_lookup()
        self._base_hover_target = None
        self._hover_target = None
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.update()
        return self._sampling_color

    def _sample_color_at(self, point: QPoint) -> bool:
        if (
            not self._selection.isValid()
            or not self._selection_contains(QPointF(point))
        ):
            return False
        sampled = self._frame.color_at_local(point)
        if sampled is None:
            sampled = self._image.pixelColor(point)
        color = sampled.name().upper()
        annotation = self._selected_annotation
        text_target = (
            annotation is not None
            and annotation.tool is AnnotationTool.TEXT
        ) or (
            annotation is None
            and self._tool is AnnotationTool.TEXT
        )
        if text_target:
            self._text_background_color = color
            self._toolbar._set_text_background_button(color)
            self._toolbar.set_default_text_colors(
                self._text_color,
                self._text_background_color,
            )
            if annotation is not None and annotation.background_color != color:
                self._checkpoint()
                annotation.background_color = color
                self._sync_annotation_actions()
            self._sampling_color = False
            self.setCursor(Qt.CursorShape.CrossCursor)
            self.update()
            return True
        self._color = color
        self._toolbar._set_color_button(color)
        if annotation is not None and annotation.color != color:
            self._checkpoint()
            annotation.color = color
            self._sync_annotation_actions()
        self._sampling_color = False
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.update()
        return True

    def _select_current_monitor(self) -> bool:
        global_cursor = self.mapToGlobal(self._cursor_point)
        selection: QRect | None = None
        for monitor in self._monitors:
            if monitor.logical_geometry.contains(global_cursor):
                selection = QRect(
                    monitor.logical_geometry,
                ).translated(
                    -self._frame.geometry.topLeft(),
                ).intersected(self.rect())
                break
        if selection is None or selection.isEmpty():
            selection = QRect(self.rect())
        if (
            selection == self._selection
            and abs(self._selection_rotation) < 0.0001
        ):
            return False
        self._checkpoint()
        self._cancel_uia_lookup()
        self._base_hover_target = None
        self._hover_target = None
        self._selection_rotation = 0.0
        self._set_selection(selection)
        self._toolbar.set_tool(self._tool)
        self._position_toolbar()
        return True

    def open_size_editor(self) -> bool:
        if not self._selection.isValid():
            return False
        self._cancel_uia_lookup()
        dialog = CaptureSizeDialog(
            self._selection.width(),
            self._selection.height(),
            self.width(),
            self.height(),
            self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return False
        size = dialog.selected_size()
        return self._apply_selection_size(size.width(), size.height())

    def _apply_selection_size(self, width: int, height: int) -> bool:
        if not self._selection.isValid():
            return False
        width = max(
            _MIN_SELECTION,
            min(int(width), self.width()),
        )
        height = max(
            _MIN_SELECTION,
            min(int(height), self.height()),
        )
        x = max(
            0,
            min(self._selection.x(), self.width() - width),
        )
        y = max(
            0,
            min(self._selection.y(), self.height() - height),
        )
        target = QRect(x, y, width, height)
        rotation = self._selection_rotation
        if abs(rotation) >= 0.0001:
            clamped = self._clamp_rotated_selection(target, rotation)
            if clamped is not None:
                target = clamped
            else:
                rotation = 0.0
        if (
            target == self._selection
            and abs(rotation - self._selection_rotation) < 0.0001
        ):
            return False
        self._checkpoint()
        self._selection_rotation = rotation
        self._set_selection(target)
        self._toolbar.set_tool(self._tool)
        self._position_toolbar()
        return True

    def _complete(self, intent: CaptureIntent) -> None:
        if self._completed:
            return
        if (
            intent in {CaptureIntent.OCR, CaptureIntent.OCR_COPY}
            and not self._ocr_enabled
        ):
            return
        selection = self._selection.intersected(self.rect())
        if (
            selection.width() < _MIN_SELECTION
            or selection.height() < _MIN_SELECTION
        ):
            return
        if self._text_editor is not None:
            self._commit_text_editor()
        self._sampling_color = False
        self._shutdown_uia()
        rotation = self._selection_rotation
        rotated_export = (
            abs(rotation) >= 0.0001
            and intent not in {
                CaptureIntent.LONG,
                CaptureIntent.RECORD,
                CaptureIntent.RECORD_GIF,
            }
        )
        export_bounds = (
            self._selection_polygon(
                selection,
                rotation,
            ).boundingRect().toAlignedRect().intersected(self.rect())
            if rotated_export
            else selection
        )
        if rotated_export:
            raw_source, scale_x, scale_y = (
                self._frame.capture_native_selection(export_bounds)
            )
            output_width = max(
                1, int(round(selection.width() * scale_x)))
            output_height = max(
                1, int(round(selection.height() * scale_y)))
            selection_center = self._selection_rectf(
                selection).center()
            raw_center = QPointF(
                (selection_center.x() - export_bounds.x()) * scale_x,
                (selection_center.y() - export_bounds.y()) * scale_y,
            )
            output_center = QPointF(
                output_width / 2.0,
                output_height / 2.0,
            )

            def rotate_canvas(raw_image: QImage) -> QImage:
                output = QImage(
                    output_width,
                    output_height,
                    QImage.Format.Format_ARGB32_Premultiplied,
                )
                output.fill(0)
                painter = QPainter(output)
                painter.setRenderHint(
                    QPainter.RenderHint.Antialiasing,
                    True,
                )
                painter.setRenderHint(
                    QPainter.RenderHint.SmoothPixmapTransform,
                    True,
                )
                painter.translate(
                    output_center.x(),
                    output_center.y(),
                )
                painter.rotate(-rotation)
                painter.translate(
                    -raw_center.x(),
                    -raw_center.y(),
                )
                painter.drawImage(0, 0, raw_image)
                painter.end()
                return output

            scaled_annotations = [
                annotation.scaled_to_canvas(
                    QPointF(export_bounds.topLeft()),
                    scale_x,
                    scale_y,
                )
                for annotation in self._annotations
            ]
            raw_annotated = compose_selection(
                raw_source,
                QRect(0, 0, raw_source.width(), raw_source.height()),
                scaled_annotations,
            )
            source = rotate_canvas(raw_source)
            image = rotate_canvas(raw_annotated)
        else:
            source, scale_x, scale_y = (
                self._frame.capture_native_selection(selection)
            )
            scaled_annotations = [
                annotation.scaled_to_canvas(
                    QPointF(selection.topLeft()),
                    scale_x,
                    scale_y,
                )
                for annotation in self._annotations
            ]
            output_rect = QRect(0, 0, source.width(), source.height())
            image = compose_selection(
                source,
                output_rect,
                scaled_annotations,
            )
        if scale_x != 1.0 or scale_y != 1.0:
            image.setDevicePixelRatio(max(scale_x, scale_y))
        global_rect = export_bounds.translated(
            self._frame.geometry.topLeft())
        result = CaptureResult(
            image=image,
            intent=intent,
            bounds=global_rect,
            source_image=source,
            application_name=self._application_name,
        )
        self._completed = True
        self.hide()
        self.completed.emit(result)

    def cancel(self) -> None:
        if self._completed:
            return
        self._completed = True
        if self._text_editor is not None:
            self._cancel_text_editor(self._text_editor)
        self._sampling_color = False
        self._shutdown_uia()
        self.hide()
        self.canceled.emit()

    def _cancel_needs_confirmation(self, *, right_click: bool) -> bool:
        # Esc always exits immediately. The setting controls right-click only;
        # legacy "esc"/"both" values are normalized in __init__ for old configs.
        return bool(right_click and self._exit_ask_mode == "right")

    def _request_cancel(self, *, right_click: bool) -> None:
        if self._cancel_needs_confirmation(right_click=right_click):
            answer = QMessageBox.question(
                self,
                "退出截图",
                "确定要放弃当前截图吗？",
                (
                    QMessageBox.StandardButton.Yes
                    | QMessageBox.StandardButton.No
                ),
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        self.cancel()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        modifiers = event.modifiers()
        if key == Qt.Key.Key_Escape:
            if self._text_editor is not None:
                self._cancel_text_editor()
            self._operation = ""
            self._active_annotation = None
            self._request_cancel(right_click=False)
            event.accept()
            return
        if self._text_editor is not None:
            super().keyPressEvent(event)
            return
        input_method = QGuiApplication.inputMethod()
        if input_method is not None and input_method.isVisible():
            super().keyPressEvent(event)
            return
        if (
            key in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
            and modifiers == Qt.KeyboardModifier.NoModifier
            and not self._sampling_color
            and self._selection.isValid()
        ):
            self._complete(CaptureIntent.COPY)
            event.accept()
            return
        if key == Qt.Key.Key_Delete and self._delete_selected_annotation():
            return
        action = self._editor_action_for_event(event)
        if self._handle_editor_action(action):
            event.accept()
            return
        blocked_modifiers = (
            Qt.KeyboardModifier.ControlModifier
            | Qt.KeyboardModifier.AltModifier
            | Qt.KeyboardModifier.MetaModifier
        )
        if (
            key in _NUDGE_KEYS
            and self._selection.isValid()
            and not modifiers & blocked_modifiers
        ):
            step = 10 if modifiers & Qt.KeyboardModifier.ShiftModifier else 1
            dx, dy = _NUDGE_KEYS[key]
            dx *= step
            dy *= step
            moved = self._selection.translated(dx, dy)
            if abs(self._selection_rotation) >= 0.0001:
                clamped = self._clamp_rotated_selection(
                    moved,
                    self._selection_rotation,
                )
                if clamped is None:
                    return
                moved = clamped
            else:
                moved.moveLeft(
                    max(0, min(
                        moved.left(),
                        self.width() - moved.width(),
                    )))
                moved.moveTop(
                    max(0, min(
                        moved.top(),
                        self.height() - moved.height(),
                    )))
            if moved != self._selection:
                self._checkpoint()
                self._move_selection_to(moved)
            return
        super().keyPressEvent(event)

    def paintEvent(self, event) -> None:
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if not self._frame.paint_desktop(painter):
            painter.drawImage(self.rect(), self._image)

        if self._selection.isValid():
            selection_polygon = self._selection_polygon()
            selection_clip = QPainterPath()
            selection_clip.addPolygon(selection_polygon)
            selection_clip.closeSubpath()
            shade = QPainterPath()
            shade.setFillRule(Qt.FillRule.OddEvenFill)
            shade.addRect(QRectF(self.rect()))
            shade.addPath(selection_clip)
            painter.fillPath(shade, QColor(0, 0, 0, 118))
            paint_annotations(
                painter,
                self._annotations,
                self._image,
                self._selection,
                selection_clip,
            )
            if self._active_annotation is not None:
                painter.save()
                painter.setClipPath(selection_clip)
                self._active_annotation.paint(
                    painter,
                    self._image,
                    QRectF(self._selection),
                    selection_clip,
                )
                painter.restore()
            border = QPen(QColor("#2B9AF3"), 1)
            painter.setPen(border)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPolygon(selection_polygon)
            painter.setPen(QPen(QColor(255, 255, 255, 210), 1))
            painter.setBrush(QColor("#2B9AF3"))
            for handle in self._handle_rects():
                painter.drawRect(handle)
            self._paint_selection_rotation_handle(painter)
            self._paint_selected_annotation(painter)
            self._paint_size_badge(painter)
        else:
            painter.fillRect(self.rect(), QColor(4, 10, 20, 76))
            target = self._hover_target
            if target is not None and target.rect.isValid():
                painter.setBrush(QColor(43, 154, 243, 28))
                painter.setPen(QPen(QColor("#2B9AF3"), 2))
                painter.drawRect(target.rect)
                self._paint_target_label(painter, target)

        if self.underMouse() or self._operation or self._sampling_color:
            self._paint_magnifier(painter)
        painter.end()

    def _paint_selected_annotation(self, painter: QPainter) -> None:
        annotation = self._selected_annotation
        if annotation is None:
            return
        rotation_bounds = annotation.rotation_bounds()
        center = rotation_bounds.center()
        painter.save()
        painter.translate(center.x(), center.y())
        painter.rotate(annotation.rotation)
        painter.translate(-center.x(), -center.y())
        bounds = annotation.geometry_bounds().adjusted(-4, -4, 4, 4)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor("#93C5FD"), 1, Qt.PenStyle.DashLine))
        painter.drawRect(bounds)
        if annotation.tool in {AnnotationTool.LINE, AnnotationTool.ARROW}:
            painter.setBrush(QColor("#FFFFFF"))
            painter.setPen(QPen(QColor("#2563EB"), 1))
            for point in (annotation.start, annotation.end):
                painter.drawEllipse(point, 4.0, 4.0)
        painter.restore()
        if annotation.resizable_by_box:
            painter.setPen(QPen(QColor("#2563EB"), 1))
            painter.setBrush(QColor("#FFFFFF"))
            for rect in self._annotation_handle_rects(annotation):
                painter.drawRect(QRectF(rect))
        rotation_handle = self._annotation_rotation_handle_point(annotation)
        if rotation_handle is not None:
            anchor = _rotate_point_about(
                QPointF(center.x(), rotation_bounds.top()),
                center,
                annotation.rotation,
            )
            painter.setPen(QPen(QColor("#2B9AF3"), 1.2))
            painter.drawLine(anchor, rotation_handle)
            painter.setBrush(QColor("#FFFFFF"))
            painter.setPen(QPen(QColor("#2563EB"), 1.4))
            painter.drawEllipse(rotation_handle, 5.0, 5.0)
            painter.drawArc(
                QRectF(
                    rotation_handle.x() - 2.8,
                    rotation_handle.y() - 2.8,
                    5.6,
                    5.6,
                ),
                35 * 16,
                250 * 16,
            )

    def _paint_selection_rotation_handle(self, painter: QPainter) -> None:
        handle = self._selection_rotation_handle_point()
        if handle is None:
            return
        rect = self._selection_rectf()
        center = rect.center()
        top = _rotate_point_about(
            QPointF(center.x(), rect.top()),
            center,
            self._selection_rotation,
        )
        bottom = _rotate_point_about(
            QPointF(center.x(), rect.bottom()),
            center,
            self._selection_rotation,
        )
        anchor = (
            top
            if hypot(handle.x() - top.x(), handle.y() - top.y())
            <= hypot(
                handle.x() - bottom.x(),
                handle.y() - bottom.y(),
            )
            else bottom
        )
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor("#2B9AF3"), 1.2))
        painter.drawLine(anchor, handle)
        painter.setBrush(QColor("#FFFFFF"))
        painter.setPen(QPen(QColor("#2563EB"), 1.4))
        painter.drawEllipse(handle, 5.0, 5.0)
        painter.drawArc(
            QRectF(handle.x() - 2.8, handle.y() - 2.8, 5.6, 5.6),
            35 * 16,
            250 * 16,
        )

    def _paint_size_badge(self, painter: QPainter) -> None:
        rect = self._selection_bounds()
        text = f"{self._selection.width()} × {self._selection.height()}"
        font = QFont("Segoe UI", 9)
        painter.setFont(font)
        metrics = QFontMetrics(font)
        width = metrics.horizontalAdvance(text) + 14
        badge = QRectF(
            rect.left(),
            max(2, rect.top() - 25),
            width,
            21,
        )
        background = QColor(COLOR_SURFACE_SUBTLE)
        background.setAlpha(245)
        painter.setPen(QPen(QColor(COLOR_BORDER), 1))
        painter.setBrush(background)
        painter.drawRoundedRect(badge, 4, 4)
        painter.setPen(QColor(COLOR_TEXT))
        painter.drawText(
            badge.adjusted(7, 0, -5, 0),
            Qt.AlignmentFlag.AlignVCenter,
            text,
        )

    def _paint_target_label(
        self,
        painter: QPainter,
        target: SnapTarget,
    ) -> None:
        if not target.title:
            return
        text = target.title[:60]
        font = QFont("Microsoft YaHei UI", 9)
        painter.setFont(font)
        metrics = QFontMetrics(font)
        rect = QRect(
            target.rect.left(),
            max(4, target.rect.top() - 25),
            metrics.horizontalAdvance(text) + 16,
            22,
        )
        background = QColor(COLOR_SURFACE_SUBTLE)
        background.setAlpha(245)
        painter.setPen(QPen(QColor(COLOR_BORDER), 1))
        painter.setBrush(background)
        painter.drawRoundedRect(rect, 4, 4)
        painter.setPen(QColor(COLOR_TEXT))
        painter.drawText(
            rect.adjusted(8, 0, -8, 0),
            Qt.AlignmentFlag.AlignVCenter,
            text,
        )

    def _paint_magnifier(self, painter: QPainter) -> None:
        point = self._cursor_point
        if not self.rect().contains(point):
            return
        size = _MAGNIFIER_SIZE
        sample = _magnifier_sample_count(self._magnifier_zoom, size)
        source_image, source, ratio = self._frame.magnifier_source(
            point,
            sample,
        )
        target = self._magnifier_target_rect(point)
        if target.isNull():
            return
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
        painter.setPen(QPen(QColor(COLOR_SURFACE), 2))
        painter.setBrush(QColor(COLOR_SURFACE_SUBTLE))
        painter.drawRoundedRect(target.adjusted(-2, -2, 2, 2), 6, 6)
        if (
            source_image is not None
            and not source_image.isNull()
            and source.isValid()
        ):
            painter.save()
            painter.setClipRect(target)
            painter.drawImage(target, source_image, source)
            painter.restore()
        center = QRectF(target).center()
        cell = size / max(1, source.width())
        highlight = max(1.0, cell * ratio)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(COLOR_PRIMARY), 1))
        painter.drawRect(
            QRectF(
                center.x() - highlight / 2.0,
                center.y() - highlight / 2.0,
                highlight,
                highlight,
            )
        )
        color = self._frame.color_at_local(point)
        if color is None:
            color = self._image.pixelColor(point)
        info = QRect(target.x(), target.y() + size + 5, size, 30)
        background = QColor(COLOR_SURFACE)
        background.setAlpha(245)
        painter.setPen(QPen(QColor(COLOR_BORDER), 1))
        painter.setBrush(background)
        painter.drawRoundedRect(info, 4, 4)
        painter.setPen(QColor(COLOR_TEXT))
        font = QFont("Segoe UI", 8)
        painter.setFont(font)
        painter.drawText(
            info.adjusted(6, 0, -4, 0),
            Qt.AlignmentFlag.AlignVCenter,
            f"{point.x()},{point.y()}  {color.name().upper()}",
        )

    def closeEvent(self, event) -> None:
        if not self._completed:
            self.cancel()
        super().closeEvent(event)

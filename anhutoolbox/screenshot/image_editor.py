"""Reusable annotation editor for an existing screenshot or pinned image."""

from __future__ import annotations

from math import atan2, cos, degrees, hypot, sin
from collections.abc import Mapping

from PySide6.QtCore import QPointF, QRect, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QImage,
    QKeyEvent,
    QKeySequence,
    QMouseEvent,
    QPainter,
    QPen,
)
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .annotation import (
    DEFAULT_COLORS,
    Annotation,
    paint_annotations,
)
from .models import (
    DEFAULT_ANNOTATION_TOOL,
    AnnotationTool,
    normalize_annotation_tool,
)
from .overlay import CaptureTextEdit, CaptureToolbar
from .hotkeys import HotkeyParseError
from .shortcut_config import EDITOR_SHORTCUTS, normalize_shortcut


_BOX_TOOLS = {
    AnnotationTool.RECTANGLE,
    AnnotationTool.ELLIPSE,
    AnnotationTool.STAR,
    AnnotationTool.MOSAIC,
    AnnotationTool.SPOTLIGHT,
    AnnotationTool.LENS,
}
_STROKE_TOOLS = {
    AnnotationTool.PEN,
    AnnotationTool.MARKER,
}
_HANDLE_SIZE = 8
_HANDLE_HIT_RADIUS = 9.0
_ROTATION_HANDLE_DISTANCE = 18.0
_MIN_RESIZE_SIZE = 6.0
_RESIZE_HANDLE_CURSORS = (
    Qt.CursorShape.SizeFDiagCursor,
    Qt.CursorShape.SizeBDiagCursor,
    Qt.CursorShape.SizeFDiagCursor,
    Qt.CursorShape.SizeBDiagCursor,
    Qt.CursorShape.SizeVerCursor,
    Qt.CursorShape.SizeHorCursor,
    Qt.CursorShape.SizeVerCursor,
    Qt.CursorShape.SizeHorCursor,
)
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


def _compile_editor_shortcuts(
    overrides: Mapping[str, str] | None,
) -> dict[tuple[int, int], str]:
    sequences = {spec.action: spec.default for spec in EDITOR_SHORTCUTS}
    if overrides is not None:
        for action, sequence in overrides.items():
            if action in sequences:
                sequences[action] = str(sequence or "")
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


def _copy_annotation(annotation: Annotation) -> Annotation:
    return Annotation(
        tool=annotation.tool,
        points=[QPointF(point) for point in annotation.points],
        color=annotation.color,
        background_color=annotation.background_color,
        width=annotation.width,
        filled=annotation.filled,
        line_style=annotation.line_style,
        text=annotation.text,
        font_size=annotation.font_size,
        number=annotation.number,
        shadow=annotation.shadow,
        outline=annotation.outline,
        rotation=annotation.rotation,
        uniform_arrow=annotation.uniform_arrow,
        bold=annotation.bold,
        italic=annotation.italic,
    )


def _rotate_point_about(
    point: QPointF,
    center: QPointF,
    angle_degrees: float,
) -> QPointF:
    """Rotate a point using screen coordinates, where positive is clockwise."""

    angle = angle_degrees * 3.141592653589793 / 180.0
    cos_angle = cos(angle)
    sin_angle = sin(angle)
    dx = point.x() - center.x()
    dy = point.y() - center.y()
    return QPointF(
        center.x() + dx * cos_angle - dy * sin_angle,
        center.y() + dx * sin_angle + dy * cos_angle,
    )


def _normalize_angle(value: float) -> float:
    return ((value + 180.0) % 360.0) - 180.0


class ImageAnnotationCanvas(QWidget):
    """Image canvas for drawing, selecting, moving and editing annotations."""

    state_changed = Signal()
    cancel_requested = Signal()
    tool_requested = Signal(object)

    def __init__(
        self,
        image: QImage,
        *,
        color: str = DEFAULT_COLORS[0],
        width: int = 4,
        text_bold: bool = True,
        text_italic: bool = False,
        text_shadow: bool = True,
        text_outline: bool = False,
        editor_shortcuts: Mapping[str, str] | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._image = QImage(image)
        self._image.setDevicePixelRatio(1.0)
        self._annotations: list[Annotation] = []
        self._undo_stack: list[tuple[list[Annotation], int | None]] = []
        self._redo_stack: list[tuple[list[Annotation], int | None]] = []
        self._selected_index: int | None = None
        self._tool = DEFAULT_ANNOTATION_TOOL
        self._color = color
        self._text_color = "#FFFFFF"
        self._text_background_color = color
        self._width = max(1, min(40, int(width)))
        self._font_size = 24
        self._text_bold = bool(text_bold)
        self._text_italic = bool(text_italic)
        self._text_shadow = bool(text_shadow)
        self._text_outline = bool(text_outline)
        self._shortcuts = _compile_editor_shortcuts(editor_shortcuts)
        self._filled = False
        self._line_style = "solid"
        self._active: Annotation | None = None
        self._drag_index: int | None = None
        self._drag_mode: str | None = None
        self._drag_last: QPointF | None = None
        self._drag_changed = False
        self._drag_bounds = QRectF()
        self._drag_fixed = QPointF()
        self._drag_original: Annotation | None = None
        self._drag_center = QPointF()
        self._drag_handle = -1
        self._drag_start_angle = 0.0
        self._drag_rotation = 0.0
        self._text_editor: CaptureTextEdit | None = None
        self._active_text: Annotation | None = None
        self._editing_text_index: int | None = None
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setMinimumSize(560, 360)

    @property
    def current_tool(self) -> AnnotationTool:
        return self._tool

    @property
    def annotation_count(self) -> int:
        return len(self._annotations)

    @property
    def has_undo(self) -> bool:
        return bool(self._undo_stack)

    @property
    def has_redo(self) -> bool:
        return bool(self._redo_stack)

    @property
    def annotations(self) -> list[Annotation]:
        return [_copy_annotation(item) for item in self._annotations]

    @property
    def text_color(self) -> str:
        return self._text_color

    @property
    def text_background_color(self) -> str:
        return self._text_background_color

    @property
    def selected_annotation(self) -> Annotation | None:
        if self._selected_index is None:
            return None
        if not 0 <= self._selected_index < len(self._annotations):
            return None
        return _copy_annotation(self._annotations[self._selected_index])

    def set_tool(self, tool: AnnotationTool | str) -> None:
        if self._text_editor is not None:
            self._commit_text_editor()
        tool = normalize_annotation_tool(tool)
        self._tool = tool
        self._active = None
        self._clear_drag()
        self._set_selected_index(None)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.state_changed.emit()

    def set_color(self, color: str) -> None:
        color = QColor(color).name()
        selected = self._selected()
        if selected is not None and selected.color != color:
            self._record_undo()
            selected.color = color
            self._notify()
        self._color = color

    def set_text_color(self, color: str) -> None:
        color = QColor(color).name()
        selected = self._selected()
        if (
            selected is not None
            and selected.tool is AnnotationTool.TEXT
            and selected.color != color
        ):
            self._record_undo()
            selected.color = color
            self._notify()
        self._text_color = color
        if self._active_text is not None and self._text_editor is not None:
            self._active_text.color = color
            self._text_editor.apply_annotation_style(
                self._active_text,
                scale=self._image_widget_scale(),
            )
            self._position_text_editor()
            self.update()

    def set_text_background_color(self, color: str) -> None:
        color = QColor(color).name()
        selected = self._selected()
        if (
            selected is not None
            and selected.tool is AnnotationTool.TEXT
            and selected.background_color != color
        ):
            self._record_undo()
            selected.background_color = color
            self._notify()
        self._text_background_color = color
        if self._active_text is not None and self._text_editor is not None:
            self._active_text.background_color = color
            self._text_editor.apply_annotation_style(
                self._active_text,
                scale=self._image_widget_scale(),
            )
            self._position_text_editor()
            self.update()

    def set_width(self, width: int) -> None:
        width = max(1, min(40, int(width)))
        selected = self._selected()
        if selected is not None and selected.width != width:
            self._record_undo()
            selected.width = width
            self._notify()
        self._width = width

    def set_font_size(self, size: int) -> None:
        size = max(6, min(96, int(size)))
        selected = self._selected()
        if selected is not None and selected.font_size != size:
            self._record_undo()
            selected.font_size = size
            self._notify()
        self._font_size = size
        if self._active_text is not None and self._text_editor is not None:
            self._active_text.font_size = size
            self._text_editor.apply_annotation_style(
                self._active_text,
                scale=self._image_widget_scale(),
            )
            self._position_text_editor()
            self.update()

    def set_filled(self, filled: bool) -> None:
        filled = bool(filled)
        selected = self._selected()
        if selected is not None and selected.filled != filled:
            self._record_undo()
            selected.filled = filled
            self._notify()
        self._filled = filled

    def set_line_style(self, style: str) -> None:
        style = str(style)
        selected = self._selected()
        if selected is not None and selected.line_style != style:
            self._record_undo()
            selected.line_style = style
            self._notify()
        self._line_style = style

    def add_annotation(self, annotation: Annotation, *, select: bool = False) -> None:
        if not annotation.points:
            return
        self._record_undo()
        self._annotations.append(_copy_annotation(annotation))
        self._set_selected_index(
            len(self._annotations) - 1 if select else None
        )
        self._notify()

    def delete_selected(self) -> bool:
        if self._selected_index is None:
            return False
        if not 0 <= self._selected_index < len(self._annotations):
            self._set_selected_index(None)
            return False
        self._record_undo()
        del self._annotations[self._selected_index]
        self._set_selected_index(None)
        self._notify()
        return True

    def undo(self) -> bool:
        if not self._undo_stack:
            return False
        self._redo_stack.append(self._snapshot())
        self._restore(self._undo_stack.pop())
        return True

    def redo(self) -> bool:
        if not self._redo_stack:
            return False
        self._undo_stack.append(self._snapshot())
        self._restore(self._redo_stack.pop())
        return True

    def export_image(self) -> QImage:
        output = QImage(self._image)
        output.setDevicePixelRatio(1.0)
        painter = QPainter(output)
        paint_annotations(
            painter,
            self._annotations,
            self._image,
            QRect(0, 0, output.width(), output.height()),
        )
        painter.end()
        return output

    def image_rect(self) -> QRectF:
        if self._image.isNull():
            return QRectF()
        margin = 22.0
        available_width = max(1.0, self.width() - margin * 2.0)
        available_height = max(1.0, self.height() - margin * 2.0)
        scale = min(
            available_width / max(1, self._image.width()),
            available_height / max(1, self._image.height()),
        )
        scale = max(0.05, min(scale, 8.0))
        width = self._image.width() * scale
        height = self._image.height() * scale
        return QRectF(
            (self.width() - width) / 2.0,
            (self.height() - height) / 2.0,
            width,
            height,
        )

    def image_to_widget(self, point: QPointF) -> QPointF:
        rect = self.image_rect()
        scale = rect.width() / max(1, self._image.width())
        return QPointF(
            rect.left() + point.x() * scale,
            rect.top() + point.y() * scale,
        )

    def widget_to_image(self, point: QPointF) -> QPointF | None:
        rect = self.image_rect()
        if rect.isEmpty() or not rect.contains(point):
            return None
        scale_x = self._image.width() / rect.width()
        scale_y = self._image.height() / rect.height()
        return QPointF(
            max(0.0, min(float(self._image.width()),
                         (point.x() - rect.left()) * scale_x)),
            max(0.0, min(float(self._image.height()),
                         (point.y() - rect.top()) * scale_y)),
        )

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._text_editor is not None:
            self._position_text_editor()

    def paintEvent(self, event) -> None:
        del event
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#0F172A"))
        rect = self.image_rect()
        if rect.isEmpty():
            painter.end()
            return
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.fillRect(
            rect.translated(7, 8),
            QColor(0, 0, 0, 90),
        )
        self._paint_checkerboard(painter, rect)
        painter.drawImage(rect, self._image)

        scale_x = rect.width() / self._image.width()
        scale_y = rect.height() / self._image.height()
        painter.save()
        painter.setClipRect(rect)
        painter.translate(rect.topLeft())
        painter.scale(scale_x, scale_y)
        visible_annotations = [
            item
            for index, item in enumerate(self._annotations)
            if index != self._editing_text_index
        ]
        paint_annotations(
            painter,
            visible_annotations,
            self._image,
            QRect(0, 0, self._image.width(), self._image.height()),
        )
        if self._active is not None:
            self._active.paint(
                painter,
                self._image,
                QRectF(0, 0, self._image.width(), self._image.height()),
            )
        painter.restore()

        painter.setPen(QPen(QColor("#94A3B8"), 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(rect)
        self._paint_selection(painter, rect, scale_x, scale_y)
        painter.end()

    def _paint_checkerboard(self, painter: QPainter, rect: QRectF) -> None:
        painter.save()
        painter.setClipRect(rect)
        tile = 12
        top = int(rect.top())
        bottom = int(rect.bottom()) + 1
        left = int(rect.left())
        right = int(rect.right()) + 1
        painter.fillRect(rect, QColor("#CBD5E1"))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#E2E8F0"))
        row = 0
        for y in range(top, bottom, tile):
            start_x = left + (tile if row % 2 else 0)
            for x in range(start_x, right, tile * 2):
                painter.drawRect(x, y, tile, tile)
            row += 1
        painter.restore()

    def _paint_selection(
        self,
        painter: QPainter,
        rect: QRectF,
        scale_x: float,
        scale_y: float,
    ) -> None:
        selected = self._selected()
        if selected is None:
            return
        del rect, scale_x, scale_y
        if selected.resizable_by_box:
            bounds = selected.geometry_bounds()
            handles = self._selection_handle_points(selected)
        else:
            bounds = selected.rotation_bounds()
            handles = []
        center = selected.rotation_bounds().center()
        corners = [
            _rotate_point_about(point, center, selected.rotation)
            for point in (
                bounds.topLeft(),
                bounds.topRight(),
                bounds.bottomRight(),
                bounds.bottomLeft(),
            )
        ]
        mapped_corners = [self.image_to_widget(point) for point in corners]
        pen = QPen(QColor("#38BDF8"), 1.5, Qt.PenStyle.DashLine)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for index, point in enumerate(mapped_corners):
            painter.drawLine(
                point,
                mapped_corners[(index + 1) % len(mapped_corners)],
            )

        rotation_handle = self._rotation_handle_point(selected)
        if rotation_handle is not None:
            top_center = _rotate_point_about(
                QPointF(bounds.center().x(), bounds.top()),
                center,
                selected.rotation,
            )
            mapped_top = self.image_to_widget(top_center)
            mapped_rotation = self.image_to_widget(rotation_handle)
            painter.setPen(QPen(QColor("#38BDF8"), 1.2))
            painter.drawLine(mapped_top, mapped_rotation)
            painter.setPen(QPen(QColor("#0284C7"), 1.2))
            painter.setBrush(QColor("#FFFFFF"))
            painter.drawEllipse(mapped_rotation, 5.0, 5.0)

        painter.setPen(QPen(QColor("#0284C7"), 1))
        painter.setBrush(QColor("#FFFFFF"))
        half = _HANDLE_SIZE / 2.0
        for handle_point in handles:
            point = self.image_to_widget(handle_point)
            painter.drawRect(
                QRectF(
                    point.x() - half,
                    point.y() - half,
                    _HANDLE_SIZE,
                    _HANDLE_SIZE,
                )
            )

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        if self._text_editor is not None:
            self._commit_text_editor()
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        handle = self._selection_handle_at(event.position())
        if handle is not None and self._selected() is not None:
            self._begin_transform(handle, event.position())
            event.accept()
            return
        point = self.widget_to_image(event.position())
        if point is None:
            return
        hit = self._hit_annotation(point)
        if hit is not None:
            self._set_selected_index(hit)
            self._drag_index = hit
            self._drag_mode = "move"
            self._drag_last = QPointF(point)
            self._drag_changed = False
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            self.update()
            event.accept()
            return
        self._set_selected_index(None)
        if self._tool is AnnotationTool.TEXT:
            self._open_text_editor(QPointF(point))
            event.accept()
            return
        if self._tool is AnnotationTool.NUMBER:
            number = max(
                (
                    item.number
                    for item in self._annotations
                    if item.tool is AnnotationTool.NUMBER
                ),
                default=0,
            ) + 1
            self.add_annotation(
                Annotation(
                    tool=AnnotationTool.NUMBER,
                    points=[QPointF(point), QPointF(point)],
                    color=self._color,
                    width=self._width,
                    number=number,
                    shadow=True,
                ),
                select=True,
            )
            event.accept()
            return
        if self._tool in _STROKE_TOOLS:
            self._active = Annotation(
                tool=self._tool,
                points=[QPointF(point)],
                color=self._color,
                width=self._width,
                filled=self._filled,
                line_style=self._line_style,
                shadow=True,
            )
        else:
            self._active = Annotation(
                tool=self._tool,
                points=[QPointF(point), QPointF(point)],
                color=self._color,
                width=self._width,
                filled=self._filled,
                line_style=self._line_style,
                shadow=True,
            )
        self.update()
        event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._active is not None:
            point = self.widget_to_image(event.position())
            if point is None:
                point = self._clamped_image_point(event.position())
            if self._active.tool in _STROKE_TOOLS:
                last = self._active.end
                scale = max(
                    0.05,
                    self.image_rect().width()
                    / max(1, self._image.width()),
                )
                if hypot(point.x() - last.x(), point.y() - last.y()) >= max(
                    1.0, 1.5 / scale
                ):
                    self._active.add_point(point)
            else:
                self._active.end = point
            self.update()
            event.accept()
            return
        if self._drag_mode == "resize":
            self._drag_resize(event.position())
            event.accept()
            return
        if self._drag_mode == "rotate":
            self._drag_rotate(event.position(), event.modifiers())
            event.accept()
            return
        if (
            self._drag_mode == "move"
            and self._drag_index is not None
            and self._drag_last is not None
        ):
            point = self._clamped_image_point(event.position())
            delta = point - self._drag_last
            if hypot(delta.x(), delta.y()) < 0.01:
                return
            if not self._drag_changed:
                self._record_undo()
                self._drag_changed = True
            if 0 <= self._drag_index < len(self._annotations):
                self._annotations[self._drag_index].translate(delta)
            self._drag_last = QPointF(point)
            self.update()
            self.state_changed.emit()
            event.accept()
            return
        self._update_hover_cursor(event.position())
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            super().mouseReleaseEvent(event)
            return
        if self._drag_index is not None:
            changed = self._drag_changed
            self._clear_drag()
            if changed:
                self._notify()
            self._update_hover_cursor(event.position())
            event.accept()
            return
        if self._active is not None:
            annotation = self._active
            self._active = None
            if self._annotation_is_meaningful(annotation):
                self.add_annotation(
                    annotation,
                    select=annotation.tool is AnnotationTool.NUMBER,
                )
            else:
                self.update()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            super().mouseDoubleClickEvent(event)
            return
        point = self.widget_to_image(event.position())
        index = self._hit_annotation(point) if point is not None else None
        if index is None:
            super().mouseDoubleClickEvent(event)
            return
        annotation = self._annotations[index]
        self._set_selected_index(index)
        if annotation.tool is AnnotationTool.TEXT:
            self._open_text_editor(
                annotation=annotation,
                index=index,
            )
            event.accept()
            return
        elif annotation.tool is AnnotationTool.NUMBER:
            value, accepted = QInputDialog.getInt(
                self,
                "修改序号",
                "序号：",
                annotation.number,
                1,
                9999,
            )
            if accepted and value != annotation.number:
                self._record_undo()
                annotation.number = value
                self._notify()
                event.accept()
                return
        self.update()
        event.accept()

    def _image_widget_scale(self) -> float:
        rect = self.image_rect()
        return rect.width() / max(1, self._image.width())

    def _open_text_editor(
        self,
        point: QPointF | None = None,
        *,
        annotation: Annotation | None = None,
        index: int | None = None,
    ) -> None:
        if self._text_editor is not None:
            self._commit_text_editor()
        if annotation is not None:
            active = _copy_annotation(annotation)
            self._editing_text_index = index
        else:
            origin = QPointF(point or QPointF())
            active = Annotation(
                tool=AnnotationTool.TEXT,
                points=[origin, origin],
                color=self._text_color,
                background_color=self._text_background_color,
                width=self._width,
                font_size=self._font_size,
                shadow=self._text_shadow,
                outline=self._text_outline,
                bold=self._text_bold,
                italic=self._text_italic,
            )
            active.anchor_text_top_left(origin)
            self._editing_text_index = None
        self._active_text = active
        self._selected_index = None
        editor = CaptureTextEdit(self)
        editor.setObjectName("CaptureTextEditor")
        editor.setPlaceholderText(
            "输入文字；Ctrl+Enter 确认，Esc 取消")
        editor.apply_annotation_style(
            active,
            scale=self._image_widget_scale(),
        )
        editor.setPlainText(active.text)
        editor.commit_requested.connect(
            lambda current=editor: self._commit_text_editor(current))
        editor.cancel_requested.connect(
            lambda current=editor: self._cancel_text_editor(current))
        editor.textChanged.connect(self._on_text_editor_changed)
        self._text_editor = editor
        self._position_text_editor()
        editor.show()
        editor.setFocus(Qt.FocusReason.MouseFocusReason)
        self.update()

    def _position_text_editor(self) -> None:
        editor = self._text_editor
        active = self._active_text
        if editor is None or active is None:
            return
        active.translate_text_within(
            QRectF(
                0.0,
                0.0,
                float(self._image.width()),
                float(self._image.height()),
            )
        )
        bounds = active.text_bubble_rect()
        top_left = self.image_to_widget(bounds.topLeft())
        bottom_right = self.image_to_widget(bounds.bottomRight())
        editor.setGeometry(
            max(0, int(round(top_left.x()))),
            max(0, int(round(top_left.y()))),
            max(18, int(round(bottom_right.x() - top_left.x()))),
            max(16, int(round(bottom_right.y() - top_left.y()))),
        )

    def _on_text_editor_changed(self) -> None:
        active = self._active_text
        editor = self._text_editor
        if active is None or editor is None:
            return
        active.text = editor.toPlainText()
        active._path = None
        self._position_text_editor()
        self.update()

    def commit_text_editor(self) -> bool:
        return self._commit_text_editor()

    def _commit_text_editor(
        self,
        editor: CaptureTextEdit | None = None,
    ) -> bool:
        if editor is not None and editor is not self._text_editor:
            editor.deleteLater()
            return False
        editor = self._text_editor
        active = self._active_text
        index = self._editing_text_index
        if editor is None or active is None:
            return False
        text = editor.toPlainText().strip()
        self._text_editor = None
        self._active_text = None
        self._editing_text_index = None
        editor.deleteLater()
        if not text:
            self._selected_index = index
            self._notify()
            return True
        active.text = text
        if index is not None and 0 <= index < len(self._annotations):
            self._record_undo()
            self._annotations[index] = _copy_annotation(active)
            self._selected_index = index
        else:
            self._record_undo()
            self._annotations.append(_copy_annotation(active))
            self._selected_index = len(self._annotations) - 1
        self._notify()
        return True

    def _cancel_text_editor(
        self,
        editor: CaptureTextEdit | None = None,
    ) -> bool:
        if editor is not None and editor is not self._text_editor:
            editor.deleteLater()
            return False
        editor = self._text_editor
        if editor is None:
            return False
        index = self._editing_text_index
        self._text_editor = None
        self._active_text = None
        self._editing_text_index = None
        editor.deleteLater()
        self._selected_index = index
        self._notify()
        return True

    def keyPressEvent(self, event: QKeyEvent) -> None:
        action = self._shortcut_action(event)
        if action == "undo":
            self.undo()
            event.accept()
            return
        if action == "redo":
            self.redo()
            event.accept()
            return
        tool = _EDITOR_TOOL_ACTIONS.get(action or "")
        if tool is not None:
            self.tool_requested.emit(tool)
            event.accept()
            return
        if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            self.delete_selected()
            event.accept()
            return
        if event.key() == Qt.Key.Key_Escape:
            self.cancel_requested.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def _shortcut_action(self, event: QKeyEvent) -> str | None:
        try:
            sequence = QKeySequence(
                event.keyCombination(),
            ).toString(QKeySequence.SequenceFormat.PortableText)
            if not sequence:
                return None
            key = normalize_shortcut(sequence, editor=True)
        except (HotkeyParseError, TypeError, ValueError):
            return None
        return self._shortcuts.get(key)

    def _annotation_is_meaningful(self, annotation: Annotation) -> bool:
        if annotation.tool in _STROKE_TOOLS:
            return len(annotation.points) >= 2
        if annotation.tool in (AnnotationTool.LINE, AnnotationTool.ARROW):
            return hypot(
                annotation.end.x() - annotation.start.x(),
                annotation.end.y() - annotation.start.y(),
            ) >= 2.0
        if annotation.tool in _BOX_TOOLS:
            bounds = annotation.geometry_bounds()
            return bounds.width() >= 2.0 or bounds.height() >= 2.0
        return True

    def _hit_annotation(self, point: QPointF) -> int | None:
        for index in range(len(self._annotations) - 1, -1, -1):
            if self._annotations[index].hit_outline(point):
                return index
        return None

    def _clamped_image_point(self, point: QPointF) -> QPointF:
        rect = self.image_rect()
        if rect.isEmpty():
            return QPointF()
        scale_x = self._image.width() / rect.width()
        scale_y = self._image.height() / rect.height()
        return QPointF(
            max(0.0, min(float(self._image.width()),
                         (point.x() - rect.left()) * scale_x)),
            max(0.0, min(float(self._image.height()),
                         (point.y() - rect.top()) * scale_y)),
        )

    def _clear_drag(self) -> None:
        self._drag_index = None
        self._drag_mode = None
        self._drag_last = None
        self._drag_changed = False
        self._drag_bounds = QRectF()
        self._drag_fixed = QPointF()
        self._drag_original = None
        self._drag_center = QPointF()
        self._drag_handle = -1
        self._drag_start_angle = 0.0
        self._drag_rotation = 0.0

    def _selection_handle_points(self, annotation: Annotation) -> list[QPointF]:
        if not annotation.resizable_by_box:
            return []
        bounds = annotation.geometry_bounds().normalized()
        center = annotation.rotation_bounds().center()
        local_points = (
            bounds.topLeft(),
            bounds.topRight(),
            bounds.bottomRight(),
            bounds.bottomLeft(),
            QPointF(bounds.center().x(), bounds.top()),
            QPointF(bounds.right(), bounds.center().y()),
            QPointF(bounds.center().x(), bounds.bottom()),
            QPointF(bounds.left(), bounds.center().y()),
        )
        return [
            _rotate_point_about(point, center, annotation.rotation)
            for point in local_points
        ]

    def _rotation_handle_point(
        self,
        annotation: Annotation | None,
    ) -> QPointF | None:
        if annotation is None:
            return None
        bounds = annotation.rotation_bounds()
        if bounds.isNull():
            return None
        rect = self.image_rect()
        scale = max(
            0.05,
            rect.width() / max(1, self._image.width()),
        )
        center = bounds.center()
        local = QPointF(
            center.x(),
            bounds.top() - _ROTATION_HANDLE_DISTANCE / scale,
        )
        return _rotate_point_about(local, center, annotation.rotation)

    def _selection_handle_at(self, point: QPointF) -> str | None:
        annotation = self._selected()
        if annotation is None:
            return None
        rotation_point = self._rotation_handle_point(annotation)
        if rotation_point is not None:
            mapped = self.image_to_widget(rotation_point)
            if (
                hypot(mapped.x() - point.x(), mapped.y() - point.y())
                <= _HANDLE_HIT_RADIUS
            ):
                return "rotate"
        for index, handle_point in enumerate(
            self._selection_handle_points(annotation)
        ):
            mapped = self.image_to_widget(handle_point)
            distance = hypot(
                mapped.x() - point.x(),
                mapped.y() - point.y(),
            )
            if distance <= _HANDLE_HIT_RADIUS:
                return f"resize:{index}"
        return None

    def _update_hover_cursor(self, point: QPointF) -> None:
        if self._drag_mode is not None or self._active is not None:
            return
        handle = self._selection_handle_at(point)
        if handle == "rotate":
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            return
        if handle is not None and handle.startswith("resize:"):
            try:
                index = int(handle.partition(":")[2])
            except ValueError:
                self.setCursor(Qt.CursorShape.CrossCursor)
                return
            self.setCursor(
                _RESIZE_HANDLE_CURSORS[index % len(_RESIZE_HANDLE_CURSORS)]
            )
            return
        image_point = self.widget_to_image(point)
        if image_point is not None and self._hit_annotation(image_point) is not None:
            self.setCursor(Qt.CursorShape.SizeAllCursor)
            return
        self.setCursor(Qt.CursorShape.CrossCursor)

    def _begin_transform(self, handle: str, pointer: QPointF) -> None:
        annotation = self._selected()
        if annotation is None:
            return
        self._drag_index = self._selected_index
        self._drag_changed = False
        self._drag_original = _copy_annotation(annotation)
        if handle == "rotate":
            bounds = annotation.rotation_bounds()
            self._drag_mode = "rotate"
            self._drag_center = bounds.center()
            self._drag_rotation = annotation.rotation
            widget_center = self.image_to_widget(self._drag_center)
            self._drag_start_angle = degrees(
                atan2(
                    pointer.y() - widget_center.y(),
                    pointer.x() - widget_center.x(),
                )
            )
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            return
        self._drag_mode = "resize"
        self._drag_handle = int(handle.partition(":")[2])
        self._drag_bounds = annotation.geometry_bounds().normalized()
        self._drag_fixed = self._resize_fixed_point(
            self._drag_bounds,
            self._drag_handle,
        )
        self.setCursor(
            _RESIZE_HANDLE_CURSORS[
                self._drag_handle % len(_RESIZE_HANDLE_CURSORS)
            ]
        )

    @staticmethod
    def _resize_fixed_point(bounds: QRectF, handle: int) -> QPointF:
        center = bounds.center()
        fixed = {
            0: bounds.bottomRight(),
            1: bounds.bottomLeft(),
            2: bounds.topLeft(),
            3: bounds.topRight(),
            4: QPointF(center.x(), bounds.bottom()),
            5: QPointF(bounds.left(), center.y()),
            6: QPointF(center.x(), bounds.top()),
            7: QPointF(bounds.right(), center.y()),
        }
        return fixed[handle]

    def _drag_resize(self, widget_point: QPointF) -> None:
        annotation = self._selected()
        if annotation is None or self._drag_handle < 0:
            return
        point = self._clamped_image_point(widget_point)
        delta = _rotate_point_about(
            QPointF(
                point.x() - self._drag_fixed.x(),
                point.y() - self._drag_fixed.y(),
            ),
            QPointF(),
            -annotation.rotation,
        )
        target_x = self._drag_fixed.x() + delta.x()
        target_y = self._drag_fixed.y() + delta.y()
        original = self._drag_bounds
        fixed = self._drag_fixed
        handle = self._drag_handle
        if handle == 0:
            target_x = min(target_x, fixed.x() - _MIN_RESIZE_SIZE)
            target_y = min(target_y, fixed.y() - _MIN_RESIZE_SIZE)
            target = QRectF(
                QPointF(target_x, target_y),
                fixed,
            ).normalized()
        elif handle == 1:
            target_x = max(target_x, fixed.x() + _MIN_RESIZE_SIZE)
            target_y = min(target_y, fixed.y() - _MIN_RESIZE_SIZE)
            target = QRectF(
                QPointF(fixed.x(), target_y),
                QPointF(target_x, fixed.y()),
            ).normalized()
        elif handle == 2:
            target_x = max(target_x, fixed.x() + _MIN_RESIZE_SIZE)
            target_y = max(target_y, fixed.y() + _MIN_RESIZE_SIZE)
            target = QRectF(fixed, QPointF(target_x, target_y)).normalized()
        elif handle == 3:
            target_x = min(target_x, fixed.x() - _MIN_RESIZE_SIZE)
            target_y = max(target_y, fixed.y() + _MIN_RESIZE_SIZE)
            target = QRectF(
                QPointF(target_x, fixed.y()),
                QPointF(fixed.x(), target_y),
            ).normalized()
        elif handle == 4:
            target_y = min(target_y, fixed.y() - _MIN_RESIZE_SIZE)
            target = QRectF(original.left(), target_y, original.width(), fixed.y() - target_y)
        elif handle == 5:
            target_x = max(target_x, fixed.x() + _MIN_RESIZE_SIZE)
            target = QRectF(fixed.x(), original.top(), target_x - fixed.x(), original.height())
        elif handle == 6:
            target_y = max(target_y, fixed.y() + _MIN_RESIZE_SIZE)
            target = QRectF(original.left(), fixed.y(), original.width(), target_y - fixed.y())
        else:
            target_x = min(target_x, fixed.x() - _MIN_RESIZE_SIZE)
            target = QRectF(target_x, original.top(), fixed.x() - target_x, original.height())
        if target == original:
            return
        if not self._drag_changed:
            self._record_undo()
            self._drag_changed = True
        if self._drag_original is not None:
            annotation.points = [
                QPointF(point)
                for point in self._drag_original.points
            ]
            annotation._path = None
        annotation.resize_from(original, target)
        self.update()
        self.state_changed.emit()

    def _drag_rotate(
        self,
        widget_point: QPointF,
        modifiers: Qt.KeyboardModifier,
    ) -> None:
        annotation = self._selected()
        if annotation is None:
            return
        center = self.image_to_widget(self._drag_center)
        angle = degrees(
            atan2(
                widget_point.y() - center.y(),
                widget_point.x() - center.x(),
            )
        )
        delta = angle - self._drag_start_angle
        rotation = _normalize_angle(self._drag_rotation + delta)
        if modifiers & Qt.KeyboardModifier.ShiftModifier:
            rotation = round(rotation / 15.0) * 15.0
        if abs(rotation - round(rotation / 90.0) * 90.0) <= 3.0:
            rotation = round(rotation / 90.0) * 90.0
        if rotation == annotation.rotation:
            return
        if not self._drag_changed:
            self._record_undo()
            self._drag_changed = True
        annotation.rotation = rotation
        self.update()
        self.state_changed.emit()

    def _selected(self) -> Annotation | None:
        if self._selected_index is None:
            return None
        if 0 <= self._selected_index < len(self._annotations):
            return self._annotations[self._selected_index]
        return None

    def _set_selected_index(self, index: int | None) -> None:
        self._selected_index = index

    def _snapshot(self) -> tuple[list[Annotation], int | None]:
        return (
            [_copy_annotation(item) for item in self._annotations],
            self._selected_index,
        )

    def _restore(
        self,
        state: tuple[list[Annotation], int | None],
    ) -> None:
        annotations, selected = state
        self._annotations = [_copy_annotation(item) for item in annotations]
        if selected is not None and not 0 <= selected < len(self._annotations):
            selected = None
        self._selected_index = selected
        self._clear_drag()
        self._notify()

    def _record_undo(self) -> None:
        self._undo_stack.append(self._snapshot())
        if len(self._undo_stack) > 100:
            del self._undo_stack[:-100]
        self._redo_stack.clear()

    def _notify(self) -> None:
        self.update()
        self.state_changed.emit()


class ImageAnnotationEditor(QDialog):
    """Modal editor that returns an annotated copy of an existing image."""

    def __init__(
        self,
        image: QImage,
        parent=None,
        *,
        default_color: str = DEFAULT_COLORS[0],
        default_width: int = 4,
        text_bold: bool = True,
        text_italic: bool = False,
        text_shadow: bool = True,
        text_outline: bool = False,
        editor_shortcuts: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(parent)
        self._original = QImage(image)
        self._pixel_ratio = max(
            1.0, float(self._original.devicePixelRatio())
        )
        working = QImage(self._original)
        working.setDevicePixelRatio(1.0)
        self._result: QImage | None = None
        self._canvas = ImageAnnotationCanvas(
            working,
            color=default_color,
            width=default_width,
            text_bold=text_bold,
            text_italic=text_italic,
            text_shadow=text_shadow,
            text_outline=text_outline,
            editor_shortcuts=editor_shortcuts,
            parent=self,
        )
        self._toolbar = CaptureToolbar(
            default_color,
            default_width,
            self,
        )
        self._toolbar.set_default_text_colors(
            self._canvas.text_color,
            self._canvas.text_background_color,
        )
        for button, _tooltip in self._toolbar._image_action_buttons.values():
            button.hide()
        self._toolbar.close_button.hide()
        self._toolbar.confirm_button.hide()
        self._toolbar.tool_changed.connect(self._canvas.set_tool)
        self._canvas.tool_requested.connect(self.select_tool)
        self._toolbar.annotation_action.connect(self._on_annotation_action)
        self._toolbar.color_changed.connect(self._canvas.set_color)
        self._toolbar.background_color_changed.connect(
            self._canvas.set_text_background_color)
        self._toolbar.text_color_changed.connect(
            self._canvas.set_text_color)
        self._toolbar.width_changed.connect(self._canvas.set_width)
        self._toolbar.font_changed.connect(self._canvas.set_font_size)
        self._toolbar.fill_changed.connect(self._canvas.set_filled)
        self._toolbar.line_style_changed.connect(self._canvas.set_line_style)
        self._canvas.state_changed.connect(self._sync_toolbar)
        self._canvas.cancel_requested.connect(self.reject)

        title = QLabel("编辑图片标注", self)
        title.setObjectName("ScreenshotEditorTitle")
        hint = QLabel(
            "在图片上直接绘制；拖动标注边框可移动，拖动控制点可缩放或旋转，"
            "双击文字或序号可直接修改。",
            self,
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #64748B;")
        header = QHBoxLayout()
        header.addWidget(title)
        header.addWidget(hint, 1)

        delete_button = QPushButton("删除所选", self)
        delete_button.clicked.connect(self._canvas.delete_selected)
        cancel_button = QPushButton("取消", self)
        cancel_button.clicked.connect(self.reject)
        save_button = QPushButton("保存修改", self)
        save_button.setObjectName("ScreenshotEditorSave")
        save_button.setDefault(True)
        save_button.clicked.connect(self.accept)
        footer = QHBoxLayout()
        footer.addWidget(delete_button)
        footer.addStretch(1)
        footer.addWidget(cancel_button)
        footer.addWidget(save_button)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)
        root.addLayout(header)
        root.addWidget(self._toolbar)
        root.addWidget(self._canvas, 1)
        root.addLayout(footer)

        self.setWindowTitle("编辑贴图")
        self.setModal(True)
        self.setMinimumSize(820, 600)
        self.resize(1080, 760)
        self.setStyleSheet(
            """
            QDialog {
                background: #F8FAFC;
            }
            QLabel#ScreenshotEditorTitle {
                color: #0F172A;
                font-size: 16px;
                font-weight: 600;
            }
            QPushButton#ScreenshotEditorSave {
                color: white;
                background: #0078D4;
                border: 0;
                border-radius: 5px;
                padding: 7px 16px;
                font-weight: 600;
            }
            QPushButton#ScreenshotEditorSave:hover {
                background: #006CBE;
            }
            """
        )
        self._sync_toolbar()

    @property
    def canvas(self) -> ImageAnnotationCanvas:
        return self._canvas

    @property
    def toolbar(self) -> CaptureToolbar:
        return self._toolbar

    def add_annotation(
        self,
        annotation: Annotation,
        *,
        select: bool = False,
    ) -> None:
        self._canvas.add_annotation(annotation, select=select)

    def select_tool(self, tool: AnnotationTool | str) -> None:
        self._canvas.set_tool(tool)
        self._toolbar.set_tool(self._canvas.current_tool)

    def edited_image(self) -> QImage:
        if self._result is not None:
            return QImage(self._result)
        return QImage(self._original)

    def accept(self) -> None:
        self._canvas.commit_text_editor()
        self._result = self._canvas.export_image()
        self._result.setDevicePixelRatio(self._pixel_ratio)
        super().accept()

    def _on_annotation_action(self, action: str) -> None:
        self._canvas.commit_text_editor()
        if action == "undo":
            self._canvas.undo()
        elif action == "redo":
            self._canvas.redo()

    def _sync_toolbar(self) -> None:
        self._toolbar.set_default_text_colors(
            self._canvas.text_color,
            self._canvas.text_background_color,
        )
        self._toolbar.set_annotation_selected(
            self._canvas.selected_annotation,
            has_undo=self._canvas.has_undo,
            has_redo=self._canvas.has_redo,
        )


def edit_image(
    parent,
    image: QImage,
    *,
    default_color: str = DEFAULT_COLORS[0],
    default_width: int = 4,
    text_bold: bool | None = None,
    text_italic: bool | None = None,
    text_shadow: bool | None = None,
    text_outline: bool | None = None,
) -> QImage | None:
    """Open the modal editor and return the accepted image, or ``None``."""

    if image.isNull():
        return None
    if None in (text_bold, text_italic, text_shadow, text_outline):
        from anhutoolbox.app import settings as app_settings

        text_bold = bool(app_settings.get("screenshot.text_bold", True))
        text_italic = bool(app_settings.get("screenshot.text_italic", False))
        text_shadow = bool(app_settings.get("screenshot.text_shadow", True))
        text_outline = bool(app_settings.get("screenshot.text_outline", False))
    else:
        app_settings = None
    if app_settings is None:
        from anhutoolbox.app import settings as app_settings
    editor_shortcuts = {
        spec.action: str(
            app_settings.get("screenshot." + spec.setting, spec.default) or ""
        )
        for spec in EDITOR_SHORTCUTS
    }
    dialog = ImageAnnotationEditor(
        image,
        parent,
        default_color=default_color,
        default_width=default_width,
        text_bold=text_bold,
        text_italic=text_italic,
        text_shadow=text_shadow,
        text_outline=text_outline,
        editor_shortcuts=editor_shortcuts,
    )
    try:
        if dialog.exec() == QDialog.DialogCode.Accepted:
            return dialog.edited_image()
        return None
    finally:
        dialog.deleteLater()

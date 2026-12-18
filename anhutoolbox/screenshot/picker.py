"""Fullscreen frozen-desktop color picker with a pixel magnifier."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import (
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QTimer,
    Qt,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QFontMetrics,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPen,
    QRegion,
)
from PySide6.QtWidgets import QWidget

from .monitors import DesktopFrame, exclude_window_from_capture


def format_picker_color(color: QColor, output_format: str = "hex") -> str:
    """Return a clipboard-friendly representation of *color*."""
    if str(output_format).lower() == "rgb":
        return f"rgb({color.red()}, {color.green()}, {color.blue()})"
    return color.name(QColor.NameFormat.HexRgb).upper()


def picker_magnifier_geometry(
    zoom: int,
) -> tuple[int, int]:
    """Return ``(sample_cells, rendered_size)`` for a readable zoom view."""
    safe_zoom = max(2, min(24, int(zoom)))
    cells = max(5, min(51, round(100 / safe_zoom)))
    if cells % 2 == 0:
        cells += 1
    return cells, cells * safe_zoom


class ColorPickerOverlay(QWidget):
    """Freeze the desktop and copy the color under the cursor."""

    color_picked = Signal(str, object)
    canceled = Signal()

    def __init__(
        self,
        frame: DesktopFrame,
        *,
        magnifier_zoom: int = 10,
        output_format: str = "hex",
        live: bool = False,
        frame_provider: Callable[[], DesktopFrame] | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._frame = frame
        self._image = frame.image
        self._zoom = max(2, min(24, int(magnifier_zoom)))
        self._output_format = str(output_format or "hex").lower()
        self._live_frame_provider = frame_provider
        self._live_enabled = bool(live and frame_provider is not None)
        self._cursor = QPoint(-1, -1)
        self._finished = False
        self._live_timer = QTimer(self)
        self._live_timer.setInterval(100)
        self._live_timer.timeout.connect(self._refresh_live_frame)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setGeometry(frame.geometry)

    @property
    def output_format(self) -> str:
        return self._output_format

    @property
    def magnifier_zoom(self) -> int:
        return self._zoom

    @property
    def live_refreshing(self) -> bool:
        return self._live_timer.isActive()

    def color_at(self, point: QPoint) -> QColor | None:
        return self._frame.color_at_local(point)

    def _cursor_paint_rects(self, point: QPoint) -> list[QRect]:
        if not self.rect().contains(point):
            return []
        rects = [
            QRect(point.x() - 9, 0, 18, self.height()),
            QRect(0, point.y() - 9, self.width(), 18),
        ]
        _cells, size = picker_magnifier_geometry(self._zoom)
        target = self._magnifier_rect(size)
        rects.append(
            QRect(
                target.x() - 8,
                target.y() - 8,
                max(target.width() + 16, 360),
                target.height() + 55,
            ).intersected(self.rect())
        )
        return rects

    def _update_cursor(
        self,
        local_point: QPointF,
        *,
        full_repaint: bool = False,
    ) -> None:
        point = local_point.toPoint()
        point.setX(max(0, min(self.width() - 1, point.x())))
        point.setY(max(0, min(self.height() - 1, point.y())))
        if point == self._cursor and not full_repaint:
            return
        previous = self._cursor
        self._cursor = point
        if full_repaint:
            self.update()
            return
        region = QRegion()
        for rect in (
            *self._cursor_paint_rects(previous),
            *self._cursor_paint_rects(point),
        ):
            if rect.isValid():
                region = region.united(rect)
        if region.isEmpty():
            self.update()
        else:
            self.update(region)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._live_enabled:
            exclude_window_from_capture(self)
            self._live_timer.start()
        global_point = QCursor.pos()
        self._update_cursor(
            QPointF(global_point - self._frame.geometry.topLeft()))
        self.raise_()
        self.activateWindow()
        self.setFocus(Qt.FocusReason.ActiveWindowFocusReason)

    def hideEvent(self, event) -> None:
        self._live_timer.stop()
        super().hideEvent(event)

    def _refresh_live_frame(self, *, sync_cursor: bool = True) -> None:
        if (
            not self._live_enabled
            or self._finished
            or self._live_frame_provider is None
        ):
            return
        try:
            frame = self._live_frame_provider()
        except (OSError, RuntimeError, ValueError):
            self._live_timer.stop()
            return
        if frame.image.isNull():
            return
        self._frame = frame
        self._image = frame.image
        if self.geometry() != frame.geometry:
            self.setGeometry(frame.geometry)
        if sync_cursor:
            global_point = QCursor.pos()
            self._update_cursor(
                QPointF(global_point - frame.geometry.topLeft()),
                full_repaint=True,
            )
        else:
            self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        self._update_cursor(event.position())

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.RightButton:
            self.cancel()
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return
        if self._live_enabled:
            self._refresh_live_frame(sync_cursor=False)
        self._update_cursor(event.position())
        color = self.color_at(self._cursor)
        if color is None:
            self.cancel()
            return
        value = format_picker_color(color, self._output_format)
        self._finished = True
        self.color_picked.emit(value, QColor(color))
        self.close()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.cancel()
            return
        super().keyPressEvent(event)

    def cancel(self) -> None:
        if self._finished:
            return
        self._finished = True
        self.canceled.emit()
        self.close()

    def closeEvent(self, event) -> None:
        self._live_timer.stop()
        if not self._finished:
            self._finished = True
            self.canceled.emit()
        super().closeEvent(event)

    def _magnifier_rect(self, size: int) -> QRect:
        x = self._cursor.x() + 22
        y = self._cursor.y() + 22
        if x + size > self.width() - 10:
            x = self._cursor.x() - size - 22
        if y + size + 42 > self.height() - 10:
            y = self._cursor.y() - size - 64
        x = max(10, min(x, self.width() - size - 10))
        y = max(10, min(y, self.height() - size - 42))
        return QRect(x, y, size, size)

    def _paint_magnifier(self, painter: QPainter) -> None:
        cells, size = picker_magnifier_geometry(self._zoom)
        target = self._magnifier_rect(size)
        painter.setRenderHint(
            QPainter.RenderHint.SmoothPixmapTransform,
            False,
        )
        painter.setPen(QPen(QColor("#F8FAFC"), 2))
        painter.setBrush(QColor("#111827"))
        painter.drawRoundedRect(target.adjusted(-2, -2, 2, 2), 7, 7)
        source_image, source, ratio = self._frame.magnifier_source(
            self._cursor,
            cells,
        )
        painter.save()
        painter.setClipRect(target)
        if (
            source_image is not None
            and not source_image.isNull()
            and source.isValid()
        ):
            painter.drawImage(target, source_image, source)
        painter.restore()
        cell = size / max(1, source.width())
        highlight = max(1.0, cell * ratio)
        center = QRectF(target).center()
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor("#2B9AF3"), 2))
        painter.drawRect(
            QRectF(
                center.x() - highlight / 2.0,
                center.y() - highlight / 2.0,
                highlight,
                highlight,
            )
        )

    def _paint_color_badge(
        self,
        painter: QPainter,
        target: QRect,
        color: QColor,
    ) -> None:
        value = format_picker_color(color, "hex")
        rgb = (
            f"RGB {color.red()}, {color.green()}, {color.blue()}")
        text = f"{value}  {rgb}"
        font = QFont("Microsoft YaHei UI", 9)
        painter.setFont(font)
        metrics = QFontMetrics(font)
        width = min(
            self.width() - 20,
            max(target.width(), metrics.horizontalAdvance(text) + 20),
        )
        info = QRect(target.left(), target.bottom() + 8, width, 31)
        if info.right() > self.width() - 10:
            info.moveRight(self.width() - 10)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(17, 24, 39, 238))
        painter.drawRoundedRect(info, 5, 5)
        painter.setPen(QColor("#F8FAFC"))
        painter.drawText(
            info.adjusted(8, 0, -8, 0),
            Qt.AlignmentFlag.AlignVCenter,
            text,
        )

    def paintEvent(self, event) -> None:
        del event
        painter = QPainter(self)
        if not self._frame.paint_desktop(painter, smooth=True):
            painter.drawImage(self.rect(), self._image)
        if not self.rect().contains(self._cursor):
            painter.end()
            return

        painter.setPen(QPen(QColor(43, 154, 243, 220), 1))
        painter.drawLine(
            QPoint(self._cursor.x(), 0),
            QPoint(self._cursor.x(), self.height()),
        )
        painter.drawLine(
            QPoint(0, self._cursor.y()),
            QPoint(self.width(), self._cursor.y()),
        )
        painter.setPen(QPen(QColor("#FFFFFF"), 2))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(self._cursor, 7, 7)

        font = QFont("Microsoft YaHei UI", 9)
        painter.setFont(font)
        hint = "移动鼠标查看像素，单击复制颜色 · Esc/右键取消"
        metrics = QFontMetrics(font)
        hint_rect = QRect(
            max(10, (self.width() - metrics.horizontalAdvance(hint) - 24) // 2),
            12,
            metrics.horizontalAdvance(hint) + 24,
            31,
        )
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(17, 24, 39, 230))
        painter.drawRoundedRect(hint_rect, 6, 6)
        painter.setPen(QColor("#F8FAFC"))
        painter.drawText(
            hint_rect,
            Qt.AlignmentFlag.AlignCenter,
            hint,
        )

        color = self.color_at(self._cursor)
        if color is None:
            return
        self._paint_magnifier(painter)
        _cells, size = picker_magnifier_geometry(self._zoom)
        self._paint_color_badge(
            painter,
            self._magnifier_rect(size),
            color,
        )

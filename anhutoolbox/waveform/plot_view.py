"""Custom QPainter waveform plot (no external plotting dependency)."""

from __future__ import annotations

import math

import numpy as np
from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QPainter,
    QPen,
    QPolygonF,
)
from PySide6.QtWidgets import QSizePolicy, QWidget

from ..ui.ui_tokens import (
    COLOR_BORDER,
    COLOR_BORDER_STRONG,
    COLOR_DIVIDER,
    COLOR_PRIMARY_SOFT,
    COLOR_SURFACE,
    COLOR_TEXT_MUTED,
    COLOR_TEXT_SECONDARY,
    FONT_UI,
)
from .presets import X_AXIS_TIME


def _format_tick_number(value: float) -> str:
    if value == 0:
        return "0"
    absolute = abs(value)
    if absolute >= 1e6 or absolute < 1e-3:
        return f"{value:.3g}"
    return f"{value:.6g}"


def _format_time_tick(value_seconds: float, step_seconds: float) -> str:
    step = abs(step_seconds)
    if step >= 10:
        return f"{value_seconds:.0f}s"
    if step >= 1:
        return f"{value_seconds:.1f}s"
    if step >= 0.1:
        return f"{value_seconds:.2f}s"
    if step >= 0.01:
        return f"{value_seconds:.3f}s"
    return f"{value_seconds:.4f}s"


class WaveformPlot(QWidget):
    """Viewport in absolute frame indices with wheel zoom / drag pan."""

    follow_changed = Signal(bool)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._session = None
        self._group = ""
        self._x_mode = "index"
        self._dt_ms = 10.0
        self._default_span = 2000.0
        self._span = 2000.0
        self._view_start = 0.0
        self._view_end = 2000.0
        self._auto_y = True
        self._follow = True
        self._frozen = False
        self._manual_y = (-1.0, 1.0)
        self._last_y_range = (-1.0, 1.0)
        self._empty_text = "等待波形数据..."
        self._drag_last = None
        self.last_render_info: dict = {}
        self.setMinimumSize(260, 150)
        self.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Expanding,
        )
        self.setMouseTracking(False)

    # ---------------- configuration ----------------
    def set_session(self, session) -> None:
        self._session = session
        self.update()

    def set_group(self, group: str) -> None:
        group = str(group or "")
        if group != self._group:
            self._group = group
            self.update()

    def set_x_options(self, x_mode: str, dt_ms: float) -> None:
        self._x_mode = "time" if x_mode == X_AXIS_TIME else "index"
        try:
            self._dt_ms = float(dt_ms)
        except (TypeError, ValueError):
            self._dt_ms = 10.0
        self.update()

    def set_visible_points(self, count: int) -> None:
        span = float(max(2, int(count)))
        self._default_span = span
        self._span = span
        self.update()

    def set_auto_y(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if not enabled and self._auto_y:
            self._manual_y = self._last_y_range
        self._auto_y = enabled
        self.update()

    def set_follow(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if enabled == self._follow:
            return
        self._follow = enabled
        self.update()

    def set_frozen(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if enabled == self._frozen:
            return
        if enabled:
            start, end = self._current_view()
            self._view_start = start
            self._view_end = end
            self._frozen = True
        else:
            self._frozen = False
        self.update()

    def set_empty_text(self, text: str) -> None:
        text = str(text or "")
        if text != self._empty_text:
            self._empty_text = text
            self.update()

    def reset_view(self) -> None:
        self._span = self._default_span
        if self._frozen:
            base, total = self._bounds()
            end = float(max(total, 2))
            self._view_end = end
            self._view_start = max(float(base), end - self._span)
        else:
            if not self._follow:
                self._follow = True
                self.follow_changed.emit(True)
        self.update()

    def is_following(self) -> bool:
        return self._follow

    def is_frozen(self) -> bool:
        return self._frozen

    # ---------------- view math ----------------
    def _bounds(self) -> tuple[int, int]:
        if self._session is None:
            return (0, 0)
        try:
            return self._session.stored_bounds(self._group)
        except Exception:
            return (0, 0)

    def _current_view(self) -> tuple[float, float]:
        base, total = self._bounds()
        return self._resolve_view(float(base), float(total))

    def _resolve_view(self, base: float, total: float) -> tuple[float, float]:
        span = max(2.0, self._span)
        if self._frozen:
            start = self._view_start
            end = self._view_end
            if end - start <= 1e-9:
                start = max(base, total - span)
                end = start + span
            return start, end
        if self._follow:
            if total <= 0:
                return 0.0, max(2.0, min(span, 2.0))
            end = float(max(total, 2.0))
            start = max(0.0, end - span)
            self._view_start = start
            self._view_end = end
            return start, end
        start = self._view_start
        end = self._view_end
        if end - start <= 1e-9:
            start = max(base, total - span)
            end = start + span
        if total > 0:
            span = max(2.0, end - start)
            start = self._clamp_start(start, span, base, total)
            end = start + span
            self._view_start = start
            self._view_end = end
        return start, end

    @staticmethod
    def _clamp_start(start: float, span: float, base: float, total: float) -> float:
        if total <= 0:
            return start
        if total - base <= span:
            return base
        return max(base, min(start, total - span))

    _RIGHT_MARGIN = 14.0
    _TOP_MARGIN = 12.0
    _BOTTOM_MARGIN = 28.0
    _EMPTY_BOTTOM_MARGIN = 1.0

    def _content_rect_for_left(
            self, left: float, bottom: float | None = None) -> QRectF:
        width = float(self.width())
        height = float(self.height())
        left = max(self._RIGHT_MARGIN, float(left))
        bottom = self._BOTTOM_MARGIN if bottom is None else float(bottom)
        return QRectF(
            left,
            self._TOP_MARGIN,
            max(1.0, width - left - self._RIGHT_MARGIN),
            max(1.0, height - self._TOP_MARGIN - bottom),
        )

    @staticmethod
    def _left_margin_for_range(y_low: float, y_high: float) -> float:
        font = QFont(FONT_UI)
        font.setPixelSize(10)
        metrics = QFontMetrics(font)
        widest = 0
        for index in range(5):
            fraction = index / 4.0
            value = y_high - (y_high - y_low) * fraction
            widest = max(
                widest,
                metrics.horizontalAdvance(_format_tick_number(value)),
            )
        # Y 刻度文字绘制在绘图区左侧(留 8px 间隙), 左侧只预留实际需要的宽度;
        # 没有数据时不画刻度, 左右间距保持一致。
        return max(
            WaveformPlot._RIGHT_MARGIN,
            float(widest) + 12.0,
        )

    def _content_rect(self) -> QRectF:
        if self.last_render_info.get("points", 0) > 0:
            y_low, y_high = self._last_y_range
            left = self._left_margin_for_range(y_low, y_high)
            bottom = self._BOTTOM_MARGIN
        else:
            # 没有数据和 X 轴刻度时不需要底部文字留白, 绘图区一直延伸到底,
            # 与右侧通道表底边对齐。
            left = self._RIGHT_MARGIN
            bottom = self._EMPTY_BOTTOM_MARGIN
        return self._content_rect_for_left(left, bottom=bottom)

    # ---------------- interaction ----------------
    def wheelEvent(self, event) -> None:
        base, total = self._bounds()
        if total <= 0 or event.angleDelta().y() == 0:
            event.ignore()
            return
        step = event.angleDelta().y()
        factor = 0.8 if step > 0 else 1.25
        start, end = self._resolve_view(float(base), float(total))
        rect = self._content_rect()
        x = float(event.position().x())
        fraction = (x - rect.left()) / max(1.0, rect.width())
        fraction = max(0.0, min(1.0, fraction))
        anchor = start + fraction * (end - start)
        new_span = max(2.0, min(5_000_000.0, (end - start) * factor))
        new_start = anchor - fraction * new_span
        if self._follow:
            self._follow = False
            self.follow_changed.emit(False)
        if self._frozen:
            self._frozen = True
        self._span = new_span
        self._view_start = new_start
        self._view_end = new_start + new_span
        if not self._frozen:
            clamped = self._clamp_start(
                new_start, new_span, float(base), float(total))
            self._view_start = clamped
            self._view_end = clamped + new_span
        self.update()
        event.accept()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_last = event.position()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._drag_last is None:
            super().mouseMoveEvent(event)
            return
        pos = event.position()
        delta_x = float(pos.x() - self._drag_last.x())
        self._drag_last = pos
        if abs(delta_x) < 1e-6:
            return
        base, total = self._bounds()
        if total <= 0:
            return
        start, end = self._resolve_view(float(base), float(total))
        span = end - start
        rect = self._content_rect()
        shift = -delta_x * span / max(1.0, rect.width())
        new_start = start + shift
        if self._follow:
            self._follow = False
            self.follow_changed.emit(False)
        if not self._frozen:
            new_start = self._clamp_start(
                new_start, span, float(base), float(total))
        self._view_start = new_start
        self._view_end = new_start + span
        self.update()
        event.accept()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._drag_last is not None:
            self._drag_last = None
            self.unsetCursor()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.reset_view()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    # ---------------- painting ----------------
    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.fillRect(self.rect(), QColor(COLOR_SURFACE))
        empty_rect = self._content_rect_for_left(
            self._RIGHT_MARGIN, bottom=self._EMPTY_BOTTOM_MARGIN)
        rect = self._content_rect()
        base, total = self._bounds()
        start, end = self._resolve_view(float(base), float(total))
        self.last_render_info = {
            "start": start,
            "end": end,
            "y_min": 0.0,
            "y_max": 0.0,
            "visible_channels": [],
            "points": 0,
            "left": empty_rect.left(),
            "right": self.width() - empty_rect.right(),
            "bottom": self.height() - empty_rect.bottom(),
        }
        if self._session is None or total <= 0:
            self._draw_axes_frame(painter, empty_rect)
            self._draw_center_message(painter, empty_rect, self._empty_text)
            painter.end()
            return
        max_points = max(400, min(8000, int(rect.width() * 2.2)))
        waveform = self._session.view_data(
            self._group, start, end, max_points=max_points)
        if waveform is None:
            self._draw_axes_frame(painter, empty_rect)
            self._draw_center_message(painter, empty_rect, "等待有效数据...")
            painter.end()
            return
        channel_count = min(waveform.channel_count, waveform.values.shape[0])
        metas = self._session.channel_meta(self._group)
        while len(metas) < channel_count:
            metas.append({
                "name": f"CH{len(metas) + 1}",
                "color": "#0078D4",
                "visible": True,
                "scale": 1.0,
                "offset": 0.0,
            })
        visible_channels: list[tuple[int, dict, np.ndarray]] = []
        y_min = math.inf
        y_max = -math.inf
        for index in range(channel_count):
            meta = metas[index]
            if not meta.get("visible", True):
                continue
            try:
                scale = float(meta.get("scale", 1.0))
            except (TypeError, ValueError):
                scale = 1.0
            try:
                offset = float(meta.get("offset", 0.0))
            except (TypeError, ValueError):
                offset = 0.0
            data = waveform.values[index].astype(np.float64, copy=True)
            if scale != 1.0:
                data *= scale
            if offset != 0.0:
                data += offset
            finite = np.isfinite(data)
            if not finite.any():
                visible_channels.append((index, meta, data))
                continue
            local_min = float(data[finite].min())
            local_max = float(data[finite].max())
            if local_min < y_min:
                y_min = local_min
            if local_max > y_max:
                y_max = local_max
            visible_channels.append((index, meta, data))
        if not visible_channels:
            self._draw_axes_frame(painter, empty_rect)
            self._draw_center_message(
                painter, empty_rect, "没有可显示的通道")
            painter.end()
            return
        if not math.isfinite(y_min) or not math.isfinite(y_max):
            self._draw_axes_frame(painter, empty_rect)
            self._draw_center_message(
                painter, empty_rect, "等待有效数据...")
            painter.end()
            return
        if self._auto_y:
            span_y = y_max - y_min
            if span_y <= 1e-12:
                pad = max(0.5, abs(y_max) * 0.1)
            else:
                pad = span_y * 0.06
            y_low = y_min - pad
            y_high = y_max + pad
            self._last_y_range = (y_low, y_high)
        else:
            y_low, y_high = self._manual_y
            if abs(y_high - y_low) <= 1e-12:
                y_low -= 1.0
                y_high += 1.0
        rect = self._content_rect_for_left(
            self._left_margin_for_range(y_low, y_high))
        self.last_render_info["y_min"] = float(y_low)
        self.last_render_info["y_max"] = float(y_high)
        self.last_render_info["visible_channels"] = [
            int(index) for index, _meta, _data in visible_channels
        ]
        self.last_render_info["points"] = int(waveform.indices.size)
        self.last_render_info["left"] = rect.left()
        self.last_render_info["right"] = (
            self.width() - rect.right())
        self.last_render_info["bottom"] = (
            self.height() - rect.bottom())
        self._draw_grid_and_axes(
            painter, rect, start, end, y_low, y_high)
        x_span = max(1e-9, end - start)
        y_span = max(1e-12, y_high - y_low)
        plot_bottom = rect.top() + rect.height()

        def map_x(indices: np.ndarray) -> np.ndarray:
            return rect.left() + (indices.astype(np.float64) - start) / x_span * rect.width()

        def map_y(values: np.ndarray) -> np.ndarray:
            return plot_bottom - (values - y_low) / y_span * rect.height()

        painter.save()
        painter.setClipRect(rect)
        indices = waveform.indices
        for _index, meta, data in visible_channels:
            finite = np.isfinite(data)
            if not finite.any():
                continue
            color = QColor(str(meta.get("color") or "#0078D4"))
            if not color.isValid():
                color = QColor("#0078D4")
            pen = QPen(color, 1.5)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            px = map_x(indices)
            py = map_y(data)
            self._draw_segmented_polyline(painter, px, py, finite)
        painter.restore()
        # border + frozen badge
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(COLOR_BORDER), 1))
        painter.drawRect(rect)
        if self._frozen:
            self._draw_badge(painter, rect, "已冻结")
        painter.end()

    @staticmethod
    def _draw_segmented_polyline(
        painter: QPainter,
        px: np.ndarray,
        py: np.ndarray,
        finite: np.ndarray,
    ) -> None:
        if finite.all():
            points = [QPointF(float(x), float(y)) for x, y in zip(px, py)]
            if len(points) >= 2:
                painter.drawPolyline(QPolygonF(points))
            elif points:
                painter.drawPoint(points[0])
            return
        finite_indices = np.flatnonzero(finite)
        if finite_indices.size == 0:
            return
        # split into contiguous runs
        breaks = np.where(np.diff(finite_indices) > 1)[0]
        starts = np.concatenate(([0], breaks + 1))
        stops = np.concatenate((breaks + 1, [finite_indices.size]))
        for run_start, run_stop in zip(starts, stops):
            run = finite_indices[run_start:run_stop]
            if run.size == 1:
                index = int(run[0])
                painter.drawPoint(QPointF(float(px[index]), float(py[index])))
                continue
            points = [
                QPointF(float(px[int(i)]), float(py[int(i)]))
                for i in run
            ]
            painter.drawPolyline(QPolygonF(points))

    def _draw_axes_frame(self, painter: QPainter, rect: QRectF) -> None:
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(COLOR_BORDER), 1))
        painter.drawRect(rect)
        grid_pen = QPen(QColor(COLOR_DIVIDER), 1)
        painter.setPen(grid_pen)
        for index in range(1, 4):
            y = rect.top() + rect.height() * index / 4.0
            painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
        for index in range(1, 5):
            x = rect.left() + rect.width() * index / 5.0
            painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))

    def _draw_center_message(
        self, painter: QPainter, rect: QRectF, text: str) -> None:
        font = QFont(FONT_UI)
        font.setPixelSize(12)
        painter.setFont(font)
        painter.setPen(QColor(COLOR_TEXT_MUTED))
        painter.drawText(
            rect,
            int(Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap),
            text,
        )

    def _draw_badge(self, painter: QPainter, rect: QRectF, text: str) -> None:
        font = QFont(FONT_UI)
        font.setPixelSize(11)
        font.setBold(True)
        painter.setFont(font)
        metrics = painter.fontMetrics()
        width = metrics.horizontalAdvance(text) + 16
        height = 22
        badge = QRectF(rect.right() - width - 8, rect.top() + 8, width, height)
        painter.setPen(QPen(QColor("#B8D9F5"), 1))
        painter.setBrush(QColor(COLOR_PRIMARY_SOFT))
        painter.drawRoundedRect(badge, 4, 4)
        painter.setPen(QColor("#0067B8"))
        painter.drawText(badge, int(Qt.AlignmentFlag.AlignCenter), text)

    def _draw_grid_and_axes(
        self,
        painter: QPainter,
        rect: QRectF,
        x_start: float,
        x_end: float,
        y_low: float,
        y_high: float,
    ) -> None:
        font = QFont(FONT_UI)
        font.setPixelSize(10)
        painter.setFont(font)
        metrics = painter.fontMetrics()
        grid_pen = QPen(QColor("#E9EEF3"), 1)
        axis_pen = QPen(QColor(COLOR_BORDER_STRONG), 1)
        text_pen = QPen(QColor(COLOR_TEXT_SECONDARY))
        x_span = max(1e-9, x_end - x_start)
        x_intervals = 5
        y_intervals = 4
        # horizontal grid + y labels
        painter.setPen(grid_pen)
        for index in range(y_intervals + 1):
            fraction = index / y_intervals
            y = rect.top() + rect.height() * fraction
            painter.setPen(grid_pen)
            painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
            value = y_high - (y_high - y_low) * fraction
            label = _format_tick_number(value)
            text_width = metrics.horizontalAdvance(label)
            painter.setPen(text_pen)
            painter.drawText(
                QRectF(
                    rect.left() - text_width - 8,
                    y - metrics.height() / 2.0,
                    text_width + 4,
                    metrics.height(),
                ),
                int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                label,
            )
        # vertical grid + x labels
        if self._x_mode == X_AXIS_TIME:
            time_scale = max(0.0, self._dt_ms) / 1000.0
            step_seconds = x_span * time_scale / x_intervals
        else:
            step_seconds = 0.0
        for index in range(x_intervals + 1):
            fraction = index / x_intervals
            x = rect.left() + rect.width() * fraction
            painter.setPen(grid_pen)
            painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
            frame_index = x_start + x_span * fraction
            if self._x_mode == X_AXIS_TIME:
                label = _format_time_tick(
                    frame_index * max(0.0, self._dt_ms) / 1000.0,
                    step_seconds,
                )
            else:
                if x_span / x_intervals >= 1.0:
                    label = f"{int(round(frame_index))}"
                else:
                    label = f"{frame_index:.1f}"
            text_width = metrics.horizontalAdvance(label)
            painter.setPen(text_pen)
            painter.drawText(
                QRectF(
                    x - text_width / 2.0 - 4,
                    rect.bottom() + 6,
                    text_width + 8,
                    metrics.height(),
                ),
                int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop),
                label,
            )
        # axes frame
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(axis_pen)
        painter.drawLine(
            QPointF(rect.left(), rect.top()),
            QPointF(rect.left(), rect.bottom()),
        )
        painter.drawLine(
            QPointF(rect.left(), rect.bottom()),
            QPointF(rect.right(), rect.bottom()),
        )

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(640, 360)

"""Custom QPainter waveform plot (no external plotting dependency)."""

from __future__ import annotations

import math

import numpy as np
from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QAction,
    QColor,
    QFont,
    QFontMetrics,
    QIcon,
    QPainter,
    QPen,
    QPixmap,
    QPolygonF,
)
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QMenu,
    QSizePolicy,
    QToolButton,
    QWidget,
    QWidgetAction,
)

from ..ui.styles import prepare_menu
from ..ui.ui_tokens import (
    COLOR_BORDER,
    COLOR_BORDER_STRONG,
    COLOR_DIVIDER,
    COLOR_PRIMARY,
    COLOR_PRIMARY_SOFT,
    COLOR_SURFACE,
    COLOR_TEXT_MUTED,
    COLOR_TEXT_SECONDARY,
    FONT_UI,
)
from .presets import X_AXIS_TIME, X_AXIS_TIME_MS


def _format_y_tick(value: float, decimals: int = 3) -> str:
    decimals = max(0, min(8, int(decimals)))
    if not math.isfinite(value):
        return "--"
    if abs(value) < 0.5 * (10.0 ** -decimals):
        value = 0.0
    return f"{value:.{decimals}f}"


def _format_hover_number(value: float) -> str:
    if not math.isfinite(value):
        return "--"
    if value == 0:
        return "0"
    if abs(value) >= 1e12 or abs(value) < 1e-6:
        return f"{value:.9g}"
    text = f"{value:.6f}".rstrip("0").rstrip(".")
    return text or "0"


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


def _format_ms_tick(value_ms: float, step_ms: float) -> str:
    step = abs(step_ms)
    if step >= 1:
        decimals = 0
    elif step >= 0.1:
        decimals = 1
    elif step >= 0.01:
        decimals = 2
    else:
        decimals = 3
    if abs(value_ms) < 0.5 * (10.0 ** -decimals):
        value_ms = 0.0
    return f"{value_ms:.{decimals}f} ms"


class WaveformPlot(QWidget):
    """Viewport in absolute frame indices with wheel zoom / drag pan."""

    follow_changed = Signal(bool)
    auto_y_changed = Signal(bool)
    channel_visibility_changed = Signal()
    channels_changed = Signal()
    y_axis_prefs_changed = Signal()
    activated = Signal()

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
        self._y_decimals = 3
        self._y_axis_visible = True
        self._channel_indices = None
        self._active = False
        self._multi_plot = False
        self._hover_pos = None
        self._hover_readout = None
        self._empty_text = "等待波形数据..."
        self._drag_last = None
        self.last_render_info: dict = {}
        self.setMinimumSize(260, 150)
        self.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Expanding,
        )
        self.setMouseTracking(True)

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
        mode = str(x_mode or "")
        if mode == X_AXIS_TIME:
            self._x_mode = "time"
        elif mode == X_AXIS_TIME_MS:
            self._x_mode = "time_ms"
        else:
            self._x_mode = "index"
        try:
            self._dt_ms = float(dt_ms)
        except (TypeError, ValueError):
            self._dt_ms = 10.0
        self.update()

    def set_y_decimals(self, decimals: int) -> None:
        try:
            decimals = int(decimals)
        except (TypeError, ValueError):
            decimals = 3
        decimals = max(0, min(8, decimals))
        if decimals == self._y_decimals:
            return
        self._y_decimals = decimals
        self.update()
        self.y_axis_prefs_changed.emit()

    def y_decimals(self) -> int:
        return self._y_decimals

    def set_y_axis_visible(self, visible: bool) -> None:
        visible = bool(visible)
        if visible == self._y_axis_visible:
            return
        self._y_axis_visible = visible
        self.update()
        self.y_axis_prefs_changed.emit()

    def y_axis_visible(self) -> bool:
        return self._y_axis_visible

    def set_channel_indices(self, indices, *, notify: bool = True) -> None:
        if indices is None:
            normalized = None
        else:
            if not isinstance(indices, (list, tuple, set)):
                normalized = None
            else:
                values: list[int] = []
                for item in indices:
                    try:
                        index = int(item)
                    except (TypeError, ValueError, OverflowError):
                        continue
                    if 0 <= index < 256 and index not in values:
                        values.append(index)
                normalized = sorted(values)
        if normalized == self._channel_indices:
            return
        self._channel_indices = normalized
        self.update()
        if notify:
            self.channels_changed.emit()
            self.channel_visibility_changed.emit()

    def channel_indices(self):
        if self._channel_indices is None:
            return None
        return list(self._channel_indices)

    def set_active(self, active: bool) -> None:
        active = bool(active)
        if active == self._active:
            return
        self._active = active
        self.update()

    def is_active(self) -> bool:
        return self._active

    def set_multi_plot(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if enabled == self._multi_plot:
            return
        self._multi_plot = enabled
        self.update()

    def auto_y_enabled(self) -> bool:
        return self._auto_y

    def hover_readout(self) -> dict | None:
        return (
            dict(self._hover_readout)
            if isinstance(self._hover_readout, dict)
            else None
        )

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

    def _left_margin_for_range(self, y_low: float, y_high: float) -> float:
        if not self._y_axis_visible:
            return self._RIGHT_MARGIN
        font = QFont(FONT_UI)
        font.setPixelSize(10)
        metrics = QFontMetrics(font)
        widest = 0
        for index in range(5):
            fraction = index / 4.0
            value = y_high - (y_high - y_low) * fraction
            widest = max(
                widest,
                metrics.horizontalAdvance(
                    _format_y_tick(value, self._y_decimals)),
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

    # ---------------- context menu / y-axis controls ----------------
    @staticmethod
    def _color_dot_icon(color_text: str, checked: bool = False) -> QIcon:
        color = QColor(str(color_text or "#0078D4"))
        if not color.isValid():
            color = QColor("#0078D4")
        # 原生 QMenu 在带图标的 checkable action 上不会绘制勾选标记，
        # 因此把颜色圆点和勾选标记合成同一个图标，确保用户能看出该图
        # 已选择了哪些 Y 轴。
        pixmap = QPixmap(26, 16)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawEllipse(QRectF(2.0, 4.0, 8.0, 8.0))
        if checked:
            pen = QPen(QColor(COLOR_PRIMARY), 2.0)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.drawPolyline(QPolygonF([
                QPointF(13.0, 8.0),
                QPointF(16.0, 11.0),
                QPointF(22.0, 4.0),
            ]))
        painter.end()
        return QIcon(pixmap)

    def _selected_channels_summary(self, metas) -> str:
        selected = (
            set(range(len(metas)))
            if self._channel_indices is None
            else set(self._channel_indices)
        )
        total = set(range(len(metas)))
        if not metas or not selected:
            text = "未选择 Y 轴"
        elif selected == total:
            text = "已选 Y 轴：全部"
        else:
            names = [
                str(meta.get("name") or f"CH{index + 1}")
                for index, meta in enumerate(metas)
                if index in selected
            ]
            if not names:
                text = "未选择 Y 轴"
            else:
                if len(names) > 5:
                    names = names[:5] + ["…"]
                text = "已选 Y 轴：" + "、".join(names)
        return text

    def _set_channel_selected(self, index: int, selected: bool) -> None:
        if self._session is None:
            return
        meta = self._session.channel_meta(self._group)
        if index < 0 or index >= len(meta):
            return
        if self._channel_indices is None:
            current = set(range(len(meta)))
        else:
            current = set(self._channel_indices)
        if selected:
            current.add(index)
        else:
            current.discard(index)
        if (
            current == set(range(len(meta)))
            and not self._multi_plot
        ):
            target = None
        else:
            target = sorted(current)
        self.set_channel_indices(target)

    def _set_auto_y_from_menu(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if enabled == self._auto_y:
            return
        self.set_auto_y(enabled)
        self.auto_y_changed.emit(enabled)

    def _create_context_menu(self) -> QMenu:
        menu = prepare_menu(QMenu(self))
        y_menu = menu.addMenu("Y轴")

        decimal_row = QWidget()
        decimal_layout = QHBoxLayout(decimal_row)
        decimal_layout.setContentsMargins(12, 4, 8, 4)
        decimal_layout.setSpacing(4)
        decimal_label = QLabel("波形图Y轴小数位数：")
        decimal_layout.addWidget(decimal_label)
        decimal_layout.addStretch(1)
        minus_button = QToolButton()
        minus_button.setText("−")
        minus_button.setToolTip("减少小数位数")
        plus_button = QToolButton()
        plus_button.setText("+")
        plus_button.setToolTip("增加小数位数")
        button_style = (
            "QToolButton{background:transparent;border:none;color:#0078D4;"
            "font-weight:700;font-size:13px;padding:0;}"
            "QToolButton:hover{background:#EAF4FF;border-radius:4px;}"
            "QToolButton:disabled{color:#B8C4D0;}"
        )
        for button in (minus_button, plus_button):
            button.setFixedSize(20, 20)
            button.setAutoRaise(True)
            button.setStyleSheet(button_style)
        value_label = QLabel(str(self._y_decimals))
        value_label.setMinimumWidth(14)
        value_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        decimal_layout.addWidget(minus_button)
        decimal_layout.addWidget(value_label)
        decimal_layout.addWidget(plus_button)
        decimal_action = QWidgetAction(y_menu)
        decimal_action.setDefaultWidget(decimal_row)
        y_menu.addAction(decimal_action)

        def change_decimals(delta: int) -> None:
            target = max(0, min(8, self._y_decimals + int(delta)))
            if target == self._y_decimals:
                return
            self._y_decimals = target
            value_label.setText(str(target))
            minus_button.setEnabled(target > 0)
            plus_button.setEnabled(target < 8)
            self.update()
            self.y_axis_prefs_changed.emit()

        minus_button.setEnabled(self._y_decimals > 0)
        plus_button.setEnabled(self._y_decimals < 8)
        minus_button.clicked.connect(
            lambda _checked=False: change_decimals(-1))
        plus_button.clicked.connect(
            lambda _checked=False: change_decimals(1))

        hide_action = QAction("隐藏 Y 轴", y_menu)
        hide_action.setCheckable(True)
        hide_action.setChecked(not self._y_axis_visible)
        hide_action.toggled.connect(
            lambda checked: self.set_y_axis_visible(not checked))
        y_menu.addAction(hide_action)
        y_menu.addSeparator()

        metas = (
            self._session.channel_meta(self._group)
            if self._session is not None else []
        )
        if self._channel_indices is None:
            selected_channels = set(range(len(metas)))
        else:
            selected_channels = set(self._channel_indices)
        summary_action = QAction(
            self._selected_channels_summary(metas), y_menu)
        summary_action.setEnabled(False)
        y_menu.addAction(summary_action)
        all_action = QAction("All", y_menu)
        all_action.setCheckable(True)
        all_action.setChecked(
            bool(metas)
            and all(
                channel_index in selected_channels
                for channel_index in range(len(metas))
            )
        )

        def toggle_all_channels(checked: bool) -> None:
            if checked:
                target = (
                    sorted(range(len(metas)))
                    if self._multi_plot else None
                )
            else:
                target = []
            self.set_channel_indices(target)
            summary_action.setText(
                self._selected_channels_summary(metas))

        all_action.toggled.connect(toggle_all_channels)
        y_menu.addAction(all_action)
        for channel_index, meta in enumerate(metas):
            name = str(
                meta.get("name") or f"CH{channel_index + 1}")
            color = meta.get("color")
            action = QAction(
                self._color_dot_icon(
                    color, channel_index in selected_channels),
                name,
                y_menu,
            )
            action.setCheckable(True)
            action.setChecked(channel_index in selected_channels)
            action.setData(channel_index)

            def toggle_channel(
                    checked: bool,
                    idx: int = channel_index,
                    act: QAction = action,
                    color_text: str = color,
            ) -> None:
                act.setIcon(
                    self._color_dot_icon(color_text, checked))
                self._set_channel_selected(idx, checked)
                summary_action.setText(
                    self._selected_channels_summary(metas))

            action.toggled.connect(toggle_channel)
            y_menu.addAction(action)

        auto_action = QAction("自动 Y", menu)
        auto_action.setCheckable(True)
        auto_action.setChecked(self._auto_y)
        auto_action.toggled.connect(self._set_auto_y_from_menu)
        menu.addAction(auto_action)
        reset_action = menu.addAction("重置视图")
        reset_action.triggered.connect(self.reset_view)
        return menu

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        self.activated.emit()
        self._hover_pos = None
        self._hover_readout = None
        self.update()
        menu = self._create_context_menu()
        menu.exec(event.globalPos())
        event.accept()

    # ---------------- interaction ----------------
    def wheelEvent(self, event) -> None:
        self.activated.emit()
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
            self.activated.emit()
            self._drag_last = event.position()
            self._hover_pos = None
            self._hover_readout = None
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            self.update()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._drag_last is None:
            self._hover_pos = event.position()
            self.update()
            event.accept()
            return
        self._hover_pos = None
        self._hover_readout = None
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
            self._hover_pos = event.position()
            self.unsetCursor()
            self.update()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hover_pos = None
        self._hover_readout = None
        self.update()
        super().leaveEvent(event)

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
        self._hover_readout = None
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
            self._draw_widget_border(painter)
            painter.end()
            return
        max_points = max(400, min(8000, int(rect.width() * 2.2)))
        waveform = self._session.view_data(
            self._group, start, end, max_points=max_points)
        if waveform is None:
            self._draw_axes_frame(painter, empty_rect)
            self._draw_center_message(painter, empty_rect, "等待有效数据...")
            self._draw_widget_border(painter)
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
        selected_channels = (
            None if self._channel_indices is None
            else set(self._channel_indices)
        )
        y_min = math.inf
        y_max = -math.inf
        for index in range(channel_count):
            if (
                selected_channels is not None
                and index not in selected_channels
            ):
                continue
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
            self._draw_widget_border(painter)
            painter.end()
            return
        if not math.isfinite(y_min) or not math.isfinite(y_max):
            self._draw_axes_frame(painter, empty_rect)
            self._draw_center_message(
                painter, empty_rect, "等待有效数据...")
            self._draw_widget_border(painter)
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

        hover = self._hover_data(
            rect, start, end, y_low, y_high, visible_channels)
        self._hover_readout = hover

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
        if self._frozen:
            self._draw_badge(painter, rect, "已冻结")
        if hover is not None:
            self._draw_hover_overlay(painter, rect, hover)
        self._draw_widget_border(painter)
        painter.end()

    def _draw_widget_border(self, painter: QPainter) -> None:
        rect = QRectF(self.rect()).adjusted(1.0, 1.0, -1.0, -1.0)
        if rect.width() <= 0 or rect.height() <= 0:
            return
        painter.save()
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if self._active and self._multi_plot:
            painter.setPen(QPen(QColor(COLOR_PRIMARY), 2.0))
        else:
            painter.setPen(QPen(QColor(COLOR_BORDER), 1.0))
        painter.drawRect(rect)
        painter.restore()

    def _format_hover_x(self, index: int) -> str:
        if self._x_mode == "time":
            seconds = float(index) * max(0.0, self._dt_ms) / 1000.0
            return "X: {} s".format(_format_hover_number(seconds))
        if self._x_mode == "time_ms":
            milliseconds = float(index) * max(0.0, self._dt_ms)
            return "X: {} ms".format(
                _format_hover_number(milliseconds))
        return "X: 帧 {}".format(int(index))

    def _hover_data(
        self,
        rect: QRectF,
        start: float,
        end: float,
        y_low: float,
        y_high: float,
        visible_channels,
    ):
        pos = self._hover_pos
        if (
            pos is None
            or self._session is None
            or not rect.contains(pos)
        ):
            return None
        x_span = max(1e-9, end - start)
        fraction = (float(pos.x()) - rect.left()) / max(1.0, rect.width())
        fraction = max(0.0, min(1.0, fraction))
        frame = start + fraction * x_span
        base, total = self._bounds()
        if total <= base:
            return None
        index = int(round(frame))
        index = max(int(base), min(int(total) - 1, index))
        try:
            sample = self._session.sample_at(self._group, index)
        except Exception:
            sample = None
        if sample is None:
            return None
        _timestamp, raw_values = sample
        y_span = max(1e-12, y_high - y_low)
        plot_bottom = rect.top() + rect.height()
        points = []
        for channel_index, meta, _data in visible_channels:
            if channel_index < 0 or channel_index >= len(raw_values):
                continue
            try:
                scale = float(meta.get("scale", 1.0))
            except (TypeError, ValueError):
                scale = 1.0
            try:
                offset = float(meta.get("offset", 0.0))
            except (TypeError, ValueError):
                offset = 0.0
            value = float(raw_values[channel_index]) * scale + offset
            if not math.isfinite(value):
                continue
            y = plot_bottom - (value - y_low) / y_span * rect.height()
            points.append((int(channel_index), meta, value, y))
        if not points:
            return None
        nearest = min(points, key=lambda item: abs(item[3] - pos.y()))
        x = rect.left() + (index - start) / x_span * rect.width()
        x = max(rect.left(), min(rect.right(), x))
        return {
            "index": index,
            "x": float(x),
            "x_text": self._format_hover_x(index),
            "channel": nearest[0],
            "name": str(
                nearest[1].get("name") or f"CH{nearest[0] + 1}"),
            "color": str(nearest[1].get("color") or "#0078D4"),
            "value": float(nearest[2]),
            "y": float(nearest[3]),
            "pos": (float(pos.x()), float(pos.y())),
            "values": [
                (int(item[0]), str(
                    item[1].get("name") or f"CH{item[0] + 1}"),
                 str(item[1].get("color") or "#0078D4"),
                 float(item[2]))
                for item in points
            ],
        }

    def _draw_hover_overlay(
        self,
        painter: QPainter,
        rect: QRectF,
        hover: dict,
    ) -> None:
        x = float(hover["x"])
        y = float(hover["y"])
        color = QColor(hover.get("color") or "#0078D4")
        if not color.isValid():
            color = QColor("#0078D4")
        painter.save()
        painter.setClipRect(rect)
        guide_pen = QPen(QColor(COLOR_BORDER_STRONG), 1, Qt.PenStyle.DashLine)
        painter.setPen(guide_pen)
        painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
        painter.setPen(QPen(color, 2.0))
        painter.setBrush(QColor(COLOR_SURFACE))
        painter.drawEllipse(QPointF(x, y), 4.0, 4.0)
        painter.restore()

        value_text = _format_hover_number(hover["value"])
        line_one = "{}: {}".format(hover["name"], value_text)
        line_two = str(hover.get("x_text") or "")
        font = QFont(FONT_UI)
        font.setPixelSize(11)
        painter.setFont(font)
        metrics = painter.fontMetrics()
        box_width = max(
            metrics.horizontalAdvance(line_one),
            metrics.horizontalAdvance(line_two),
        ) + 28.0
        box_height = float(metrics.height() * 2 + 12)
        px, py = hover["pos"]
        left = px + 14.0
        if left + box_width > self.width() - 6.0:
            left = px - box_width - 14.0
        top = py - box_height - 10.0
        if top < 4.0:
            top = py + 14.0
        left = max(4.0, min(left, self.width() - box_width - 4.0))
        top = max(4.0, min(top, self.height() - box_height - 4.0))
        box = QRectF(left, top, box_width, box_height)
        painter.setPen(QPen(QColor(COLOR_BORDER), 1.0))
        painter.setBrush(QColor(255, 255, 255, 242))
        painter.drawRoundedRect(box, 6.0, 6.0)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        dot_y = top + 8.0 + metrics.height() / 2.0
        painter.drawEllipse(QPointF(left + 11.0, dot_y), 3.5, 3.5)
        painter.setPen(QColor(COLOR_TEXT_SECONDARY))
        painter.drawText(
            QRectF(
                left + 20.0,
                top + 6.0,
                box_width - 26.0,
                metrics.height(),
            ),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            line_one,
        )
        painter.setPen(QColor(COLOR_TEXT_MUTED))
        painter.drawText(
            QRectF(
                left + 20.0,
                top + 6.0 + metrics.height(),
                box_width - 26.0,
                metrics.height(),
            ),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            line_two,
        )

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
            if not self._y_axis_visible:
                continue
            value = y_high - (y_high - y_low) * fraction
            label = _format_y_tick(value, self._y_decimals)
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
        step_seconds = 0.0
        step_ms = 0.0
        if self._x_mode == "time":
            time_scale = max(0.0, self._dt_ms) / 1000.0
            step_seconds = x_span * time_scale / x_intervals
        elif self._x_mode == "time_ms":
            step_ms = x_span * max(0.0, self._dt_ms) / x_intervals
        for index in range(x_intervals + 1):
            fraction = index / x_intervals
            x = rect.left() + rect.width() * fraction
            painter.setPen(grid_pen)
            painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
            frame_index = x_start + x_span * fraction
            if self._x_mode == "time":
                label = _format_time_tick(
                    frame_index * max(0.0, self._dt_ms) / 1000.0,
                    step_seconds,
                )
            elif self._x_mode == "time_ms":
                label = _format_ms_tick(
                    frame_index * max(0.0, self._dt_ms),
                    step_ms,
                )
            else:
                if x_span / x_intervals >= 1.0:
                    label = f"{int(round(frame_index))}"
                else:
                    label = f"{frame_index:.1f}"
            text_width = metrics.horizontalAdvance(label)
            label_left = x - text_width / 2.0 - 4
            label_left = max(
                2.0,
                min(label_left, self.width() - text_width - 10.0),
            )
            painter.setPen(text_pen)
            painter.drawText(
                QRectF(
                    label_left,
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
        if self._y_axis_visible:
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

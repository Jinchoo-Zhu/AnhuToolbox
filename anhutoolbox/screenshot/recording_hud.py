"""Floating controls shown while an area recording is active."""

from __future__ import annotations

import time

from PySide6.QtCore import QRect, QTimer, Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
)

from .monitors import exclude_window_from_capture


class RecordingBorder(QFrame):
    """Click-through outline that marks the exact area being recorded."""

    def __init__(self, region: QRect, parent=None) -> None:
        super().__init__(parent)
        margin = 4
        self._region = QRect(region)
        self.setObjectName("RecordingBorder")
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setGeometry(
            QRect(region).adjusted(-margin, -margin, margin, margin)
        )
        self.setStyleSheet(
            """
            QFrame#RecordingBorder {
                background: transparent;
                border: 3px solid #F43F5E;
                border-radius: 5px;
            }
            """
        )

    def showEvent(self, event) -> None:
        super().showEvent(event)
        exclude_window_from_capture(self)


def format_recording_duration(duration_ms: int) -> str:
    total_seconds = max(0, int(duration_ms)) // 1000
    hours, remainder = divmod(total_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours:
        return f"{hours:02d}:{minutes:02d}:{seconds:02d}"
    return f"{minutes:02d}:{seconds:02d}"


class RecordingHud(QFrame):
    """Compact topmost recording bar excluded from captures on Windows."""

    pause_requested = Signal()
    stop_requested = Signal()
    cancel_requested = Signal()

    def __init__(
        self,
        region: QRect,
        parent=None,
        *,
        show_border: bool = True,
    ) -> None:
        super().__init__(parent)
        self._region = QRect(region)
        self._border = (
            RecordingBorder(region, parent)
            if show_border
            else None
        )
        self._started = False
        self._paused = False
        self._stopping = False
        self._started_ns = 0
        self._pause_started_ns = 0
        self._paused_total_ns = 0
        self.setObjectName("RecordingHud")
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setStyleSheet(
            """
            QFrame#RecordingHud {
                background: #111827;
                border: 1px solid #334155;
                border-radius: 9px;
            }
            QFrame#RecordingHud QLabel { color: #E5E7EB; }
            QFrame#RecordingHud QLabel#RecordingState {
                color: #94A3B8;
                font-size: 12px;
            }
            QFrame#RecordingHud QLabel#RecordingClock {
                color: #F8FAFC;
                font-family: "Cascadia Mono", "Consolas";
                font-size: 15px;
                font-weight: 600;
            }
            QFrame#RecordingHud QPushButton {
                color: #E5E7EB;
                background: #1F2937;
                border: 1px solid #475569;
                border-radius: 4px;
                min-height: 28px;
                padding: 0 11px;
            }
            QFrame#RecordingHud QPushButton:disabled {
                color: #64748B;
                border-color: #334155;
            }
            """
        )

        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(10)

        dot = QLabel("●", self)
        dot.setStyleSheet("color: #EF4444; font-size: 15px;")
        layout.addWidget(dot)

        text_column = QVBoxLayout()
        text_column.setSpacing(0)
        title = QLabel("区域录屏", self)
        title.setStyleSheet("font-weight: 600;")
        self._state_label = QLabel("准备开始…", self)
        self._state_label.setObjectName("RecordingState")
        text_column.addWidget(title)
        text_column.addWidget(self._state_label)
        layout.addLayout(text_column)

        self._clock_label = QLabel("00:00", self)
        self._clock_label.setObjectName("RecordingClock")
        self._clock_label.setMinimumWidth(58)
        layout.addWidget(self._clock_label)

        self._pause_button = QPushButton("暂停", self)
        self._pause_button.setEnabled(False)
        self._pause_button.clicked.connect(self.pause_requested)
        layout.addWidget(self._pause_button)

        self._stop_button = QPushButton("停止", self)
        self._stop_button.setEnabled(False)
        self._stop_button.clicked.connect(self._request_stop)
        layout.addWidget(self._stop_button)

        self._cancel_button = QPushButton("取消", self)
        self._cancel_button.clicked.connect(self.cancel_requested)
        layout.addWidget(self._cancel_button)

        self._timer = QTimer(self)
        self._timer.setInterval(250)
        self._timer.timeout.connect(self._refresh_clock)
        self.adjustSize()
        self._place_near_region()

    @property
    def elapsed_ms(self) -> int:
        if not self._started:
            return 0
        now = self._pause_started_ns if self._paused else time.monotonic_ns()
        active_ns = max(0, now - self._started_ns - self._paused_total_ns)
        return active_ns // 1_000_000

    def _place_near_region(self) -> None:
        screen = QGuiApplication.screenAt(self._region.center())
        if screen is None:
            screen = QGuiApplication.primaryScreen()
        if screen is None:
            return
        available = screen.availableGeometry()
        width, height = self.width(), self.height()
        x = self._region.center().x() - width // 2
        x = max(available.left(), min(x, available.right() - width + 1))
        below = self._region.bottom() + 10
        above = self._region.top() - height - 10
        if below + height <= available.bottom() + 1:
            y = below
        elif above >= available.top():
            y = above
        else:
            y = available.top() + 24
        self.move(x, y)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        exclude_window_from_capture(self)
        if self._border is not None:
            self._border.show()
            self._border.raise_()

    def set_countdown(self, seconds: int) -> None:
        self._state_label.setText(f"{max(1, int(seconds))} 秒后开始录制")
        self._pause_button.setEnabled(False)
        self._stop_button.setEnabled(False)

    def set_started(self) -> None:
        if self._started:
            return
        self._started = True
        self._started_ns = time.monotonic_ns()
        self._state_label.setText("正在录制")
        self._pause_button.setEnabled(True)
        self._stop_button.setEnabled(True)
        self._timer.start()
        self._refresh_clock()

    def set_paused(self, paused: bool) -> None:
        paused = bool(paused)
        if not self._started or self._stopping or paused == self._paused:
            return
        now = time.monotonic_ns()
        if paused:
            self._pause_started_ns = now
            self._paused = True
            self._pause_button.setText("继续")
            self._state_label.setText("已暂停")
        else:
            self._paused_total_ns += max(
                0, now - self._pause_started_ns)
            self._pause_started_ns = 0
            self._paused = False
            self._pause_button.setText("暂停")
            self._state_label.setText("正在录制")
        self._refresh_clock()

    def set_stopping(self) -> None:
        self._stopping = True
        self._state_label.setText("正在保存录屏…")
        self._pause_button.setEnabled(False)
        self._stop_button.setEnabled(False)
        self._cancel_button.setEnabled(False)

    def set_warning(self, message: str) -> None:
        if not self._stopping and str(message).strip():
            self._state_label.setText(str(message).strip())

    def _request_stop(self) -> None:
        self.set_stopping()
        self.stop_requested.emit()

    def _refresh_clock(self) -> None:
        self._clock_label.setText(
            format_recording_duration(self.elapsed_ms))

    def closeEvent(self, event) -> None:
        self._timer.stop()
        if self._border is not None:
            border = self._border
            self._border = None
            border.close()
            border.deleteLater()
        super().closeEvent(event)

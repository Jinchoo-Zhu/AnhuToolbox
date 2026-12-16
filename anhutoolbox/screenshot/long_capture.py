"""Incremental row-overlap stitcher and automatic scrolling capture."""

from __future__ import annotations

import ctypes
import hashlib
import os
from ctypes import wintypes
from typing import Callable

from PySide6.QtCore import QObject, QPoint, QRect, QTimer, Qt, Signal
from PySide6.QtGui import QCursor, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
)

from .monitors import (
    capture_virtual_desktop,
    exclude_window_from_capture,
    logical_monitor_specs,
    logical_point_to_physical,
)


class LongCaptureError(RuntimeError):
    pass


MAX_CANVAS_ROWS = 32000
MAX_CANVAS_PIXELS = 40_000_000


def _row_signatures(image: QImage) -> list[bytes]:
    normalized = image.convertToFormat(QImage.Format.Format_RGB32)
    width = normalized.width()
    height = normalized.height()
    stride = normalized.bytesPerLine()
    data = memoryview(normalized.constBits()).cast("B")
    positions = sorted({
        min(width - 1, max(0, round(width * ratio)))
        for ratio in (0.03, 0.18, 0.34, 0.5, 0.66, 0.82, 0.97)
    })
    signatures = []
    for y in range(height):
        row_offset = y * stride
        sample = bytearray()
        for x in positions:
            offset = row_offset + x * 4
            sample.extend(data[offset:offset + 4])
        signatures.append(hashlib.blake2s(sample, digest_size=12).digest())
    return signatures


def _line_similarity(
    first: list[bytes],
    first_start: int,
    second: list[bytes],
    second_start: int,
    count: int,
) -> float:
    if count <= 0:
        return 1.0
    matches = 0
    for index in range(count):
        if (
            first[first_start + index]
            == second[second_start + index]
        ):
            matches += 1
    return matches / count


class ScrollStitcher:
    def __init__(self) -> None:
        self._width = 0
        self._rows = 0
        self._segments: list[QImage] = []
        self._hashes: list[bytes] = []
        self.frames_seen = 0
        self.last_overlap = 0

    @property
    def width(self) -> int:
        return self._width

    @property
    def row_count(self) -> int:
        return self._rows

    def append(self, frame: QImage) -> int:
        if frame.isNull():
            return 0
        frame = frame.convertToFormat(QImage.Format.Format_ARGB32)
        if self._width == 0:
            self._width = frame.width()
            self._rows = frame.height()
            self._segments.append(
                frame.copy(0, 0, self._width, self._rows))
            self._hashes = _row_signatures(frame)
            self.frames_seen = 1
            return self._rows
        if frame.width() != self._width:
            raise LongCaptureError("滚动截图各帧宽度不一致")
        signatures = _row_signatures(frame)
        candidate_positions = [
            index
            for index in range(max(0, self._rows - 6000), self._rows)
            if self._hashes[index] == signatures[0]
        ]
        best_start = None
        best_overlap = 0
        for candidate in reversed(candidate_positions):
            overlap = self._rows - candidate
            if overlap < 16:
                continue
            similarity = _line_similarity(
                self._hashes,
                candidate,
                signatures,
                0,
                min(overlap, len(signatures)),
            )
            if similarity >= 0.985 and overlap > best_overlap:
                best_start = candidate
                best_overlap = overlap
        self.frames_seen += 1
        self.last_overlap = best_overlap
        if best_start is None:
            added = frame.height()
            start_y = 0
        else:
            overlap = min(best_overlap, frame.height())
            added = frame.height() - overlap
            start_y = overlap
        if start_y >= frame.height() or added <= 2:
            return 0
        new_rows = self._rows + added
        if new_rows > MAX_CANVAS_ROWS:
            raise LongCaptureError(
                f"长截图高度超过 {MAX_CANVAS_ROWS} 像素限制")
        if new_rows * self._width > MAX_CANVAS_PIXELS:
            raise LongCaptureError("长截图超过 4000 万像素限制")
        segment = frame.copy(
            0, start_y, self._width, frame.height() - start_y)
        self._segments.append(segment)
        self._hashes.extend(signatures[start_y:])
        self._rows = new_rows
        return added

    def prepend(self, frame: QImage) -> int:
        """Add rows above the canvas when the user scrolls upward."""

        if frame.isNull():
            return 0
        frame = frame.convertToFormat(QImage.Format.Format_ARGB32)
        if self._width == 0:
            return self.append(frame)
        if frame.width() != self._width:
            raise LongCaptureError("滚动截图各帧宽度不一致")
        signatures = _row_signatures(frame)
        best_start = None
        best_overlap = 0
        candidate_start = max(0, len(signatures) - 6000)
        for start in range(candidate_start, max(0, len(signatures) - 15)):
            if signatures[start] != self._hashes[0]:
                continue
            overlap = min(len(signatures) - start, self._rows)
            similarity = _line_similarity(
                signatures,
                start,
                self._hashes,
                0,
                overlap,
            )
            if similarity >= 0.985 and overlap > best_overlap:
                best_start = start
                best_overlap = overlap
        self.frames_seen += 1
        self.last_overlap = best_overlap
        if best_start is None:
            added = frame.height()
            start = added
        else:
            added = best_start
            start = added
        if added <= 2:
            return 0
        new_rows = self._rows + added
        if new_rows > MAX_CANVAS_ROWS:
            raise LongCaptureError(
                f"长截图高度超过 {MAX_CANVAS_ROWS} 像素限制")
        if new_rows * self._width > MAX_CANVAS_PIXELS:
            raise LongCaptureError("长截图超过 4000 万像素限制")
        segment = frame.copy(0, 0, self._width, added)
        self._segments.insert(0, segment)
        self._hashes = signatures[:start] + self._hashes
        self._rows = new_rows
        return added

    def finish(self) -> QImage:
        if not self._segments:
            return QImage()
        result = QImage(
            self._width,
            self._rows,
            QImage.Format.Format_ARGB32,
        )
        result.fill(0)
        painter = QPainter(result)
        y = 0
        for segment in self._segments:
            painter.drawImage(0, y, segment)
            y += segment.height()
        painter.end()
        return result


def capture_global_region(region: QRect) -> QImage:
    frame = capture_virtual_desktop()
    local = region.translated(-frame.geometry.topLeft())
    local = local.intersected(frame.image.rect())
    if not local.isValid():
        raise LongCaptureError("选中的滚动区域不在当前桌面内")
    image, scale_x, scale_y = frame.capture_native_selection(local)
    if scale_x != 1.0 or scale_y != 1.0:
        image.setDevicePixelRatio(max(scale_x, scale_y))
    return image


def _focus_window_at(point: QPoint) -> None:
    if os.name != "nt":
        return
    user32 = ctypes.windll.user32
    user32.WindowFromPoint.argtypes = [wintypes.POINT]
    user32.WindowFromPoint.restype = wintypes.HWND
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    physical = logical_point_to_physical(
        logical_monitor_specs(), point)
    native = wintypes.POINT(physical.x(), physical.y())
    window = user32.WindowFromPoint(native)
    if window:
        user32.SetForegroundWindow(window)


def _move_native_cursor(point: QPoint) -> None:
    if os.name != "nt":
        return
    user32 = ctypes.windll.user32
    user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
    user32.SetCursorPos.restype = wintypes.BOOL
    physical = logical_point_to_physical(
        logical_monitor_specs(), point)
    user32.SetCursorPos(physical.x(), physical.y())


def send_scroll_wheel(notches: int = -5) -> None:
    if os.name != "nt":
        return
    user32 = ctypes.windll.user32
    user32.mouse_event.argtypes = [
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_size_t,
    ]
    user32.mouse_event.restype = None
    user32.mouse_event(
        0x0800,
        0,
        0,
        int(notches * 120),
        0,
    )


class LongCaptureController(QObject):
    state_changed = Signal(str)
    progress = Signal(object, int)
    finished = Signal(object)
    failed = Signal(str)
    direction_locked = Signal()

    def __init__(
        self,
        region: QRect,
        *,
        frame_provider: Callable[[QRect], QImage] | None = None,
        scroll_sender: Callable[[int], None] | None = None,
        cursor_getter: Callable[[], QPoint] | None = None,
        cursor_mover: Callable[[QPoint], None] | None = None,
        focuser: Callable[[QPoint], None] | None = None,
        interval_ms: int = 420,
        max_frames: int = 30,
        direction: str = "down",
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._region = QRect(region)
        self._capture = frame_provider or capture_global_region
        self._scroll = scroll_sender or send_scroll_wheel
        self._cursor_getter = cursor_getter or QCursor.pos
        self._cursor_mover = cursor_mover or _move_native_cursor
        self._focuser = focuser or _focus_window_at
        self._interval_ms = max(150, int(interval_ms))
        self._max_frames = max(2, int(max_frames))
        self._direction = (
            "up" if str(direction).lower() == "up" else "down")
        self._stitcher = ScrollStitcher()
        self._timer = QTimer(self)
        self._timer.setInterval(self._interval_ms)
        self._timer.timeout.connect(self._step)
        self._capture_timer = QTimer(self)
        self._capture_timer.setSingleShot(True)
        self._capture_timer.setInterval(self._interval_ms)
        self._capture_timer.timeout.connect(self._capture_frame)
        self._frames = 0
        self._duplicate_streak = 0
        self._running = False
        self._direction_locked = False
        self._original_cursor: QPoint | None = None

    @property
    def running(self) -> bool:
        return self._running

    @property
    def direction(self) -> str:
        return self._direction

    def set_direction(self, direction: str) -> bool:
        normalized = "up" if str(direction).lower() == "up" else "down"
        if self._direction_locked:
            return False
        if normalized == self._direction:
            return True
        self._direction = normalized
        self.state_changed.emit(f"direction:{normalized}")
        return True

    def start(self) -> None:
        if self._running:
            return
        if not self._region.isValid():
            self.failed.emit("滚动截图区域无效")
            return
        self._direction_locked = False
        try:
            first = self._capture(self._region)
            self._stitcher.append(first)
            self._original_cursor = self._cursor_getter()
            self._cursor_mover(self._region.center())
            self._focuser(self._region.center())
        except Exception as exc:
            self._restore_cursor()
            self.failed.emit(str(exc))
            return
        self._running = True
        self._frames = 1
        self.state_changed.emit("capturing")
        self.progress.emit(self._stitcher.finish(), self._stitcher.row_count)
        self._timer.start()

    def _step(self) -> None:
        if not self._running:
            return
        if self._frames >= self._max_frames:
            self.stop()
            return
        try:
            self._send_scroll()
            self._timer.stop()
            self._capture_timer.start()
        except Exception as exc:
            self._fail(str(exc))

    def _send_scroll(self) -> None:
        if not self._direction_locked:
            self._direction_locked = True
            self.direction_locked.emit()
        self._cursor_mover(self._region.center())
        self._scroll(5 if self._direction == "up" else -5)

    def _capture_frame(self) -> None:
        if not self._running:
            return
        try:
            frame = self._capture(self._region)
            if self._direction == "up":
                added = self._stitcher.prepend(frame)
            else:
                added = self._stitcher.append(frame)
            self._frames += 1
            if added <= 2:
                self._duplicate_streak += 1
            else:
                self._duplicate_streak = 0
            self.progress.emit(
                self._stitcher.finish(),
                self._stitcher.row_count,
            )
            if self._duplicate_streak >= 2:
                self.stop()
                return
            self._timer.start()
        except Exception as exc:
            self._fail(str(exc))

    def _fail(self, message: str) -> None:
        if not self._running:
            return
        self._timer.stop()
        self._capture_timer.stop()
        self._running = False
        self._direction_locked = False
        self._restore_cursor()
        self.state_changed.emit("failed")
        self.failed.emit(str(message))

    def stop(self) -> None:
        if not self._running:
            return
        self._timer.stop()
        self._capture_timer.stop()
        self._running = False
        self._direction_locked = False
        self._restore_cursor()
        image = self._stitcher.finish()
        self.state_changed.emit("finished")
        self.finished.emit(image)

    def cancel(self) -> None:
        if not self._running:
            return
        self._timer.stop()
        self._capture_timer.stop()
        self._running = False
        self._direction_locked = False
        self._restore_cursor()
        self.state_changed.emit("cancelled")

    def _restore_cursor(self) -> None:
        if self._original_cursor is None:
            return
        position = self._original_cursor
        self._original_cursor = None
        try:
            self._cursor_mover(position)
        except OSError:
            pass


class LongCaptureHud(QFrame):
    stop_requested = Signal()
    cancel_requested = Signal()
    direction_changed = Signal(str)

    def __init__(
        self,
        preview: QImage,
        parent=None,
        *,
        direction: str = "down",
    ) -> None:
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setObjectName("LongCaptureHud")
        self.setStyleSheet(
            """
            QFrame#LongCaptureHud {
                background: #111827;
                border: 1px solid #334155;
                border-radius: 8px;
            }
            QFrame#LongCaptureHud QLabel { color: #E5E7EB; }
            QFrame#LongCaptureHud QPushButton {
                color: #E5E7EB; background: #1F2937;
                border: 1px solid #475569; border-radius: 4px;
                min-height: 28px; padding: 0 10px;
            }
            """
        )
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 7, 10, 7)
        layout.setSpacing(8)
        self._preview_label = QLabel(self)
        self._preview_label.setFixedSize(52, 52)
        self._preview_label.setScaledContents(True)
        self._preview_label.setPixmap(
            QPixmap.fromImage(
                QImage(preview).scaled(
                    52,
                    52,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
        )
        layout.addWidget(self._preview_label)
        info_column = QVBoxLayout()
        info_column.setSpacing(2)
        title = QLabel("滚动长截图", self)
        title.setStyleSheet("font-weight: 600;")
        self._size_label = QLabel("正在拼接…", self)
        self._size_label.setStyleSheet("color: #94A3B8;")
        info_column.addWidget(title)
        info_column.addWidget(self._size_label)
        layout.addLayout(info_column)
        self._direction = "up" if str(direction).lower() == "up" else "down"
        self._direction_button = QPushButton(
            "向上滚动" if self._direction == "up" else "向下滚动",
            self,
        )
        self._direction_button.setToolTip("切换滚动采集方向")
        self._direction_button.clicked.connect(self._toggle_direction)
        layout.addWidget(self._direction_button)
        stop_button = QPushButton("完成", self)
        stop_button.clicked.connect(self.stop_requested)
        cancel_button = QPushButton("取消", self)
        cancel_button.clicked.connect(self.cancel_requested)
        layout.addWidget(stop_button)
        layout.addWidget(cancel_button)
        self.adjustSize()

    @property
    def direction(self) -> str:
        return self._direction

    def _toggle_direction(self) -> None:
        if not self._direction_button.isEnabled():
            return
        self._direction = "up" if self._direction == "down" else "down"
        self._direction_button.setText(
            "向上滚动" if self._direction == "up" else "向下滚动")
        self.direction_changed.emit(self._direction)

    def lock_direction(self) -> None:
        self._direction_button.setEnabled(False)
        self._direction_button.setToolTip("滚动开始后已锁定采集方向")

    def showEvent(self, event) -> None:
        super().showEvent(event)
        exclude_window_from_capture(self)

    def update_progress(self, image: QImage, rows: int) -> None:
        self._size_label.setText(f"已拼接 {rows} 像素")
        if not image.isNull():
            self._preview_label.setPixmap(
                QPixmap.fromImage(
                    image.scaled(
                        52,
                        52,
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                )
            )


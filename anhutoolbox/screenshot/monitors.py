"""Virtual-desktop capture and mixed-DPI monitor coordinate conversion."""

from __future__ import annotations

import ctypes
import os
from ctypes import wintypes
from dataclasses import dataclass
from typing import Callable, Iterable

from PySide6.QtCore import QPoint, QRect, QRectF, QSize
from PySide6.QtGui import (
    QColor,
    QGuiApplication,
    QImage,
    QPainter,
    QPixmap,
    QScreen,
)

from .models import MonitorSpec


class MonitorCaptureError(RuntimeError):
    pass


def exclude_window_from_capture(widget) -> bool:
    """Exclude a helper window from desktop captures when Windows supports it."""
    if os.name != "nt":
        return False
    try:
        hwnd = wintypes.HWND(int(widget.winId()))
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.SetWindowDisplayAffinity.argtypes = [
            wintypes.HWND,
            wintypes.DWORD,
        ]
        user32.SetWindowDisplayAffinity.restype = wintypes.BOOL
        return bool(user32.SetWindowDisplayAffinity(hwnd, 0x11))
    except (AttributeError, OSError, TypeError, ValueError):
        return False


@dataclass(frozen=True)
class NativeMonitorFrame:
    """One monitor grab retained at its native pixel resolution."""

    monitor: MonitorSpec
    image: QImage


@dataclass(frozen=True)
class DesktopFrame:
    image: QImage
    geometry: QRect
    monitors: tuple[MonitorSpec, ...]
    native_monitors: tuple[NativeMonitorFrame, ...] = ()

    def local_rect(self, global_rect: QRect) -> QRect:
        return global_rect.translated(-self.geometry.topLeft())

    def capture_native_selection(
        self,
        selection: QRect,
    ) -> tuple[QImage, float, float]:
        """Return a selection at the best available native pixel density.

        ``image`` remains the logical-resolution frozen desktop shown by the
        overlay.  Per-monitor grabs are retained separately so exporting a
        selection on a scaled display does not throw away native pixels.  A
        cross-monitor selection uses the highest scale among the displays it
        intersects and resamples lower-density portions into that canvas.
        """

        local_selection = selection.intersected(self.image.rect())
        if not local_selection.isValid():
            raise MonitorCaptureError("选区超出桌面捕获范围")

        parts: list[
            tuple[NativeMonitorFrame, QRect, QRectF, float, float]
        ] = []
        for native in self.native_monitors:
            if native.image.isNull():
                continue
            logical = native.monitor.logical_geometry.translated(
                -self.geometry.topLeft()
            )
            if (
                logical.width() <= 0
                or logical.height() <= 0
            ):
                continue
            overlap = local_selection.intersected(logical)
            if not overlap.isValid():
                continue
            scale_x = native.image.width() / logical.width()
            scale_y = native.image.height() / logical.height()
            source_rect = QRectF(
                (overlap.x() - logical.x()) * scale_x,
                (overlap.y() - logical.y()) * scale_y,
                overlap.width() * scale_x,
                overlap.height() * scale_y,
            )
            parts.append(
                (native, overlap, source_rect, scale_x, scale_y)
            )

        if not parts:
            return self.image.copy(local_selection), 1.0, 1.0

        target_scale_x = max(item[3] for item in parts)
        target_scale_y = max(item[4] for item in parts)
        target_width = max(
            1, round(local_selection.width() * target_scale_x))
        target_height = max(
            1, round(local_selection.height() * target_scale_y))
        output = QImage(
            target_width,
            target_height,
            QImage.Format.Format_ARGB32_Premultiplied,
        )
        output.fill(0xFF000000)
        painter = QPainter(output)
        painter.setRenderHint(
            QPainter.RenderHint.SmoothPixmapTransform,
            target_scale_x != 1.0 or target_scale_y != 1.0,
        )
        for native, overlap, source_rect, _scale_x, _scale_y in parts:
            target_rect = QRectF(
                (overlap.x() - local_selection.x()) * target_scale_x,
                (overlap.y() - local_selection.y()) * target_scale_y,
                overlap.width() * target_scale_x,
                overlap.height() * target_scale_y,
            )
            painter.drawImage(
                target_rect,
                native.image,
                source_rect,
            )
        painter.end()
        return output, target_scale_x, target_scale_y

    def native_pixel_at(
        self,
        local_point: QPoint,
    ) -> tuple[QImage, QPoint, float, float] | None:
        """Map an overlay-local point to a native monitor pixel."""

        global_point = local_point + self.geometry.topLeft()
        for native in self.native_monitors:
            if native.image.isNull():
                continue
            logical = native.monitor.logical_geometry
            if logical.width() <= 0 or logical.height() <= 0:
                continue
            if not logical.contains(global_point):
                continue
            scale_x = native.image.width() / logical.width()
            scale_y = native.image.height() / logical.height()
            x = int((global_point.x() - logical.x()) * scale_x)
            y = int((global_point.y() - logical.y()) * scale_y)
            x = max(0, min(native.image.width() - 1, x))
            y = max(0, min(native.image.height() - 1, y))
            return native.image, QPoint(x, y), scale_x, scale_y
        return None

    def color_at_local(self, local_point: QPoint) -> QColor | None:
        """Return the native pixel color at a logical local point."""

        if not self.image.rect().contains(local_point):
            return None
        native = self.native_pixel_at(local_point)
        if native is not None:
            image, point, _scale_x, _scale_y = native
            return QColor(image.pixelColor(point))
        return QColor(self.image.pixelColor(local_point))

    def magnifier_source(
        self,
        local_point: QPoint,
        logical_sample: int,
    ) -> tuple[QImage, QRect, float]:
        """Return the best source image and sample rect for a magnifier.

        The returned rect may extend outside the source image; QPainter clips
        it naturally while preserving the zoom around the cursor pixel.
        """

        sample = max(5, int(logical_sample))
        native = self.native_pixel_at(local_point)
        if native is not None:
            image, point, scale_x, scale_y = native
            ratio = max(1.0, (scale_x + scale_y) / 2.0)
            native_sample = max(
                5, min(101, int(round(sample * ratio))))
            if native_sample % 2 == 0:
                native_sample += 1
            source = QRect(
                point.x() - native_sample // 2,
                point.y() - native_sample // 2,
                native_sample,
                native_sample,
            )
            return image, source, ratio
        source = QRect(
            local_point.x() - sample // 2,
            local_point.y() - sample // 2,
            sample,
            sample,
        )
        return self.image, source, 1.0

    def paint_desktop(
        self,
        painter: QPainter,
        *,
        smooth: bool = False,
    ) -> bool:
        """Paint the logical desktop from native monitor grabs when possible."""

        if not self.native_monitors:
            return False
        previous = painter.testRenderHint(
            QPainter.RenderHint.SmoothPixmapTransform)
        painter.setRenderHint(
            QPainter.RenderHint.SmoothPixmapTransform,
            bool(smooth),
        )
        drew = False
        try:
            for native in self.native_monitors:
                if native.image.isNull():
                    continue
                logical = native.monitor.logical_geometry.translated(
                    -self.geometry.topLeft()
                )
                if logical.width() <= 0 or logical.height() <= 0:
                    continue
                painter.drawImage(
                    QRectF(logical),
                    native.image,
                    QRectF(native.image.rect()),
                )
                drew = True
        finally:
            painter.setRenderHint(
                QPainter.RenderHint.SmoothPixmapTransform,
                bool(previous),
            )
        return drew


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]

    def to_qrect(self) -> QRect:
        return QRect(
            int(self.left),
            int(self.top),
            int(self.right - self.left),
            int(self.bottom - self.top),
        )


class _MONITORINFOEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", _RECT),
        ("rcWork", _RECT),
        ("dwFlags", wintypes.DWORD),
        ("szDevice", wintypes.WCHAR * 32),
    ]


_MONITORENUMPROC = ctypes.WINFUNCTYPE(
    wintypes.BOOL,
    wintypes.HMONITOR,
    wintypes.HDC,
    ctypes.POINTER(_RECT),
    wintypes.LPARAM,
)


def _win32_monitor_rects() -> dict[str, QRect]:
    if os.name != "nt":
        return {}
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetMonitorInfoW.argtypes = [
        wintypes.HMONITOR,
        ctypes.POINTER(_MONITORINFOEXW),
    ]
    user32.GetMonitorInfoW.restype = wintypes.BOOL
    user32.EnumDisplayMonitors.argtypes = [
        wintypes.HDC,
        ctypes.POINTER(_RECT),
        _MONITORENUMPROC,
        wintypes.LPARAM,
    ]
    user32.EnumDisplayMonitors.restype = wintypes.BOOL
    records: dict[str, QRect] = {}
    enum_proc = _MONITORENUMPROC

    def callback(monitor, _hdc, _rect, _data):
        info = _MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(info)
        if user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
            records[str(info.szDevice)] = info.rcMonitor.to_qrect()
        return True

    callback_ref = enum_proc(callback)
    user32.EnumDisplayMonitors(
        None, None, callback_ref, 0)
    return records


def logical_monitor_specs(
    screens: Iterable[QScreen] | None = None,
) -> tuple[MonitorSpec, ...]:
    screen_list = list(screens or QGuiApplication.screens())
    physical = _win32_monitor_rects()
    specs = []
    for index, screen in enumerate(screen_list):
        logical = screen.geometry()
        native = physical.get(screen.name())
        if native is None and index < len(physical):
            native = list(physical.values())[index]
        ratio = max(1.0, float(screen.devicePixelRatio()))
        if native is None:
            physical_geometry = QRect(
                round(logical.x() * ratio),
                round(logical.y() * ratio),
                round(logical.width() * ratio),
                round(logical.height() * ratio),
            )
        else:
            physical_geometry = native
        specs.append(
            MonitorSpec(
                name=screen.name() or f"DISPLAY{index + 1}",
                logical_geometry=logical,
                physical_geometry=physical_geometry,
                device_pixel_ratio=ratio,
            )
        )
    return tuple(specs)


def monitor_for_physical_point(
    monitors: Iterable[MonitorSpec],
    point: QPoint,
) -> MonitorSpec | None:
    specs = list(monitors)
    for monitor in specs:
        if monitor.physical_geometry.contains(point):
            return monitor
    if not specs:
        return None
    return min(
        specs,
        key=lambda item: (
            item.physical_geometry.center().x() - point.x()
        ) ** 2 + (
            item.physical_geometry.center().y() - point.y()
        ) ** 2,
    )


def physical_point_to_logical(
    monitors: Iterable[MonitorSpec],
    point: QPoint,
) -> QPoint:
    monitor = monitor_for_physical_point(monitors, point)
    if monitor is None:
        return QPoint(point)
    ratio = monitor.device_pixel_ratio
    native = monitor.physical_geometry
    logical = monitor.logical_geometry
    return QPoint(
        logical.x() + round((point.x() - native.x()) / ratio),
        logical.y() + round((point.y() - native.y()) / ratio),
    )


def physical_rect_to_logical(
    monitors: Iterable[MonitorSpec],
    rect: QRect,
) -> QRect:
    monitor = monitor_for_physical_point(monitors, rect.center())
    if monitor is None:
        return QRect(rect)
    ratio = monitor.device_pixel_ratio
    native = monitor.physical_geometry
    logical = monitor.logical_geometry
    left = logical.x() + round((rect.x() - native.x()) / ratio)
    top = logical.y() + round((rect.y() - native.y()) / ratio)
    width = max(1, round(rect.width() / ratio))
    height = max(1, round(rect.height() / ratio))
    return QRect(left, top, width, height)


def logical_point_to_physical(
    monitors: Iterable[MonitorSpec],
    point: QPoint,
) -> QPoint:
    specs = list(monitors)
    monitor = next(
        (item for item in specs if item.logical_geometry.contains(point)),
        None,
    )
    if monitor is None:
        return QPoint(point)
    ratio = monitor.device_pixel_ratio
    logical = monitor.logical_geometry
    native = monitor.physical_geometry
    return QPoint(
        native.x() + round((point.x() - logical.x()) * ratio),
        native.y() + round((point.y() - logical.y()) * ratio),
    )


def capture_virtual_desktop(
    screens: Iterable[QScreen] | None = None,
    *,
    grabber: Callable[[QScreen], QPixmap] | None = None,
) -> DesktopFrame:
    screen_list = list(screens or QGuiApplication.screens())
    if not screen_list:
        raise MonitorCaptureError("没有可用的显示器")
    geometry = QRect(screen_list[0].geometry())
    for screen in screen_list[1:]:
        geometry = geometry.united(screen.geometry())
    if geometry.width() <= 0 or geometry.height() <= 0:
        raise MonitorCaptureError("无法确定虚拟桌面尺寸")

    monitors = logical_monitor_specs(screen_list)
    image = QImage(
        QSize(geometry.width(), geometry.height()),
        QImage.Format.Format_ARGB32_Premultiplied,
    )
    image.fill(0xFF000000)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
    grabbed = False
    native_monitors: list[NativeMonitorFrame] = []
    grab = grabber or (lambda screen: screen.grabWindow(0))
    for index, screen in enumerate(screen_list):
        pixmap = grab(screen)
        if pixmap.isNull():
            continue
        target = screen.geometry().translated(-geometry.topLeft())
        painter.drawPixmap(target, pixmap, pixmap.rect())
        native_image = pixmap.toImage()
        if not native_image.isNull():
            native_image.setDevicePixelRatio(1.0)
            native_monitors.append(
                NativeMonitorFrame(
                    monitor=monitors[index],
                    image=native_image,
                )
            )
        grabbed = True
    painter.end()
    if not grabbed:
        raise MonitorCaptureError("桌面截图失败，系统未返回画面")
    return DesktopFrame(
        image=image,
        geometry=geometry,
        monitors=monitors,
        native_monitors=tuple(native_monitors),
    )

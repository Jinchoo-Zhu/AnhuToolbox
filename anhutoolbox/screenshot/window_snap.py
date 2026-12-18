"""Windows window/control snapping for the capture overlay."""

from __future__ import annotations

import ctypes
import os
import time
from ctypes import wintypes
from dataclasses import dataclass
from typing import Iterable

from PySide6.QtCore import QPoint, QRect

from .models import MonitorSpec
from .monitors import logical_point_to_physical, physical_rect_to_logical


@dataclass(frozen=True)
class SnapTarget:
    window_id: int
    title: str
    rect: QRect
    kind: str = "window"


class WindowSnapProvider:
    def target_at(
        self,
        point: QPoint,
        monitors: Iterable[MonitorSpec],
        *,
        detect_mode: str = "controls",
    ) -> SnapTarget | None:
        raise NotImplementedError


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]

    @classmethod
    def from_qrect(cls, rect: QRect) -> "_RECT":
        return cls(
            rect.x(),
            rect.y(),
            rect.x() + rect.width(),
            rect.y() + rect.height(),
        )

    def to_qrect(self) -> QRect:
        return QRect(
            int(self.left),
            int(self.top),
            int(self.right - self.left),
            int(self.bottom - self.top),
        )


class WindowsWindowSnapProvider(WindowSnapProvider):
    """Find the top-level window or child control under the cursor."""

    _DWMWA_EXTENDED_FRAME_BOUNDS = 9
    _DWMWA_CLOAKED = 14
    _WS_EX_TOOLWINDOW = 0x00000080
    _WS_EX_NOACTIVATE = 0x08000000
    _WS_EX_TRANSPARENT = 0x00000020
    _SNAP_CACHE_SECONDS = 0.15

    def __init__(self) -> None:
        self._enabled = os.name == "nt"
        self._enum_proc_type = None
        self._top_cache: list[tuple[int, str, QRect]] | None = None
        self._top_cache_at = 0.0
        self._child_cache: dict[int, tuple[float, list[tuple[int, QRect]]]] = {}
        if self._enabled:
            # WinDLL instances own their ctypes function prototypes.  Using
            # the process-wide ``ctypes.windll`` cache here would overwrite
            # GetWindowRect's argument type for unrelated modules (notably
            # the desktop pet's RECT structure).
            self._user32 = ctypes.WinDLL("user32", use_last_error=True)
            self._dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
            self._enum_proc_type = ctypes.WINFUNCTYPE(
                wintypes.BOOL,
                wintypes.HWND,
                wintypes.LPARAM,
            )
            self._configure_prototypes()

    def _configure_prototypes(self) -> None:
        """Declare pointer-sized Win32 signatures for 64-bit HWND safety."""

        user32 = self._user32
        user32.WindowFromPoint.argtypes = [wintypes.POINT]
        user32.WindowFromPoint.restype = wintypes.HWND
        user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        user32.GetAncestor.restype = wintypes.HWND
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [
            wintypes.HWND,
            wintypes.LPWSTR,
            ctypes.c_int,
        ]
        user32.GetWindowTextW.restype = ctypes.c_int
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL
        user32.GetWindowThreadProcessId.argtypes = [
            wintypes.HWND,
            ctypes.POINTER(wintypes.DWORD),
        ]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.GetWindowLongW.restype = wintypes.LONG
        user32.GetWindowRect.argtypes = [
            wintypes.HWND,
            ctypes.POINTER(_RECT),
        ]
        user32.GetWindowRect.restype = wintypes.BOOL
        user32.EnumWindows.argtypes = [
            self._enum_proc_type,
            wintypes.LPARAM,
        ]
        user32.EnumWindows.restype = wintypes.BOOL
        user32.EnumChildWindows.argtypes = [
            wintypes.HWND,
            self._enum_proc_type,
            wintypes.LPARAM,
        ]
        user32.EnumChildWindows.restype = wintypes.BOOL
        user32.GetParent.argtypes = [wintypes.HWND]
        user32.GetParent.restype = wintypes.HWND

        self._dwmapi.DwmGetWindowAttribute.argtypes = [
            wintypes.HWND,
            wintypes.DWORD,
            wintypes.LPVOID,
            wintypes.DWORD,
        ]
        self._dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long

    def _window_title(self, hwnd: int) -> str:
        length = int(self._user32.GetWindowTextLengthW(hwnd))
        if length <= 0:
            return ""
        buffer = ctypes.create_unicode_buffer(length + 1)
        self._user32.GetWindowTextW(hwnd, buffer, length + 1)
        return buffer.value.strip()

    def _is_ignored_window(self, hwnd: int) -> bool:
        if not self._user32.IsWindowVisible(hwnd):
            return True
        process_id = wintypes.DWORD()
        self._user32.GetWindowThreadProcessId(
            hwnd, ctypes.byref(process_id))
        if int(process_id.value) == os.getpid():
            return True
        cloaked = wintypes.DWORD()
        if self._dwmapi.DwmGetWindowAttribute(
            hwnd,
            self._DWMWA_CLOAKED,
            ctypes.byref(cloaked),
            ctypes.sizeof(cloaked),
        ) == 0 and cloaked.value:
            return True
        ex_style = int(self._user32.GetWindowLongW(hwnd, -20))
        if ex_style & (
            self._WS_EX_TOOLWINDOW | self._WS_EX_NOACTIVATE
        ):
            return True
        return False

    def _window_rect(self, hwnd: int) -> QRect:
        rect = _RECT()
        result = self._dwmapi.DwmGetWindowAttribute(
            hwnd,
            self._DWMWA_EXTENDED_FRAME_BOUNDS,
            ctypes.byref(rect),
            ctypes.sizeof(rect),
        )
        if result != 0:
            if not self._user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                return QRect()
        return rect.to_qrect()

    def _top_windows(self) -> list[tuple[int, str, QRect]]:
        now = time.monotonic()
        cached = getattr(self, "_top_cache", None)
        cached_at = getattr(self, "_top_cache_at", 0.0)
        if (
            cached is not None
            and now - cached_at < self._SNAP_CACHE_SECONDS
        ):
            return list(cached)
        windows: list[tuple[int, str, QRect]] = []
        enum_proc = self._enum_proc_type

        def callback(hwnd, _data):
            window_id = hwnd or 0
            if self._is_ignored_window(window_id):
                return True
            rect = self._window_rect(window_id)
            if rect.width() < 8 or rect.height() < 8:
                return True
            windows.append(
                (window_id, self._window_title(window_id), rect))
            return True

        callback_ref = enum_proc(callback)
        self._user32.EnumWindows(callback_ref, 0)
        self._top_cache = list(windows)
        self._top_cache_at = time.monotonic()
        return windows

    def _window_depth(self, hwnd: int, root_hwnd: int) -> int:
        """Return nesting depth below root_hwnd for candidate ranking."""

        depth = 0
        current = hwnd
        while current and current != root_hwnd and depth < 64:
            current = int(self._user32.GetParent(current) or 0)
            depth += 1
        return depth

    @staticmethod
    def _pick_child_candidate(
        candidates: Iterable[tuple[int, int, QRect]],
    ) -> tuple[int, QRect] | None:
        """Pick the deepest, then smallest, visible control at the point."""

        best = None
        best_key = None
        for hwnd, depth, rect in candidates:
            if rect.width() < 12 or rect.height() < 12:
                continue
            area = rect.width() * rect.height()
            key = (depth, -area)
            if best_key is None or key > best_key:
                best = (hwnd, QRect(rect))
                best_key = key
        return best

    def _enumerate_children(
        self,
        root_hwnd: int,
    ) -> list[tuple[int, QRect]]:
        entries: list[tuple[int, QRect]] = []

        def callback(hwnd, _data):
            window_id = int(hwnd or 0)
            if not window_id or not self._user32.IsWindowVisible(window_id):
                return True
            ex_style = int(self._user32.GetWindowLongW(window_id, -20))
            if ex_style & self._WS_EX_TRANSPARENT:
                return True
            rect = self._window_rect(window_id)
            if rect.width() >= 12 and rect.height() >= 12:
                entries.append((window_id, rect))
            return True

        callback_ref = self._enum_proc_type(callback)
        self._user32.EnumChildWindows(root_hwnd, callback_ref, 0)
        return entries

    def _control_at(
        self,
        root_hwnd: int,
        native_point: wintypes.POINT,
    ) -> tuple[int, QRect] | None:
        """Find a visible child control without WindowFromPoint.

        WindowFromPoint always observes the capture overlay (which belongs to
        this process), so enumerating descendant windows relative to the
        already-selected underlying root window is required.  Child geometry
        is cached briefly so moving the cursor over a complex window does not
        re-enumerate every descendant on each mouse move.
        """

        now = time.monotonic()
        cache = getattr(self, "_child_cache", None)
        if cache is None:
            cache = {}
            self._child_cache = cache
        entry = cache.get(root_hwnd)
        if (
            entry is None
            or now - entry[0] >= self._SNAP_CACHE_SECONDS
        ):
            if len(cache) >= 32:
                oldest = min(cache, key=lambda key: cache[key][0])
                cache.pop(oldest, None)
            entry = (now, self._enumerate_children(root_hwnd))
            cache[root_hwnd] = entry
        point = QPoint(native_point.x, native_point.y)
        candidates = [
            (
                window_id,
                self._window_depth(window_id, root_hwnd),
                rect,
            )
            for window_id, rect in entry[1]
            if rect.contains(point)
        ]
        return self._pick_child_candidate(candidates)

    def target_at(
        self,
        point: QPoint,
        monitors: Iterable[MonitorSpec],
        *,
        detect_mode: str = "controls",
    ) -> SnapTarget | None:
        if not self._enabled:
            return None
        monitor_specs = list(monitors)
        physical = logical_point_to_physical(monitor_specs, point)
        native_point = wintypes.POINT(physical.x(), physical.y())
        # EnumWindows returns top-level windows in Z order. The first visible
        # non-toolbox window containing the cursor is therefore the real
        # window underneath this fullscreen overlay.
        for window_id, title, physical_rect in self._top_windows():
            if not physical_rect.contains(physical):
                continue
            logical_rect = physical_rect_to_logical(
                monitor_specs, physical_rect)
            if detect_mode != "windows":
                control = self._control_at(window_id, native_point)
                if control is not None:
                    child_hwnd, child_rect = control
                    control_logical = physical_rect_to_logical(
                        monitor_specs, child_rect)
                    if control_logical != logical_rect:
                        return SnapTarget(
                            window_id,
                            title or self._window_title(child_hwnd),
                            control_logical,
                            "control",
                        )
            return SnapTarget(
                window_id, title, logical_rect, "window")
        return None

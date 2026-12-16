"""Bounded Windows UI Automation lookups for control-level snapping.

Native child-window enumeration covers classic Win32 controls, but modern
applications (Chromium, UWP, WinUI, many DirectUI clients) often expose their
deep controls only through UI Automation.  This module provides a small,
read-only UIA client without adding a runtime dependency.

Coordinates accepted and returned by this module are physical desktop pixels.
The capture overlay works in Qt logical coordinates, so callers must map the
request point and returned rectangle through ``monitors.py``.
"""

from __future__ import annotations

import ctypes
import os
import threading
import time
import uuid
from contextlib import AbstractContextManager
from ctypes import wintypes
from dataclasses import dataclass
from typing import Protocol

from PySide6.QtCore import QObject, QPoint, QRect, QThread, Signal


_CLSCTX_INPROC_SERVER = 0x1
_COINIT_APARTMENTTHREADED = 0x2
_COINIT_MULTITHREADED = 0x0
_RPC_E_CHANGED_MODE = 0x80010106

_TREE_SCOPE_CHILDREN = 2

_UIA_BOUNDING_RECTANGLE_PROPERTY_ID = 30001
_UIA_CONTROL_TYPE_PROPERTY_ID = 30003
_UIA_NAME_PROPERTY_ID = 30005
_UIA_IS_CONTROL_ELEMENT_PROPERTY_ID = 30016
_UIA_NATIVE_WINDOW_HANDLE_PROPERTY_ID = 30020
_UIA_IS_OFFSCREEN_PROPERTY_ID = 30022

_UIA_TEXT_CONTROL_TYPE_ID = 50020
_UIA_TOOLTIP_CONTROL_TYPE_ID = 50022
_UIA_SEPARATOR_CONTROL_TYPE_ID = 50038
_IGNORED_CONTROL_TYPES = frozenset(
    {
        _UIA_TEXT_CONTROL_TYPE_ID,
        _UIA_TOOLTIP_CONTROL_TYPE_ID,
        _UIA_SEPARATOR_CONTROL_TYPE_ID,
    }
)


@dataclass(frozen=True)
class UiaControlTarget:
    """One UIA control intersecting the requested physical desktop point."""

    rect: QRect
    name: str
    control_type: int
    window_hwnd: int


@dataclass(frozen=True)
class _ElementProperties:
    rect: QRect
    is_offscreen: bool
    is_control: bool
    control_type: int
    name: str
    native_hwnd: int


@dataclass(frozen=True)
class UiaSearchLimits:
    timeout_ms: int = 180
    max_depth: int = 24
    max_nodes: int = 160


class _AutomationBackend(Protocol):
    def element_from_handle(self, hwnd: int) -> object | None: ...

    def element_from_point(self, point: QPoint) -> object | None: ...

    def children(self, element: object) -> list[object]: ...

    def properties(self, element: object) -> _ElementProperties | None: ...

    def release(self, element: object) -> None: ...


def _guid(value: str) -> "_GUID":
    return _GUID.from_string(value)


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def from_string(cls, value: str) -> "_GUID":
        parsed = uuid.UUID(value)
        fields = parsed.fields
        data4 = (ctypes.c_ubyte * 8)(
            *parsed.bytes[8:]
        )
        return cls(fields[0], fields[1], fields[2], data4)


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]

    def is_valid(self) -> bool:
        return self.right > self.left and self.bottom > self.top

    def to_qrect(self) -> QRect:
        return QRect(
            int(self.left),
            int(self.top),
            int(self.right - self.left),
            int(self.bottom - self.top),
        )


_CLSID_CUIAUTOMATION8 = _guid("e22ad333-b25f-460c-83d0-0581107395c9")
_IID_IUIAUTOMATION2 = _guid("34723aff-0c9d-49d0-9896-7ab52df8cd8a")
_CLSID_CUIAUTOMATION = _guid("ff48dba4-60ef-4201-aa87-54103eef594e")
_IID_IUIAUTOMATION = _guid("30cbe57d-d9d0-452a-ab13-7ac5ac4825ee")


_RELEASE = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)
_CREATE_TRUE_CONDITION = ctypes.WINFUNCTYPE(
    ctypes.c_long,
    ctypes.c_void_p,
    ctypes.POINTER(ctypes.c_void_p),
)
_CREATE_CACHE_REQUEST = ctypes.WINFUNCTYPE(
    ctypes.c_long,
    ctypes.c_void_p,
    ctypes.POINTER(ctypes.c_void_p),
)
_SET_TIMEOUT = ctypes.WINFUNCTYPE(
    ctypes.c_long,
    ctypes.c_void_p,
    ctypes.c_int,
)
_ELEMENT_FROM_HANDLE = ctypes.WINFUNCTYPE(
    ctypes.c_long,
    ctypes.c_void_p,
    wintypes.HWND,
    ctypes.POINTER(ctypes.c_void_p),
)
_ELEMENT_FROM_POINT = ctypes.WINFUNCTYPE(
    ctypes.c_long,
    ctypes.c_void_p,
    wintypes.POINT,
    ctypes.POINTER(ctypes.c_void_p),
)
_ADD_PROPERTY = ctypes.WINFUNCTYPE(
    ctypes.c_long,
    ctypes.c_void_p,
    ctypes.c_int,
)
_FIND_ALL_BUILD_CACHE = ctypes.WINFUNCTYPE(
    ctypes.c_long,
    ctypes.c_void_p,
    ctypes.c_int,
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.POINTER(ctypes.c_void_p),
)
_ARRAY_LENGTH = ctypes.WINFUNCTYPE(
    ctypes.c_long,
    ctypes.c_void_p,
    ctypes.POINTER(ctypes.c_int),
)
_ARRAY_GET_ELEMENT = ctypes.WINFUNCTYPE(
    ctypes.c_long,
    ctypes.c_void_p,
    ctypes.c_int,
    ctypes.POINTER(ctypes.c_void_p),
)
_GET_BOUNDS = ctypes.WINFUNCTYPE(
    ctypes.c_long,
    ctypes.c_void_p,
    ctypes.POINTER(_RECT),
)
_GET_BOOL = ctypes.WINFUNCTYPE(
    ctypes.c_long,
    ctypes.c_void_p,
    ctypes.POINTER(wintypes.BOOL),
)
_GET_INT = ctypes.WINFUNCTYPE(
    ctypes.c_long,
    ctypes.c_void_p,
    ctypes.POINTER(ctypes.c_int),
)
_GET_HANDLE = ctypes.WINFUNCTYPE(
    ctypes.c_long,
    ctypes.c_void_p,
    ctypes.POINTER(ctypes.c_void_p),
)
_GET_BSTR = ctypes.WINFUNCTYPE(
    ctypes.c_long,
    ctypes.c_void_p,
    ctypes.POINTER(ctypes.c_void_p),
)


def _vtable(pointer: object) -> ctypes.Array:
    address = (
        pointer
        if isinstance(pointer, int)
        else ctypes.cast(pointer, ctypes.c_void_p).value
    )
    if not address:
        raise ValueError("null COM interface")
    vtable = ctypes.cast(
        address,
        ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)),
    )
    return vtable.contents


def _call(
    prototype,
    pointer: object,
    slot: int,
    *arguments,
):
    address = ctypes.cast(
        _vtable(pointer)[slot],
        ctypes.c_void_p,
    ).value
    if not address:
        raise OSError("COM method is unavailable")
    return prototype(address)(
        pointer
        if isinstance(pointer, int)
        else ctypes.cast(pointer, ctypes.c_void_p),
        *arguments,
    )


def _release(pointer: object) -> None:
    if not pointer:
        return
    try:
        _call(_RELEASE, pointer, 2)
    except (OSError, TypeError, ValueError):
        pass


class _ComElement:
    """Small RAII wrapper around an IUIAutomationElement pointer."""

    __slots__ = ("_pointer", "_released")

    def __init__(self, pointer: ctypes.c_void_p | int) -> None:
        self._pointer = (
            int(pointer.value)
            if isinstance(pointer, ctypes.c_void_p)
            else int(pointer)
        )
        self._released = False

    @property
    def pointer(self) -> int:
        return self._pointer

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        _release(self._pointer)


class _ComUiaBackend:
    """Minimal IUIAutomation2 cache traversal backend."""

    # IUIAutomation: CreateCacheRequest, CreateTrueCondition,
    # ElementFromHandle, ElementFromPoint.
    _SLOT_CREATE_CACHE_REQUEST = 20
    _SLOT_CREATE_TRUE_CONDITION = 21
    _SLOT_ELEMENT_FROM_HANDLE = 6
    _SLOT_ELEMENT_FROM_POINT = 7
    # IUIAutomation2 property setters.
    _SLOT_PUT_CONNECTION_TIMEOUT = 61
    _SLOT_PUT_TRANSACTION_TIMEOUT = 63
    # IUIAutomationCacheRequest::AddProperty.
    _SLOT_ADD_PROPERTY = 3
    # IUIAutomationElement::FindAllBuildCache.
    _SLOT_FIND_ALL_BUILD_CACHE = 8
    # IUIAutomationElement cached property getters.
    _SLOT_CACHED_NAME = 55
    _SLOT_CACHED_CONTROL_TYPE = 53
    _SLOT_CACHED_IS_CONTROL_ELEMENT = 65
    _SLOT_CACHED_NATIVE_WINDOW_HANDLE = 68
    _SLOT_CACHED_IS_OFFSCREEN = 70
    _SLOT_CACHED_BOUNDING_RECTANGLE = 75
    # IUIAutomationElementArray methods.
    _SLOT_ARRAY_LENGTH = 3
    _SLOT_ARRAY_GET_ELEMENT = 4

    def __init__(self, timeout_ms: int) -> None:
        self._ole32 = ctypes.WinDLL("ole32")
        self._oleaut32 = ctypes.WinDLL("oleaut32")
        self._oleaut32.SysFreeString.argtypes = [ctypes.c_void_p]
        self._oleaut32.SysFreeString.restype = None
        self._ole32.CoCreateInstance.argtypes = [
            ctypes.POINTER(_GUID),
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(_GUID),
            ctypes.POINTER(ctypes.c_void_p),
        ]
        self._ole32.CoCreateInstance.restype = ctypes.c_long
        self._automation: ctypes.c_void_p | None = None
        self._condition: ctypes.c_void_p | None = None
        self._cache: ctypes.c_void_p | None = None
        self._timeout_ms = max(25, int(timeout_ms))
        try:
            self._initialize_automation()
        except (OSError, TypeError, ValueError):
            self.close()
            raise

    def _initialize_automation(self) -> None:
        supports_timeouts = False
        for clsid, iid, use_timeouts in (
            (
                _CLSID_CUIAUTOMATION8,
                _IID_IUIAUTOMATION2,
                True,
            ),
            (
                _CLSID_CUIAUTOMATION,
                _IID_IUIAUTOMATION,
                False,
            ),
        ):
            automation = ctypes.c_void_p()
            result = self._ole32.CoCreateInstance(
                ctypes.byref(clsid),
                None,
                _CLSCTX_INPROC_SERVER,
                ctypes.byref(iid),
                ctypes.byref(automation),
            )
            if result >= 0 and automation.value:
                self._automation = automation
                supports_timeouts = use_timeouts
                break
        if self._automation is None:
            raise OSError("无法创建 Windows UI Automation 客户端")
        if supports_timeouts:
            self._set_timeout(self._SLOT_PUT_CONNECTION_TIMEOUT)
            self._set_timeout(self._SLOT_PUT_TRANSACTION_TIMEOUT)
        condition = ctypes.c_void_p()
        if _call(
            _CREATE_TRUE_CONDITION,
            self._automation,
            self._SLOT_CREATE_TRUE_CONDITION,
            ctypes.byref(condition),
        ) < 0:
            raise OSError("无法创建 UIA 条件")
        self._condition = condition
        cache = ctypes.c_void_p()
        if _call(
            _CREATE_CACHE_REQUEST,
            self._automation,
            self._SLOT_CREATE_CACHE_REQUEST,
            ctypes.byref(cache),
        ) < 0:
            raise OSError("无法创建 UIA 缓存请求")
        self._cache = cache
        for property_id in (
            _UIA_BOUNDING_RECTANGLE_PROPERTY_ID,
            _UIA_CONTROL_TYPE_PROPERTY_ID,
            _UIA_NAME_PROPERTY_ID,
            _UIA_IS_CONTROL_ELEMENT_PROPERTY_ID,
            _UIA_NATIVE_WINDOW_HANDLE_PROPERTY_ID,
            _UIA_IS_OFFSCREEN_PROPERTY_ID,
        ):
            if _call(
                _ADD_PROPERTY,
                self._cache,
                self._SLOT_ADD_PROPERTY,
                property_id,
            ) < 0:
                raise OSError("无法配置 UIA 缓存属性")

    def _set_timeout(self, slot: int) -> None:
        _call(
            _SET_TIMEOUT,
            self._automation,
            slot,
            self._timeout_ms,
        )

    def close(self) -> None:
        _release(self._cache)
        self._cache = None
        _release(self._condition)
        self._condition = None
        _release(self._automation)
        self._automation = None

    def element_from_handle(self, hwnd: int) -> _ComElement | None:
        element = ctypes.c_void_p()
        result = _call(
            _ELEMENT_FROM_HANDLE,
            self._automation,
            self._SLOT_ELEMENT_FROM_HANDLE,
            int(hwnd),
            ctypes.byref(element),
        )
        if result < 0 or not element.value:
            return None
        return _ComElement(element)

    def element_from_point(self, point: QPoint) -> _ComElement | None:
        element = ctypes.c_void_p()
        result = _call(
            _ELEMENT_FROM_POINT,
            self._automation,
            self._SLOT_ELEMENT_FROM_POINT,
            wintypes.POINT(int(point.x()), int(point.y())),
            ctypes.byref(element),
        )
        if result < 0 or not element.value:
            return None
        return _ComElement(element)

    def children(self, element: object) -> list[_ComElement]:
        if not isinstance(element, _ComElement):
            return []
        array = ctypes.c_void_p()
        result = _call(
            _FIND_ALL_BUILD_CACHE,
            element.pointer,
            self._SLOT_FIND_ALL_BUILD_CACHE,
            _TREE_SCOPE_CHILDREN,
            self._condition,
            self._cache,
            ctypes.byref(array),
        )
        if result < 0 or not array.value:
            return []
        try:
            length = ctypes.c_int()
            if _call(
                _ARRAY_LENGTH,
                array,
                self._SLOT_ARRAY_LENGTH,
                ctypes.byref(length),
            ) < 0:
                return []
            children: list[_ComElement] = []
            for index in range(max(0, min(length.value, 512))):
                child = ctypes.c_void_p()
                if _call(
                    _ARRAY_GET_ELEMENT,
                    array,
                    self._SLOT_ARRAY_GET_ELEMENT,
                    index,
                    ctypes.byref(child),
                ) >= 0 and child.value:
                    children.append(_ComElement(child))
            return children
        finally:
            _release(array)

    def properties(
        self,
        element: object,
    ) -> _ElementProperties | None:
        if not isinstance(element, _ComElement):
            return None
        rect = _RECT()
        if _call(
            _GET_BOUNDS,
            element.pointer,
            self._SLOT_CACHED_BOUNDING_RECTANGLE,
            ctypes.byref(rect),
        ) < 0:
            return None
        offscreen = wintypes.BOOL()
        is_control = wintypes.BOOL()
        control_type = ctypes.c_int()
        native_hwnd = ctypes.c_void_p()
        name = ctypes.c_void_p()
        try:
            _call(
                _GET_BOOL,
                element.pointer,
                self._SLOT_CACHED_IS_OFFSCREEN,
                ctypes.byref(offscreen),
            )
            _call(
                _GET_BOOL,
                element.pointer,
                self._SLOT_CACHED_IS_CONTROL_ELEMENT,
                ctypes.byref(is_control),
            )
            _call(
                _GET_INT,
                element.pointer,
                self._SLOT_CACHED_CONTROL_TYPE,
                ctypes.byref(control_type),
            )
            _call(
                _GET_HANDLE,
                element.pointer,
                self._SLOT_CACHED_NATIVE_WINDOW_HANDLE,
                ctypes.byref(native_hwnd),
            )
            _call(
                _GET_BSTR,
                element.pointer,
                self._SLOT_CACHED_NAME,
                ctypes.byref(name),
            )
            display_name = (
                ctypes.wstring_at(name.value).strip()
                if name.value
                else ""
            )
            return _ElementProperties(
                rect=rect.to_qrect(),
                is_offscreen=bool(offscreen.value),
                is_control=bool(is_control.value),
                control_type=int(control_type.value),
                name=display_name,
                native_hwnd=int(native_hwnd.value or 0),
            )
        finally:
            if name.value:
                self._oleaut32.SysFreeString(name)

    def release(self, element: object) -> None:
        if isinstance(element, _ComElement):
            element.release()


class _ComApartment(AbstractContextManager):
    """Initialize COM for one lookup and keep the caller's mode untouched."""

    def __init__(self, threading_model: int) -> None:
        self._threading_model = threading_model
        self._initialized = False
        self._usable = False
        self._ole32 = None

    def __enter__(self) -> "_ComApartment":
        self._ole32 = ctypes.WinDLL("ole32")
        self._ole32.CoInitializeEx.argtypes = [
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        self._ole32.CoInitializeEx.restype = ctypes.c_long
        self._ole32.CoUninitialize.argtypes = []
        self._ole32.CoUninitialize.restype = None
        result = int(
            self._ole32.CoInitializeEx(
                None,
                self._threading_model,
            )
        )
        unsigned = result & 0xFFFFFFFF
        if result >= 0:
            self._initialized = True
            self._usable = True
        elif unsigned == _RPC_E_CHANGED_MODE:
            # COM is already initialized in another apartment model.  It is
            # still usable here, but this call must not be balanced.
            self._usable = True
        return self

    @property
    def usable(self) -> bool:
        return self._usable

    def __exit__(self, exc_type, exc, traceback) -> None:
        if self._initialized and self._ole32 is not None:
            self._ole32.CoUninitialize()
        self._initialized = False


def _point_in_rect(point: QPoint, rect: QRect) -> bool:
    return rect.contains(point)


def _find_control_at(
    backend: _AutomationBackend,
    root_hwnd: int,
    physical_point: QPoint,
    limits: UiaSearchLimits,
) -> UiaControlTarget | None:
    """Traverse cached UIA children and pick the deepest control at a point."""

    if (
        not root_hwnd
        or limits.max_depth < 1
        or limits.max_nodes < 1
    ):
        return None
    root = backend.element_from_handle(int(root_hwnd))
    if root is None:
        return None
    deadline = time.monotonic() + max(0.001, limits.timeout_ms / 1000.0)
    queue_elements: list[tuple[object, int]] = [(root, 0)]
    visited = 0
    best: _ElementProperties | None = None
    best_key: tuple[int, int, int] | None = None
    try:
        while queue_elements:
            if (
                visited >= limits.max_nodes
                or time.monotonic() >= deadline
            ):
                break
            parent, depth = queue_elements.pop(0)
            if depth >= limits.max_depth:
                continue
            children: list[object] = []
            index = 0
            try:
                children = backend.children(parent)
                while index < len(children):
                    child = children[index]
                    child_owned = True
                    visited += 1
                    try:
                        if (
                            visited > limits.max_nodes
                            or time.monotonic() >= deadline
                        ):
                            break
                        properties = backend.properties(child)
                        if (
                            properties is not None
                            and not properties.is_offscreen
                            and properties.is_control
                            and properties.control_type
                            not in _IGNORED_CONTROL_TYPES
                            and _point_in_rect(
                                physical_point,
                                properties.rect,
                            )
                        ):
                            rect = properties.rect
                            area = rect.width() * rect.height()
                            key = (
                                depth + 1,
                                -area,
                                properties.control_type,
                            )
                            if best_key is None or key > best_key:
                                best = properties
                                best_key = key
                        descend = (
                            properties is not None
                            and not properties.is_offscreen
                            and (
                                properties.rect.isEmpty()
                                or _point_in_rect(
                                    physical_point,
                                    properties.rect,
                                )
                            )
                        )
                        if descend and depth + 1 < limits.max_depth:
                            queue_elements.append((child, depth + 1))
                            child_owned = False
                    finally:
                        if child_owned:
                            backend.release(child)
                        index += 1
            finally:
                for child in children[index:]:
                    backend.release(child)
                backend.release(parent)
    finally:
        for element, _depth in queue_elements:
            backend.release(element)
    if best is None:
        return None
    return UiaControlTarget(
        rect=QRect(best.rect),
        name=best.name,
        control_type=best.control_type,
        window_hwnd=best.native_hwnd or int(root_hwnd),
    )


def _real_backend_factory(timeout_ms: int) -> _ComUiaBackend | None:
    if os.name != "nt":
        return None
    try:
        return _ComUiaBackend(timeout_ms)
    except (AttributeError, OSError, TypeError, ValueError):
        return None


def query_uia_control(
    point: QPoint,
    *,
    root_hwnd: int,
    timeout_ms: int = 180,
    max_depth: int = 24,
    max_nodes: int = 160,
    backend_factory=None,
) -> UiaControlTarget | None:
    """Return the deepest UIA control at a physical desktop coordinate.

    ``root_hwnd`` must be the underlying top-level window beneath the capture
    overlay.  Anchoring to that window prevents the overlay itself from being
    returned as the hit target.  This function is synchronous and bounded; UI
    code should invoke it through ``WindowsUiaSnapWorker`` when latency matters.
    """

    if os.name != "nt" and backend_factory is None:
        return None
    if not root_hwnd:
        return None
    physical_point = QPoint(int(point.x()), int(point.y()))
    limits = UiaSearchLimits(
        timeout_ms=max(25, int(timeout_ms)),
        max_depth=max(1, int(max_depth)),
        max_nodes=max(1, int(max_nodes)),
    )
    factory = backend_factory or _real_backend_factory
    backend = None
    try:
        if factory is _real_backend_factory:
            with _ComApartment(_COINIT_APARTMENTTHREADED) as apartment:
                if not apartment.usable:
                    return None
                backend = factory(limits.timeout_ms)
                if backend is None:
                    return None
                return _find_control_at(
                    backend,
                    int(root_hwnd),
                    physical_point,
                    limits,
                )
        backend = factory(limits.timeout_ms)
        if backend is None:
            return None
        return _find_control_at(
            backend,
            int(root_hwnd),
            physical_point,
            limits,
        )
    except (AttributeError, OSError, TypeError, ValueError):
        return None
    finally:
        close = getattr(backend, "close", None)
        if callable(close):
            try:
                close()
            except (OSError, TypeError, ValueError):
                pass


class WindowsUiaSnapProvider:
    """Small facade for synchronous UIA lookups on physical desktop pixels."""

    def __init__(self, *, timeout_ms: int = 180) -> None:
        self._timeout_ms = max(25, int(timeout_ms))

    def target_at(
        self,
        point: QPoint,
        *,
        root_hwnd: int,
    ) -> UiaControlTarget | None:
        return query_uia_control(
            point,
            root_hwnd=root_hwnd,
            timeout_ms=self._timeout_ms,
        )

    lookup = target_at


class _UiaWorkerThread(QThread):
    """Dedicated MTA thread so UIA never blocks the Qt GUI event loop."""

    resolved = Signal(int, object)

    def __init__(
        self,
        *,
        timeout_ms: int,
        max_depth: int,
        max_nodes: int,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._timeout_ms = max(25, int(timeout_ms))
        self._limits = UiaSearchLimits(
            timeout_ms=self._timeout_ms,
            max_depth=max(1, int(max_depth)),
            max_nodes=max(1, int(max_nodes)),
        )
        self._condition = threading.Condition()
        self._pending: tuple[int, QPoint, int] | None = None
        self._stopping = False

    def submit(
        self,
        token: int,
        point: QPoint,
        root_hwnd: int,
    ) -> None:
        with self._condition:
            # Keep only the newest request; cursor motion produces many points.
            self._pending = (
                int(token),
                QPoint(point),
                int(root_hwnd),
            )
            self._condition.notify()
        if not self.isRunning():
            self.start()

    def stop(self) -> None:
        with self._condition:
            self._stopping = True
            self._pending = None
            self._condition.notify_all()
        if self.isRunning():
            self.wait(2000)
            if self.isRunning():
                self.terminate()
                self.wait(1000)

    def run(self) -> None:
        backend = None
        try:
            with _ComApartment(_COINIT_MULTITHREADED) as apartment:
                if not apartment.usable:
                    return
                backend = _real_backend_factory(self._timeout_ms)
                if backend is None:
                    return
                while True:
                    with self._condition:
                        while (
                            self._pending is None
                            and not self._stopping
                        ):
                            self._condition.wait()
                        if self._stopping:
                            return
                        token, point, root_hwnd = self._pending
                        self._pending = None
                    result = _find_control_at(
                        backend,
                        root_hwnd,
                        point,
                        self._limits,
                    )
                    self.resolved.emit(token, result)
        except (AttributeError, OSError, TypeError, ValueError):
            return
        finally:
            if backend is not None:
                try:
                    backend.close()
                except (OSError, TypeError, ValueError):
                    pass


class WindowsUiaSnapService(QObject):
    """Queued, coalescing UIA lookup service for overlay mouse-move use."""

    resolved = Signal(int, object)

    def __init__(
        self,
        *,
        timeout_ms: int = 180,
        max_depth: int = 24,
        max_nodes: int = 160,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._worker = _UiaWorkerThread(
            timeout_ms=timeout_ms,
            max_depth=max_depth,
            max_nodes=max_nodes,
            parent=self,
        )
        self._worker.resolved.connect(self.resolved)
        self._token = 0

    def lookup(
        self,
        point: QPoint,
        *,
        root_hwnd: int,
    ) -> int:
        if os.name != "nt" or not int(root_hwnd or 0):
            return 0
        self._token += 1
        token = self._token
        self._worker.submit(token, point, root_hwnd)
        return token

    def stop(self) -> None:
        self._worker.stop()

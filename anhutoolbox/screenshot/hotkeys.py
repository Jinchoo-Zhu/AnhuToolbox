"""Global screenshot shortcuts with user-visible registration failures."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass

from PySide6.QtCore import QAbstractNativeEventFilter, QObject, Signal

from anhutoolbox.desktop_pet import winapi


class HotkeyParseError(ValueError):
    pass


def parse_hotkey(
    sequence: str,
    *,
    allow_unmodified: bool = False,
) -> tuple[int, int]:
    parts = [
        part.strip().upper()
        for part in str(sequence or "").replace(" ", "").split("+")
        if part.strip()
    ]
    if not parts:
        raise HotkeyParseError("快捷键不能为空")
    modifiers = 0
    virtual_key = None
    for part in parts:
        if part in {"CTRL", "CONTROL"}:
            modifiers |= winapi.MOD_CONTROL
        elif part == "ALT":
            modifiers |= winapi.MOD_ALT
        elif part == "SHIFT":
            modifiers |= winapi.MOD_SHIFT
        elif part in {"WIN", "META", "SUPER"}:
            modifiers |= winapi.MOD_WIN
        elif part in winapi.VK_MAP:
            virtual_key = winapi.VK_MAP[part]
        elif len(part) == 1 and part.isascii() and part.isalnum():
            virtual_key = ord(part)
        elif (
            part.startswith("F")
            and part[1:].isdigit()
            and 1 <= int(part[1:]) <= 24
        ):
            virtual_key = 0x70 + int(part[1:]) - 1
        else:
            raise HotkeyParseError(f"无法识别快捷键按键：{part}")
    if virtual_key is None:
        raise HotkeyParseError("快捷键缺少主按键")
    if modifiers == 0 and not allow_unmodified and not (
        virtual_key >= 0x70 or virtual_key == 0x2C
    ):
        raise HotkeyParseError("普通按键必须搭配 Ctrl、Alt、Shift 或 Win")
    if (
        allow_unmodified
        and modifiers == 0
        and _is_edit_navigation_blocked(virtual_key)
    ):
        raise HotkeyParseError("W、A、S、D 不能单独作为编辑器快捷键")
    return modifiers, virtual_key


def _is_edit_navigation_blocked(virtual_key: int) -> bool:
    """Keep unmodified WASD free for annotation nudging."""

    return virtual_key in {ord("W"), ord("A"), ord("S"), ord("D")}


@dataclass(frozen=True)
class HotkeyBinding:
    action: str
    sequence: str


class _HotkeyEventFilter(QAbstractNativeEventFilter):
    def __init__(self, owner: "ScreenshotHotkeys") -> None:
        super().__init__()
        self._owner = owner

    def nativeEventFilter(self, event_type, message):
        try:
            event_name = bytes(event_type)
        except (TypeError, ValueError):
            return False, 0
        if event_name not in {
            b"windows_generic_MSG",
            b"windows_dispatcher_MSG",
        }:
            return False, 0
        try:
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == winapi.WM_HOTKEY:
                return self._owner.handle_hotkey_id(int(msg.wParam)), 0
        except (TypeError, ValueError, OSError):
            return False, 0
        return False, 0


class ForegroundEventMonitor(QObject):
    """Notify when the foreground application changes on Windows."""

    changed = Signal()

    EVENT_SYSTEM_FOREGROUND = 0x0003
    WINEVENT_OUTOFCONTEXT = 0x0000
    WINEVENT_SKIPOWNPROCESS = 0x0002

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._hook = None
        self._callback = None

    @property
    def running(self) -> bool:
        return bool(self._hook)

    def start(self) -> bool:
        if not winapi.IS_WINDOWS:
            return False
        if self._hook:
            return True
        try:
            callback_type = ctypes.WINFUNCTYPE(
                None,
                ctypes.c_void_p,
                wintypes.DWORD,
                wintypes.HWND,
                wintypes.LONG,
                wintypes.LONG,
                wintypes.DWORD,
                wintypes.DWORD,
            )
            self._callback = callback_type(self._on_foreground_event)
            user32 = ctypes.windll.user32
            user32.SetWinEventHook.argtypes = [
                wintypes.DWORD,
                wintypes.DWORD,
                ctypes.c_void_p,
                callback_type,
                wintypes.DWORD,
                wintypes.DWORD,
                wintypes.DWORD,
            ]
            user32.SetWinEventHook.restype = ctypes.c_void_p
            self._hook = user32.SetWinEventHook(
                self.EVENT_SYSTEM_FOREGROUND,
                self.EVENT_SYSTEM_FOREGROUND,
                None,
                self._callback,
                0,
                0,
                self.WINEVENT_OUTOFCONTEXT | self.WINEVENT_SKIPOWNPROCESS,
            )
        except (AttributeError, OSError, TypeError, ValueError):
            self._hook = None
            self._callback = None
            return False
        if not self._hook:
            self._callback = None
            return False
        return True

    def stop(self) -> None:
        if self._hook and winapi.IS_WINDOWS:
            try:
                user32 = ctypes.windll.user32
                user32.UnhookWinEvent.argtypes = [ctypes.c_void_p]
                user32.UnhookWinEvent.restype = wintypes.BOOL
                user32.UnhookWinEvent(self._hook)
            except (AttributeError, OSError, TypeError, ValueError):
                pass
        self._hook = None
        self._callback = None

    def _on_foreground_event(self, *_args) -> None:
        self.changed.emit()


class ScreenshotHotkeys(QObject):
    triggered = Signal(str)
    registration_changed = Signal(object)

    FIRST_ID = 0xD300

    def __init__(self, app, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._app = app
        self._filter = _HotkeyEventFilter(self)
        self._registered: dict[int, str] = {}
        self._registered_sequences: dict[int, str] = {}
        self._errors: dict[str, str] = {}
        self._installed = False

    @property
    def errors(self) -> dict[str, str]:
        return dict(self._errors)

    @property
    def registered_actions(self) -> tuple[str, ...]:
        return tuple(self._registered.values())

    def handle_hotkey_id(self, hotkey_id: int) -> bool:
        action = self._registered.get(hotkey_id)
        if not action:
            return False
        self.triggered.emit(action)
        return True

    def sync(self, bindings: list[HotkeyBinding]) -> dict[str, str]:
        desired: dict[int, tuple[str, str]] = {}
        desired_by_action: dict[str, tuple[int, str]] = {}
        for index, binding in enumerate(bindings):
            sequence = str(binding.sequence or "").strip()
            if not sequence:
                continue
            hotkey_id = self.FIRST_ID + index
            desired[hotkey_id] = (binding.action, sequence)
            desired_by_action[binding.action] = (hotkey_id, sequence)

        # Reconcile instead of dropping every working shortcut. A temporarily
        # occupied shortcut must not cause unrelated filters to stop working,
        # and repeated retries should touch only the bindings that are missing.
        for hotkey_id, action in tuple(self._registered.items()):
            sequence = self._registered_sequences.get(hotkey_id, "")
            if desired_by_action.get(action) != (hotkey_id, sequence):
                self._unregister_id(hotkey_id)

        errors: dict[str, str] = {}
        if winapi.IS_WINDOWS and not self._installed:
            self._app.installNativeEventFilter(self._filter)
            self._installed = True
        for hotkey_id, (action, sequence) in desired.items():
            if (
                self._registered.get(hotkey_id) == action
                and self._registered_sequences.get(hotkey_id) == sequence
            ):
                continue
            try:
                modifiers, virtual_key = parse_hotkey(sequence)
            except HotkeyParseError as exc:
                errors[action] = str(exc)
                continue
            if not winapi.IS_WINDOWS:
                errors[action] = "当前系统不支持全局快捷键"
                continue
            if hotkey_id in self._registered:
                self._unregister_id(hotkey_id)
            user32 = ctypes.windll.user32
            user32.RegisterHotKey.argtypes = [
                wintypes.HWND,
                ctypes.c_int,
                wintypes.UINT,
                wintypes.UINT,
            ]
            user32.RegisterHotKey.restype = wintypes.BOOL
            registered = bool(user32.RegisterHotKey(
                None,
                hotkey_id,
                modifiers,
                virtual_key,
            ))
            if not registered:
                errors[action] = (
                    f"{sequence} 已被其他程序占用或系统拒绝")
                continue
            self._registered[hotkey_id] = action
            self._registered_sequences[hotkey_id] = sequence
        self._errors = errors
        self.registration_changed.emit(dict(errors))
        return dict(errors)

    def _unregister_id(self, hotkey_id: int) -> None:
        if winapi.IS_WINDOWS:
            user32 = ctypes.windll.user32
            user32.UnregisterHotKey.argtypes = [
                wintypes.HWND,
                ctypes.c_int,
            ]
            user32.UnregisterHotKey.restype = wintypes.BOOL
            try:
                user32.UnregisterHotKey(None, hotkey_id)
            except OSError:
                pass
        self._registered.pop(hotkey_id, None)
        self._registered_sequences.pop(hotkey_id, None)

    def unregister_all(self) -> None:
        for hotkey_id in tuple(self._registered):
            self._unregister_id(hotkey_id)
        self._registered_sequences.clear()

    def shutdown(self) -> None:
        self.unregister_all()
        if self._installed:
            self._app.removeNativeEventFilter(self._filter)
            self._installed = False

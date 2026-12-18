"""Foreground-application guards for screenshot global hotkeys."""

from __future__ import annotations

import ctypes
import os
from ctypes import wintypes
from dataclasses import dataclass
from typing import Callable, Iterable

from anhutoolbox.desktop_pet.winapi import foreground_info


@dataclass(frozen=True)
class ForegroundApplication:
    executable: str
    fullscreen: bool
    title: str = ""


def normalize_blocked_apps(value: str | Iterable[str] | None) -> tuple[str, ...]:
    """Normalize a user-entered process exclusion list."""

    if value is None:
        return ()
    if isinstance(value, str):
        parts = value.replace(";", ",").replace("\n", ",").split(",")
    else:
        parts = list(value)
    result: list[str] = []
    seen: set[str] = set()
    for part in parts:
        text = str(part).strip().strip("\"'")
        if not text:
            continue
        name = text.replace("\\", "/").rsplit("/", 1)[-1].casefold()
        if name and name not in seen:
            seen.add(name)
            result.append(name)
    return tuple(result)


def foreground_application() -> ForegroundApplication | None:
    """Return foreground process name and fullscreen state on Windows."""

    if os.name != "nt":
        return None
    try:
        info = foreground_info()
        if not info:
            return None
        hwnd = wintypes.HWND(int(info["hwnd"]))
        pid = wintypes.DWORD()
        user32 = ctypes.windll.user32
        user32.GetWindowThreadProcessId.argtypes = [
            wintypes.HWND,
            ctypes.POINTER(wintypes.DWORD),
        ]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        if not user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)):
            return ForegroundApplication(
                "", bool(info.get("fullscreen")), str(info.get("title") or ""))

        kernel32 = ctypes.windll.kernel32
        kernel32.OpenProcess.argtypes = [
            wintypes.DWORD,
            wintypes.BOOL,
            wintypes.DWORD,
        ]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        process = kernel32.OpenProcess(0x1000, False, int(pid.value))
        if not process:
            return ForegroundApplication(
                "", bool(info.get("fullscreen")), str(info.get("title") or ""))
        try:
            capacity = 32768
            buffer = ctypes.create_unicode_buffer(capacity)
            length = wintypes.DWORD(capacity)
            if not kernel32.QueryFullProcessImageNameW(
                    process, 0, buffer, ctypes.byref(length)):
                executable = ""
            else:
                executable = os.path.basename(buffer.value)
        finally:
            kernel32.CloseHandle(process)
        return ForegroundApplication(
            executable,
            bool(info.get("fullscreen")),
            str(info.get("title") or ""),
        )
    except (AttributeError, OSError, TypeError, ValueError):
        return None


def should_yield_hotkey(
    blocked_apps: str | Iterable[str] | None,
    yield_fullscreen: bool,
    *,
    foreground_provider: Callable[[], ForegroundApplication | None] = foreground_application,
) -> bool:
    """Return True when a global screenshot shortcut must stay unused."""

    blocked = normalize_blocked_apps(blocked_apps)
    if not blocked and not yield_fullscreen:
        return False
    foreground = foreground_provider()
    if foreground is None:
        return False
    if yield_fullscreen and foreground.fullscreen:
        return True
    executable = str(foreground.executable or "").replace(
        "\\", "/").rsplit("/", 1)[-1].casefold()
    return bool(executable and executable in blocked)

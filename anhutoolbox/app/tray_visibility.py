# -*- coding: utf-8 -*-
"""Windows 系统托盘图标的可见性辅助。"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from typing import Optional


_NOTIFY_ICON_SETTINGS_KEY = r"Control Panel\NotifyIconSettings"


@dataclass(frozen=True)
class NotifyIconEntry:
    """Windows 11 为单个托盘图标保存的设置项。"""

    subkey: str
    executable_path: str
    is_promoted: Optional[bool]


def windows_build_number() -> int:
    """返回 Windows 构建号；非 Windows 或无法读取时返回 0。"""
    try:
        return int(sys.getwindowsversion().build)
    except (AttributeError, TypeError, ValueError):
        return 0


def is_windows_11() -> bool:
    """Windows 11 保留了 10.0 主版本号，需要用构建号区分。"""
    return os.name == "nt" and windows_build_number() >= 22000


def can_auto_promote() -> bool:
    """仅正式打包程序可安全自动提升，避免把 python.exe 当作应用。"""
    return is_windows_11() and bool(getattr(sys, "frozen", False))


def normalize_executable_path(path: object) -> str:
    text = str(path or "").strip().strip('"')
    if not text:
        return ""
    return os.path.normcase(os.path.abspath(os.path.expandvars(text)))


class WindowsNotifyIconRegistry:
    """只读写当前用户的 Windows 11 托盘图标设置。"""

    def matching_entries(self, executable_path: str) -> list[NotifyIconEntry]:
        import winreg

        expected = normalize_executable_path(executable_path)
        if not expected:
            return []

        entries = []
        try:
            root = winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                _NOTIFY_ICON_SETTINGS_KEY,
                0,
                winreg.KEY_READ,
            )
        except OSError:
            return entries

        with root:
            index = 0
            while True:
                try:
                    subkey = winreg.EnumKey(root, index)
                except OSError:
                    break
                index += 1
                try:
                    with winreg.OpenKey(root, subkey) as item:
                        raw_path, _ = winreg.QueryValueEx(
                            item, "ExecutablePath")
                        if normalize_executable_path(raw_path) != expected:
                            continue
                        try:
                            promoted, _ = winreg.QueryValueEx(
                                item, "IsPromoted")
                            is_promoted = bool(int(promoted))
                        except (FileNotFoundError, OSError, TypeError,
                                ValueError):
                            is_promoted = None
                        entries.append(NotifyIconEntry(
                            subkey=subkey,
                            executable_path=str(raw_path),
                            is_promoted=is_promoted,
                        ))
                except (FileNotFoundError, OSError, TypeError, ValueError):
                    continue
        return entries

    def set_promoted(self, subkey: str) -> bool:
        import winreg

        try:
            with winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER,
                    _NOTIFY_ICON_SETTINGS_KEY,
                    0,
                    winreg.KEY_SET_VALUE) as root, \
                    winreg.OpenKey(
                        root, subkey, 0, winreg.KEY_SET_VALUE) as item:
                winreg.SetValueEx(item, "IsPromoted", 0, winreg.REG_DWORD, 1)
            return True
        except OSError:
            return False


def promote_registered_icon(
        executable_path: str, registry=None) -> str:
    """提升已登记的图标，同时保留用户明确设置的隐藏状态。"""
    registry = registry or WindowsNotifyIconRegistry()
    try:
        entries = registry.matching_entries(executable_path)
    except OSError:
        return "error"
    if not entries:
        return "not-found"
    if any(entry.is_promoted is True for entry in entries):
        return "already-visible"

    pending = [entry for entry in entries if entry.is_promoted is None]
    if not pending:
        return "user-hidden"
    if not all(registry.set_promoted(entry.subkey) for entry in pending):
        return "error"
    return "promoted"


def promote_default_tray_icon(registry=None) -> str:
    """尝试把当前正式打包程序的 Windows 11 托盘图标移到可见区。"""
    if os.name != "nt":
        return "unsupported"
    if not getattr(sys, "frozen", False):
        return "development"
    if windows_build_number() < 22000:
        return "windows-10"
    return promote_registered_icon(sys.executable, registry=registry)

# -*- coding: utf-8 -*-
"""Launch Windows Remote Desktop from a short-lived, protected RDP profile."""

import ipaddress
import os
import tempfile
import uuid

from PySide6.QtCore import QProcess, QTimer

from .secrets import protect_windows_credential_password


DEFAULT_RDP_PORT = 3389


class RemoteDesktopLaunchError(RuntimeError):
    """Windows Remote Desktop could not be started."""


def _remote_address(hostname, port):
    hostname = str(hostname or "").strip()
    try:
        if ipaddress.ip_address(hostname).version == 6:
            hostname = "[{}]".format(hostname)
    except ValueError:
        pass
    port = int(port)
    if port == DEFAULT_RDP_PORT:
        return hostname
    return "{}:{}".format(hostname, port)


def _protected_password_line(password):
    password = str(password or "")
    if not password:
        return ""
    if len(password) > 1024:
        raise RemoteDesktopLaunchError("远程桌面密码过长。")
    protected = protect_windows_credential_password(password)
    return "password 51:b:{}".format(protected.hex().upper())


def build_rdp_profile(host, *, password=""):
    """Return a minimal RDP profile, protecting a saved password with DPAPI."""
    if str(getattr(host, "connection_type", "")) != "rdp":
        raise RemoteDesktopLaunchError("该主机不是 Windows 远程桌面连接。")
    address = _remote_address(host.hostname, host.port)
    username = str(host.username or "").strip()
    if "\r" in username or "\n" in username:
        raise RemoteDesktopLaunchError("远程桌面用户名包含非法换行。")
    protected_password = _protected_password_line(password)
    prompt_for_credentials = 0 if protected_password else 1
    lines = [
        "screen mode id:i:2",
        "use multimon:i:0",
        "full address:s:" + address,
        "prompt for credentials:i:{}".format(prompt_for_credentials),
        "promptcredentialonce:i:1",
        "authentication level:i:2",
        "enablecredsspsupport:i:1",
        "redirectclipboard:i:1",
        "redirectprinters:i:0",
        "redirectcomports:i:0",
        "redirectsmartcards:i:0",
        "drivestoredirect:s:",
        "audiomode:i:0",
    ]
    if username:
        lines.append("username:s:" + username)
    if protected_password:
        lines.append(protected_password)
    return "\r\n".join(lines) + "\r\n"


def write_rdp_profile(host, *, temporary_root=None, password=""):
    root = temporary_root or os.path.join(
        tempfile.gettempdir(), "AnhuToolbox-rdp")
    os.makedirs(root, exist_ok=True)
    path = os.path.join(root, "anhu-{}.rdp".format(uuid.uuid4().hex))
    # mstsc accepts UTF-16 RDP files and this avoids ambiguity for non-ASCII
    # Windows account names.
    with open(path, "w", encoding="utf-16", newline="") as stream:
        stream.write(build_rdp_profile(host, password=password))
    return path


def _start_mstsc(program, arguments):
    result = QProcess.startDetached(program, arguments)
    if isinstance(result, tuple):
        return bool(result[0])
    return bool(result)


def _remove_profile(path):
    try:
        os.remove(path)
    except OSError:
        pass


class RemoteDesktopLauncher:
    """Create a short-lived RDP profile and start the Windows client."""

    def __init__(
            self,
            *,
            program=None,
            process_launcher=None,
            temporary_root=None,
            cleanup_delay_ms=300_000):
        self.program = program or os.path.join(
            os.environ.get("SystemRoot", r"C:\Windows"),
            "System32",
            "mstsc.exe",
        )
        self._process_launcher = process_launcher or _start_mstsc
        self._temporary_root = temporary_root
        self._cleanup_delay_ms = int(cleanup_delay_ms)

    def launch(self, host, *, password=""):
        if not os.path.isfile(self.program):
            raise RemoteDesktopLaunchError(
                "找不到 Windows 远程桌面客户端 mstsc.exe。")
        profile_path = write_rdp_profile(
            host,
            temporary_root=self._temporary_root,
            password=password,
        )
        try:
            started = self._process_launcher(
                self.program, [profile_path])
        except OSError as exc:
            _remove_profile(profile_path)
            raise RemoteDesktopLaunchError(
                "无法启动 Windows 远程桌面客户端。") from exc
        if not started:
            _remove_profile(profile_path)
            raise RemoteDesktopLaunchError(
                "Windows 远程桌面客户端启动失败。")
        # mstsc reads the profile during startup. Keep it briefly so slow
        # clients and redirectors can finish opening it, then remove it.
        QTimer.singleShot(
            self._cleanup_delay_ms,
            lambda path=profile_path: _remove_profile(path),
        )
        return profile_path

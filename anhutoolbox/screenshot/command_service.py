"""Local command transport for the running AnhuToolbox process."""

from __future__ import annotations

import getpass
import hashlib
import json
import os
import time
from collections.abc import Callable
from typing import Any
from uuid import uuid4

from PySide6.QtCore import QEventLoop, QObject, QTimer
from PySide6.QtGui import QImage
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication

from anhutoolbox.app import settings
from anhutoolbox.core.version import __version__

from .models import CaptureExport


_MAX_REQUEST_BYTES = 1024 * 1024
_COMMAND_TIMEOUT_MS = 1500
_CAPTURE_WAIT_TIMEOUT_MS = 30 * 60 * 1000
_SETTINGS_SECTIONS = frozenset(
    {
        "general",
        "startup",
        "update",
        "about",
        "pet",
        "screenshot",
        "capture",
        "pin",
        "record",
        "picker",
        "ocr",
        "hotkeys",
        "editor",
    }
)


class CommandTransportError(RuntimeError):
    pass


class CommandNotRunning(CommandTransportError):
    pass


class CommandTimeout(CommandTransportError):
    pass


def command_server_name() -> str:
    """Return a stable, user-scoped local socket name."""

    user = getpass.getuser() or "user"
    digest = hashlib.sha256(user.encode("utf-8")).hexdigest()[:12]
    return f"AnhuToolbox.Screenshot.Commands.v1.{digest}"


def send_command(
    command: str,
    args: dict[str, Any] | None = None,
    *,
    timeout_ms: int = _COMMAND_TIMEOUT_MS,
    server_name: str | None = None,
) -> dict[str, Any]:
    """Send one JSON command to a running instance and return its response."""

    socket = QLocalSocket()
    socket.connectToServer(server_name or command_server_name())
    connect_timeout_ms = min(1500, max(1, int(timeout_ms)))
    if not socket.waitForConnected(connect_timeout_ms):
        socket.abort()
        raise CommandNotRunning("AnhuToolbox 正在运行实例不可用")

    request_id = uuid4().hex
    payload = json.dumps(
        {
            "id": request_id,
            "command": str(command),
            "args": dict(args or {}),
        },
        ensure_ascii=False,
    ).encode("utf-8") + b"\n"
    if socket.write(payload) != len(payload):
        socket.abort()
        raise CommandTransportError("无法发送命令")
    socket.flush()

    deadline = time.monotonic() + max(1, int(timeout_ms)) / 1000.0
    buffer = bytearray()
    while True:
        newline = buffer.find(b"\n")
        if newline >= 0:
            break
        remaining_ms = int((deadline - time.monotonic()) * 1000)
        if remaining_ms <= 0:
            socket.abort()
            raise CommandTimeout("等待 AnhuToolbox 响应超时")
        if socket.bytesAvailable() <= 0 and not socket.waitForReadyRead(remaining_ms):
            if socket.error() == QLocalSocket.LocalSocketError.PeerClosedError:
                socket.abort()
                raise CommandTransportError("AnhuToolbox 在响应前关闭了连接")
            socket.abort()
            raise CommandTimeout("等待 AnhuToolbox 响应超时")
        buffer.extend(bytes(socket.readAll()))

    socket.disconnectFromServer()
    raw = bytes(buffer[:newline])
    try:
        response = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CommandTransportError("AnhuToolbox 返回了无效响应") from exc
    if not isinstance(response, dict):
        raise CommandTransportError("AnhuToolbox 返回了无效响应")
    if response.get("id") not in (None, request_id):
        raise CommandTransportError("AnhuToolbox 响应标识不匹配")
    return response


def _ensure_screenshot_page(window):
    ensure = getattr(window, "_ensure_screenshot_page", None)
    if callable(ensure):
        page = ensure()
        if page is not None:
            return page
    pages = getattr(window, "_library_pages", None)
    if isinstance(pages, dict) and "screenshot" in pages:
        return pages["screenshot"]
    builder = getattr(window, "_build_extra_tabs", None)
    if callable(builder):
        builder()
    pages = getattr(window, "_library_pages", None)
    if isinstance(pages, dict):
        return pages.get("screenshot")
    return None


def _open_screenshot_page(window) -> None:
    pet_controller = getattr(window, "_pet_controller", None)
    opener = getattr(pet_controller, "_open_screenshot_page", None)
    if callable(opener):
        opener()
        return

    page = _ensure_screenshot_page(window)
    if page is None:
        raise RuntimeError("截图与录屏页面不可用")
    show_window = getattr(window, "show_window", None)
    if callable(show_window):
        show_window()
    else:
        show_normal = getattr(window, "showNormal", None)
        if callable(show_normal):
            show_normal()
    library_stack = getattr(window, "_library_stack", None)
    if library_stack is not None:
        library_stack.setCurrentWidget(page)
    tab_widget = getattr(window, "_tab_widget", None)
    if tab_widget is not None:
        tab_widget.setCurrentWidget(library_stack)


def _open_settings_section(window, section: str | None) -> None:
    opener = getattr(window, "open_settings_center", None)
    if callable(opener):
        if opener(section):
            return
    page = _ensure_screenshot_page(window)
    _open_screenshot_page(window)
    if page is not None and section is not None:
        focus = getattr(page, "focus_settings_section", None)
        if callable(focus):
            focus(section)


def _controller_for(window):
    page = _ensure_screenshot_page(window)
    controller = getattr(page, "controller", page)
    if controller is None:
        raise RuntimeError("截图与录屏控制器不可用")
    return controller


def _capture_export_from_args(args: dict[str, Any]) -> CaptureExport | None:
    copy = bool(args.get("copy", False))
    save_path = str(args.get("save_path") or "").strip()
    pin = bool(args.get("pin", False))
    if not (copy or save_path or pin):
        return None
    return CaptureExport(copy=copy, save_path=save_path, pin=pin)


def handle_window_command(
    window,
    command: str,
    args: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute a command against the live main window."""

    args = dict(args or {})
    command = str(command or "").strip().lower()

    if command == "status":
        try:
            controller = _controller_for(window)
        except RuntimeError:
            controller = None
        pin_manager = getattr(controller, "pin_manager", None)
        return {
            "running": True,
            "version": __version__,
            "overlay": bool(getattr(controller, "overlay", None) is not None),
            "picker": bool(getattr(controller, "picker", None) is not None),
            "pins": int(getattr(pin_manager, "count", 0) or 0),
        }

    if command == "activate":
        show_window = getattr(window, "show_window", None)
        if callable(show_window):
            show_window()
        else:
            for method_name in ("showNormal", "raise_", "activateWindow"):
                method = getattr(window, method_name, None)
                if callable(method):
                    method()
        return {"activated": True}

    if command == "settings":
        raw_section = args.get("page")
        section = (
            str(raw_section).strip().lower()
            if raw_section not in (None, "")
            else None
        )
        if section is not None and section not in _SETTINGS_SECTIONS:
            raise ValueError(f"未知设置页：{section}")
        QTimer.singleShot(
            0,
            lambda section=section: _open_settings_section(window, section),
        )
        result: dict[str, Any] = {"opened": True}
        if section is not None:
            result["page"] = section
        return result

    if command == "update":
        check = getattr(window, "_start_update_check", None)
        if not callable(check):
            raise RuntimeError("更新检查不可用")
        QTimer.singleShot(0, lambda: check(manual=True))
        return {"checking": True}

    if command == "quit":
        def close_window() -> None:
            window._close_authorized = True
            close = getattr(window, "close", None)
            if callable(close):
                close()
            app = QApplication.instance()
            if app is not None:
                app.quit()

        QTimer.singleShot(30, close_window)
        return {"quitting": True}

    actions = {
        "capture": "capture",
        "copy": "copy",
        "quick-save": "quick_save",
        "pin": "pin",
        "toggle-pins": "toggle_pins",
        "picker": "picker",
        "ocr": "ocr",
        "ocr-copy": "ocr_copy",
        "long": "long",
        "record": "record",
        "save-window": "save_window",
    }
    if command not in actions:
        raise ValueError(f"未知命令：{command}")

    controller = _controller_for(window)
    if command == "pin":
        text = args.get("text")
        image_path = args.get("image")
        if text is not None:
            if not bool(settings.get("screenshot.pin_text_enabled", True)):
                raise ValueError(
                    "文字贴图已在设置中关闭，请先在截图设置中启用。"
                )
            pin_manager = getattr(controller, "pin_manager", None)
            if pin_manager is None:
                raise RuntimeError("贴图管理器不可用")
            pin_manager.show_text(str(text))
            return {"accepted": True, "kind": "text"}
        if image_path:
            image = QImage(str(image_path))
            if image.isNull():
                raise ValueError(f"无法读取图片：{image_path}")
            show_pin_image = getattr(controller, "show_pin_image", None)
            if not callable(show_pin_image):
                raise RuntimeError("图片贴图不可用")
            show_pin_image(image)
            return {"accepted": True, "kind": "image"}
        accepted = controller.pin_clipboard()
        if not accepted:
            raise RuntimeError("剪贴板中没有可贴的图片或文字")
        return {"accepted": True, "kind": "clipboard"}

    capture_export = (
        _capture_export_from_args(args) if command == "capture" else None
    )
    if command == "capture" and bool(args.get("wait", False)):
        return _wait_for_capture_command(
            controller,
            args,
            export=capture_export,
        )

    if command == "capture" and capture_export is not None:
        if getattr(controller, "picker", None) is not None:
            raise RuntimeError("取色器正在使用，无法开始截图")
        if bool(getattr(controller, "_shutting_down", False)):
            raise RuntimeError("应用正在退出，无法开始截图")
        if (
            getattr(controller, "overlay", None) is not None
            or bool(getattr(controller, "_capture_pending", False))
        ):
            raise RuntimeError("已有截图选区正在使用，无法应用新的输出参数")
        capture_interactive = getattr(controller, "capture_interactive", None)
        if not callable(capture_interactive):
            raise RuntimeError("当前截图控制器不支持交互输出")
        capture_interactive(export=capture_export)
        return {"accepted": True}

    if command in {"capture", "copy", "quick-save", "ocr", "ocr-copy", "long", "record"}:
        controller.handle_hotkey(actions[command])
        return {"accepted": True}

    result = controller.handle_hotkey(actions[command])
    if command in {"toggle-pins", "picker", "save-window"}:
        return {"accepted": True, "result": result}
    return {"accepted": True}


def _wait_for_capture_command(
    controller,
    args: dict[str, Any],
    *,
    export: CaptureExport | None = None,
) -> dict[str, Any]:
    signal = getattr(controller, "capture_finished", None)
    if signal is None:
        raise RuntimeError("当前截图控制器不支持等待完成结果")
    if getattr(controller, "picker", None) is not None:
        raise RuntimeError("取色器正在使用，无法开始截图")
    if bool(getattr(controller, "_shutting_down", False)):
        raise RuntimeError("应用正在退出，无法开始截图")
    if export is not None and (
        getattr(controller, "overlay", None) is not None
        or bool(getattr(controller, "_capture_pending", False))
    ):
        raise RuntimeError("已有截图任务正在使用，无法应用新的输出参数")
    raw_timeout = args.get("timeout_ms", _CAPTURE_WAIT_TIMEOUT_MS)
    try:
        timeout_ms = int(raw_timeout)
    except (TypeError, ValueError, OverflowError):
        timeout_ms = _CAPTURE_WAIT_TIMEOUT_MS
    timeout_ms = min(
        _CAPTURE_WAIT_TIMEOUT_MS,
        max(1, timeout_ms),
    )
    loop = QEventLoop()
    timer = QTimer(loop)
    timer.setSingleShot(True)
    results: list[dict[str, Any]] = []
    timed_out = False

    def on_finished(payload: object) -> None:
        if not isinstance(payload, dict):
            payload = {"completed": False, "cancelled": True}
        results.append(dict(payload))
        loop.quit()

    def on_timeout() -> None:
        nonlocal timed_out
        timed_out = True
        loop.quit()

    signal.connect(on_finished)
    timer.timeout.connect(on_timeout)
    try:
        if export is not None:
            capture_interactive = getattr(
                controller,
                "capture_interactive",
                None,
            )
            if not callable(capture_interactive):
                raise RuntimeError("当前截图控制器不支持交互输出")
            capture_interactive(export=export)
        else:
            controller.handle_hotkey("capture")
        if not results:
            timer.start(timeout_ms)
            loop.exec()
    finally:
        timer.stop()
        try:
            signal.disconnect(on_finished)
        except (RuntimeError, TypeError):
            pass
    if timed_out:
        raise RuntimeError("等待交互截图超时")
    if not results:
        return {"completed": False, "cancelled": True}
    result = results[0]
    error = result.get("error")
    if error:
        raise RuntimeError(str(error))
    return result


class ScreenshotCommandService(QObject):
    """Serve bounded JSON commands over a per-user local socket."""

    def __init__(
        self,
        window,
        parent=None,
        *,
        server_name: str | None = None,
        handler: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(parent)
        self._window = window
        self._server_name = server_name or command_server_name()
        self._handler = handler
        self._server = QLocalServer(self)
        if os.name == "nt":
            self._server.setSocketOptions(
                QLocalServer.SocketOption.UserAccessOption,
            )
        self._server.newConnection.connect(self._accept_connections)
        self._buffers: dict[int, bytearray] = {}
        self._sockets: dict[int, QLocalSocket] = {}

    @property
    def server_name(self) -> str:
        return self._server_name

    @property
    def is_listening(self) -> bool:
        return bool(self._server.isListening())

    def start(self) -> bool:
        if self._server.isListening():
            return True
        if os.name != "nt":
            QLocalServer.removeServer(self._server_name)
        return bool(self._server.listen(self._server_name))

    def close(self) -> None:
        for socket in tuple(self._sockets.values()):
            socket.abort()
        self._sockets.clear()
        self._buffers.clear()
        self._server.close()

    def _accept_connections(self) -> None:
        while self._server.hasPendingConnections():
            socket = self._server.nextPendingConnection()
            if socket is None:
                continue
            key = id(socket)
            self._sockets[key] = socket
            self._buffers[key] = bytearray()
            socket.readyRead.connect(lambda key=key: self._read_socket(key))
            socket.disconnected.connect(lambda key=key: self._drop_socket(key))

    def _read_socket(self, key: int) -> None:
        socket = self._sockets.get(key)
        if socket is None:
            return
        buffer = self._buffers[key]
        buffer.extend(bytes(socket.readAll()))
        if len(buffer) > _MAX_REQUEST_BYTES:
            self._send_response(
                socket,
                {"ok": False, "code": 2, "error": "命令请求过大"},
            )
            self._close_socket(socket)
            return
        newline = buffer.find(b"\n")
        if newline < 0:
            return
        raw = bytes(buffer[:newline])
        del buffer[: newline + 1]
        self._dispatch(socket, raw)
        if newline + 1 < len(buffer):
            self._close_socket(socket)

    def _dispatch(self, socket: QLocalSocket, raw: bytes) -> None:
        request_id = None
        try:
            request = json.loads(raw.decode("utf-8"))
            if not isinstance(request, dict):
                raise ValueError("命令必须是 JSON 对象")
            request_id = request.get("id")
            command = str(request.get("command") or "").strip()
            args = request.get("args") or {}
            if not command:
                raise ValueError("缺少命令名")
            if not isinstance(args, dict):
                raise ValueError("args 必须是对象")
            if self._handler is not None:
                result = self._handler(command, args)
            else:
                result = handle_window_command(
                    self._window,
                    command,
                    args,
                )
            response = {
                "ok": True,
                "id": request_id,
                "command": command,
                "code": 0,
                "data": result if isinstance(result, dict) else {"result": result},
            }
        except ValueError as exc:
            response = {
                "ok": False,
                "id": request_id,
                "code": 2,
                "error": str(exc),
            }
        except Exception as exc:
            response = {
                "ok": False,
                "id": request_id,
                "code": 1,
                "error": str(exc),
            }
        self._send_response(socket, response)
        self._close_socket(socket)

    @staticmethod
    def _send_response(socket: QLocalSocket, response: dict[str, Any]) -> None:
        payload = json.dumps(
            response,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8") + b"\n"
        try:
            socket.write(payload)
            socket.flush()
            socket.waitForBytesWritten(500)
        except Exception:
            pass

    def _close_socket(self, socket: QLocalSocket) -> None:
        key = id(socket)
        self._buffers.pop(key, None)
        self._sockets.pop(key, None)
        socket.disconnectFromServer()
        socket.deleteLater()

    def _drop_socket(self, key: int) -> None:
        self._buffers.pop(key, None)
        socket = self._sockets.pop(key, None)
        if socket is not None:
            socket.deleteLater()


def activate_existing_instance(
    *,
    timeout_ms: int = 800,
    server_name: str | None = None,
) -> bool:
    """Ask an existing instance to show itself, returning False if none runs."""

    try:
        send_command(
            "activate",
            timeout_ms=timeout_ms,
            server_name=server_name,
        )
    except CommandNotRunning:
        return False
    except CommandTransportError:
        # The server accepted our connection, so an instance is already
        # running even if it could not answer in time.  Starting a second GUI
        # here would create duplicate tray icons and global shortcuts.
        return True
    # Any response proves an existing instance handled the request.
    return True

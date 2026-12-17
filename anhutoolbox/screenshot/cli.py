"""Command-line interface for screenshots, pins, OCR and app control."""

from __future__ import annotations

import argparse
import ctypes
import io
import json
import os
import subprocess
import sys
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from anhutoolbox.app import settings
from anhutoolbox.core.app_paths import choose_data_root
from anhutoolbox.core.version import __version__

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_NOT_RUNNING = 4
EXIT_CANCELLED = 6

CLI_COMMANDS = frozenset(
    {
        "version",
        "start",
        "status",
        "quit",
        "exit",
        "activate",
        "settings",
        "update",
        "capture",
        "pin",
        "pick",
        "picker",
        "ocr",
    }
)


class CliUsageError(ValueError):
    pass


class _WindowsHandleTextStream(io.TextIOBase):
    """Write text to an inherited Windows console or redirected handle."""

    def __init__(self, handle: int, *, console: bool) -> None:
        super().__init__()
        self._handle = int(handle)
        self._console = bool(console)

    @property
    def encoding(self) -> str:
        return "utf-8"

    @property
    def errors(self) -> str:
        return "replace"

    def writable(self) -> bool:
        return True

    def isatty(self) -> bool:
        return self._console

    def flush(self) -> None:
        return None

    def write(self, text: str) -> int:
        if not isinstance(text, str):
            raise TypeError("write() argument must be str")
        if not text or self.closed:
            return 0
        kernel32 = ctypes.windll.kernel32
        if self._console:
            kernel32.WriteConsoleW.argtypes = [
                wintypes.HANDLE,
                wintypes.LPWSTR,
                wintypes.DWORD,
                ctypes.POINTER(wintypes.DWORD),
                ctypes.c_void_p,
            ]
            kernel32.WriteConsoleW.restype = wintypes.BOOL
            offset = 0
            while offset < len(text):
                end = min(offset + 4096, len(text))
                if (
                    end < len(text)
                    and 0xD800 <= ord(text[end - 1]) <= 0xDBFF
                ):
                    end -= 1
                chunk = text[offset:end]
                buffer = ctypes.create_unicode_buffer(chunk)
                written = wintypes.DWORD()
                if not kernel32.WriteConsoleW(
                    self._handle,
                    buffer,
                    len(chunk),
                    ctypes.byref(written),
                    None,
                ) or written.value <= 0:
                    raise OSError("无法写入 Windows 控制台")
                offset += int(written.value)
            return len(text)

        kernel32.WriteFile.argtypes = [
            wintypes.HANDLE,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
            ctypes.c_void_p,
        ]
        kernel32.WriteFile.restype = wintypes.BOOL
        data = text.encode("utf-8")
        offset = 0
        while offset < len(data):
            chunk = data[offset:]
            written = wintypes.DWORD()
            if not kernel32.WriteFile(
                self._handle,
                chunk,
                len(chunk),
                ctypes.byref(written),
                None,
            ):
                raise OSError("无法写入标准输出")
            if written.value <= 0:
                raise OSError("标准输出写入被截断")
            offset += int(written.value)
        return len(text)


def _windows_standard_handle(stream_index: int) -> int | None:
    kernel32 = ctypes.windll.kernel32
    kernel32.GetStdHandle.argtypes = [wintypes.DWORD]
    kernel32.GetStdHandle.restype = wintypes.HANDLE
    handle = kernel32.GetStdHandle(stream_index & 0xFFFFFFFF)
    if not handle or int(handle) == ctypes.c_void_p(-1).value:
        return None
    return int(handle)


def _windows_console_output_handle() -> int | None:
    kernel32 = ctypes.windll.kernel32
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    handle = kernel32.CreateFileW(
        "CONOUT$",
        0x40000000,
        0x00000003,
        None,
        3,
        0,
        None,
    )
    if not handle or int(handle) == ctypes.c_void_p(-1).value:
        return None
    return int(handle)


def _windows_stream_from_handle(handle: int) -> _WindowsHandleTextStream:
    kernel32 = ctypes.windll.kernel32
    kernel32.GetConsoleMode.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.GetConsoleMode.restype = wintypes.BOOL
    mode = wintypes.DWORD()
    console = bool(kernel32.GetConsoleMode(handle, ctypes.byref(mode)))
    return _WindowsHandleTextStream(handle, console=console)


def _install_windows_cli_streams() -> bool:
    """Restore output streams in a windowed PyInstaller executable."""

    missing = {
        name: stream is None
        for name, stream in (("stdout", sys.stdout), ("stderr", sys.stderr))
        if stream is None
    }
    if not missing:
        return False
    handles = {
        "stdout": _windows_standard_handle(-11),
        "stderr": _windows_standard_handle(-12),
    }
    if any(handles[name] is None for name in missing):
        try:
            kernel32 = ctypes.windll.kernel32
            kernel32.AttachConsole.argtypes = [wintypes.DWORD]
            kernel32.AttachConsole.restype = wintypes.BOOL
            kernel32.AttachConsole(0xFFFFFFFF)
        except (AttributeError, OSError, TypeError, ValueError):
            pass
        handles = {
            "stdout": _windows_standard_handle(-11),
            "stderr": _windows_standard_handle(-12),
        }
        if any(handles[name] is None for name in missing):
            console_handle = _windows_console_output_handle()
            if console_handle is not None:
                for name in missing:
                    if handles[name] is None:
                        handles[name] = console_handle
    installed = False
    for name in missing:
        handle = handles[name]
        if handle is None:
            stream = open(os.devnull, "w", encoding="utf-8")
        else:
            stream = _windows_stream_from_handle(handle)
        setattr(sys, name, stream)
        installed = True
    return installed


def _ensure_cli_output_streams() -> None:
    if sys.stdout is not None and sys.stderr is not None:
        return
    if os.name == "nt":
        _install_windows_cli_streams()
        return
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise CliUsageError(message)


@dataclass(frozen=True)
class CliContext:
    base_dir: Path
    data_dir: Path
    server_name: str | None = None


def is_cli_invocation(argv: list[str]) -> bool:
    if not argv:
        return False
    if "--settings" in argv:
        return True
    if any(arg in {"-h", "--help", "--version", "--json"} for arg in argv):
        return True
    for arg in argv:
        if not arg.startswith("-"):
            return arg.lower() in CLI_COMMANDS
    return False


def _add_json_flag(parser: argparse.ArgumentParser, *, suppress_default=False):
    default = argparse.SUPPRESS if suppress_default else False
    parser.add_argument(
        "--json",
        action="store_true",
        default=default,
        help="输出机器可读 JSON",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="AnhuToolbox",
        description="Anhu 百宝箱截图、贴图、取色与 OCR 命令行接口",
    )
    _add_json_flag(parser)
    parser.add_argument(
        "--version",
        action="version",
        version=f"AnhuToolbox {__version__}",
    )
    subparsers = parser.add_subparsers(dest="command")

    version_parser = subparsers.add_parser(
        "version", help="显示版本")
    _add_json_flag(version_parser, suppress_default=True)

    for name, help_text in (
        ("start", "启动或激活安护百宝箱"),
        ("status", "查询正在运行的百宝箱"),
        ("activate", "显示并激活正在运行的百宝箱"),
        ("update", "立即检查更新"),
    ):
        child = subparsers.add_parser(name, help=help_text)
        _add_json_flag(child, suppress_default=True)
    quit_parser = subparsers.add_parser(
        "quit",
        aliases=("exit",),
        help="退出正在运行的百宝箱",
    )
    _add_json_flag(quit_parser, suppress_default=True)
    settings_parser = subparsers.add_parser(
        "settings",
        help="打开设置中心",
    )
    _add_json_flag(settings_parser, suppress_default=True)
    settings_parser.add_argument(
        "page",
        nargs="?",
        choices=(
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
        ),
        help="滚动到指定设置区域",
    )

    capture = subparsers.add_parser(
        "capture",
        help="截图；区域/全屏无头运行，不带范围时唤起交互选区",
    )
    _add_json_flag(capture, suppress_default=True)
    capture_kind = capture.add_mutually_exclusive_group()
    capture_kind.add_argument(
        "--full", action="store_true", help="截取整个虚拟桌面")
    capture_kind.add_argument(
        "--rect",
        metavar="X,Y,W,H",
        help="截取指定逻辑屏幕区域",
    )
    capture.add_argument(
        "--out", metavar="PATH", help="保存到指定图片文件")
    capture.add_argument(
        "--clip", action="store_true", help="复制图片到剪贴板")
    capture.add_argument(
        "--pin", action="store_true", help="以桌面贴图显示截图")
    capture.add_argument(
        "--ocr", action="store_true", help="同时识别截图中文字")
    capture.add_argument(
        "--wait",
        action="store_true",
        help="等待交互截图完成后再返回",
    )
    capture.add_argument(
        "--once",
        action="store_true",
        help="没有运行实例时独立完成本次截图并退出",
    )

    pin = subparsers.add_parser("pin", help="粘贴剪贴板、文字或图片")
    _add_json_flag(pin, suppress_default=True)
    pin.add_argument(
        "image_path",
        nargs="?",
        metavar="IMAGE",
        help="贴指定图片文件（省略时使用剪贴板）",
    )
    pin_kind = pin.add_mutually_exclusive_group()
    pin_kind.add_argument(
        "--clipboard",
        action="store_true",
        help="贴剪贴板内容（默认）",
    )
    pin_kind.add_argument(
        "--text", metavar="TEXT", help="贴一段文字")
    pin_kind.add_argument(
        "--image", metavar="PATH", help="贴指定图片文件")

    picker = subparsers.add_parser(
        "picker",
        aliases=("pick",),
        help="全屏像素取色",
    )
    _add_json_flag(picker, suppress_default=True)
    picker.add_argument(
        "--format",
        choices=("hex", "rgb"),
        help="覆盖设置中的颜色格式",
    )
    picker.add_argument(
        "--no-copy",
        action="store_true",
        help="只输出颜色，不写入剪贴板",
    )

    ocr = subparsers.add_parser(
        "ocr",
        help="识别桌面区域文字；无 --full/--rect 时唤起交互选区",
    )
    _add_json_flag(ocr, suppress_default=True)
    ocr_kind = ocr.add_mutually_exclusive_group()
    ocr_kind.add_argument(
        "--full", action="store_true", help="识别整个虚拟桌面")
    ocr_kind.add_argument(
        "--rect",
        metavar="X,Y,W,H",
        help="识别指定逻辑屏幕区域",
    )
    ocr.add_argument(
        "--copy",
        action="store_true",
        help="把识别文本复制到剪贴板",
    )
    return parser


def parse_cli_args(argv: list[str]) -> argparse.Namespace:
    return build_parser().parse_args(list(argv))


def _default_base_dir() -> Path:
    return Path(__file__).resolve().parents[2]


def _context(
    base_dir: str | Path | None,
    server_name: str | None,
) -> CliContext:
    base = Path(base_dir).resolve() if base_dir else _default_base_dir()
    data_root = Path(choose_data_root(str(base)))
    data_dir = data_root / "data"
    return CliContext(
        base_dir=base,
        data_dir=data_dir,
        server_name=server_name,
    )


def _init_settings(context: CliContext) -> None:
    settings.init(str(context.data_dir / "settings.json"))


def _write_json(payload: dict[str, Any]) -> None:
    # JSON is frequently consumed through redirected stdout.  Keeping it ASCII
    # avoids Windows code-page mismatches while remaining valid UTF-8 JSON.
    print(json.dumps(payload, ensure_ascii=True))


def _error_payload(message: str, code: int) -> dict[str, Any]:
    return {"ok": False, "code": int(code), "error": str(message)}


def _emit_error(message: str, code: int, *, json_mode: bool) -> int:
    if json_mode:
        _write_json(_error_payload(message, code))
    else:
        print(f"错误：{message}", file=sys.stderr)
    return code


def _ensure_qt_app(*, gui: bool):
    from PySide6.QtCore import QCoreApplication

    instance = QCoreApplication.instance()
    if instance is not None:
        if gui:
            from PySide6.QtWidgets import QApplication

            if not isinstance(instance, QApplication):
                raise RuntimeError("GUI 命令无法复用现有 Core 应用实例")
            from anhutoolbox.ui.wheel_guard import (
                install_application_wheel_guard,
            )

            install_application_wheel_guard(instance)
        return instance
    if gui:
        from PySide6.QtWidgets import QApplication
        from anhutoolbox.ui.wheel_guard import install_application_wheel_guard

        application = QApplication(["AnhuToolbox"])
        install_application_wheel_guard(application)
        return application
    return QCoreApplication(["AnhuToolbox"])


def _parse_rect(value: str) -> Any:
    from PySide6.QtCore import QRect

    pieces = [piece.strip() for piece in str(value).split(",")]
    if len(pieces) != 4:
        raise ValueError("矩形格式应为 X,Y,W,H")
    try:
        x, y, width, height = (int(piece) for piece in pieces)
    except ValueError as exc:
        raise ValueError("矩形坐标必须是整数") from exc
    if width <= 0 or height <= 0:
        raise ValueError("矩形宽高必须大于 0")
    return QRect(x, y, width, height)


def _remote_call(
    context: CliContext,
    command: str,
    args: dict[str, Any] | None = None,
    *,
    timeout_ms: int = 1500,
):
    from .command_service import send_command

    return send_command(
        command,
        args,
        timeout_ms=timeout_ms,
        server_name=context.server_name,
    )


def _run_start(context: CliContext, *, json_mode: bool) -> int:
    from .command_service import CommandNotRunning, CommandTransportError

    try:
        response = _remote_call(context, "activate")
    except CommandNotRunning:
        response = None
    except CommandTransportError as exc:
        return _emit_error(str(exc), EXIT_ERROR, json_mode=json_mode)
    if response is not None:
        if not response.get("ok"):
            return _emit_error(
                str(response.get("error") or "激活百宝箱失败"),
                int(response.get("code") or EXIT_ERROR),
                json_mode=json_mode,
            )
        payload = {"started": False, "activated": True}
        if json_mode:
            _write_json({"ok": True, "data": payload})
        else:
            print("安护百宝箱已在运行，已切换到主窗口")
        return EXIT_OK

    command = (
        [sys.executable]
        if getattr(sys, "frozen", False)
        else [sys.executable, str(context.base_dir / "main.py")]
    )
    kwargs: dict[str, Any] = {
        "cwd": str(context.base_dir),
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if os.name == "nt":
        kwargs["creationflags"] = (
            subprocess.DETACHED_PROCESS
            | subprocess.CREATE_NEW_PROCESS_GROUP
        )
    else:
        kwargs["start_new_session"] = True
    try:
        process = subprocess.Popen(command, **kwargs)
    except OSError as exc:
        return _emit_error(
            f"启动安护百宝箱失败：{exc}",
            EXIT_ERROR,
            json_mode=json_mode,
        )
    payload = {"started": True, "activated": False, "pid": process.pid}
    if json_mode:
        _write_json({"ok": True, "data": payload})
    else:
        print("已启动安护百宝箱")
    return EXIT_OK


def _capture_native(frame, selection):
    from PySide6.QtCore import QRect

    local = selection.translated(-frame.geometry.topLeft())
    local = local.intersected(QRect(0, 0, frame.image.width(), frame.image.height()))
    if not local.isValid():
        raise ValueError("选区不在当前虚拟桌面范围内")
    image, scale_x, scale_y = frame.capture_native_selection(local)
    image.setDevicePixelRatio(max(scale_x, scale_y))
    return image


def _capture_output_target(
    output_path: str | Path,
    *,
    image_format: str,
    filename_template: str,
) -> Path:
    raw = os.fspath(output_path)
    target = Path(raw).expanduser()
    if target.is_dir() or raw.endswith(("/", "\\")):
        from .image_io import unique_screenshot_path

        directory = target.resolve()
        directory.mkdir(parents=True, exist_ok=True)
        return unique_screenshot_path(
            directory,
            image_format,
            template=filename_template,
        )
    return target.resolve()


def _interactive_capture_export_args(args) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    output_path = getattr(args, "out", None)
    if output_path:
        image_format = str(
            settings.get("screenshot.image_format", "PNG") or "PNG")
        filename_template = str(
            settings.get(
                "screenshot.filename_template",
                "截图_{date}_{time}",
            )
            or "截图_{date}_{time}"
        )
        payload["save_path"] = str(
            _capture_output_target(
                output_path,
                image_format=image_format,
                filename_template=filename_template,
            )
        )
    if bool(getattr(args, "clip", False)):
        payload["copy"] = True
    if bool(getattr(args, "pin", False)):
        payload["pin"] = True
    return payload


def _headless_capture(args, context: CliContext) -> tuple[dict[str, Any], object | None]:
    from PySide6.QtCore import QRect

    from .image_io import copy_image, copy_text, save_image
    from .monitors import capture_virtual_desktop
    from .ocr import clean_ocr_text, recognize_image
    from .pin import PinManager

    frame = capture_virtual_desktop()
    if args.full:
        selection = QRect(0, 0, frame.image.width(), frame.image.height())
    else:
        selection = _parse_rect(args.rect)
        selection = selection.translated(-frame.geometry.topLeft())
    image = _capture_native(frame, selection.translated(frame.geometry.topLeft()))

    is_ocr_command = args.command == "ocr"
    wants_ocr = bool(getattr(args, "ocr", False) or is_ocr_command)
    wants_clip = bool(getattr(args, "clip", False))
    wants_pin = bool(getattr(args, "pin", False))
    wants_text_copy = bool(
        args.command == "ocr" and getattr(args, "copy", False))
    if (
        args.command == "capture"
        and not wants_ocr
        and not wants_clip
        and not wants_pin
        and not args.out
    ):
        wants_clip = True

    result: dict[str, Any] = {
        "width": image.width(),
        "height": image.height(),
        "pixel_ratio": float(image.devicePixelRatio()),
        "copied": False,
        "pinned": False,
    }
    pin_manager = None
    output_path = getattr(args, "out", None)
    if output_path:
        image_format = str(
            settings.get("screenshot.image_format", "PNG") or "PNG")
        filename_template = str(
            settings.get(
                "screenshot.filename_template",
                "截图_{date}_{time}",
            )
            or "截图_{date}_{time}"
        )
        target = _capture_output_target(
            output_path,
            image_format=image_format,
            filename_template=filename_template,
        )
        saved = save_image(
            image,
            str(context.data_dir),
            configured_dir=str(settings.get("screenshot.save_dir", "") or ""),
            image_format=image_format,
            quality=int(settings.get("screenshot.image_quality", 92) or 92),
            target=target,
        )
        result["path"] = str(saved)

    if wants_clip:
        copy_image(image)
        result["copied"] = True

    if wants_pin:
        pin_manager = PinManager()
        pin_manager.show_image(
            image,
            topmost=bool(settings.get("screenshot.pin_topmost", True)),
            shadow=bool(settings.get("screenshot.pin_shadow", True)),
        )
        result["pinned"] = True

    if wants_ocr:
        ocr_result = recognize_image(image)
        text = clean_ocr_text(ocr_result.text)
        result["ocr"] = {
            "text": text,
            "language": ocr_result.language,
            "table_markdown": ocr_result.table_markdown,
            "table_tsv": ocr_result.table_tsv,
            "warnings": list(ocr_result.warnings),
        }
        if wants_text_copy:
            copy_text(text)
            result["text_copied"] = True
    return result, pin_manager


def _print_capture(result: dict[str, Any], *, json_mode: bool) -> None:
    if json_mode:
        _write_json({"ok": True, "data": result})
        return
    lines = []
    if result.get("path"):
        lines.append(f"已保存：{result['path']}")
    if result.get("copied"):
        lines.append("图片已复制到剪贴板")
    if result.get("pinned"):
        lines.append("图片已贴到桌面")
    if result.get("text_copied"):
        lines.append("文字已复制到剪贴板")
    if lines:
        print("\n".join(lines))
    ocr_data = result.get("ocr")
    if isinstance(ocr_data, dict):
        if lines:
            print()
        print(str(ocr_data.get("text") or ""))


def _run_picker(args, context: CliContext, app) -> int:
    from .image_io import copy_text
    from .monitors import capture_virtual_desktop
    from .picker import ColorPickerOverlay

    frame = capture_virtual_desktop()
    output_format = (
        args.format
        or str(settings.get("screenshot.picker_format", "hex") or "hex")
    )
    zoom = int(settings.get("screenshot.magnifier_zoom", 10) or 10)
    picker = ColorPickerOverlay(
        frame,
        magnifier_zoom=zoom,
        output_format=output_format,
    )
    picked: dict[str, str] = {}

    def on_picked(text: str, _color) -> None:
        picked["text"] = str(text)
        if not args.no_copy:
            copy_text(str(text))
        picker.close()
        app.quit()

    def on_canceled() -> None:
        app.quit()

    picker.color_picked.connect(on_picked)
    picker.canceled.connect(on_canceled)
    picker.show()
    app.exec()
    if "text" not in picked:
        return _emit_error("已取消取色", EXIT_CANCELLED, json_mode=args.json)
    payload = {
        "ok": True,
        "data": {
            "color": picked["text"],
            "format": output_format,
            "copied": not args.no_copy,
        },
    }
    if args.json:
        _write_json(payload)
    else:
        print(picked["text"])
    return EXIT_OK


def _run_pin(args, context: CliContext, app) -> int:
    from PySide6.QtGui import QGuiApplication, QImage

    from .pin import PinManager
    from .command_service import CommandNotRunning, CommandTransportError

    if (
        args.text is not None
        and not bool(settings.get("screenshot.pin_text_enabled", True))
    ):
        return _emit_error(
            "文字贴图已在设置中关闭，请先在截图设置中启用。",
            EXIT_USAGE,
            json_mode=args.json,
        )
    remote_args: dict[str, Any] = {}
    if args.text is not None:
        remote_args["text"] = args.text
    elif args.image:
        remote_args["image"] = str(Path(args.image).expanduser().resolve())
    try:
        response = _remote_call(context, "pin", remote_args)
    except CommandNotRunning:
        response = None
    except CommandTransportError as exc:
        return _emit_error(str(exc), EXIT_ERROR, json_mode=args.json)
    if response is not None:
        if not response.get("ok"):
            return _emit_error(
                str(response.get("error") or "贴图失败"),
                int(response.get("code") or EXIT_ERROR),
                json_mode=args.json,
            )
        if args.json:
            _write_json(response)
        else:
            print("已请求正在运行的百宝箱显示贴图")
        return EXIT_OK

    manager = PinManager()
    topmost = bool(settings.get("screenshot.pin_topmost", True))
    shadow = bool(settings.get("screenshot.pin_shadow", True))
    if args.text is not None:
        if not str(args.text).strip():
            return _emit_error("贴图文字不能为空", EXIT_USAGE, json_mode=args.json)
        manager.show_text(str(args.text), topmost=topmost, shadow=shadow)
        kind = "text"
    elif args.image:
        image = QImage(str(Path(args.image).expanduser().resolve()))
        if image.isNull():
            return _emit_error(f"无法读取图片：{args.image}", EXIT_ERROR, json_mode=args.json)
        manager.show_image(image, topmost=topmost, shadow=shadow)
        kind = "image"
    else:
        clipboard = QGuiApplication.clipboard()
        if clipboard is None:
            return _emit_error("系统剪贴板不可用", EXIT_ERROR, json_mode=args.json)
        image = clipboard.image()
        if not image.isNull():
            manager.show_image(image, topmost=topmost, shadow=shadow)
            kind = "image"
        elif clipboard.text().strip():
            if not bool(settings.get("screenshot.pin_text_enabled", True)):
                return _emit_error(
                    "文字贴图已在设置中关闭，请先在截图设置中启用。",
                    EXIT_USAGE,
                    json_mode=args.json,
                )
            manager.show_text(clipboard.text(), topmost=topmost, shadow=shadow)
            kind = "text"
        else:
            return _emit_error("剪贴板中没有可贴的图片或文字", EXIT_ERROR, json_mode=args.json)
    if args.json:
        _write_json({"ok": True, "data": {"kind": kind, "pinned": True}})
    else:
        print("贴图已显示；关闭全部贴图后命令结束")
    return int(app.exec())


def _run_capture_once(args, context: CliContext) -> int:
    """Complete one interactive capture without leaving a resident GUI."""

    from PySide6.QtCore import QTimer

    from .controller import ScreenshotController
    from .models import CaptureExport

    app = _ensure_qt_app(gui=True)
    controller = ScreenshotController(str(context.data_dir), app=app)
    outcome: dict[str, Any] | None = None

    def finish_if_idle() -> None:
        if outcome is None:
            return
        if getattr(controller, "has_active_tasks", lambda: False)():
            return
        app.quit()

    def on_finished(payload: object) -> None:
        nonlocal outcome
        outcome = (
            dict(payload)
            if isinstance(payload, dict)
            else {
                "completed": False,
                "cancelled": False,
                "intent": "capture",
                "error": "截图控制器返回了无效结果",
            }
        )
        QTimer.singleShot(0, finish_if_idle)

    previous_quit_on_close = bool(app.quitOnLastWindowClosed())
    app.setQuitOnLastWindowClosed(False)
    poll = QTimer()
    poll.setInterval(100)
    poll.timeout.connect(finish_if_idle)
    export_payload = getattr(args, "_interactive_export_args", None)
    if export_payload is None:
        export_payload = _interactive_capture_export_args(args)
    export = (
        CaptureExport(
            copy=bool(export_payload.get("copy", False)),
            save_path=str(export_payload.get("save_path") or ""),
            pin=bool(export_payload.get("pin", False)),
        )
        if export_payload
        else None
    )
    controller.capture_finished.connect(on_finished)
    QTimer.singleShot(
        0,
        lambda: controller.capture_interactive(export=export),
    )
    poll.start()
    try:
        app.exec()
    finally:
        poll.stop()
        try:
            controller.capture_finished.disconnect(on_finished)
        except (RuntimeError, TypeError):
            pass
        controller.shutdown()
        app.setQuitOnLastWindowClosed(previous_quit_on_close)

    if outcome is None:
        return _emit_error(
            "截图已取消",
            EXIT_CANCELLED,
            json_mode=args.json,
        )
    error = outcome.get("error")
    if error:
        return _emit_error(
            str(error),
            EXIT_ERROR,
            json_mode=args.json,
        )
    if outcome.get("cancelled"):
        return _emit_error(
            "已取消截图",
            EXIT_CANCELLED,
            json_mode=args.json,
        )
    if args.json:
        _write_json({"ok": True, "data": outcome})
    elif outcome.get("saved_path"):
        print(f"已保存：{outcome['saved_path']}")
    elif outcome.get("copied"):
        print("截图已复制到剪贴板")
    elif outcome.get("pinned"):
        print("截图已贴到桌面")
    else:
        print("截图已完成")
    return EXIT_OK


def _handle_remote_command(
    args,
    context: CliContext,
    *,
    allow_one_shot: bool = False,
) -> int:
    from .command_service import CommandNotRunning, CommandTransportError

    if args.command == "status":
        try:
            response = _remote_call(context, "status")
        except CommandNotRunning:
            if args.json:
                _write_json(
                    {
                        "ok": False,
                        "code": EXIT_NOT_RUNNING,
                        "error": "AnhuToolbox 未运行",
                        "data": {"running": False},
                    }
                )
            else:
                print("AnhuToolbox 未运行")
            return EXIT_NOT_RUNNING
        except CommandTransportError as exc:
            return _emit_error(str(exc), EXIT_ERROR, json_mode=args.json)
        if args.json:
            _write_json(response)
        else:
            data = response.get("data") or {}
            print(f"AnhuToolbox {data.get('version', __version__)} 正在运行")
        return EXIT_OK if response.get("ok") else EXIT_ERROR

    remote_args: dict[str, Any] = {}
    remote_command = args.command
    if args.command == "capture":
        remote_command = "capture"
        if getattr(args, "wait", False):
            remote_args["wait"] = True
        export_payload = getattr(args, "_interactive_export_args", None)
        if export_payload is None:
            export_payload = _interactive_capture_export_args(args)
        remote_args.update(export_payload)
    elif args.command == "settings":
        page = getattr(args, "page", None)
        if page:
            remote_args["page"] = page
    elif args.command == "ocr":
        remote_command = "ocr-copy" if args.copy else "ocr"
    try:
        response = _remote_call(
            context,
            remote_command,
            remote_args,
            timeout_ms=(
                30 * 60 * 1000
                if getattr(args, "wait", False)
                else 1500
            ),
        )
    except CommandNotRunning:
        if (
            allow_one_shot
            and args.command == "capture"
            and (
                getattr(args, "once", False)
                or getattr(args, "wait", False)
            )
        ):
            return _run_capture_once(args, context)
        return _emit_error(
            "AnhuToolbox 未运行，无法执行该交互命令",
            EXIT_NOT_RUNNING,
            json_mode=args.json,
        )
    except CommandTransportError as exc:
        return _emit_error(str(exc), EXIT_ERROR, json_mode=args.json)
    if not response.get("ok"):
        return _emit_error(
            str(response.get("error") or "命令执行失败"),
            int(response.get("code") or EXIT_ERROR),
            json_mode=args.json,
        )
    response_data = response.get("data") or {}
    if (
        args.command == "capture"
        and getattr(args, "wait", False)
        and response_data.get("cancelled")
    ):
        return _emit_error(
            "已取消截图",
            EXIT_CANCELLED,
            json_mode=args.json,
        )
    if args.json:
        _write_json(response)
    elif args.command == "settings":
        page = getattr(args, "page", None)
        print(
            "已打开截图与录屏设置"
            if not page else f"已打开截图与录屏设置：{page}"
        )
    elif args.command == "update":
        print("已开始检查更新")
    elif args.command == "capture":
        if response_data.get("saved_path"):
            print(f"已保存：{response_data['saved_path']}")
        elif response_data.get("copied"):
            print("截图已复制到剪贴板")
        elif response_data.get("pinned"):
            print("截图已贴到桌面")
        else:
            print("截图已完成")
    else:
        print("已发送命令")
    return EXIT_OK


def run_cli(
    argv: list[str],
    *,
    base_dir: str | Path | None = None,
    server_name: str | None = None,
) -> int:
    """Run the command-line interface and return a process exit code."""

    _ensure_cli_output_streams()
    argv = [
        "settings" if value == "--settings" else value
        for value in argv
    ]
    json_hint = "--json" in argv
    try:
        args = parse_cli_args(argv)
    except CliUsageError as exc:
        return _emit_error(str(exc), EXIT_USAGE, json_mode=json_hint)
    except SystemExit as exc:
        code = exc.code
        return int(code) if isinstance(code, int) else EXIT_OK
    if not hasattr(args, "json"):
        args.json = False
    if args.command == "exit":
        args.command = "quit"
    elif args.command == "pick":
        args.command = "picker"
    if not args.command:
        return _emit_error(
            "缺少命令，请使用 --help 查看用法",
            EXIT_USAGE,
            json_mode=args.json,
        )
    if args.command == "pin" and getattr(args, "image_path", None):
        if args.image or args.text is not None or args.clipboard:
            return _emit_error(
                "IMAGE 位置参数不能与 --image、--text 或 --clipboard 同时使用",
                EXIT_USAGE,
                json_mode=args.json,
            )
        args.image = args.image_path

    if args.command == "version":
        if args.json:
            _write_json({"ok": True, "version": __version__})
        else:
            print(f"AnhuToolbox {__version__}")
        return EXIT_OK

    if args.command in {"capture", "ocr"} and getattr(args, "rect", None):
        try:
            _parse_rect(args.rect)
        except ValueError as exc:
            return _emit_error(str(exc), EXIT_USAGE, json_mode=args.json)

    context = _context(base_dir, server_name)
    _init_settings(context)
    if args.command == "start":
        return _run_start(context, json_mode=args.json)
    if not settings.get("screenshot.ocr_enabled", True) and (
        args.command == "ocr"
        or (args.command == "capture" and getattr(args, "ocr", False))
    ):
        return _emit_error(
            "OCR 已在设置中关闭，请先在截图设置中启用。",
            EXIT_USAGE,
            json_mode=args.json,
        )

    if args.command in {"status", "quit", "activate", "settings", "update"}:
        _ensure_qt_app(gui=False)
        return _handle_remote_command(args, context)

    if args.command == "capture":
        if not args.full and not args.rect:
            if bool(args.ocr):
                return _emit_error(
                    "--ocr 需要同时指定 --full 或 --rect；"
                    "交互截图请在选区工具栏选择“识别文字”",
                    EXIT_USAGE,
                    json_mode=args.json,
                )
            args._interactive_export_args = _interactive_capture_export_args(
                args
            )
            if getattr(args, "once", False) or getattr(
                args,
                "wait",
                False,
            ):
                _ensure_qt_app(gui=True)
                return _handle_remote_command(
                    args,
                    context,
                    allow_one_shot=True,
                )
            _ensure_qt_app(gui=False)
            return _handle_remote_command(args, context)
        app = _ensure_qt_app(gui=True)
        try:
            result, pin_manager = _headless_capture(args, context)
        except (OSError, RuntimeError, ValueError) as exc:
            return _emit_error(str(exc), EXIT_ERROR, json_mode=args.json)
        _print_capture(result, json_mode=args.json)
        if pin_manager is not None:
            return int(app.exec())
        return EXIT_OK

    if args.command == "ocr":
        if not args.full and not args.rect:
            _ensure_qt_app(gui=False)
            return _handle_remote_command(args, context)
        app = _ensure_qt_app(gui=True)
        try:
            result, pin_manager = _headless_capture(args, context)
        except (OSError, RuntimeError, ValueError) as exc:
            return _emit_error(str(exc), EXIT_ERROR, json_mode=args.json)
        _print_capture(result, json_mode=args.json)
        if pin_manager is not None:
            return int(app.exec())
        return EXIT_OK

    if args.command == "picker":
        app = _ensure_qt_app(gui=True)
        try:
            return _run_picker(args, context, app)
        except (OSError, RuntimeError, ValueError) as exc:
            return _emit_error(str(exc), EXIT_ERROR, json_mode=args.json)

    if args.command == "pin":
        app = _ensure_qt_app(gui=True)
        try:
            return _run_pin(args, context, app)
        except (OSError, RuntimeError, ValueError) as exc:
            return _emit_error(str(exc), EXIT_ERROR, json_mode=args.json)

    return _emit_error(
        f"未知命令：{args.command}",
        EXIT_USAGE,
        json_mode=bool(getattr(args, "json", False)),
    )

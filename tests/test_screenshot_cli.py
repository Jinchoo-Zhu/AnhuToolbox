"""Regression tests for screenshot CLI parsing, headless capture and IPC."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEventLoop, QObject, QRect, QTimer, Signal
from PySide6.QtGui import QImage
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication

from anhutoolbox.core.version import __version__
from anhutoolbox.screenshot.cli import (
    CliUsageError,
    EXIT_CANCELLED,
    EXIT_NOT_RUNNING,
    EXIT_OK,
    EXIT_USAGE,
    _WindowsHandleTextStream,
    _ensure_cli_output_streams,
    _parse_rect,
    build_parser,
    is_cli_invocation,
    run_cli,
)
from anhutoolbox.screenshot.command_service import (
    CommandNotRunning,
    CommandTimeout,
    CommandTransportError,
    ScreenshotCommandService,
    activate_existing_instance,
    handle_window_command,
    send_command,
)
from anhutoolbox.screenshot.models import MonitorSpec
from anhutoolbox.screenshot.monitors import DesktopFrame
from anhutoolbox.screenshot.ocr import OcrResult


def _image(width: int, height: int, color: str = "#336699") -> QImage:
    image = QImage(width, height, QImage.Format.Format_ARGB32)
    image.fill(color)
    return image


class _FakePinManager:
    def __init__(self) -> None:
        self.texts: list[str] = []
        self.images: list[QImage] = []

    def show_text(self, text: str, **_kwargs) -> None:
        self.texts.append(text)

    def show_image(self, image: QImage, **_kwargs) -> None:
        self.images.append(image)


class _FakeController:
    def __init__(self) -> None:
        self.overlay = None
        self.picker = None
        self.pin_manager = _FakePinManager()
        self.actions: list[str] = []
        self.exports: list[object] = []

    def handle_hotkey(self, action: str) -> None:
        self.actions.append(action)

    def capture_interactive(self, *, export=None) -> None:
        self.actions.append("capture_interactive")
        self.exports.append(export)

    def pin_clipboard(self) -> bool:
        self.actions.append("pin_clipboard")
        return True

    def show_pin_image(self, image: QImage) -> None:
        self.pin_manager.images.append(image)


class _FakePage:
    def __init__(self) -> None:
        self.controller = _FakeController()
        self.focused_sections: list[str | None] = []

    def focus_settings_section(self, section: str | None = None) -> bool:
        self.focused_sections.append(section)
        return True


class _WaitingController(QObject):
    capture_finished = Signal(object)

    def __init__(
        self,
        result: dict | None = None,
        *,
        delay_ms: int = 5,
    ) -> None:
        super().__init__()
        self.actions: list[str] = []
        self.exports: list[object] = []
        self._result = result
        self._delay_ms = delay_ms

    def handle_hotkey(self, action: str) -> None:
        self.actions.append(action)
        if self._result is not None:
            QTimer.singleShot(
                self._delay_ms,
                lambda: self.capture_finished.emit(dict(self._result or {})),
            )

    def capture_interactive(self, *, export=None) -> None:
        self.exports.append(export)
        if self._result is not None:
            QTimer.singleShot(
                self._delay_ms,
                lambda: self.capture_finished.emit(dict(self._result or {})),
            )


class _OnceController(QObject):
    capture_finished = Signal(object)
    instances: list["_OnceController"] = []
    payload: dict[str, object] = {
        "completed": True,
        "cancelled": False,
        "intent": "copy",
        "copied": True,
    }
    active_checks = 0

    def __init__(self, data_dir: str, app=None) -> None:
        super().__init__()
        self.data_dir = data_dir
        self.app = app
        self.started = False
        self.shutdown_called = False
        self.exports: list[object | None] = []
        self._active_checks = type(self).active_checks
        type(self).instances.append(self)

    def capture_interactive(self, *, export=None) -> None:
        self.started = True
        self.exports.append(export)
        QTimer.singleShot(
            0,
            lambda: self.capture_finished.emit(dict(type(self).payload)),
        )

    def has_active_tasks(self) -> bool:
        if self._active_checks:
            self._active_checks -= 1
            return True
        return False

    def shutdown(self) -> bool:
        self.shutdown_called = True
        return True


class _FakeWindow:
    def __init__(self) -> None:
        self._library_pages = {"screenshot": _FakePage()}
        self._pet_controller = SimpleNamespace(
            _open_screenshot_page=lambda: None, opened=0
        )
        self._start_update_check = lambda **_kwargs: None
        self._close_authorized = False
        self.closed = False

    def close(self) -> None:
        self.closed = True


class CliOutputStreamTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows output handles only")
    def test_redirected_handle_writes_utf8(self) -> None:
        import msvcrt

        read_fd, write_fd = os.pipe()
        try:
            handle = msvcrt.get_osfhandle(write_fd)
            stream = _WindowsHandleTextStream(handle, console=False)
            self.assertFalse(stream.isatty())
            self.assertEqual(stream.write("识别成功\n"), 5)
            os.close(write_fd)
            write_fd = -1
            self.assertEqual(
                os.read(read_fd, 1024).decode("utf-8"),
                "识别成功\n",
            )
        finally:
            if write_fd >= 0:
                os.close(write_fd)
            os.close(read_fd)

    @unittest.skipUnless(os.name == "nt", "Windows output handles only")
    def test_windowed_cli_restores_streams_before_output(self) -> None:
        installed: list[io.StringIO] = []

        def install() -> bool:
            stream = io.StringIO()
            installed.append(stream)
            sys.stdout = stream
            sys.stderr = io.StringIO()
            return True

        with patch.object(sys, "stdout", None), patch.object(
            sys, "stderr", None
        ), patch(
            "anhutoolbox.screenshot.cli._install_windows_cli_streams",
            side_effect=install,
        ) as installer:
            code = run_cli(["version"])
            installer.assert_called_once()
        self.assertEqual(code, EXIT_OK)
        self.assertEqual(
            installed[0].getvalue(), f"AnhuToolbox {__version__}\n")

    def test_existing_capture_streams_are_not_replaced(self) -> None:
        output = io.StringIO()
        errors = io.StringIO()
        original = sys.stdout
        with patch.object(sys, "stdout", output), patch.object(
            sys, "stderr", errors
        ), patch(
            "anhutoolbox.screenshot.cli._install_windows_cli_streams",
        ) as installer:
            _ensure_cli_output_streams()
            installer.assert_not_called()
        self.assertIs(sys.stdout, original)


class ScreenshotCliTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_is_cli_invocation_does_not_steal_qt_arguments(self) -> None:
        self.assertTrue(is_cli_invocation(["capture", "--full"]))
        self.assertTrue(is_cli_invocation(["--settings", "record"]))
        self.assertTrue(is_cli_invocation(["--json", "version"]))
        self.assertTrue(is_cli_invocation(["--help"]))
        self.assertTrue(is_cli_invocation(["--json"]))
        self.assertFalse(is_cli_invocation([]))
        self.assertFalse(is_cli_invocation(["-platform", "offscreen"]))
        self.assertFalse(is_cli_invocation(["project.json", "capture"]))

    def test_parser_covers_commands_and_rejects_conflicting_capture_modes(self) -> None:
        parser = build_parser()
        fields = parser._subparsers._group_actions[0].choices
        self.assertTrue(
            {
                "version",
                "status",
                "quit",
                "activate",
                "settings",
                "update",
                "capture",
                "pin",
                "picker",
                "ocr",
            }.issubset(fields)
        )
        parsed = parser.parse_args(["capture", "--rect", "1,2,30,40", "--clip", "--json"])
        self.assertTrue(parsed.json)
        self.assertEqual(parsed.rect, "1,2,30,40")
        with self.assertRaises(CliUsageError):
            parser.parse_args(["capture", "--full", "--rect", "0,0,1,1"])

    def test_parser_supports_compatibility_aliases_and_pages(self) -> None:
        parser = build_parser()
        self.assertEqual(parser.parse_args(["start"]).command, "start")
        self.assertEqual(parser.parse_args(["exit"]).command, "exit")
        self.assertEqual(parser.parse_args(["pick"]).command, "pick")
        settings_args = parser.parse_args(["settings", "record", "--json"])
        self.assertEqual(settings_args.page, "record")
        self.assertTrue(settings_args.json)
        self.assertEqual(
            parser.parse_args(["settings", "editor"]).page,
            "editor",
        )
        pin_args = parser.parse_args(["pin", "image.png", "--json"])
        self.assertEqual(pin_args.image_path, "image.png")
        self.assertTrue(parser.parse_args(["capture", "--wait"]).wait)
        self.assertTrue(parser.parse_args(["capture", "--once"]).once)

    def test_start_activates_existing_or_launches_detached(self) -> None:
        with (
            patch(
                "anhutoolbox.screenshot.cli._remote_call",
                return_value={"ok": True, "data": {"activated": True}},
            ) as remote_call,
            patch("anhutoolbox.screenshot.cli.subprocess.Popen") as popen,
            redirect_stdout(io.StringIO()),
        ):
            code = run_cli(
                ["start", "--json"],
                base_dir=tempfile.gettempdir(),
            )
        self.assertEqual(code, EXIT_OK)
        self.assertEqual(remote_call.call_args.args[1], "activate")
        popen.assert_not_called()

        process = SimpleNamespace(pid=2468)
        with (
            patch(
                "anhutoolbox.screenshot.cli._remote_call",
                side_effect=CommandNotRunning("missing"),
            ),
            patch(
                "anhutoolbox.screenshot.cli.subprocess.Popen",
                return_value=process,
            ) as popen,
            redirect_stdout(io.StringIO()),
        ):
            code = run_cli(
                ["start", "--json"],
                base_dir=tempfile.gettempdir(),
            )
        self.assertEqual(code, EXIT_OK)
        command = popen.call_args.args[0]
        self.assertTrue(str(command[-1]).endswith("main.py"))
        self.assertEqual(
            popen.call_args.kwargs["stdin"],
            subprocess.DEVNULL,
        )

    def test_run_cli_normalizes_aliases_legacy_settings_and_pin_positional(
        self,
    ) -> None:
        with patch(
            "anhutoolbox.screenshot.cli._handle_remote_command",
            return_value=EXIT_OK,
        ) as handler:
            self.assertEqual(run_cli(["exit"]), EXIT_OK)
        self.assertEqual(handler.call_args.args[0].command, "quit")

        response = {"ok": True, "data": {"opened": True, "page": "record"}}
        with (
            patch(
                "anhutoolbox.screenshot.cli._remote_call",
                return_value=response,
            ) as remote_call,
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(
                run_cli(["--settings", "record", "--json"]),
                EXIT_OK,
            )
        self.assertEqual(remote_call.call_args.args[1], "settings")
        self.assertEqual(
            remote_call.call_args.args[2],
            {"page": "record"},
        )

        with patch(
            "anhutoolbox.screenshot.cli._run_pin",
            return_value=EXIT_OK,
        ) as pin_runner:
            self.assertEqual(run_cli(["pin", "image.png"]), EXIT_OK)
        self.assertTrue(str(pin_runner.call_args.args[0].image).endswith("image.png"))

        out = io.StringIO()
        with redirect_stdout(out):
            code = run_cli(["pin", "image.png", "--text", "x", "--json"])
        self.assertEqual(code, EXIT_USAGE)
        self.assertFalse(json.loads(out.getvalue())["ok"])

    def test_settings_page_and_capture_wait_are_forwarded(self) -> None:
        settings_response = {
            "ok": True,
            "data": {"opened": True, "page": "pin"},
        }
        with (
            patch(
                "anhutoolbox.screenshot.cli._remote_call",
                return_value=settings_response,
            ) as remote_call,
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(
                run_cli(["settings", "pin", "--json"]),
                EXIT_OK,
            )
        self.assertEqual(
            remote_call.call_args.args[2],
            {"page": "pin"},
        )

        capture_response = {
            "ok": True,
            "data": {
                "completed": True,
                "cancelled": False,
                "intent": "copy",
                "copied": True,
            },
        }
        with (
            patch(
                "anhutoolbox.screenshot.cli._remote_call",
                return_value=capture_response,
            ) as remote_call,
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(
                run_cli(["capture", "--wait", "--json"]),
                EXIT_OK,
            )
        self.assertEqual(remote_call.call_args.args[2], {"wait": True})
        self.assertEqual(remote_call.call_args.kwargs["timeout_ms"], 30 * 60 * 1000)

        cancelled_response = {
            "ok": True,
            "data": {"completed": False, "cancelled": True},
        }
        out = io.StringIO()
        with (
            patch(
                "anhutoolbox.screenshot.cli._remote_call",
                return_value=cancelled_response,
            ),
            redirect_stdout(out),
        ):
            self.assertEqual(
                run_cli(["capture", "--wait", "--json"]),
                EXIT_CANCELLED,
            )
        self.assertEqual(json.loads(out.getvalue())["code"], EXIT_CANCELLED)

    def test_capture_once_without_daemon_runs_local_once(self) -> None:
        app = QApplication.instance() or QApplication([])
        original_quit_on_close = app.quitOnLastWindowClosed()
        _OnceController.instances.clear()
        out = io.StringIO()
        with (
            patch("anhutoolbox.screenshot.cli._init_settings"),
            patch(
                "anhutoolbox.screenshot.cli._ensure_qt_app",
                return_value=app,
            ),
            patch(
                "anhutoolbox.screenshot.cli._remote_call",
                side_effect=CommandNotRunning("missing"),
            ),
            patch(
                "anhutoolbox.screenshot.controller.ScreenshotController",
                _OnceController,
            ),
            patch.object(_OnceController, "active_checks", 1),
            redirect_stdout(out),
        ):
            code = run_cli(
                ["capture", "--once", "--clip", "--json"],
                base_dir=tempfile.gettempdir(),
            )
        self.assertEqual(code, EXIT_OK)
        payload = json.loads(out.getvalue())
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["data"]["copied"])
        self.assertEqual(len(_OnceController.instances), 1)
        controller = _OnceController.instances[0]
        self.assertTrue(controller.started)
        self.assertTrue(controller.shutdown_called)
        self.assertEqual(len(controller.exports), 1)
        self.assertTrue(controller.exports[0].copy)
        self.assertEqual(app.quitOnLastWindowClosed(), original_quit_on_close)

    def test_capture_once_reports_local_cancellation(self) -> None:
        app = QApplication.instance() or QApplication([])
        _OnceController.instances.clear()
        out = io.StringIO()
        with (
            patch("anhutoolbox.screenshot.cli._init_settings"),
            patch(
                "anhutoolbox.screenshot.cli._ensure_qt_app",
                return_value=app,
            ),
            patch(
                "anhutoolbox.screenshot.cli._remote_call",
                side_effect=CommandNotRunning("missing"),
            ),
            patch(
                "anhutoolbox.screenshot.controller.ScreenshotController",
                _OnceController,
            ),
            patch.object(
                _OnceController,
                "payload",
                {"completed": False, "cancelled": True},
            ),
            patch.object(_OnceController, "active_checks", 0),
            redirect_stdout(out),
        ):
            code = run_cli(
                ["capture", "--wait", "--json"],
                base_dir=tempfile.gettempdir(),
            )
        self.assertEqual(code, EXIT_CANCELLED)
        self.assertEqual(json.loads(out.getvalue())["code"], EXIT_CANCELLED)
        self.assertTrue(_OnceController.instances[0].shutdown_called)

    def test_version_is_fast_and_machine_readable(self) -> None:
        out = io.StringIO()
        with redirect_stdout(out):
            code = run_cli(["version", "--json"])
        self.assertEqual(code, EXIT_OK)
        self.assertEqual(
            json.loads(out.getvalue()),
            {"ok": True, "version": __version__},
        )

    def test_main_entry_point_handles_version_before_building_gui(self) -> None:
        project_root = Path(__file__).resolve().parents[1]
        environment = os.environ.copy()
        environment["QT_QPA_PLATFORM"] = "offscreen"
        process = subprocess.run(
            [sys.executable, "-B", str(project_root / "main.py"), "version", "--json"],
            cwd=project_root,
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            check=False,
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(
            json.loads(process.stdout),
            {"ok": True, "version": __version__},
        )

    def test_rect_parser_validates_shape(self) -> None:
        self.assertEqual(_parse_rect("10,20,30,40"), QRect(10, 20, 30, 40))
        with self.assertRaisesRegex(ValueError, "X,Y,W,H"):
            _parse_rect("10,20,30")
        with self.assertRaisesRegex(ValueError, "大于 0"):
            _parse_rect("10,20,0,40")

    def test_invalid_rect_is_a_usage_error(self) -> None:
        out = io.StringIO()
        with redirect_stdout(out):
            code = run_cli(["capture", "--rect", "10,20,0,40", "--json"])
        self.assertEqual(code, EXIT_USAGE)
        payload = json.loads(out.getvalue())
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["code"], EXIT_USAGE)

    def test_disabled_ocr_setting_blocks_cli_ocr(self) -> None:
        out = io.StringIO()
        with patch(
            "anhutoolbox.screenshot.cli.settings.get",
            return_value=False,
        ), redirect_stdout(out):
            code = run_cli(["ocr", "--full", "--json"])
        self.assertEqual(code, EXIT_USAGE)
        payload = json.loads(out.getvalue())
        self.assertFalse(payload["ok"])
        self.assertIn("OCR", payload["error"])

    def test_disabled_text_pin_setting_blocks_cli_text_pin(self) -> None:
        out = io.StringIO()
        with patch(
            "anhutoolbox.screenshot.cli.settings.get",
            return_value=False,
        ), redirect_stdout(out):
            code = run_cli(["pin", "--text", "blocked", "--json"])
        self.assertEqual(code, EXIT_USAGE)
        payload = json.loads(out.getvalue())
        self.assertFalse(payload["ok"])
        self.assertIn("文字贴图", payload["error"])

    def test_headless_capture_saves_selected_native_region(self) -> None:
        frame = DesktopFrame(
            image=_image(40, 30),
            geometry=QRect(100, 50, 40, 30),
            monitors=(
                MonitorSpec("DISPLAY1", QRect(100, 50, 40, 30), QRect(100, 50, 40, 30), 1.0),
            ),
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / "crop.png"
            out = io.StringIO()
            with (
                patch(
                    "anhutoolbox.screenshot.monitors.capture_virtual_desktop",
                    return_value=frame,
                ),
                redirect_stdout(out),
            ):
                code = run_cli(
                    [
                        "capture",
                        "--rect",
                        "105,60,20,10",
                        "--out",
                        str(target),
                        "--json",
                    ],
                    base_dir=temp_dir,
                    server_name=f"no-server-{uuid4().hex}",
                )
            self.assertEqual(code, EXIT_OK, out.getvalue())
            self.assertTrue(target.is_file())
            payload = json.loads(out.getvalue())
            self.assertEqual(payload["ok"], True)
            self.assertEqual(payload["data"]["width"], 20)
            self.assertEqual(payload["data"]["height"], 10)
            self.assertEqual(payload["data"]["path"], str(target.resolve()))
            loaded = QImage(str(target))
            self.assertEqual((loaded.width(), loaded.height()), (20, 10))

    def test_headless_capture_out_directory_uses_unique_name(self) -> None:
        frame = DesktopFrame(
            image=_image(40, 30),
            geometry=QRect(0, 0, 40, 30),
            monitors=(),
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            output_dir = Path(temp_dir) / "out"
            output_dir.mkdir()
            out = io.StringIO()
            with (
                patch(
                    "anhutoolbox.screenshot.monitors.capture_virtual_desktop",
                    return_value=frame,
                ),
                redirect_stdout(out),
            ):
                code = run_cli(
                    [
                        "capture",
                        "--full",
                        "--out",
                        str(output_dir),
                        "--json",
                    ],
                    base_dir=temp_dir,
                    server_name=f"no-server-{uuid4().hex}",
                )
            self.assertEqual(code, EXIT_OK, out.getvalue())
            payload = json.loads(out.getvalue())
            saved = Path(payload["data"]["path"])
            self.assertEqual(saved.parent, output_dir.resolve())
            self.assertTrue(saved.is_file())

    def test_headless_ocr_returns_text_and_markdown(self) -> None:
        frame = DesktopFrame(
            image=_image(80, 40),
            geometry=QRect(0, 0, 80, 40),
            monitors=(),
        )
        result = OcrResult(
            text="Hello\nWorld",
            language="en-US",
            table_markdown="|A|B|",
            table_tsv="A\tB",
        )
        with (
            patch(
                "anhutoolbox.screenshot.monitors.capture_virtual_desktop",
                return_value=frame,
            ),
            patch(
                "anhutoolbox.screenshot.ocr.recognize_image",
                return_value=result,
            ),
        ):
            out = io.StringIO()
            with redirect_stdout(out):
                code = run_cli(
                    ["ocr", "--full", "--json"],
                    base_dir=tempfile.gettempdir(),
                    server_name=f"no-server-{uuid4().hex}",
                )
        self.assertEqual(code, EXIT_OK, out.getvalue())
        payload = json.loads(out.getvalue())
        self.assertEqual(payload["data"]["ocr"]["text"], "Hello\nWorld")
        self.assertEqual(payload["data"]["ocr"]["table_tsv"], "A\tB")

    def test_interactive_capture_reports_missing_instance(self) -> None:
        out = io.StringIO()
        with redirect_stdout(out):
            code = run_cli(
                ["capture", "--json"],
                base_dir=tempfile.gettempdir(),
                server_name=f"no-server-{uuid4().hex}",
            )
        self.assertEqual(code, EXIT_NOT_RUNNING)
        payload = json.loads(out.getvalue())
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["code"], EXIT_NOT_RUNNING)

    def test_remote_status_and_interactive_capture_use_command_channel(self) -> None:
        response = {
            "ok": True,
            "code": 0,
            "data": {"running": True, "version": "1.2.2", "pins": 0},
        }
        with (
            patch(
                "anhutoolbox.screenshot.cli._remote_call",
                return_value=response,
            ) as remote_call,
            patch("anhutoolbox.screenshot.cli._headless_capture") as headless,
        ):
            out = io.StringIO()
            with redirect_stdout(out):
                status_code = run_cli(["status", "--json"])
            self.assertEqual(status_code, EXIT_OK)
            self.assertEqual(json.loads(out.getvalue()), response)
            self.assertEqual(remote_call.call_args.args[1], "status")

            out = io.StringIO()
            with redirect_stdout(out):
                capture_code = run_cli(
                    ["capture", "--json"],
                    server_name="test-server",
                )
            self.assertEqual(capture_code, EXIT_OK)
            self.assertEqual(remote_call.call_args.args[1], "capture")
            headless.assert_not_called()

            out = io.StringIO()
            with redirect_stdout(out):
                ocr_code = run_cli(
                    ["ocr", "--copy", "--json"],
                    server_name="test-server",
                )
            self.assertEqual(ocr_code, EXIT_OK)
            self.assertEqual(remote_call.call_args.args[1], "ocr-copy")
            headless.assert_not_called()

    def test_interactive_capture_rejects_headless_ocr_option(self) -> None:
        out = io.StringIO()
        with redirect_stdout(out):
            code = run_cli(
                ["capture", "--ocr", "--json"],
                server_name="unused",
            )
        self.assertEqual(code, EXIT_USAGE)
        payload = json.loads(out.getvalue())
        self.assertFalse(payload["ok"])
        self.assertIn("--ocr", payload["error"])

    def test_interactive_capture_forwards_output_actions(self) -> None:
        response = {"ok": True, "code": 0, "data": {"accepted": True}}
        with tempfile.TemporaryDirectory() as temp_dir:
            output_dir = Path(temp_dir) / "capture"
            output_dir.mkdir()
            with (
                patch(
                    "anhutoolbox.screenshot.cli._remote_call",
                    return_value=response,
                ) as remote_call,
                redirect_stdout(io.StringIO()),
            ):
                code = run_cli(
                    [
                        "capture",
                        "--out",
                        str(output_dir),
                        "--clip",
                        "--pin",
                        "--json",
                    ],
                    base_dir=temp_dir,
                    server_name="test-server",
                )
            self.assertEqual(code, EXIT_OK)
            payload = remote_call.call_args.args[2]
            self.assertTrue(payload["copy"])
            self.assertTrue(payload["pin"])
            target = Path(payload["save_path"])
            self.assertEqual(target.parent, output_dir.resolve())
            self.assertEqual(target.suffix.lower(), ".png")

    def test_usage_error_uses_json_when_requested(self) -> None:
        out = io.StringIO()
        with redirect_stdout(out):
            code = run_cli(["capture", "--json", "--unknown-option"])
        self.assertEqual(code, EXIT_USAGE)
        self.assertTrue(out.getvalue().isascii())
        payload = json.loads(out.getvalue())
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["code"], EXIT_USAGE)


class CommandServiceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_window_command_status_and_action_dispatch(self) -> None:
        window = _FakeWindow()
        status = handle_window_command(window, "status", {})
        self.assertTrue(status["running"])
        self.assertEqual(status["version"], __version__)
        self.assertEqual(status["pins"], 0)

        handle_window_command(window, "capture", {})
        handle_window_command(window, "ocr-copy", {})
        handle_window_command(window, "pin", {"text": "note"})
        controller = window._library_pages["screenshot"].controller
        self.assertEqual(controller.actions, ["capture", "ocr_copy"])
        self.assertEqual(controller.pin_manager.texts, ["note"])

    def test_capture_export_without_wait_uses_interactive_export(self) -> None:
        window = _FakeWindow()
        result = handle_window_command(
            window,
            "capture",
            {
                "copy": True,
                "save_path": "C:/capture.png",
                "pin": True,
            },
        )
        self.assertEqual(result, {"accepted": True})
        controller = window._library_pages["screenshot"].controller
        self.assertEqual(controller.actions, ["capture_interactive"])
        self.assertEqual(len(controller.exports), 1)
        export = controller.exports[0]
        self.assertTrue(export.copy)
        self.assertEqual(export.save_path, "C:/capture.png")
        self.assertTrue(export.pin)

    def test_capture_export_without_wait_rejects_busy_controller(self) -> None:
        window = _FakeWindow()
        controller = window._library_pages["screenshot"].controller
        controller.picker = object()
        with self.assertRaisesRegex(RuntimeError, "取色器正在使用"):
            handle_window_command(
                window,
                "capture",
                {"copy": True},
            )
        self.assertEqual(controller.actions, [])

    def test_settings_page_dispatch_focuses_requested_section(self) -> None:
        window = _FakeWindow()
        result = handle_window_command(
            window,
            "settings",
            {"page": "record"},
        )
        self.assertEqual(result, {"opened": True, "page": "record"})
        self.app.processEvents()
        page = window._library_pages["screenshot"]
        self.assertEqual(page.focused_sections, ["record"])
        with self.assertRaisesRegex(ValueError, "未知设置页"):
            handle_window_command(window, "settings", {"page": "nope"})

    def test_settings_center_sections_dispatch_to_main_window(self) -> None:
        opened = []

        def open_center(section=None):
            opened.append(section)
            return True

        window = SimpleNamespace(open_settings_center=open_center)
        for page in ("pet", "hotkeys", "editor"):
            result = handle_window_command(
                window,
                "settings",
                {"page": page},
            )
            self.assertEqual(result, {"opened": True, "page": page})
        self.app.processEvents()
        self.assertEqual(opened, ["pet", "hotkeys", "editor"])

    def test_capture_wait_returns_completed_and_timeout_results(self) -> None:
        controller = _WaitingController(
            {"completed": True, "cancelled": False, "intent": "copy"},
        )
        window = SimpleNamespace(
            _library_pages={
                "screenshot": SimpleNamespace(controller=controller),
            }
        )
        result = handle_window_command(
            window,
            "capture",
            {"wait": True, "timeout_ms": 1000},
        )
        self.assertTrue(result["completed"])
        self.assertEqual(controller.actions, ["capture"])
        self.assertEqual(controller.exports, [])

        export_controller = _WaitingController(
            {"completed": True, "copied": True, "pinned": True},
        )
        export_window = SimpleNamespace(
            _library_pages={
                "screenshot": SimpleNamespace(controller=export_controller),
            }
        )
        exported = handle_window_command(
            export_window,
            "capture",
            {
                "wait": True,
                "timeout_ms": 1000,
                "copy": True,
                "save_path": "C:/capture.png",
                "pin": True,
            },
        )
        self.assertTrue(exported["completed"])
        self.assertEqual(export_controller.actions, [])
        self.assertEqual(len(export_controller.exports), 1)
        export = export_controller.exports[0]
        self.assertTrue(export.copy)
        self.assertEqual(export.save_path, "C:/capture.png")
        self.assertTrue(export.pin)

        timeout_controller = _WaitingController()
        timeout_window = SimpleNamespace(
            _library_pages={
                "screenshot": SimpleNamespace(controller=timeout_controller),
            }
        )
        with self.assertRaisesRegex(RuntimeError, "超时"):
            handle_window_command(
                timeout_window,
                "capture",
                {"wait": True, "timeout_ms": 20},
            )

        failed_controller = _WaitingController(
            {"completed": False, "error": "启动截图失败"},
        )
        failed_window = SimpleNamespace(
            _library_pages={
                "screenshot": SimpleNamespace(controller=failed_controller),
            }
        )
        with self.assertRaisesRegex(RuntimeError, "启动截图失败"):
            handle_window_command(
                failed_window,
                "capture",
                {"wait": True, "timeout_ms": 1000},
            )

        picker_controller = _WaitingController()
        picker_controller.picker = object()
        picker_window = SimpleNamespace(
            _library_pages={
                "screenshot": SimpleNamespace(controller=picker_controller),
            }
        )
        with self.assertRaisesRegex(RuntimeError, "取色器正在使用"):
            handle_window_command(
                picker_window,
                "capture",
                {"wait": True, "timeout_ms": 1000},
            )

    def test_window_command_rejects_disabled_text_pin(self) -> None:
        window = _FakeWindow()
        with patch(
            "anhutoolbox.screenshot.command_service.settings.get",
            return_value=False,
        ), self.assertRaisesRegex(ValueError, "文字贴图"):
            handle_window_command(window, "pin", {"text": "blocked"})
        controller = window._library_pages["screenshot"].controller
        self.assertEqual(controller.pin_manager.texts, [])

    def test_service_round_trips_json_over_local_socket(self) -> None:
        server_name = f"anhu-cli-test-{uuid4().hex}"
        window = _FakeWindow()
        service = ScreenshotCommandService(
            window,
            server_name=server_name,
        )
        if os.name == "nt":
            self.assertTrue(
                service._server.socketOptions()
                & QLocalServer.SocketOption.UserAccessOption
            )
        self.assertTrue(service.start())
        try:
            response = self._local_round_trip(
                server_name,
                {"id": "status-1", "command": "status", "args": {}},
            )
            self.assertTrue(response["ok"])
            self.assertEqual(response["id"], "status-1")
            self.assertEqual(
                response["data"]["version"], __version__)
        finally:
            service.close()

    def test_service_reports_bad_request_without_blocking(self) -> None:
        server_name = f"anhu-cli-bad-{uuid4().hex}"
        received: list[tuple[str, dict]] = []

        def handler(command: str, args: dict) -> dict:
            received.append((command, args))
            if command == "boom":
                raise ValueError("bad request")
            return {"accepted": True}

        service = ScreenshotCommandService(
            None,
            server_name=server_name,
            handler=handler,
        )
        self.assertTrue(service.start())
        try:
            response = self._local_round_trip(
                server_name,
                {"id": "bad-1", "command": "boom", "args": {"x": 1}},
            )
            self.assertEqual(received, [("boom", {"x": 1})])
            self.assertFalse(response["ok"])
            self.assertEqual(response["id"], "bad-1")
            self.assertEqual(response["code"], 2)
            self.assertIn("bad request", response["error"])
        finally:
            service.close()

    def test_send_command_from_separate_process(self) -> None:
        server_name = f"anhu-cli-process-{uuid4().hex}"
        service = ScreenshotCommandService(
            None,
            server_name=server_name,
            handler=lambda command, args: {"echo": command, "args": args},
        )
        self.assertTrue(service.start())
        script = (
            "import json; "
            "from anhutoolbox.screenshot.command_service import send_command; "
            f"print(json.dumps(send_command('echo', {{'value': 7}}, timeout_ms=3000, "
            f"server_name={server_name!r})))"
        )
        process = subprocess.Popen(
            [sys.executable, "-B", "-c", script],
            cwd=Path(__file__).resolve().parents[1],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        deadline = time.monotonic() + 10.0
        loop = QEventLoop()
        timer = QTimer()
        timer.setInterval(10)

        def poll() -> None:
            if process.poll() is not None or time.monotonic() >= deadline:
                loop.quit()

        timer.timeout.connect(poll)
        timer.start()
        loop.exec()
        timer.stop()
        try:
            stdout, stderr = process.communicate(timeout=5)
            self.assertEqual(process.returncode, 0, stderr)
            response = json.loads(stdout)
            self.assertTrue(response["ok"])
            self.assertEqual(response["data"], {"echo": "echo", "args": {"value": 7}})
        finally:
            if process.poll() is None:  # pragma: no cover - timeout diagnostic
                process.kill()
                process.wait(timeout=5)
            service.close()

    def test_send_to_missing_service_raises(self) -> None:
        with self.assertRaises(CommandNotRunning):
            send_command(
                "status",
                timeout_ms=100,
                server_name=f"missing-{uuid4().hex}",
            )

    def test_activate_existing_instance_only_reports_no_instance_when_absent(
        self,
    ) -> None:
        module = "anhutoolbox.screenshot.command_service.send_command"
        with patch(module, side_effect=CommandNotRunning("missing")):
            self.assertFalse(activate_existing_instance())
        for error in (CommandTimeout("busy"), CommandTransportError("bad response")):
            with self.subTest(error=type(error).__name__):
                with patch(module, side_effect=error):
                    self.assertTrue(activate_existing_instance())
        with patch(module, return_value={"ok": False}):
            self.assertTrue(activate_existing_instance())

    def _local_round_trip(
        self, server_name: str, request: dict
    ) -> dict:
        socket = QLocalSocket()
        response: list[dict] = []
        buffer = bytearray()
        loop = QEventLoop()

        def send_request() -> None:
            socket.write(json.dumps(request).encode("utf-8") + b"\n")
            socket.flush()

        def read_response() -> None:
            buffer.extend(bytes(socket.readAll()))
            newline = buffer.find(b"\n")
            if newline >= 0:
                response.append(
                    json.loads(bytes(buffer[:newline]).decode("utf-8"))
                )
                loop.quit()

        socket.connected.connect(send_request)
        socket.readyRead.connect(read_response)
        QTimer.singleShot(3000, loop.quit)
        socket.connectToServer(server_name)
        loop.exec()
        socket.disconnectFromServer()
        self.assertEqual(len(response), 1, "local server returned no JSON response")
        return response[0]

"""Controller lifecycle tests for delayed desktop capture."""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, QRect, QThread, Qt, Signal  # noqa: E402
from PySide6.QtGui import QImage  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QWidget  # noqa: E402

from anhutoolbox.app import settings  # noqa: E402
from anhutoolbox.screenshot.controller import (  # noqa: E402
    _RETIRED_OCR_WORKERS,
    _join_retired_ocr_workers,
    ScreenshotController,
)
from anhutoolbox.screenshot.models import (  # noqa: E402
    CaptureExport,
    CaptureIntent,
    CaptureResult,
    MonitorSpec,
)
from anhutoolbox.screenshot.monitors import DesktopFrame  # noqa: E402


def _frame() -> DesktopFrame:
    image = QImage(640, 480, QImage.Format.Format_ARGB32)
    image.fill(0xFF202020)
    rect = QRect(0, 0, 640, 480)
    return DesktopFrame(
        image,
        rect,
        (MonitorSpec("virtual", rect, rect, 1.0),),
    )


class _SlowWorker(QThread):
    def run(self) -> None:
        time.sleep(0.1)


class _StuckWorker:
    def __init__(self) -> None:
        self.terminated = False
        self.deleted = False

    def wait(self, _timeout: int) -> bool:
        return self.terminated

    def isRunning(self) -> bool:
        return not self.terminated

    def terminate(self) -> None:
        self.terminated = True

    def deleteLater(self) -> None:
        self.deleted = True


class _NoopHotkeys(QObject):
    triggered = Signal(str)
    registration_changed = Signal(object)

    def __init__(self, _app=None, parent=None) -> None:
        super().__init__(parent)

    def sync(self, _bindings):
        return {}

    def shutdown(self) -> None:
        return None


class _TrackingHotkeys(QObject):
    triggered = Signal(str)
    registration_changed = Signal(object)

    def __init__(self, _app=None, parent=None) -> None:
        super().__init__(parent)
        self.sync_calls: list[tuple[str, ...]] = []
        self.shutdown_called = False

    def sync(self, bindings):
        self.sync_calls.append(tuple(item.action for item in bindings))
        return {}

    def shutdown(self) -> None:
        self.shutdown_called = True


class _RetryingHotkeys(_TrackingHotkeys):
    def __init__(self, _app=None, parent=None) -> None:
        super().__init__(_app, parent)
        self.results = [
            {"capture": "F1 已被其他程序占用或系统拒绝"},
            {},
        ]

    def sync(self, bindings):
        self.sync_calls.append(tuple(item.action for item in bindings))
        return self.results.pop(0) if self.results else {}


class _FakeRecorder(QObject):
    finished = Signal(str, int)
    failed = Signal(str)
    countdown = Signal(int)
    started = Signal()
    warning = Signal(str)
    paused_changed = Signal(bool)
    instances = []

    def __init__(self, region, recording_settings, parent=None) -> None:
        super().__init__(parent)
        type(self).instances.append(self)
        self.region = region
        self.settings = recording_settings
        self.started_count = 0
        self.stopped_count = 0
        self.cancelled_count = 0
        self.paused = False

    def start(self) -> None:
        self.started_count += 1

    def stop(self) -> None:
        self.stopped_count += 1

    def cancel(self) -> None:
        self.cancelled_count += 1

    def toggle_pause(self) -> bool:
        self.paused = not self.paused
        self.paused_changed.emit(self.paused)
        return self.paused


class _StartFailRecorder(_FakeRecorder):
    def start(self) -> None:
        raise OSError("编码器启动失败")


class _PauseFailRecorder(_FakeRecorder):
    def toggle_pause(self) -> bool:
        raise RuntimeError("暂停编码器失败")


class _StopFailRecorder(_FakeRecorder):
    def stop(self) -> None:
        raise RuntimeError("停止编码器失败")


class ScreenshotControllerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        _FakeRecorder.instances.clear()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        settings.init(str(Path(self.temp.name) / "settings.json"))
        self.host = QWidget()
        self.host.resize(320, 240)
        self.addCleanup(self.host.close)
        self.host.show()
        self.app.processEvents()
        with patch(
            "anhutoolbox.screenshot.controller.ScreenshotHotkeys",
            return_value=None,
        ):
            self.controller = ScreenshotController(
                self.temp.name, parent=self.host)
        self.addCleanup(self.controller.shutdown)

    def _wait_for_overlay(self, timeout: float = 2.0):
        deadline = time.monotonic() + timeout
        while self.controller.overlay is None and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.01)
        return self.controller.overlay

    def test_canceling_inactive_long_capture_is_silent(self) -> None:
        messages = []
        self.controller.status.connect(
            lambda message, error: messages.append((message, error)))
        self.controller.cancel_long_capture()
        self.assertEqual(messages, [])

    def test_canceling_active_long_capture_restores_capture_windows(self):
        controller = MagicMock()
        self.controller._long_controller = controller
        try:
            with patch.object(
                self.controller, "_clear_long_capture",
            ) as clear, patch.object(
                self.controller, "_restore_capture_windows",
            ) as restore:
                self.controller.cancel_long_capture()
            controller.cancel.assert_called_once_with()
            clear.assert_called_once_with()
            restore.assert_called_once_with()
        finally:
            self.controller._long_controller = None

    def test_capture_hides_host_until_cancel_and_restores_it(self) -> None:
        settings.set("screenshot.hide_toolbox_on_capture", True)
        with patch(
            "anhutoolbox.screenshot.controller.capture_virtual_desktop",
            return_value=_frame(),
        ):
            self.controller.capture_interactive()
            self.assertFalse(self.host.isVisible())
            overlay = self._wait_for_overlay()
            self.assertIsNotNone(overlay)
            self.assertFalse(self.host.isVisible())
            overlay.cancel()
            self.app.processEvents()
        self.assertIsNone(self.controller.overlay)
        self.assertTrue(self.host.isVisible())

    def test_capture_keeps_host_visible_by_default_while_suspending_pins(
        self,
    ) -> None:
        self.assertFalse(
            settings.DEFAULTS["screenshot"]["hide_toolbox_on_capture"])
        self.assertFalse(settings.get("screenshot.hide_toolbox_on_capture"))
        with patch(
            "anhutoolbox.screenshot.controller.capture_virtual_desktop",
            return_value=_frame(),
        ), patch.object(
            self.controller._pin_manager,
            "suspend_for_capture",
        ) as suspend_pins, patch.object(
            self.controller._pin_manager,
            "restore_after_capture",
        ) as restore_pins:
            self.controller.capture_interactive()
            self.assertTrue(self.host.isVisible())
            overlay = self._wait_for_overlay()
            self.assertIsNotNone(overlay)
            self.assertTrue(self.host.isVisible())
            self.assertFalse(self.controller._restore_host_window)
            suspend_pins.assert_called_once_with()
            overlay.cancel()
            self.app.processEvents()
        self.assertIsNone(self.controller.overlay)
        self.assertTrue(self.host.isVisible())
        restore_pins.assert_called_once_with()

    def test_capture_preserves_minimized_host_state(self) -> None:
        self.host.showMinimized()
        self.app.processEvents()
        self.assertTrue(self.host.isMinimized())
        with patch(
            "anhutoolbox.screenshot.controller.capture_virtual_desktop",
            return_value=_frame(),
        ):
            self.controller.capture_interactive()
            overlay = self._wait_for_overlay()
            self.assertIsNotNone(overlay)
            self.assertTrue(self.host.isMinimized())
            self.assertFalse(self.controller._restore_host_window)
            overlay.cancel()
            self.app.processEvents()
        self.assertIsNone(self.controller.overlay)
        self.assertTrue(self.host.isMinimized())

    def test_capture_failure_restores_host_and_reports_error(self) -> None:
        messages = []
        self.controller.status.connect(
            lambda message, error: messages.append((message, error)))
        finished = []
        self.controller.capture_finished.connect(finished.append)
        with patch(
            "anhutoolbox.screenshot.controller.capture_virtual_desktop",
            side_effect=RuntimeError("测试失败"),
        ):
            self.controller.capture_interactive()
            deadline = time.monotonic() + 2.0
            while not messages and time.monotonic() < deadline:
                self.app.processEvents()
                time.sleep(0.01)
        self.assertTrue(self.host.isVisible())
        self.assertTrue(any(
            error and "测试失败" in message
            for message, error in messages
        ))
        self.assertEqual(len(finished), 1)
        self.assertFalse(finished[0]["completed"])
        self.assertIn("测试失败", finished[0]["error"])

    def test_capture_finished_reports_saved_and_cancelled_outcomes(self) -> None:
        events = []
        self.controller.capture_finished.connect(events.append)
        image = QImage(40, 30, QImage.Format.Format_ARGB32)
        image.fill(0xFF336699)
        result = CaptureResult(
            image=image,
            intent=CaptureIntent.SAVE,
            bounds=QRect(10, 20, 40, 30),
            application_name="Demo_",
        )
        saved = Path(self.temp.name) / "Demo_shot.png"
        with (
            patch("anhutoolbox.screenshot.controller.copy_image"),
            patch.object(self.controller, "_save_image", return_value=saved),
            patch.object(self.controller, "_notify_image"),
        ):
            self.controller._on_capture_completed(result)
        self.controller._on_capture_canceled()
        self.assertEqual(len(events), 2)
        self.assertTrue(events[0]["completed"])
        self.assertFalse(events[0]["cancelled"])
        self.assertEqual(events[0]["intent"], CaptureIntent.SAVE.value)
        self.assertEqual(events[0]["saved_path"], str(saved))
        self.assertEqual(events[0]["application_name"], "Demo_")
        self.assertEqual(
            events[1],
            {
                "completed": False,
                "cancelled": True,
                "intent": "",
            },
        )

    def test_capture_export_applies_copy_save_and_pin_together(self) -> None:
        events = []
        self.controller.capture_finished.connect(events.append)
        image = QImage(40, 30, QImage.Format.Format_ARGB32)
        image.fill(0xFF336699)
        result = CaptureResult(
            image=image,
            intent=CaptureIntent.COPY,
            bounds=QRect(10, 20, 40, 30),
            application_name="Demo_",
        )
        saved = Path(self.temp.name) / "explicit.png"
        export = CaptureExport(
            copy=True,
            save_path=str(saved),
            pin=True,
        )
        self.controller._active_capture_export = export
        with (
            patch("anhutoolbox.screenshot.controller.copy_image") as copy_image,
            patch.object(
                self.controller,
                "_save_image",
                return_value=saved,
            ) as save_image,
            patch.object(self.controller, "_show_pin") as show_pin,
            patch.object(self.controller, "_notify_image") as notify_image,
            patch.object(self.controller, "_release_overlay"),
        ):
            self.controller._on_capture_completed(result)

        copy_image.assert_called_once()
        save_image.assert_called_once_with(
            image,
            target=str(saved),
            filename_prefix="Demo_",
        )
        show_pin.assert_called_once()
        notify_image.assert_called_once_with(image, str(saved))
        self.assertEqual(len(events), 1)
        self.assertTrue(events[0]["completed"])
        self.assertTrue(events[0]["copied"])
        self.assertTrue(events[0]["pinned"])
        self.assertEqual(events[0]["saved_path"], str(saved))

    def test_capture_export_is_cleared_when_selection_cancels(self) -> None:
        export = CaptureExport(copy=True, pin=True)
        with patch(
            "anhutoolbox.screenshot.controller.capture_virtual_desktop",
            return_value=_frame(),
        ):
            self.controller.capture_interactive(export=export)
            overlay = self._wait_for_overlay()
            self.assertIsNotNone(overlay)
            self.assertEqual(self.controller._active_capture_export, export)
            overlay.cancel()
            self.app.processEvents()
        self.assertIsNone(self.controller._active_capture_export)
        self.assertIsNone(self.controller._pending_capture_export)

    def test_active_tasks_reports_background_work_pins_and_dialogs(self) -> None:
        self.assertFalse(self.controller.has_active_tasks())
        for name in ("_ocr_worker", "_long_controller", "_recorder"):
            with self.subTest(name=name):
                setattr(self.controller, name, object())
                self.assertTrue(self.controller.has_active_tasks())
                setattr(self.controller, name, None)

        self.controller._pin_manager._pins.append(object())
        self.assertTrue(self.controller.has_active_tasks())
        self.controller._pin_manager._pins.clear()

        hidden = SimpleNamespace(isVisible=lambda: False)
        visible = SimpleNamespace(isVisible=lambda: True)
        self.controller._dialogs.append(hidden)
        self.assertFalse(self.controller.has_active_tasks())
        self.controller._dialogs[0] = visible
        self.assertTrue(self.controller.has_active_tasks())
        self.controller._dialogs.clear()
        self.assertFalse(self.controller.has_active_tasks())

    def test_shutdown_cancels_pending_capture_timer(self) -> None:
        with patch(
            "anhutoolbox.screenshot.controller.capture_virtual_desktop",
            return_value=_frame(),
        ) as capture:
            self.controller.capture_interactive()
            self.assertTrue(self.host.isVisible())
            self.controller.shutdown()
            deadline = time.monotonic() + 0.3
            while time.monotonic() < deadline:
                self.app.processEvents()
                time.sleep(0.01)
        capture.assert_not_called()
        self.assertTrue(self.host.isVisible())

    def test_image_pin_recognizes_its_visible_content(self) -> None:
        image = QImage(8, 8, QImage.Format.Format_ARGB32)
        image.fill(0xFF336699)
        pin = self.controller.pin_manager.show_image(image)
        self.addCleanup(pin.close)
        with patch(
            "anhutoolbox.screenshot.controller.OCRWorker",
        ) as worker_class:
            worker = worker_class.return_value
            worker.isRunning.return_value = False
            self.assertTrue(pin.request_ocr())
        worker.start.assert_called_once_with()
        shared = worker_class.call_args.args[0]
        self.assertEqual(shared.size(), image.size())
        self.assertEqual(shared.pixelColor(0, 0), image.pixelColor(0, 0))
        self.assertIsNone(self.controller.overlay)
        self.assertTrue(self.host.isVisible())

    def test_overlay_failure_restores_host_and_reports_error(self) -> None:
        messages = []
        self.controller.status.connect(
            lambda message, error: messages.append((message, error)))
        with patch(
            "anhutoolbox.screenshot.controller.capture_virtual_desktop",
            return_value=_frame(),
        ), patch(
            "anhutoolbox.screenshot.controller.CaptureOverlay",
            side_effect=RuntimeError("选区窗口失败"),
        ):
            self.controller.capture_interactive()
            deadline = time.monotonic() + 2.0
            while not messages and time.monotonic() < deadline:
                self.app.processEvents()
                time.sleep(0.01)
        self.assertIsNone(self.controller.overlay)
        self.assertTrue(self.host.isVisible())
        self.assertTrue(any(
            error and "选区窗口失败" in message
            for message, error in messages
        ))

    def test_retired_ocr_worker_is_kept_alive_until_finished(self) -> None:
        worker = _SlowWorker(self.controller)
        worker.start()
        self.controller._retire_ocr_worker(worker)
        self.assertIn(worker, _RETIRED_OCR_WORKERS)
        self.assertTrue(worker.wait(2000))
        self.app.processEvents()
        self.assertNotIn(worker, _RETIRED_OCR_WORKERS)

    def test_shutdown_bounds_stuck_retired_ocr_worker(self) -> None:
        worker = _StuckWorker()
        _RETIRED_OCR_WORKERS.add(worker)
        try:
            _join_retired_ocr_workers(wait_ms=1)
        finally:
            _RETIRED_OCR_WORKERS.discard(worker)
        self.assertTrue(worker.terminated)
        self.assertTrue(worker.deleted)
        self.assertNotIn(worker, _RETIRED_OCR_WORKERS)

    def test_global_hotkeys_stay_registered_while_toolbox_is_active(self) -> None:
        with patch(
            "anhutoolbox.screenshot.controller.ScreenshotHotkeys",
            _TrackingHotkeys,
        ):
            controller = ScreenshotController(
                self.temp.name, parent=self.host)
        self.addCleanup(controller.shutdown)
        hotkeys = controller._hotkeys
        self.assertIsInstance(hotkeys, _TrackingHotkeys)
        self.assertIn("capture", hotkeys.sync_calls[-1])
        self.assertIn("pin", hotkeys.sync_calls[-1])
        hotkeys.sync_calls.clear()
        self.app.applicationStateChanged.emit(
            Qt.ApplicationState.ApplicationActive)
        self.app.applicationStateChanged.emit(
            Qt.ApplicationState.ApplicationInactive)
        self.app.processEvents()
        self.assertEqual(hotkeys.sync_calls, [])

    def test_occupied_hotkey_is_retried_until_registration_succeeds(self) -> None:
        settings.set("screenshot.hotkey_capture", "F1")
        with patch(
            "anhutoolbox.screenshot.controller.ScreenshotHotkeys",
            _RetryingHotkeys,
        ):
            controller = ScreenshotController(
                self.temp.name, parent=self.host)
        self.addCleanup(controller.shutdown)
        hotkeys = controller._hotkeys
        self.assertIsInstance(hotkeys, _RetryingHotkeys)
        self.assertIn("capture", controller.hotkey_errors_state)
        self.assertTrue(controller._hotkey_retry_timer.isActive())

        errors = []
        controller.hotkey_errors.connect(errors.append)
        controller._retry_failed_hotkeys()
        self.assertEqual(controller.hotkey_errors_state, {})
        self.assertFalse(controller._hotkey_retry_timer.isActive())
        self.assertEqual(errors[-1], {})

    def test_recording_start_failure_restores_host_window(self) -> None:
        messages = []
        self.controller.status.connect(
            lambda message, error: messages.append((message, error)))
        with patch(
            "anhutoolbox.screenshot.recording.RegionRecorder",
            _StartFailRecorder,
        ), patch.object(
            self.controller, "_restore_capture_windows") as restore:
            self.controller.start_recording(QRect(10, 10, 120, 80))
        self.assertTrue(restore.called)
        self.assertIsNone(self.controller._recorder)
        self.assertTrue(any(
            error and "编码器启动失败" in message
            for message, error in messages
        ))

    def test_recording_result_opens_dialog_and_clears_active_recorder(self) -> None:
        with patch(
            "anhutoolbox.screenshot.recording.RegionRecorder",
            _FakeRecorder,
        ), patch.object(self.controller, "_restore_capture_windows"):
            self.controller.start_recording(QRect(10, 10, 120, 80))
        recorder = self.controller._recorder
        self.assertIsInstance(recorder, _FakeRecorder)
        self.assertEqual(recorder.started_count, 1)
        output = str(Path(self.temp.name) / "录屏.mp4")
        recorder.finished.emit(output, 1600)
        self.app.processEvents()
        self.assertIsNone(self.controller._recorder)
        self.assertIsNone(self.controller._recording_hud)
        self.assertEqual(len(self.controller._dialogs), 1)
        self.addCleanup(self.controller._dialogs[0].close)

    def test_recording_warning_is_preserved_in_result_dialog(self) -> None:
        with patch(
            "anhutoolbox.screenshot.recording.RegionRecorder",
            _FakeRecorder,
        ), patch.object(self.controller, "_restore_capture_windows"):
            self.controller.start_recording(QRect(10, 10, 120, 80))
        recorder = self.controller._recorder
        recorder.warning.emit("未检测到麦克风音频流，已保存无声录屏")
        recorder.warning.emit("未检测到麦克风音频流，已保存无声录屏")
        output = str(Path(self.temp.name) / "无声录屏.mp4")
        recorder.finished.emit(output, 1600)
        self.app.processEvents()
        dialog = self.controller._dialogs[0]
        self.addCleanup(dialog.close)
        warning_labels = [
            label for label in dialog.findChildren(QLabel)
            if label.objectName() == "recordingWarning"
        ]
        self.assertEqual(len(warning_labels), 1)
        self.assertIn("无声录屏", warning_labels[0].text())

    def test_recording_hud_pauses_resumes_and_cancels(self) -> None:
        with patch(
            "anhutoolbox.screenshot.recording.RegionRecorder",
            _FakeRecorder,
        ), patch.object(self.controller, "_restore_capture_windows"):
            self.controller.start_recording(QRect(10, 10, 120, 80))
        recorder = self.controller._recorder
        hud = self.controller._recording_hud
        self.assertIsNotNone(hud)
        self.assertTrue(hud.isVisible())
        recorder.started.emit()
        self.assertTrue(hud._pause_button.isEnabled())
        hud.pause_requested.emit()
        self.assertTrue(recorder.paused)
        self.assertTrue(hud._paused)
        hud.pause_requested.emit()
        self.assertFalse(recorder.paused)
        self.assertFalse(hud._paused)
        hud.stop_requested.emit()
        self.assertEqual(recorder.stopped_count, 1)
        self.assertTrue(hud._stopping)
        self.controller.cancel_recording()
        self.assertEqual(recorder.cancelled_count, 1)
        self.assertIsNone(self.controller._recorder)
        self.assertIsNone(self.controller._recording_hud)

    def test_shutdown_cancels_active_recording(self) -> None:
        with patch(
            "anhutoolbox.screenshot.recording.RegionRecorder",
            _FakeRecorder,
        ), patch.object(self.controller, "_restore_capture_windows"):
            self.controller.start_recording(QRect(10, 10, 120, 80))
        recorder = self.controller._recorder
        self.assertTrue(self.controller.shutdown())
        self.assertEqual(recorder.cancelled_count, 1)
        self.assertIsNone(self.controller._recorder)

    def test_recording_hotkey_stops_the_active_recording(self) -> None:
        with patch(
            "anhutoolbox.screenshot.recording.RegionRecorder",
            _FakeRecorder,
        ), patch.object(self.controller, "_restore_capture_windows"):
            self.controller.start_recording(QRect(10, 10, 120, 80))
        recorder = self.controller._recorder
        self.assertIsNotNone(recorder)
        self.controller.handle_hotkey("record")
        self.assertEqual(recorder.stopped_count, 1)
        self.assertIsNone(self.controller._overlay)
        self.assertTrue(self.controller._recording_hud._stopping)

    def test_recording_hud_failure_cancels_recorder_and_restores_host(self) -> None:
        messages = []
        self.controller.status.connect(
            lambda message, error: messages.append((message, error)))
        with patch(
            "anhutoolbox.screenshot.recording.RegionRecorder",
            _FakeRecorder,
        ), patch(
            "anhutoolbox.screenshot.controller.RecordingHud",
            side_effect=RuntimeError("控制条创建失败"),
        ), patch.object(
            self.controller, "_restore_capture_windows",
        ) as restore:
            self.controller.start_recording(QRect(10, 10, 120, 80))
        recorder = _FakeRecorder.instances[-1]
        self.assertEqual(recorder.cancelled_count, 1)
        self.assertIsNone(self.controller._recorder)
        self.assertIsNone(self.controller._recording_hud)
        self.assertTrue(restore.called)
        self.assertTrue(any(
            error and "控制条创建失败" in message
            for message, error in messages
        ))

    def test_recording_pause_failure_cancels_live_recorder(self) -> None:
        with patch(
            "anhutoolbox.screenshot.recording.RegionRecorder",
            _PauseFailRecorder,
        ), patch.object(self.controller, "_restore_capture_windows"):
            self.controller.start_recording(QRect(10, 10, 120, 80))
        recorder = self.controller._recorder
        self.controller.toggle_recording_pause()
        self.assertEqual(recorder.cancelled_count, 1)
        self.assertIsNone(self.controller._recorder)
        self.assertIsNone(self.controller._recording_hud)

    def test_recording_stop_failure_cancels_live_recorder(self) -> None:
        with patch(
            "anhutoolbox.screenshot.recording.RegionRecorder",
            _StopFailRecorder,
        ), patch.object(self.controller, "_restore_capture_windows"):
            self.controller.start_recording(QRect(10, 10, 120, 80))
        recorder = self.controller._recorder
        self.controller.stop_recording()
        self.assertEqual(recorder.cancelled_count, 1)
        self.assertIsNone(self.controller._recorder)
        self.assertIsNone(self.controller._recording_hud)

    def test_overlay_gets_editor_shortcuts_uia_without_remembered_tool(
        self,
    ) -> None:
        settings.set("screenshot.editor_copy", "F8")
        settings.set("screenshot.last_tool", "arrow")
        settings.set("screenshot.remember_tools", True)
        settings.set("screenshot.auto_copy_on_double_click", False)
        settings.set("screenshot.rotate_selection", False)
        settings.set("screenshot.ocr_enabled", False)
        settings.set("screenshot.uniform_arrow", True)
        settings.set("screenshot.text_bold", False)
        settings.set("screenshot.text_italic", True)
        settings.set("screenshot.text_shadow", False)
        settings.set("screenshot.text_outline", True)
        settings.set("screenshot.detect_mode", "elements")
        settings.set("screenshot.exit_ask_mode", "right")
        self.controller._capture_application_prefix = "Demo_"
        fake_service = MagicMock()
        fake_overlay = MagicMock()
        with patch(
            "anhutoolbox.screenshot.controller.capture_virtual_desktop",
            return_value=_frame(),
        ), patch(
            "anhutoolbox.screenshot.controller.WindowsUiaSnapService",
            return_value=fake_service,
        ), patch(
            "anhutoolbox.screenshot.controller.CaptureOverlay",
            return_value=fake_overlay,
        ) as overlay_class:
            self.controller._begin_capture(None)
        kwargs = overlay_class.call_args.kwargs
        self.assertIs(kwargs["uia_service"], fake_service)
        self.assertFalse(kwargs["remember_tools"])
        self.assertTrue(kwargs["start_without_tool"])
        self.assertNotIn("initial_tool", kwargs)
        self.assertEqual(kwargs["editor_shortcuts"]["copy"], "F8")
        self.assertFalse(kwargs["auto_copy_on_double_click"])
        self.assertFalse(kwargs["rotate_selection"])
        self.assertFalse(kwargs["ocr_enabled"])
        self.assertTrue(kwargs["uniform_arrow"])
        self.assertFalse(kwargs["text_bold"])
        self.assertTrue(kwargs["text_italic"])
        self.assertFalse(kwargs["text_shadow"])
        self.assertTrue(kwargs["text_outline"])
        self.assertEqual(kwargs["detect_mode"], "elements")
        self.assertEqual(kwargs["exit_ask_mode"], "right")
        self.assertEqual(kwargs["application_name"], "Demo_")
        fake_overlay.tool_remembered.connect.assert_not_called()
        self.controller._release_overlay()
        fake_overlay.shutdown.assert_called_once_with()

    def test_windows_detect_mode_does_not_create_uia_worker(self) -> None:
        settings.set("screenshot.detect_mode", "windows")
        fake_overlay = MagicMock()
        with patch(
            "anhutoolbox.screenshot.controller.capture_virtual_desktop",
            return_value=_frame(),
        ), patch(
            "anhutoolbox.screenshot.controller.WindowsUiaSnapService",
        ) as service_class, patch(
            "anhutoolbox.screenshot.controller.CaptureOverlay",
            return_value=fake_overlay,
        ) as overlay_class:
            self.controller._begin_capture(None)
        service_class.assert_not_called()
        self.assertIsNone(overlay_class.call_args.kwargs["uia_service"])
        self.assertEqual(overlay_class.call_args.kwargs["detect_mode"], "windows")
        self.controller._release_overlay()

    def test_disabled_ocr_blocks_hotkey_capture_and_pin_callback(self) -> None:
        settings.set("screenshot.ocr_enabled", False)
        messages = []
        self.controller.status.connect(
            lambda message, error: messages.append((message, error)),
        )
        with patch(
            "anhutoolbox.screenshot.controller.capture_virtual_desktop",
        ) as capture, patch(
            "anhutoolbox.screenshot.controller.OCRWorker",
        ) as worker:
            self.controller.handle_hotkey("ocr")
            self.controller.handle_hotkey("ocr_copy")
            self.assertIsNone(
                self.controller.capture_interactive(CaptureIntent.OCR_COPY),
            )
            self.controller.start_ocr(
                QImage(20, 20, QImage.Format.Format_ARGB32),
            )
        capture.assert_not_called()
        worker.assert_not_called()
        self.assertEqual(len(messages), 4)
        self.assertTrue(all(error for _message, error in messages))
        self.assertTrue(all(
            "OCR 已在设置中关闭" in message
            for message, _error in messages
        ))

    def test_application_prefix_is_captured_before_hiding_host(self) -> None:
        settings.set("screenshot.app_name_prefix", True)
        order = []

        def foreground():
            order.append("foreground")
            return SimpleNamespace(executable="Demo App.EXE")

        with patch(
            "anhutoolbox.screenshot.controller.foreground_application",
            side_effect=foreground,
        ), patch.object(
            self.controller,
            "_suspend_capture_windows",
            side_effect=lambda: order.append("suspend"),
        ), patch.object(
            self.controller._capture_timer,
            "start",
        ):
            self.controller.capture_interactive()
        self.assertEqual(order, ["foreground", "suspend"])
        self.assertEqual(
            self.controller._capture_application_prefix,
            "Demo App_",
        )
        self.controller._capture_pending = False
        self.controller._restore_capture_windows()

        settings.set("screenshot.app_name_prefix", False)
        with patch(
            "anhutoolbox.screenshot.controller.foreground_application",
        ) as foreground_mock:
            self.assertEqual(self.controller._current_application_prefix(), "")
        foreground_mock.assert_not_called()

    def test_window_title_prefix_falls_back_to_application_name(self) -> None:
        settings.set("screenshot.app_name_prefix", True)
        settings.set("screenshot.app_title_mode", "window")
        with patch(
            "anhutoolbox.screenshot.controller.foreground_application",
            return_value=SimpleNamespace(
                executable="Demo.EXE",
                title="Report: Q4 / Draft",
            ),
        ):
            self.assertEqual(
                self.controller._current_application_prefix(),
                "Report_ Q4 _ Draft_",
            )
        with patch(
            "anhutoolbox.screenshot.controller.foreground_application",
            return_value=SimpleNamespace(executable="Demo.EXE", title=""),
        ):
            self.assertEqual(
                self.controller._current_application_prefix(),
                "Demo_",
            )
        settings.set("screenshot.app_title_mode", "app")

    def test_capture_completion_uses_captured_application_prefix(self) -> None:
        image = QImage(40, 30, QImage.Format.Format_ARGB32)
        image.fill(0xFF336699)
        result = CaptureResult(
            image=image,
            intent=CaptureIntent.SAVE,
            bounds=QRect(10, 20, 40, 30),
            application_name="Demo_",
        )
        with patch.object(
            self.controller,
            "_save_image",
            return_value=Path(self.temp.name) / "Demo_shot.png",
        ) as save:
            self.controller._on_capture_completed(result)
        save.assert_called_once_with(image, filename_prefix="Demo_")

    def test_disabled_text_pins_leave_clipboard_text_untouched(self) -> None:
        settings.set("screenshot.pin_text_enabled", False)
        clipboard = QApplication.clipboard()
        clipboard.clear()
        clipboard.setText("待贴文字")
        messages = []
        self.controller.status.connect(
            lambda message, error: messages.append((message, error)),
        )
        with patch.object(
            self.controller.pin_manager,
            "show_text",
        ) as show_text:
            self.assertFalse(self.controller.pin_clipboard())
        show_text.assert_not_called()
        self.assertEqual(messages[-1][0], "文字贴图已在设置中关闭，请先在截图设置中启用。")
        self.assertTrue(messages[-1][1])

    def test_reopening_capture_ignores_legacy_last_tool_and_saves_nothing(
        self,
    ) -> None:
        settings.set("screenshot.last_tool", "arrow")
        settings.set("screenshot.remember_tools", True)
        with patch(
            "anhutoolbox.screenshot.controller.capture_virtual_desktop",
            return_value=_frame(),
        ), patch(
            "anhutoolbox.screenshot.controller.settings.save",
        ) as save:
            self.controller.capture_interactive()
            overlay = self._wait_for_overlay()
            self.assertIsNotNone(overlay)
            self.assertIsNone(overlay.active_tool)
            self.assertFalse(any(
                button.isChecked()
                for button in overlay._toolbar._tool_buttons.values()
            ))

            overlay._on_tool_changed("pen")
            self.assertEqual(overlay.active_tool.value, "pen")
            self.assertEqual(
                settings.get("screenshot.last_tool"),
                "arrow",
            )
            save.assert_not_called()
            overlay.cancel()
            self.app.processEvents()

            self.controller.capture_interactive()
            reopened = self._wait_for_overlay()
            self.assertIsNot(reopened, overlay)
            self.assertIsNone(reopened.active_tool)
            self.assertFalse(any(
                button.isChecked()
                for button in reopened._toolbar._tool_buttons.values()
            ))
            reopened.cancel()
            self.app.processEvents()

    def test_gif_recording_overrides_format_and_disables_audio(self) -> None:
        with patch(
            "anhutoolbox.screenshot.recording.RegionRecorder",
            _FakeRecorder,
        ):
            self.controller.start_recording(
                QRect(10, 10, 120, 80),
                output_format="GIF",
            )
        recorder = _FakeRecorder.instances[-1]
        self.assertEqual(recorder.settings.output_format, "GIF")
        self.assertEqual(recorder.settings.audio, "none")
        self.assertEqual(recorder.settings.fps, 30)

    def test_recording_hud_honors_border_setting(self) -> None:
        settings.set("screenshot.record_border", False)
        region = QRect(12, 18, 160, 96)
        with patch(
            "anhutoolbox.screenshot.recording.RegionRecorder",
            _FakeRecorder,
        ), patch(
            "anhutoolbox.screenshot.controller.RecordingHud",
        ) as hud_class:
            self.controller.start_recording(region)
        hud_class.assert_called_once_with(region, show_border=False)

    def test_gif_capture_intent_starts_recording_with_gif_override(self) -> None:
        result = CaptureResult(
            QImage(40, 30, QImage.Format.Format_ARGB32),
            CaptureIntent.RECORD_GIF,
            QRect(10, 10, 40, 30),
        )
        with patch.object(
            self.controller,
            "_release_overlay",
        ) as release, patch.object(
            self.controller,
            "start_recording",
        ) as start:
            self.controller._on_capture_completed(result)
        release.assert_called_once_with(restore_windows=False)
        start.assert_called_once_with(
            result.bounds,
            output_format="GIF",
        )


class ScreenshotMainWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_workspace_is_registered_and_cleaned_up(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        settings.init(str(Path(temporary.name) / "settings.json"))
        with patch(
            "anhutoolbox.screenshot.controller.ScreenshotHotkeys",
            _NoopHotkeys,
        ):
            from anhutoolbox.app.main_window import LIBRARY_ORDER, MainWindow
            from anhutoolbox.screenshot.page import ScreenshotPage

            window = MainWindow(temporary.name)
            closed = False
            try:
                window._extra_tabs_timer.stop()
                window._build_extra_tabs()
                page = window._library_pages["screenshot"]
                self.assertIsInstance(page, ScreenshotPage)
                self.assertIs(window._screenshot_page, page)
                self.assertNotIn(
                    "screenshot",
                    window.sidebar._library_tool_buttons,
                )
                self.assertNotIn(
                    "效率工具",
                    window.sidebar._library_groups_map,
                )
                self.assertNotIn("screenshot", LIBRARY_ORDER)
                self.assertTrue(page.isHidden())
                pin = page.controller.pin_manager.show_text("测试贴图")
                self.assertTrue(pin.isVisible())
                window._close_authorized = True
                window.close()
                closed = True
                self.app.processEvents()
                self.assertEqual(page.controller.pin_manager.count, 0)
            finally:
                if not closed:
                    window._close_authorized = True
                    window.close()
                window.deleteLater()
                self.app.processEvents()


if __name__ == "__main__":
    unittest.main()

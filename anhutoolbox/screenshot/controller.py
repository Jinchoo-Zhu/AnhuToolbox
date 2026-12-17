"""Coordinates capture, result actions, OCR, long capture and hotkeys."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import (
    QObject,
    QPoint,
    QRect,
    QThread,
    QTimer,
    Qt,
    Signal,
)
from PySide6.QtGui import QCursor, QGuiApplication, QImage
from PySide6.QtWidgets import QApplication, QFileDialog

from anhutoolbox.app import settings

from .hotkeys import ForegroundEventMonitor, HotkeyBinding, ScreenshotHotkeys
from .hotkey_guard import foreground_application, should_yield_hotkey
from .image_io import (
    application_name_prefix,
    application_title_prefix,
    copy_image,
    copy_text,
    save_image,
)
from .long_capture import LongCaptureController, LongCaptureHud
from .models import (
    CaptureExport,
    CaptureIntent,
    CaptureResult,
)
from .monitors import MonitorCaptureError, capture_virtual_desktop
from .ocr import OCRWorker
from .overlay import CaptureOverlay
from .picker import ColorPickerOverlay
from .pin import PinManager
from .recording_hud import RecordingHud
from .shortcut_config import EDITOR_SHORTCUTS, GLOBAL_SHORTCUTS
from .uia_snap import WindowsUiaSnapService
from .window_snap import WindowsWindowSnapProvider


_RETIRED_OCR_WORKERS: set[QThread] = set()


def _join_retired_ocr_workers(wait_ms: int = 2000) -> None:
    for worker in tuple(_RETIRED_OCR_WORKERS):
        if not worker.wait(wait_ms) and worker.isRunning():
            # OCR is awaiting a system call that cannot be cancelled directly.
            # This path runs only during application shutdown, where a stuck
            # native worker must not keep the process alive indefinitely.
            worker.terminate()
            if not worker.wait(1000):
                continue
        _RETIRED_OCR_WORKERS.discard(worker)
        worker.deleteLater()


class ScreenshotController(QObject):
    status = Signal(str, bool)
    hotkey_errors = Signal(object)
    recent_image = Signal(object, str)
    capture_finished = Signal(object)

    _HOTKEY_SETTINGS = {
        spec.action: spec.setting for spec in GLOBAL_SHORTCUTS
    }
    _OCR_DISABLED_MESSAGE = (
        "OCR 已在设置中关闭，请先在截图设置中启用。"
    )
    _RETRYABLE_HOTKEY_ERROR = "已被其他程序占用或系统拒绝"

    def __init__(self, data_dir: str, app=None, parent=None) -> None:
        super().__init__(parent)
        self._data_dir = str(data_dir)
        self._app = app or QApplication.instance()
        self._pin_manager = PinManager(
            image_ocr_callback=self.start_ocr,
        )
        self._overlay: CaptureOverlay | None = None
        self._picker: ColorPickerOverlay | None = None
        self._ocr_worker: OCRWorker | None = None
        self._ocr_copy_on_success = False
        self._long_controller: LongCaptureController | None = None
        self._long_hud: LongCaptureHud | None = None
        self._recorder = None
        self._recording_connected_signals: set[str] = set()
        self._recording_hud: RecordingHud | None = None
        self._recording_warnings: list[str] = []
        self._dialogs: list[object] = []
        self._shutting_down = False
        self._capture_pending = False
        self._pending_color_picker = False
        self._pending_capture_intent: CaptureIntent | None = None
        self._pending_capture_export: CaptureExport | None = None
        self._active_capture_export: CaptureExport | None = None
        self._capture_application_prefix = ""
        self._capture_timer = QTimer(self)
        self._capture_timer.setSingleShot(True)
        self._capture_timer.setInterval(160)
        self._capture_timer.timeout.connect(self._launch_pending_capture)
        self._capture_windows_suspended = False
        self._restore_host_window = False
        self._last_hotkey_errors: dict[str, str] = {}
        self._hotkeys_guard_yielded = False
        self._foreground_monitor: ForegroundEventMonitor | None = None
        self._hotkey_guard_timer = QTimer(self)
        self._hotkey_guard_timer.setInterval(250)
        self._hotkey_guard_timer.timeout.connect(self._refresh_hotkey_guard)
        self._hotkey_retry_timer = QTimer(self)
        self._hotkey_retry_timer.setInterval(2000)
        self._hotkey_retry_timer.timeout.connect(
            self._retry_failed_hotkeys)
        self._hotkeys = (
            ScreenshotHotkeys(self._app, self)
            if self._app is not None else None
        )
        if self._app is not None:
            self._app.aboutToQuit.connect(
                _join_retired_ocr_workers,
                Qt.ConnectionType.UniqueConnection,
            )
        if self._hotkeys is not None:
            self._hotkeys.triggered.connect(self._on_global_hotkey)
            self._hotkeys.registration_changed.connect(
                self.hotkey_errors.emit)
        self.reload_hotkeys()

    @property
    def pin_manager(self) -> PinManager:
        return self._pin_manager

    @property
    def overlay(self) -> CaptureOverlay | None:
        return self._overlay

    @property
    def picker(self) -> ColorPickerOverlay | None:
        return self._picker

    @property
    def hotkeys_suspended(self) -> bool:
        """Whether another application currently owns the screenshot hotkeys."""

        return self._hotkeys_guard_yielded

    def has_active_tasks(self) -> bool:
        """Return whether closing now would hide a result or active task."""

        if (
            self._ocr_worker is not None
            or self._long_controller is not None
            or self._recorder is not None
            or self._pin_manager.count
        ):
            return True
        for dialog in list(self._dialogs):
            is_visible = getattr(dialog, "isVisible", None)
            if not callable(is_visible):
                continue
            try:
                if is_visible():
                    return True
            except RuntimeError:
                continue
        return False

    @property
    def hotkey_errors_state(self) -> dict[str, str]:
        return dict(self._last_hotkey_errors)

    def _cfg(self, key: str, default=None):
        return settings.get("screenshot." + key, default)

    def _current_application_prefix(self) -> str:
        if not bool(self._cfg("app_name_prefix", False)):
            return ""
        try:
            foreground = foreground_application()
        except (AttributeError, OSError, TypeError, ValueError):
            return ""
        if foreground is None:
            return ""
        mode = str(self._cfg("app_title_mode", "app") or "app").strip().casefold()
        if mode == "window":
            prefix = application_title_prefix(
                str(getattr(foreground, "title", "") or ""),
            )
            if prefix:
                return prefix
        return application_name_prefix(foreground.executable)

    def _global_hotkeys_should_yield(self) -> bool:
        return should_yield_hotkey(
            str(self._cfg("block_apps", "") or ""),
            bool(self._cfg("yield_hotkey_fullscreen", False)),
        )

    def _configure_hotkey_guard_watch(self) -> None:
        guard_enabled = bool(
            str(self._cfg("block_apps", "") or "").strip()
            or bool(self._cfg("yield_hotkey_fullscreen", False))
        )
        if not guard_enabled or self._hotkeys is None or self._app is None:
            self._hotkey_guard_timer.stop()
            if self._foreground_monitor is not None:
                self._foreground_monitor.stop()
            return
        if self._foreground_monitor is None:
            self._foreground_monitor = ForegroundEventMonitor(self)
            self._foreground_monitor.changed.connect(
                self._refresh_hotkey_guard)
        self._foreground_monitor.start()
        self._hotkey_guard_timer.start()

    def _refresh_hotkey_guard(self) -> None:
        if self._hotkeys is None or self._shutting_down:
            return
        yielded = self._global_hotkeys_should_yield()
        if yielded == self._hotkeys_guard_yielded:
            return
        self.reload_hotkeys()

    def _reject_disabled_ocr(self) -> bool:
        if self._cfg("ocr_enabled", True):
            return False
        self.status.emit(self._OCR_DISABLED_MESSAGE, True)
        return True

    def _editor_shortcut_overrides(self) -> dict[str, str]:
        return {
            spec.action: str(
                self._cfg(spec.setting, spec.default) or ""
            )
            for spec in EDITOR_SHORTCUTS
        }

    def reload_hotkeys(self) -> dict[str, str]:
        if self._hotkeys is None:
            return {}
        yielded = self._global_hotkeys_should_yield()
        self._hotkeys_guard_yielded = yielded
        self._configure_hotkey_guard_watch()
        if yielded:
            errors = self._hotkeys.sync([])
            self._last_hotkey_errors = dict(errors)
            self._hotkey_retry_timer.stop()
            self.hotkey_errors.emit(dict(errors))
            return errors
        errors = self._hotkeys.sync(self._hotkey_bindings())
        self._last_hotkey_errors = dict(errors)
        self._configure_hotkey_retry(errors)
        self.hotkey_errors.emit(dict(errors))
        return errors

    def _hotkey_bindings(self) -> list[HotkeyBinding]:
        return [
            HotkeyBinding(action, str(
                self._cfg(setting, "") or ""))
            for action, setting in self._HOTKEY_SETTINGS.items()
        ]

    def _configure_hotkey_retry(self, errors: dict[str, str]) -> None:
        retryable = (
            not self._shutting_down
            and not self._hotkeys_guard_yielded
            and any(
                self._RETRYABLE_HOTKEY_ERROR in message
                for message in errors.values()
            )
        )
        if retryable:
            self._hotkey_retry_timer.start()
        else:
            self._hotkey_retry_timer.stop()

    def _retry_failed_hotkeys(self) -> None:
        if self._hotkeys is None or self._shutting_down:
            self._hotkey_retry_timer.stop()
            return
        if self._global_hotkeys_should_yield():
            return
        errors = self._hotkeys.sync(self._hotkey_bindings())
        if errors != self._last_hotkey_errors:
            self._last_hotkey_errors = dict(errors)
            self.hotkey_errors.emit(dict(errors))
        self._configure_hotkey_retry(errors)

    def _on_global_hotkey(self, action: str) -> None:
        if self._global_hotkeys_should_yield():
            return
        self.handle_hotkey(action)

    def handle_hotkey(self, action: str) -> None:
        if action in {"ocr", "ocr_copy"} and self._reject_disabled_ocr():
            return
        if action == "capture":
            self.capture_interactive()
        elif action == "copy":
            self.capture_interactive(CaptureIntent.COPY)
        elif action == "quick_save":
            self.capture_interactive(CaptureIntent.SAVE)
        elif action == "pin":
            self.pin_clipboard()
        elif action == "toggle_pins":
            self.toggle_pins()
        elif action == "ocr":
            self.capture_interactive(CaptureIntent.OCR)
        elif action == "ocr_copy":
            self.capture_interactive(CaptureIntent.OCR_COPY)
        elif action == "long":
            self.capture_interactive(CaptureIntent.LONG)
        elif action == "record":
            if self._recorder is not None:
                self.stop_recording()
            else:
                self.capture_interactive(CaptureIntent.RECORD)
        elif action == "save_window":
            self.save_window_under_cursor()
        elif action == "picker":
            self.pick_color()

    def save_window_under_cursor(self) -> bool:
        """Capture and save the window underneath the pointer without an overlay."""

        if self._shutting_down or self._overlay is not None or self._picker is not None:
            return False
        filename_prefix = self._current_application_prefix()
        self._suspend_capture_windows()
        try:
            frame = capture_virtual_desktop()
            provider = WindowsWindowSnapProvider()
            target = provider.target_at(
                QCursor.pos(),
                frame.monitors,
                detect_mode=str(self._cfg("detect_mode", "controls")),
            )
            if target is None or target.rect.isEmpty():
                self.status.emit("光标下没有可保存的窗口", True)
                return False
            region = target.rect.intersected(frame.geometry)
            if region.isEmpty():
                self.status.emit("光标下的窗口不在可见桌面范围内", True)
                return False
            local_region = region.translated(-frame.geometry.topLeft())
            image, scale_x, scale_y = frame.capture_native_selection(local_region)
            image.setDevicePixelRatio(max(scale_x, scale_y))
            path = self._save_image(
                image,
                filename_prefix=filename_prefix,
            )
            self._notify_image(image, str(path))
            self.status.emit(f"窗口截图已保存：{path}", False)
            return True
        except (MonitorCaptureError, OSError, RuntimeError, ValueError) as exc:
            self.status.emit(f"保存窗口截图失败：{exc}", True)
            return False
        finally:
            self._restore_capture_windows()

    def capture_interactive(
        self,
        intent: CaptureIntent | None = None,
        *,
        export: CaptureExport | None = None,
    ) -> CaptureOverlay | None:
        if self._shutting_down:
            return None
        if (
            intent in {CaptureIntent.OCR, CaptureIntent.OCR_COPY}
            and self._reject_disabled_ocr()
        ):
            return None
        if self._capture_pending:
            return None
        if self._picker is not None:
            self._picker.raise_()
            self._picker.activateWindow()
            return None
        if self._overlay is not None:
            self._overlay.show()
            self._overlay.raise_()
            self._overlay.activateWindow()
            return self._overlay
        self._capture_application_prefix = self._current_application_prefix()
        self._suspend_capture_windows()
        self._capture_pending = True
        self._pending_color_picker = False
        self._pending_capture_intent = intent
        self._pending_capture_export = export
        self._capture_timer.start()
        return None

    def pick_color(self) -> None:
        if self._shutting_down or self._capture_pending:
            return
        if self._overlay is not None:
            return
        if self._picker is not None:
            self._picker.raise_()
            self._picker.activateWindow()
            return
        self._suspend_capture_windows()
        self._capture_pending = True
        self._pending_color_picker = True
        self._pending_capture_intent = None
        self._pending_capture_export = None
        self._capture_timer.start()

    def _launch_pending_capture(self) -> None:
        picker = self._pending_color_picker
        intent = self._pending_capture_intent
        export = self._pending_capture_export
        self._pending_color_picker = False
        self._pending_capture_intent = None
        self._pending_capture_export = None
        if self._shutting_down:
            self._capture_pending = False
            self._restore_capture_windows()
            return
        if picker:
            self._begin_color_picker()
        else:
            self._begin_capture(intent, export)

    def _begin_color_picker(self) -> None:
        self._capture_pending = False
        if self._shutting_down or self._picker is not None:
            self._restore_capture_windows()
            return
        picker: ColorPickerOverlay | None = None
        try:
            frame = capture_virtual_desktop()
            picker = ColorPickerOverlay(
                frame,
                magnifier_zoom=int(self._cfg("magnifier_zoom", 10)),
                output_format=str(self._cfg("picker_format", "hex")),
                live=bool(self._cfg("picker_live", False)),
                frame_provider=(
                    capture_virtual_desktop
                    if bool(self._cfg("picker_live", False))
                    else None
                ),
            )
            picker.color_picked.connect(self._on_color_picked)
            picker.canceled.connect(self._on_picker_canceled)
            self._picker = picker
            picker.show()
        except (MonitorCaptureError, OSError, RuntimeError) as exc:
            if picker is not None:
                picker.deleteLater()
            self._picker = None
            self._restore_capture_windows()
            self.status.emit(f"启动取色失败：{exc}", True)
        except Exception as exc:
            if picker is not None:
                picker.deleteLater()
            self._picker = None
            self._restore_capture_windows()
            self.status.emit(f"显示取色器失败：{exc}", True)

    def _begin_capture(
        self,
        intent: CaptureIntent | None,
        export: CaptureExport | None = None,
    ) -> None:
        self._capture_pending = False
        if (
            intent in {CaptureIntent.OCR, CaptureIntent.OCR_COPY}
            and self._reject_disabled_ocr()
        ):
            self._restore_capture_windows()
            self._emit_capture_failure(
                intent,
                self._OCR_DISABLED_MESSAGE,
            )
            return
        if self._overlay is not None:
            self._restore_capture_windows()
            return
        if self._shutting_down:
            self._restore_capture_windows()
            self._emit_capture_failure(intent, "应用正在退出")
            return
        try:
            frame = capture_virtual_desktop()
        except (MonitorCaptureError, OSError, RuntimeError) as exc:
            self._restore_capture_windows()
            message = f"启动截图失败：{exc}"
            self.status.emit(message, True)
            self._emit_capture_failure(intent, message)
            return
        overlay: CaptureOverlay | None = None
        uia_service: WindowsUiaSnapService | None = None
        try:
            detect_mode = str(self._cfg("detect_mode", "controls"))
            if detect_mode == "elements":
                uia_service = WindowsUiaSnapService()
            overlay = CaptureOverlay(
                frame,
                snap_provider=WindowsWindowSnapProvider(),
                uia_service=uia_service,
                editor_shortcuts=self._editor_shortcut_overrides(),
                remember_tools=False,
                start_without_tool=True,
                default_color=str(self._cfg("default_color", "#E11D48")),
                default_width=int(self._cfg("default_width", 4)),
                magnifier_zoom=int(self._cfg("magnifier_zoom", 10)),
                auto_copy_on_double_click=bool(
                    self._cfg("auto_copy_on_double_click", True)
                ),
                rotate_selection=bool(
                    self._cfg("rotate_selection", True)
                ),
                ocr_enabled=bool(self._cfg("ocr_enabled", True)),
                uniform_arrow=bool(self._cfg("uniform_arrow", False)),
                text_bold=bool(self._cfg("text_bold", True)),
                text_italic=bool(self._cfg("text_italic", False)),
                text_shadow=bool(self._cfg("text_shadow", True)),
                text_outline=bool(self._cfg("text_outline", False)),
                detect_mode=detect_mode,
                exit_ask_mode=str(self._cfg("exit_ask_mode", "never")),
                application_name=self._capture_application_prefix,
                quick_intent=intent,
            )
            overlay.completed.connect(self._on_capture_completed)
            overlay.canceled.connect(self._on_capture_canceled)
            self._overlay = overlay
            self._active_capture_export = export
            overlay.show()
            overlay.raise_()
            overlay.activateWindow()
            overlay.setFocus(Qt.FocusReason.ActiveWindowFocusReason)
        except Exception as exc:
            if overlay is not None:
                overlay.shutdown()
                overlay.deleteLater()
            elif uia_service is not None:
                try:
                    uia_service.stop()
                except (OSError, RuntimeError, TypeError, ValueError):
                    pass
                uia_service.deleteLater()
            self._overlay = None
            self._restore_capture_windows()
            message = f"显示截图选区失败：{exc}"
            self.status.emit(message, True)
            self._emit_capture_failure(intent, message)

    def _host_window(self):
        parent = self.parent()
        if parent is None:
            return None
        window = getattr(parent, "window", None)
        return window() if callable(window) else None

    def _suspend_capture_windows(self) -> None:
        if self._capture_windows_suspended:
            return
        self._capture_windows_suspended = True
        self._restore_host_window = False
        self._pin_manager.suspend_for_capture()
        if not bool(self._cfg("hide_toolbox_on_capture", False)):
            return
        host = self._host_window()
        if host is None:
            return
        self._restore_host_window = (
            host.isVisible() and not host.isMinimized())
        if self._restore_host_window:
            host.hide()

    def _restore_capture_windows(self) -> None:
        if not self._capture_windows_suspended:
            return
        self._capture_windows_suspended = False
        self._pin_manager.restore_after_capture()
        host = self._host_window()
        if host is not None and self._restore_host_window:
            host.show()
            host.raise_()
        self._restore_host_window = False

    def _release_overlay(self, *, restore_windows: bool = True) -> None:
        overlay = self._overlay
        self._overlay = None
        if overlay is not None:
            shutdown = getattr(overlay, "shutdown", None)
            if callable(shutdown):
                shutdown()
            overlay.deleteLater()
        if restore_windows:
            self._restore_capture_windows()

    def _release_picker(self, *, restore_windows: bool = True) -> None:
        picker = self._picker
        self._picker = None
        if picker is not None:
            picker.deleteLater()
        if restore_windows:
            self._restore_capture_windows()

    def _on_color_picked(self, value: str, _color) -> None:
        self._release_picker()
        try:
            copy_text(str(value))
        except Exception as exc:
            self.status.emit(f"复制颜色失败：{exc}", True)
            return
        self.status.emit(f"已复制颜色 {value}", False)

    def _on_picker_canceled(self) -> None:
        self._release_picker()

    def _on_capture_canceled(self) -> None:
        self._active_capture_export = None
        self._release_overlay()
        self.capture_finished.emit(
            {
                "completed": False,
                "cancelled": True,
                "intent": "",
            }
        )

    def _emit_capture_failure(
        self,
        intent: CaptureIntent | None,
        error: str,
    ) -> None:
        self.capture_finished.emit(
            {
                "completed": False,
                "cancelled": False,
                "intent": intent.value if intent is not None else "capture",
                "error": error,
            }
        )

    @staticmethod
    def _capture_finished_summary(result: CaptureResult) -> dict[str, object]:
        return {
            "completed": True,
            "cancelled": False,
            "intent": result.intent.value,
            "bounds": {
                "x": result.bounds.x(),
                "y": result.bounds.y(),
                "width": result.bounds.width(),
                "height": result.bounds.height(),
            },
            "width": result.image.width(),
            "height": result.image.height(),
            "application_name": result.application_name,
            "copied": False,
            "saved_path": "",
            "pinned": False,
        }

    def _on_capture_completed(self, result: CaptureResult) -> None:
        summary = self._capture_finished_summary(result)
        export = self._active_capture_export
        self._active_capture_export = None
        if export is not None:
            self._finish_capture_export(result, export, summary)
            return
        if result.intent in {CaptureIntent.OCR, CaptureIntent.OCR_COPY}:
            self._release_overlay()
            if self._reject_disabled_ocr():
                summary["error"] = self._OCR_DISABLED_MESSAGE
                self.capture_finished.emit(summary)
                return
            self.start_ocr(
                result.source_image or result.image,
                copy_after=result.intent is CaptureIntent.OCR_COPY,
            )
            summary["task"] = "ocr"
            self.capture_finished.emit(summary)
            return
        if result.intent is CaptureIntent.LONG:
            self._release_overlay(restore_windows=False)
            self.start_long_capture(result.bounds)
            summary["task"] = "long"
            self.capture_finished.emit(summary)
            return
        if result.intent in {
            CaptureIntent.RECORD,
            CaptureIntent.RECORD_GIF,
        }:
            self._release_overlay(restore_windows=False)
            self.start_recording(
                result.bounds,
                output_format=(
                    "GIF"
                    if result.intent is CaptureIntent.RECORD_GIF
                    else None
                ),
            )
            summary["task"] = "record"
            self.capture_finished.emit(summary)
            return
        self._release_overlay()
        try:
            copied = False
            if result.intent is CaptureIntent.COPY or self._cfg(
                    "auto_copy", True):
                copy_image(result.image)
                copied = True
            saved_path = ""
            if (
                result.intent is CaptureIntent.SAVE
                or self._cfg("auto_save", False)
                or (copied and self._cfg("save_on_copy", False))
            ):
                saved_path = str(
                    self._save_image(
                        result.image,
                        filename_prefix=result.application_name,
                    )
                )
            if result.intent is CaptureIntent.PIN:
                self._show_pin(
                    result.image,
                    result.bounds.topLeft() + QPoint(24, 24),
                )
            summary["copied"] = copied
            summary["saved_path"] = saved_path
            summary["pinned"] = result.intent is CaptureIntent.PIN
            if saved_path:
                self._notify_image(result.image, saved_path)
                message = f"截图已保存：{saved_path}"
            elif copied:
                message = "截图已复制到剪贴板"
            elif result.intent is CaptureIntent.PIN:
                message = "截图已贴到桌面"
            else:
                message = "截图已保存到最近结果"
            self.status.emit(message, False)
            if not saved_path:
                self.recent_image.emit(result.image, "")
            self.capture_finished.emit(summary)
        except Exception as exc:
            self.status.emit(f"处理截图失败：{exc}", True)
            summary["error"] = str(exc)
            self.capture_finished.emit(summary)

    def _finish_capture_export(
        self,
        result: CaptureResult,
        export: CaptureExport,
        summary: dict[str, object],
    ) -> None:
        self._release_overlay()
        summary["export"] = {
            "copy": export.copy,
            "save_path": export.save_path,
            "pin": export.pin,
        }
        try:
            copied = False
            if export.copy:
                copy_image(result.image)
                copied = True
                summary["copied"] = True
            saved_path = ""
            if export.save_path:
                saved_path = str(
                    self._save_image(
                        result.image,
                        target=export.save_path,
                        filename_prefix=result.application_name,
                    )
                )
                summary["saved_path"] = saved_path
                self._notify_image(result.image, saved_path)
            if export.pin:
                self._show_pin(
                    result.image,
                    result.bounds.topLeft() + QPoint(24, 24),
                )
                summary["pinned"] = True
            if saved_path:
                message = f"截图已保存：{saved_path}"
            elif copied:
                message = "截图已复制到剪贴板"
            elif export.pin:
                message = "截图已贴到桌面"
            else:
                message = "截图已保存到最近结果"
            self.status.emit(message, False)
            if not saved_path:
                self.recent_image.emit(result.image, "")
            self.capture_finished.emit(summary)
        except Exception as exc:
            self.status.emit(f"处理截图失败：{exc}", True)
            summary["error"] = str(exc)
            self.capture_finished.emit(summary)

    def _save_image(
        self,
        image: QImage,
        *,
        target: str | Path | None = None,
        filename_prefix: str = "",
    ) -> Path:
        return save_image(
            image,
            self._data_dir,
            configured_dir=str(self._cfg("save_dir", "")),
            image_format=str(self._cfg("image_format", "PNG")),
            quality=int(self._cfg("image_quality", 92)),
            target=target,
            filename_template=str(
                self._cfg("filename_template", "截图_{date}_{time}") or ""
            ),
            filename_prefix=filename_prefix,
        )

    def _notify_image(self, image: QImage, path: str) -> None:
        self.recent_image.emit(QImage(image), str(path))

    def _show_pin(self, image: QImage, position: QPoint | None = None) -> None:
        self.show_pin_image(image, position)

    def show_pin_image(
        self,
        image: QImage,
        position: QPoint | None = None,
    ) -> None:
        self._pin_manager.show_image(
            image,
            topmost=bool(self._cfg("pin_topmost", True)),
            shadow=bool(self._cfg("pin_shadow", True)),
            position=position,
        )

    def copy_image(self, image: QImage) -> None:
        copy_image(image)
        self.status.emit("图片已复制到剪贴板", False)

    def save_recent_image(self, image: QImage) -> None:
        try:
            saved = self._save_image(image)
        except Exception as exc:
            self.status.emit(f"保存截图失败：{exc}", True)
            return
        self._notify_image(image, str(saved))
        self.status.emit(f"截图已保存：{saved}", False)

    def pin_clipboard(self) -> bool:
        clipboard = QGuiApplication.clipboard()
        if clipboard is None:
            self.status.emit("系统剪贴板不可用", True)
            return False
        image = clipboard.image()
        if not image.isNull():
            self._show_pin(image)
            self.status.emit("剪贴板图片已贴到桌面", False)
            return True
        text = clipboard.text()
        if text.strip():
            if not bool(self._cfg("pin_text_enabled", True)):
                self.status.emit(
                    "文字贴图已在设置中关闭，请先在截图设置中启用。",
                    True,
                )
                return False
            self._pin_manager.show_text(
                text,
                topmost=bool(self._cfg("pin_topmost", True)),
                shadow=bool(self._cfg("pin_shadow", True)),
            )
            self.status.emit("剪贴板文字已贴到桌面", False)
            return True
        self.status.emit("剪贴板中没有可贴的图片或文字", True)
        return False

    def toggle_pins(self) -> bool:
        hidden = self._pin_manager.toggle_visible()
        self.status.emit(
            "已隐藏全部贴图" if hidden else "已显示全部贴图", False)
        return hidden

    def start_ocr(self, image: QImage, *, copy_after: bool = False) -> None:
        if self._reject_disabled_ocr():
            return
        if self._ocr_worker is not None:
            self.status.emit("已有 OCR 任务正在运行", True)
            return
        worker = OCRWorker(image, parent=self)
        self._ocr_worker = worker
        self._ocr_copy_on_success = bool(copy_after)
        worker.succeeded.connect(self._on_ocr_succeeded)
        worker.failed.connect(self._on_ocr_failed)
        worker.finished.connect(self._on_ocr_finished)
        worker.start()
        self.status.emit("正在识别文字…", False)

    def _on_ocr_succeeded(self, result) -> None:
        if self._shutting_down:
            return
        from .dialogs import OCRResultDialog

        dialog = OCRResultDialog(
            result,
            show_table=bool(self._cfg("ocr_preserve_table", True)),
        )
        self._track_dialog(dialog)
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()
        if self._ocr_copy_on_success:
            try:
                copy_text(result.text)
            except Exception as exc:
                self.status.emit(f"文字识别完成，但复制失败：{exc}", True)
                return
            self.status.emit("文字识别完成，结果已复制到剪贴板", False)
        else:
            self.status.emit("文字识别完成", False)

    def _on_ocr_failed(self, message: str) -> None:
        if self._shutting_down:
            return
        self.status.emit(f"文字识别失败：{message}", True)

    def _on_ocr_finished(self) -> None:
        worker = self._ocr_worker
        self._ocr_worker = None
        self._ocr_copy_on_success = False
        if worker is not None:
            worker.deleteLater()

    def _retire_ocr_worker(self, worker: QThread) -> None:
        """Keep an unfinished recognizer alive after its controller closes."""
        if self._app is not None:
            worker.setParent(self._app)
        _RETIRED_OCR_WORKERS.add(worker)
        worker.finished.connect(self._on_retired_ocr_finished)

    def _on_retired_ocr_finished(self) -> None:
        worker = self.sender()
        if isinstance(worker, QThread):
            _RETIRED_OCR_WORKERS.discard(worker)
            worker.deleteLater()

    def start_long_capture(self, region: QRect) -> None:
        if self._long_controller is not None:
            self.status.emit("已有长截图任务正在运行", True)
            return
        controller = LongCaptureController(region, parent=self)
        hud = LongCaptureHud(
            QImage(),
            direction=controller.direction,
        )
        hud.stop_requested.connect(controller.stop)
        hud.cancel_requested.connect(self.cancel_long_capture)
        hud.direction_changed.connect(controller.set_direction)
        controller.direction_locked.connect(hud.lock_direction)
        controller.progress.connect(hud.update_progress)
        controller.finished.connect(self._on_long_finished)
        controller.failed.connect(self._on_long_failed)
        self._long_controller = controller
        self._long_hud = hud
        screen = QGuiApplication.screenAt(region.center())
        if screen is None:
            screen = QGuiApplication.primaryScreen()
        if screen is not None:
            available = screen.availableGeometry()
        else:
            available = QRect(
                region.left(),
                region.top(),
                max(region.width(), 800),
                max(region.height(), 600),
            )
        hud.adjustSize()
        hud.move(
            available.center().x() - hud.width() // 2,
            available.bottom() - hud.height() - 48,
        )
        hud.show()
        hud.raise_()
        controller.start()

    def cancel_long_capture(self) -> None:
        if self._long_controller is None:
            return
        self._long_controller.cancel()
        self._clear_long_capture()
        self._restore_capture_windows()
        self.status.emit("已取消长截图", False)

    def _on_long_finished(self, image: QImage) -> None:
        self._clear_long_capture()
        self._restore_capture_windows()
        if image.isNull():
            self.status.emit("长截图没有获得有效画面", True)
            return
        from .dialogs import ImageResultDialog

        dialog = ImageResultDialog(image)
        self._connect_image_dialog(dialog, image)
        self._track_dialog(dialog)
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()
        self.status.emit(
            f"长截图完成，共 {image.width()} × {image.height()} 像素",
            False,
        )

    def _on_long_failed(self, message: str) -> None:
        self._clear_long_capture()
        self._restore_capture_windows()
        self.status.emit(f"长截图失败：{message}", True)

    def _clear_long_capture(self) -> None:
        hud = self._long_hud
        controller = self._long_controller
        self._long_hud = None
        self._long_controller = None
        if hud is not None:
            hud.close()
            hud.deleteLater()
        if controller is not None:
            controller.deleteLater()

    def _connect_image_dialog(self, dialog, image: QImage) -> None:
        if hasattr(dialog, "copy_requested"):
            dialog.copy_requested.connect(
                lambda: copy_image(image))
        if hasattr(dialog, "save_requested"):
            dialog.save_requested.connect(
                lambda: self._save_from_dialog(image, dialog))
        if hasattr(dialog, "pin_requested"):
            dialog.pin_requested.connect(lambda: self._show_pin(image))
        if hasattr(dialog, "ocr_requested"):
            dialog.ocr_requested.connect(lambda: self.start_ocr(image))

    def _save_from_dialog(self, image: QImage, parent=None) -> None:
        suggested = str(
            Path(self._data_dir) / "screenshots" / "长截图.png")
        path, _selected = QFileDialog.getSaveFileName(
            parent,
            "保存长截图",
            suggested,
            "PNG 图片 (*.png);;JPEG 图片 (*.jpg);;所有文件 (*.*)",
        )
        if not path:
            return
        try:
            target_format = Path(path).suffix.lstrip(".").upper() or "PNG"
            saved = save_image(
                image,
                self._data_dir,
                image_format=target_format,
                target=path,
            )
            self.recent_image.emit(QImage(image), str(saved))
            self.status.emit(f"长截图已保存：{saved}", False)
        except Exception as exc:
            self.status.emit(f"保存长截图失败：{exc}", True)

    def start_recording(
        self,
        region: QRect,
        *,
        output_format: str | None = None,
    ) -> None:
        try:
            from .recording import RegionRecorder, RecordingSettings
        except Exception as exc:
            self._restore_capture_windows()
            self.status.emit(f"录屏后端不可用：{exc}", True)
            return
        if self._recorder is not None:
            self._restore_capture_windows()
            self.status.emit("已有录屏任务正在运行", True)
            return
        try:
            recording_settings = RecordingSettings.from_user_settings(
                self._data_dir,
            )
            if output_format:
                selected_format = str(output_format).upper()
                if selected_format == "GIF":
                    recording_settings = replace(
                        recording_settings,
                        output_format="GIF",
                        audio="none",
                    )
                else:
                    recording_settings = replace(
                        recording_settings,
                        output_format=selected_format,
                    )
            recorder = RegionRecorder(
                region,
                recording_settings,
                parent=self,
            )
        except Exception as exc:
            self._restore_capture_windows()
            self.status.emit(f"启动录屏失败：{exc}", True)
            return
        self._recorder = recorder
        self._recording_connected_signals = set()
        self._recording_warnings = []
        try:
            recorder.finished.connect(self._on_recording_finished)
            self._recording_connected_signals.add("finished")
            recorder.failed.connect(self._on_recording_failed)
            self._recording_connected_signals.add("failed")
            hud = RecordingHud(
                region,
                show_border=bool(self._cfg("record_border", True)),
            )
            hud.pause_requested.connect(self.toggle_recording_pause)
            hud.stop_requested.connect(self.stop_recording)
            hud.cancel_requested.connect(self.cancel_recording)
            self._recording_hud = hud
            hud.show()
            hud.raise_()
            if hasattr(recorder, "countdown"):
                recorder.countdown.connect(self._on_recording_countdown)
                self._recording_connected_signals.add("countdown")
            if hasattr(recorder, "started"):
                recorder.started.connect(self._on_recording_started)
                self._recording_connected_signals.add("started")
            if hasattr(recorder, "warning"):
                recorder.warning.connect(self._on_recording_warning)
                self._recording_connected_signals.add("warning")
            if hasattr(recorder, "paused_changed"):
                recorder.paused_changed.connect(self._on_recording_paused)
                self._recording_connected_signals.add("paused_changed")
            recorder.start()
        except Exception as exc:
            self._abort_recording(f"启动录屏失败：{exc}")

    def _on_recording_countdown(self, seconds: int) -> None:
        if self._recording_hud is not None:
            self._recording_hud.set_countdown(seconds)
        self.status.emit(f"{seconds} 秒后开始录屏", False)

    def _on_recording_started(self) -> None:
        if self._recording_hud is not None:
            self._recording_hud.set_started()
        self.status.emit("录屏已开始", False)

    def _on_recording_warning(self, message: str) -> None:
        text = str(message).strip()
        if not text:
            return
        if text not in self._recording_warnings:
            self._recording_warnings.append(text)
        if self._recording_hud is not None:
            self._recording_hud.set_warning(text)
        self.status.emit(text, True)

    def _on_recording_paused(self, paused: bool) -> None:
        if self._recording_hud is not None:
            self._recording_hud.set_paused(bool(paused))
        self.status.emit(
            "录屏已暂停" if paused else "录屏已继续",
            False,
        )

    def _clear_recording_hud(self) -> None:
        hud = self._recording_hud
        self._recording_hud = None
        if hud is not None:
            hud.close()
            hud.deleteLater()

    def _disconnect_recording_signals(self, recorder) -> None:
        for name in tuple(self._recording_connected_signals):
            signal = getattr(recorder, name, None)
            if signal is None:
                continue
            try:
                signal.disconnect()
            except (RuntimeError, TypeError):
                pass
        self._recording_connected_signals.clear()

    def _abort_recording(self, message: str) -> None:
        """Discard a recorder after an unexpected action failure."""
        recorder = self._recorder
        self._recorder = None
        self._recording_warnings = []
        self._clear_recording_hud()
        self._restore_capture_windows()
        if recorder is not None:
            self._disconnect_recording_signals(recorder)
            try:
                if hasattr(recorder, "cancel"):
                    recorder.cancel()
                elif hasattr(recorder, "stop"):
                    recorder.stop()
            except Exception:
                pass
            recorder.deleteLater()
        self.status.emit(message, True)

    def _on_recording_finished(self, path: str, duration_ms: int) -> None:
        recorder = self._recorder
        self._recorder = None
        self._recording_connected_signals.clear()
        if recorder is not None:
            recorder.deleteLater()
        warnings = tuple(self._recording_warnings)
        self._recording_warnings = []
        self._clear_recording_hud()
        self._restore_capture_windows()
        from .dialogs import RecordingResultDialog

        dialog = RecordingResultDialog(path, duration_ms, warnings=warnings)
        self._track_dialog(dialog)
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()
        self.status.emit(f"录屏已保存：{path}", False)

    def _on_recording_failed(self, message: str) -> None:
        recorder = self._recorder
        self._recorder = None
        self._recording_connected_signals.clear()
        if recorder is not None:
            recorder.deleteLater()
        self._recording_warnings = []
        self._clear_recording_hud()
        self._restore_capture_windows()
        self.status.emit(f"录屏失败：{message}", True)

    def toggle_recording_pause(self) -> None:
        recorder = self._recorder
        if recorder is None:
            return
        try:
            recorder.toggle_pause()
        except Exception as exc:
            self._abort_recording(f"录屏失败：{exc}")

    def stop_recording(self) -> None:
        recorder = self._recorder
        if recorder is None:
            return
        if self._recording_hud is not None:
            self._recording_hud.set_stopping()
        try:
            recorder.stop()
        except Exception as exc:
            self._abort_recording(f"录屏失败：{exc}")

    def cancel_recording(self) -> None:
        recorder = self._recorder
        self._recorder = None
        self._recording_warnings = []
        self._clear_recording_hud()
        self._restore_capture_windows()
        if recorder is not None:
            self._disconnect_recording_signals(recorder)
            try:
                if hasattr(recorder, "cancel"):
                    recorder.cancel()
                else:
                    recorder.stop()
            except Exception:
                pass
            recorder.deleteLater()
        self.status.emit("已取消录屏", False)

    def _track_dialog(self, dialog) -> None:
        self._dialogs.append(dialog)
        dialog.destroyed.connect(
            lambda _obj=None, item=dialog:
            self._discard_dialog(item))

    def _discard_dialog(self, dialog) -> None:
        if dialog in self._dialogs:
            self._dialogs.remove(dialog)

    def shutdown(self) -> bool:
        self._shutting_down = True
        self._hotkey_guard_timer.stop()
        self._hotkey_retry_timer.stop()
        if self._foreground_monitor is not None:
            self._foreground_monitor.stop()
        self._capture_pending = False
        self._pending_color_picker = False
        self._pending_capture_intent = None
        self._pending_capture_export = None
        self._active_capture_export = None
        self._capture_timer.stop()
        if self._hotkeys is not None:
            self._hotkeys.shutdown()
        if self._overlay is not None:
            self._overlay.cancel()
            self._release_overlay()
        if self._picker is not None:
            picker = self._picker
            self._picker = None
            picker.cancel()
            picker.deleteLater()
        if self._overlay is None and self._picker is None:
            self._restore_capture_windows()
        self.cancel_long_capture()
        if self._recorder is not None:
            recorder = self._recorder
            self._recorder = None
            self._disconnect_recording_signals(recorder)
            self._recording_connected_signals.clear()
            try:
                if hasattr(recorder, "cancel"):
                    recorder.cancel()
                else:
                    recorder.stop()
            except Exception:
                pass
            recorder.deleteLater()
        self._clear_recording_hud()
        stopped = True
        if self._ocr_worker is not None:
            worker = self._ocr_worker
            if not worker.wait(5000):
                stopped = False
                self._retire_ocr_worker(worker)
            self._ocr_worker = None
        for dialog in list(self._dialogs):
            dialog.close()
        self._dialogs.clear()
        self._pin_manager.close_all()
        return stopped

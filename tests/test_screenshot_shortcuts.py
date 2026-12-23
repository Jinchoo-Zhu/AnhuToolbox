"""Shortcut configuration, validation and controller dispatch tests."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QRect  # noqa: E402
from PySide6.QtGui import QImage  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from anhutoolbox.app import settings  # noqa: E402
from anhutoolbox.screenshot import shortcut_config  # noqa: E402
from anhutoolbox.screenshot.controller import ScreenshotController  # noqa: E402
from anhutoolbox.screenshot.hotkey_guard import (  # noqa: E402
    ForegroundApplication,
    normalize_blocked_apps,
    should_yield_hotkey,
)
from anhutoolbox.screenshot.hotkeys import (  # noqa: E402
    HotkeyParseError,
    parse_hotkey,
)
from anhutoolbox.screenshot.models import (  # noqa: E402
    CaptureIntent,
    CaptureResult,
    MonitorSpec,
)
from anhutoolbox.screenshot.monitors import DesktopFrame  # noqa: E402
from anhutoolbox.screenshot.window_snap import SnapTarget  # noqa: E402


class ShortcutConfigTests(unittest.TestCase):
    def test_defaults_cover_all_global_and_editor_shortcuts(self) -> None:
        defaults = settings.DEFAULTS["screenshot"]
        self.assertEqual(len(shortcut_config.GLOBAL_SHORTCUTS), 11)
        self.assertEqual(len(shortcut_config.EDITOR_SHORTCUTS), 24)
        self.assertEqual(defaults["hotkey_record"], "F2")
        self.assertEqual(defaults["editor_record"], "F2")
        for spec in (
            *shortcut_config.GLOBAL_SHORTCUTS,
            *shortcut_config.EDITOR_SHORTCUTS,
        ):
            self.assertIn(spec.setting, defaults)
            self.assertEqual(defaults[spec.setting], spec.default)

    def test_editor_shortcuts_allow_letters_but_reserve_navigation(self) -> None:
        modifiers, virtual_key = parse_hotkey(
            "C", allow_unmodified=True)
        self.assertEqual(modifiers, 0)
        self.assertEqual(virtual_key, ord("C"))
        with self.assertRaises(HotkeyParseError):
            parse_hotkey("W", allow_unmodified=True)
        with self.assertRaises(HotkeyParseError):
            parse_hotkey("C")

    def test_conflicts_detect_equivalent_modifier_spellings(self) -> None:
        errors = shortcut_config.shortcut_conflicts(
            (
                ("copy", "Ctrl+C"),
                ("save", "Control+C"),
                ("pin", "F3"),
            ),
        )
        self.assertIn("copy", errors)
        self.assertIn("save", errors)
        self.assertNotIn("pin", errors)

    def test_empty_bindings_are_disabled_without_conflicts(self) -> None:
        errors = shortcut_config.shortcut_conflicts(
            (("copy", ""), ("save", ""), ("pin", "F3")),
        )
        self.assertEqual(errors, {})


class ShortcutControllerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        settings.init(str(Path(self.temp.name) / "settings.json"))
        with patch(
            "anhutoolbox.screenshot.controller.ScreenshotHotkeys",
            return_value=None,
        ):
            self.controller = ScreenshotController(self.temp.name)
        self.addCleanup(self.controller.shutdown)

    def test_new_global_actions_dispatch_to_capture_intents(self) -> None:
        with patch.object(
            self.controller,
            "capture_interactive",
        ) as capture:
            self.controller.handle_hotkey("copy")
            self.controller.handle_hotkey("quick_save")
            self.controller.handle_hotkey("ocr_copy")
        self.assertEqual(
            [call.args[0] for call in capture.call_args_list],
            [
                CaptureIntent.COPY,
                CaptureIntent.SAVE,
                CaptureIntent.OCR_COPY,
            ],
        )

    def test_save_window_uses_the_target_rectangle(self) -> None:
        settings.set("screenshot.detect_mode", "windows")
        with patch(
            "anhutoolbox.screenshot.controller.WindowsWindowSnapProvider",
        ) as provider_type, patch(
            "anhutoolbox.screenshot.controller.capture_virtual_desktop",
        ) as capture_desktop, patch.object(
            self.controller,
            "_save_image",
            return_value=Path(self.temp.name) / "window.png",
        ) as save_image_mock, patch.object(
            self.controller,
            "_notify_image",
        ), patch.object(
            self.controller,
            "_suspend_capture_windows",
        ), patch.object(
            self.controller,
            "_restore_capture_windows",
        ):
            pixel_image = QImage(640, 480, QImage.Format.Format_ARGB32)
            pixel_image.fill(0xFF224466)
            rect = QRect(0, 0, 640, 480)
            capture_desktop.return_value = DesktopFrame(
                pixel_image,
                rect,
                (MonitorSpec("virtual", rect, rect, 1.0),),
            )
            provider_type.return_value.target_at.return_value = SnapTarget(
                1, "示例", QRect(10, 20, 300, 160))
            self.assertTrue(self.controller.save_window_under_cursor())
            save_image_mock.assert_called_once()
            self.assertEqual(
                provider_type.return_value.target_at.call_args.kwargs[
                    "detect_mode"
                ],
                "windows",
            )
        self.assertEqual(save_image_mock.call_args.args[0].size().width(), 300)

    def test_save_window_translates_global_rect_to_frame_local(self) -> None:
        with patch(
            "anhutoolbox.screenshot.controller.WindowsWindowSnapProvider",
        ) as provider_type, patch(
            "anhutoolbox.screenshot.controller.capture_virtual_desktop",
        ) as capture_desktop, patch.object(
            self.controller,
            "_save_image",
            return_value=Path(self.temp.name) / "window.png",
        ), patch.object(
            self.controller,
            "_notify_image",
        ), patch.object(
            self.controller,
            "_suspend_capture_windows",
        ), patch.object(
            self.controller,
            "_restore_capture_windows",
        ), patch.object(
            DesktopFrame,
            "capture_native_selection",
            return_value=(
                QImage(300, 160, QImage.Format.Format_ARGB32),
                1.0,
                1.0,
            ),
        ) as native_capture:
            image = QImage(640, 480, QImage.Format.Format_ARGB32)
            image.fill(0xFF224466)
            geometry = QRect(100, 50, 640, 480)
            capture_desktop.return_value = DesktopFrame(
                image,
                geometry,
                (MonitorSpec("virtual", geometry, geometry, 1.0),),
            )
            provider_type.return_value.target_at.return_value = SnapTarget(
                1,
                "示例",
                QRect(110, 70, 300, 160),
            )
            self.assertTrue(self.controller.save_window_under_cursor())
        native_capture.assert_called_once_with(
            QRect(10, 20, 300, 160)
        )

    def test_global_hotkey_guard_runs_before_controller_dispatch(self) -> None:
        with patch.object(
            self.controller,
            "handle_hotkey",
        ) as dispatch, patch(
            "anhutoolbox.screenshot.controller.should_yield_hotkey",
            return_value=True,
        ):
            self.controller._on_global_hotkey("capture")
            dispatch.assert_not_called()
        with patch.object(
            self.controller,
            "handle_hotkey",
        ) as dispatch, patch(
            "anhutoolbox.screenshot.controller.should_yield_hotkey",
            return_value=False,
        ):
            self.controller._on_global_hotkey("capture")
            dispatch.assert_called_once_with("capture")

    def test_foreground_guard_releases_and_restores_global_hotkeys(self) -> None:
        hotkeys = MagicMock()
        hotkeys.sync.return_value = {}
        self.controller._hotkeys = hotkeys
        with patch.object(
            self.controller,
            "_configure_hotkey_guard_watch",
        ), patch(
            "anhutoolbox.screenshot.controller.should_yield_hotkey",
            return_value=True,
        ):
            self.controller._refresh_hotkey_guard()
            hotkeys.sync.assert_called_once_with([])
        with patch.object(
            self.controller,
            "_configure_hotkey_guard_watch",
        ), patch(
            "anhutoolbox.screenshot.controller.should_yield_hotkey",
            return_value=False,
        ):
            self.controller._refresh_hotkey_guard()
            bindings = hotkeys.sync.call_args.args[0]
            self.assertEqual(len(bindings), 11)
            self.assertTrue(all(hasattr(item, "action") for item in bindings))

    def test_copy_can_also_save_when_enabled(self) -> None:
        settings.set("screenshot.save_on_copy", True)
        image = QImage(40, 30, QImage.Format.Format_ARGB32)
        image.fill(0xFF112233)
        result = CaptureResult(
            image,
            CaptureIntent.COPY,
            QRect(0, 0, 40, 30),
        )
        with patch(
            "anhutoolbox.screenshot.controller.copy_image",
        ) as copy_mock, patch.object(
            self.controller,
            "_save_image",
            return_value=Path(self.temp.name) / "saved.png",
        ) as save_mock, patch.object(
            self.controller,
            "_notify_image",
        ):
            self.controller._on_capture_completed(result)
        copy_mock.assert_called_once()
        save_mock.assert_called_once()


class HotkeyGuardTests(unittest.TestCase):
    def test_blocked_apps_accept_paths_and_case_insensitive_names(self) -> None:
        self.assertEqual(
            normalize_blocked_apps(
                "C:\\Games\\Game.exe; obs64.exe, GAME.EXE\nnotes.txt"
            ),
            ("game.exe", "obs64.exe", "notes.txt"),
        )

    def test_fullscreen_and_blocked_foreground_yield_hotkey(self) -> None:
        self.assertTrue(
            should_yield_hotkey(
                "",
                True,
                foreground_provider=lambda: ForegroundApplication(
                    "chrome.exe", True
                ),
            )
        )
        self.assertTrue(
            should_yield_hotkey(
                "obs64.exe",
                False,
                foreground_provider=lambda: ForegroundApplication(
                    "OBS64.EXE", False
                ),
            )
        )
        self.assertFalse(
            should_yield_hotkey(
                "obs64.exe",
                True,
                foreground_provider=lambda: ForegroundApplication(
                    "notepad.exe", False
                ),
            )
        )


if __name__ == "__main__":
    unittest.main()

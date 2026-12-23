"""Regression tests for screenshot workspace UI without capturing the desktop."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, QPoint, QPointF, QRect, Qt, Signal  # noqa: E402
from PySide6.QtGui import QImage, QWheelEvent  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QComboBox,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
)

from anhutoolbox.app import settings  # noqa: E402
from anhutoolbox.screenshot.annotation import (  # noqa: E402
    Annotation,
    AnnotationTool,
)
from anhutoolbox.screenshot.dialogs import (  # noqa: E402
    ImageResultDialog,
    OCRResultDialog,
    RecordingResultDialog,
)
from anhutoolbox.screenshot.models import CaptureIntent  # noqa: E402
from anhutoolbox.screenshot.monitors import DesktopFrame  # noqa: E402
from anhutoolbox.screenshot.ocr import OcrLine, OcrResult, OcrWord  # noqa: E402
from anhutoolbox.screenshot.overlay import (  # noqa: E402
    CaptureOverlay,
    CaptureTextEdit,
)
from anhutoolbox.screenshot.page import ScreenshotPage  # noqa: E402


class _FakeController(QObject):
    status = Signal(str, bool)
    hotkey_errors = Signal(object)
    recent_image = Signal(object, str)

    def __init__(self) -> None:
        super().__init__()
        self.capture_intents = []
        self.pin_calls = 0
        self.toggle_calls = 0
        self.stop_calls = 0
        self.picker_calls = 0
        self.save_window_calls = 0
        self.reload_calls = 0
        self.image_actions = []
        self.hotkeys_suspended = False

    def capture_interactive(self, intent=None):
        self.capture_intents.append(intent)

    def pin_clipboard(self):
        self.pin_calls += 1

    def toggle_pins(self):
        self.toggle_calls += 1

    def stop_recording(self):
        self.stop_calls += 1

    def pick_color(self):
        self.picker_calls += 1

    def save_window_under_cursor(self):
        self.save_window_calls += 1

    def reload_hotkeys(self):
        self.reload_calls += 1
        return {}

    def copy_image(self, image):
        self.image_actions.append(("copy", image))

    def save_recent_image(self, image):
        self.image_actions.append(("save", image))

    def show_pin_image(self, image):
        self.image_actions.append(("pin", image))

    def start_ocr(self, image):
        self.image_actions.append(("ocr", image))


class ScreenshotPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        settings.init(str(Path(self.temp.name) / "settings.json"))
        self.controller = _FakeController()

    def test_actions_and_settings_are_persisted(self) -> None:
        page = ScreenshotPage(
            self.temp.name,
            controller=self.controller,
        )
        self.addCleanup(page.close)
        page._action_buttons["capture"].click()
        page._action_buttons["copy"].click()
        page._action_buttons["clipboard_pin"].click()
        page._toggle_pins_button.click()
        page._stop_record_button.click()
        page._action_buttons["picker"].click()
        page._action_buttons["ocr_copy"].click()
        page._action_buttons["save_window"].click()
        self.assertEqual(
            self.controller.capture_intents,
            [None, CaptureIntent.COPY, CaptureIntent.OCR_COPY],
        )
        self.assertEqual(self.controller.pin_calls, 1)
        self.assertEqual(self.controller.toggle_calls, 1)
        self.assertEqual(self.controller.stop_calls, 1)
        self.assertEqual(self.controller.picker_calls, 1)
        self.assertEqual(self.controller.save_window_calls, 1)

        page._fields["image_format"].setCurrentText("WEBP")
        page._fields["image_quality"].setValue(81)
        page._fields["auto_copy"].setChecked(False)
        self.assertTrue(
            page._fields["auto_copy_on_double_click"].isChecked())
        page._fields["auto_copy_on_double_click"].setChecked(False)
        self.assertTrue(page._fields["rotate_selection"].isChecked())
        page._fields["rotate_selection"].setChecked(False)
        self.assertFalse(
            page._fields["open_capture_on_launch"].isChecked())
        page._fields["open_capture_on_launch"].setChecked(True)
        self.assertTrue(page._fields["ocr_enabled"].isChecked())
        page._fields["ocr_enabled"].setChecked(False)
        self.assertFalse(page._action_buttons["ocr"].isEnabled())
        self.assertFalse(page._action_buttons["ocr_copy"].isEnabled())
        self.assertFalse(
            page._fields["ocr_preserve_table"].isEnabled())
        page.set_recent_image(QImage(8, 8, QImage.Format.Format_ARGB32))
        self.assertFalse(page._recent_actions["ocr"].isEnabled())
        self.assertTrue(page._fields["record_border"].isChecked())
        page._fields["record_border"].setChecked(False)
        self.assertTrue(
            page._fields["record_click_ripple"].isChecked())
        page._fields["record_click_ripple"].setChecked(False)
        page._fields["filename_template"].setText("shot_{date}_{time}")
        page._fields["save_on_copy"].setChecked(True)
        page._fields["yield_hotkey_fullscreen"].setChecked(True)
        page._fields["block_apps"].setText("obs64.exe, game.exe")
        self.assertFalse(page._fields["app_title_mode"].isEnabled())
        page._fields["app_name_prefix"].setChecked(True)
        self.assertTrue(page._fields["app_title_mode"].isEnabled())
        page._fields["hide_toolbox_on_capture"].setChecked(False)
        title_index = page._fields["app_title_mode"].findData("window")
        self.assertGreaterEqual(title_index, 0)
        page._fields["app_title_mode"].setCurrentIndex(title_index)
        page._fields["text_bold"].setChecked(False)
        page._fields["text_italic"].setChecked(True)
        page._fields["text_shadow"].setChecked(False)
        page._fields["text_outline"].setChecked(True)
        page._fields["picker_live"].setChecked(True)
        detect_index = page._fields["detect_mode"].findData("windows")
        self.assertGreaterEqual(detect_index, 0)
        page._fields["detect_mode"].setCurrentIndex(detect_index)
        exit_index = page._fields["exit_ask_mode"].findData("right")
        self.assertGreaterEqual(exit_index, 0)
        exit_combo = page._fields["exit_ask_mode"]
        self.assertEqual(
            [
                exit_combo.itemData(index)
                for index in range(exit_combo.count())
            ],
            ["never", "right"],
        )
        page._fields["exit_ask_mode"].setCurrentIndex(exit_index)
        page._fields["uniform_arrow"].setChecked(True)
        page._fields["pin_text_enabled"].setChecked(False)
        audio_index = page._fields["record_audio"].findData(
            "system+microphone"
        )
        self.assertGreaterEqual(audio_index, 0)
        page._fields["record_audio"].setCurrentIndex(audio_index)
        quality_index = page._fields["record_quality"].findData("custom")
        self.assertGreaterEqual(quality_index, 0)
        page._fields["record_quality"].setCurrentIndex(quality_index)
        page._fields["record_bitrate_kbps"].setValue(12_500)
        page._fields["record_follow_save_dir"].setChecked(False)
        custom_record_dir = str(Path(self.temp.name) / "recordings")
        page._fields["record_dir"].setText(custom_record_dir)
        page._fields["hotkey_capture"].setText("Ctrl+Alt+F1")
        page._fields["editor_color"].setText("C")
        page._fields["editor_spotlight"].setText("")
        self.assertTrue(page.save_settings())
        self.assertEqual(settings.get("screenshot.image_format"), "WEBP")
        self.assertEqual(settings.get("screenshot.image_quality"), 81)
        self.assertFalse(settings.get("screenshot.auto_copy"))
        self.assertFalse(
            settings.get("screenshot.auto_copy_on_double_click"))
        self.assertFalse(settings.get("screenshot.rotate_selection"))
        self.assertTrue(
            settings.get("screenshot.open_capture_on_launch"))
        self.assertFalse(settings.get("screenshot.ocr_enabled"))
        self.assertFalse(settings.get("screenshot.record_border"))
        self.assertFalse(
            settings.get("screenshot.record_click_ripple"))
        self.assertEqual(
            settings.get("screenshot.filename_template"),
            "shot_{date}_{time}",
        )
        self.assertTrue(settings.get("screenshot.save_on_copy"))
        self.assertTrue(
            settings.get("screenshot.yield_hotkey_fullscreen"))
        self.assertEqual(
            settings.get("screenshot.block_apps"),
            "obs64.exe, game.exe",
        )
        self.assertEqual(
            settings.get("screenshot.record_audio"),
            "system+microphone",
        )
        self.assertTrue(settings.get("screenshot.app_name_prefix"))
        self.assertFalse(settings.get("screenshot.hide_toolbox_on_capture"))
        self.assertEqual(settings.get("screenshot.app_title_mode"), "window")
        self.assertFalse(settings.get("screenshot.text_bold"))
        self.assertTrue(settings.get("screenshot.text_italic"))
        self.assertFalse(settings.get("screenshot.text_shadow"))
        self.assertTrue(settings.get("screenshot.text_outline"))
        self.assertTrue(settings.get("screenshot.picker_live"))
        self.assertEqual(settings.get("screenshot.detect_mode"), "windows")
        self.assertEqual(settings.get("screenshot.exit_ask_mode"), "right")
        self.assertTrue(settings.get("screenshot.uniform_arrow"))
        self.assertFalse(settings.get("screenshot.pin_text_enabled"))
        self.assertEqual(settings.get("screenshot.record_quality"), "custom")
        self.assertEqual(
            settings.get("screenshot.record_bitrate_kbps"),
            12_500,
        )
        self.assertFalse(
            settings.get("screenshot.record_follow_save_dir"))
        self.assertEqual(
            settings.get("screenshot.record_dir"),
            custom_record_dir,
        )
        self.assertEqual(
            settings.get("screenshot.hotkey_capture"), "Ctrl+Alt+F1")
        self.assertEqual(
            settings.get("screenshot.editor_color"), "C")
        self.assertEqual(
            settings.get("screenshot.editor_spotlight"), "")
        self.assertEqual(self.controller.reload_calls, 1)
        self.assertTrue(Path(settings.SETTINGS_FILE).is_file())
        self.assertTrue(page.cleanup())

    def test_settings_live_in_tabs_inside_a_dialog(self) -> None:
        page = ScreenshotPage(
            self.temp.name,
            controller=self.controller,
        )
        self.addCleanup(page.close)
        dialog = page._settings_dialog
        tabs = page._settings_tabs
        self.assertIsNotNone(dialog)
        self.assertIsNotNone(tabs)
        self.assertTrue(dialog.isModal())
        self.assertFalse(dialog.isVisible())
        self.assertEqual(
            [tabs.tabText(index) for index in range(tabs.count())],
            ["截图与保存", "贴图与 OCR", "录制", "快捷键设置"],
        )
        self.assertFalse(hasattr(page, "_shortcut_dialog"))
        self.assertFalse(hasattr(page, "_shortcut_button"))
        shortcut_scroll = page._settings_scrolls["shortcuts"]
        self.assertIs(page._shortcut_global_card.parentWidget(),
                      shortcut_scroll.widget())
        self.assertIs(page._shortcut_editor_card.parentWidget(),
                      shortcut_scroll.widget())

        page._settings_button.click()
        self.assertTrue(dialog.isVisible())
        self.assertEqual(page._settings_button.text(), "设置…")

        button_texts = [
            button.text() for button in dialog.findChildren(QPushButton)
        ]
        self.assertIn("完成", button_texts)
        self.assertIn("恢复当前页默认", button_texts)
        self.assertNotIn("保存设置", button_texts)
        self.assertNotIn("恢复默认", button_texts)

        self.assertTrue(page.focus_settings_section("editor"))
        self.assertTrue(dialog.isVisible())
        self.assertIs(tabs.currentWidget(), shortcut_scroll)
        self.assertGreater(
            shortcut_scroll.verticalScrollBar().value(),
            0,
        )

    def test_inline_shortcut_settings_auto_save_without_focus(self) -> None:
        page = ScreenshotPage(
            self.temp.name,
            controller=self.controller,
        )
        self.addCleanup(page.close)
        page.show()
        page.activateWindow()
        self.app.processEvents()

        self.assertTrue(page.focus_settings_section("editor"))
        self.app.processEvents()
        self.assertTrue(page._settings_dialog.isVisible())
        self.assertIs(
            page._settings_tabs.currentWidget(),
            page._settings_scrolls["shortcuts"],
        )
        inputs = [
            field
            for field in page._fields.values()
            if isinstance(field, (QLineEdit, QComboBox, QSpinBox))
        ]
        self.assertFalse(any(field.hasFocus() for field in inputs))
        self.assertIsNone(page._settings_wheel_active_control)

        page._fields["editor_color"].setText("E")
        self.assertTrue(page._settings_save_timer.isActive())
        page._settings_save_timer.timeout.emit()
        self.assertEqual(settings.get("screenshot.editor_color"), "E")
        self.assertEqual(self.controller.reload_calls, 1)
        self.assertTrue(page._settings_status_label.isHidden())

    def test_inline_shortcut_validation_and_restore_current_page(self) -> None:
        page = ScreenshotPage(
            self.temp.name,
            controller=self.controller,
        )
        self.addCleanup(page.close)
        self.assertTrue(page.focus_settings_section("editor"))
        page._fields["hotkey_capture"].setText("F5")
        page._fields["editor_copy"].setText("X")
        page._fields["editor_undo"].setText("Ctrl+Shift+Z")
        page._settings_save_timer.timeout.emit()
        self.assertEqual(settings.get("screenshot.hotkey_capture"), "F5")
        self.assertEqual(settings.get("screenshot.editor_copy"), "X")
        self.assertEqual(
            settings.get("screenshot.editor_undo"),
            "Ctrl+Shift+Z",
        )

        page._fields["editor_copy"].setText("W")
        page._settings_save_timer.timeout.emit()
        self.assertEqual(settings.get("screenshot.editor_copy"), "X")
        self.assertIn("W、A、S、D", page._settings_status_label.text())
        self.assertFalse(page._settings_status_label.isHidden())

        page._fields["editor_copy"].setText("Ctrl+C")
        page._restore_settings_tab_button.click()
        self.assertEqual(settings.get("screenshot.editor_copy"), "Ctrl+C")
        self.assertEqual(
            settings.get("screenshot.editor_undo"),
            "Ctrl+Z",
        )
        self.assertEqual(settings.get("screenshot.hotkey_capture"), "F1")
        self.assertEqual(self.controller.reload_calls, 2)

    def test_settings_dialog_opens_without_selecting_an_input(self) -> None:
        page = ScreenshotPage(
            self.temp.name,
            controller=self.controller,
        )
        self.addCleanup(page.close)
        page.show()
        page.activateWindow()
        self.app.processEvents()

        page.open_settings_dialog()
        self.app.processEvents()
        inputs = [
            field
            for field in page._fields.values()
            if isinstance(field, (QLineEdit, QComboBox, QSpinBox))
        ]
        self.assertFalse(any(field.hasFocus() for field in inputs))
        self.assertIsNone(page._settings_wheel_active_control)

        spin = page._fields["default_width"]
        spin.setFocus(Qt.FocusReason.OtherFocusReason)
        self.app.processEvents()
        page._settings_dialog.accept()
        self.app.processEvents()

        page.open_settings_dialog()
        self.app.processEvents()
        self.assertFalse(spin.hasFocus())
        self.assertFalse(any(field.hasFocus() for field in inputs))

    def test_settings_wheel_requires_left_click_on_input(self) -> None:
        page = ScreenshotPage(
            self.temp.name,
            controller=self.controller,
        )
        self.addCleanup(page.close)
        page.resize(1000, 760)
        page.show()
        page.activateWindow()
        self.app.processEvents()
        page.open_settings_dialog()
        self.app.processEvents()

        scroll = page._settings_scrolls["capture"]
        scrollbar = scroll.verticalScrollBar()
        self.assertGreater(scrollbar.maximum(), scrollbar.minimum())
        spin = page._fields["default_width"]
        spin_editor = spin.lineEdit()

        def wheel(delta: int) -> QWheelEvent:
            position = QPointF(5, 5)
            return QWheelEvent(
                position,
                position,
                QPoint(),
                QPoint(0, delta),
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
                Qt.ScrollPhase.NoScrollPhase,
                False,
            )

        initial_value = spin.value()
        scrollbar.setValue(scrollbar.maximum())
        QApplication.sendEvent(spin_editor, wheel(120))
        self.app.processEvents()
        self.assertEqual(spin.value(), initial_value)
        self.assertLess(scrollbar.value(), scrollbar.maximum())
        self.assertFalse(page._settings_save_timer.isActive())

        page._settings_dialog.setFocus(Qt.FocusReason.OtherFocusReason)
        spin.setFocus(Qt.FocusReason.TabFocusReason)
        self.app.processEvents()
        self.assertTrue(spin.hasFocus())
        self.assertIsNone(page._settings_wheel_active_control)
        scrollbar.setValue(scrollbar.maximum())
        QApplication.sendEvent(spin_editor, wheel(120))
        self.app.processEvents()
        self.assertEqual(spin.value(), initial_value)
        self.assertLess(scrollbar.value(), scrollbar.maximum())
        self.assertFalse(page._settings_save_timer.isActive())

        scrollbar.setValue(scrollbar.minimum())
        self.app.processEvents()
        QTest.mouseClick(
            spin_editor,
            Qt.MouseButton.LeftButton,
            pos=QPoint(5, 5),
        )
        self.app.processEvents()
        self.assertIs(page._settings_wheel_active_control, spin)
        QApplication.sendEvent(spin_editor, wheel(120))
        self.app.processEvents()
        self.assertEqual(spin.value(), initial_value + 1)
        self.assertTrue(page._settings_save_timer.isActive())

        checkbox = page._fields["auto_copy"]
        QTest.mouseClick(
            checkbox,
            Qt.MouseButton.LeftButton,
            pos=QPoint(8, checkbox.height() // 2),
        )
        self.app.processEvents()
        self.assertIsNone(page._settings_wheel_active_control)
        page._settings_save_timer.stop()
        spin.setFocus(Qt.FocusReason.TabFocusReason)
        self.app.processEvents()
        scrollbar.setValue(scrollbar.maximum())
        QApplication.sendEvent(spin_editor, wheel(120))
        self.app.processEvents()
        self.assertEqual(spin.value(), initial_value + 1)
        self.assertLess(scrollbar.value(), scrollbar.maximum())

        combo = page._fields["image_format"]
        combo.setCurrentIndex(0)
        page._settings_wheel_active_control = None
        combo.setFocus(Qt.FocusReason.OtherFocusReason)
        self.app.processEvents()
        scrollbar.setValue(scrollbar.minimum())
        QApplication.sendEvent(combo, wheel(-120))
        self.app.processEvents()
        self.assertEqual(combo.currentIndex(), 0)
        self.assertGreater(scrollbar.value(), scrollbar.minimum())
        self.assertFalse(page._settings_save_timer.isActive())

        scrollbar.setValue(scrollbar.minimum())
        self.app.processEvents()
        QTest.mouseClick(
            combo,
            Qt.MouseButton.LeftButton,
            pos=QPoint(combo.width() // 2, combo.height() // 2),
        )
        self.app.processEvents()
        combo.hidePopup()
        self.app.processEvents()
        combo.setFocus(Qt.FocusReason.MouseFocusReason)
        self.app.processEvents()
        self.assertIs(page._settings_wheel_active_control, combo)
        self.assertTrue(combo.hasFocus())
        QApplication.sendEvent(combo, wheel(-120))
        self.app.processEvents()
        self.assertEqual(combo.currentIndex(), 1)
        self.assertTrue(page._settings_save_timer.isActive())

    def test_setting_changes_auto_save_after_debounce(self) -> None:
        page = ScreenshotPage(
            self.temp.name,
            controller=self.controller,
        )
        self.addCleanup(page.close)
        page._fields["auto_copy"].setChecked(False)
        self.assertTrue(page._settings_save_timer.isActive())
        self.assertTrue(settings.get("screenshot.auto_copy"))
        self.assertEqual(self.controller.reload_calls, 0)

        page._settings_save_timer.timeout.emit()
        self.assertFalse(page._settings_save_timer.isActive())
        self.assertFalse(settings.get("screenshot.auto_copy"))
        self.assertEqual(self.controller.reload_calls, 1)
        self.assertEqual(page._settings_status_label.text(), "")
        self.assertTrue(page._settings_status_label.isHidden())

    def test_invalid_hotkey_prevents_auto_save(self) -> None:
        page = ScreenshotPage(
            self.temp.name,
            controller=self.controller,
        )
        self.addCleanup(page.close)
        page._fields["auto_copy"].setChecked(False)
        page._fields["hotkey_capture"].setText("Ctrl+NotAKey")
        page._settings_save_timer.timeout.emit()
        self.assertTrue(settings.get("screenshot.auto_copy"))
        self.assertFalse(settings.get("screenshot.hotkey_capture") == "Ctrl+NotAKey")
        self.assertEqual(self.controller.reload_calls, 0)
        self.assertIn("无效", page._settings_status_label.text())
        self.assertFalse(page._settings_status_label.isHidden())

    def test_automatic_save_error_does_not_steal_focus(self) -> None:
        page = ScreenshotPage(
            self.temp.name,
            controller=self.controller,
        )
        self.addCleanup(page.close)
        page.resize(1000, 760)
        page.show()
        page.activateWindow()
        self.app.processEvents()
        page.open_settings_dialog()
        self.app.processEvents()
        page._settings_dialog.setFocus(Qt.FocusReason.OtherFocusReason)
        page._fields["hotkey_capture"].setText("Ctrl+NotAKey")
        spin = page._fields["default_width"]
        spin.setFocus(Qt.FocusReason.TabFocusReason)
        self.app.processEvents()
        self.assertTrue(spin.hasFocus())
        self.assertFalse(page.save_settings(automatic=True))
        self.app.processEvents()
        self.assertTrue(spin.hasFocus())
        self.assertIn("无效", page._settings_status_label.text())

    def test_auto_save_keeps_hotkey_registration_errors_visible(self) -> None:
        errors = {"capture": "该快捷键已被其他程序占用"}

        def reload_with_error():
            self.controller.reload_calls += 1
            return errors

        self.controller.reload_hotkeys = reload_with_error
        page = ScreenshotPage(
            self.temp.name,
            controller=self.controller,
        )
        self.addCleanup(page.close)
        page._fields["auto_copy"].setChecked(False)
        page._settings_save_timer.timeout.emit()
        self.assertFalse(settings.get("screenshot.auto_copy"))
        self.assertIn(
            "部分快捷键注册失败",
            page._settings_status_label.text(),
        )
        self.assertIn(
            "该快捷键已被其他程序占用",
            page._settings_status_label.text(),
        )
        self.assertFalse(page._settings_status_label.isHidden())

    def test_focus_settings_section_switches_tab_and_opens_dialog(self) -> None:
        page = ScreenshotPage(
            self.temp.name,
            controller=self.controller,
        )
        self.addCleanup(page.close)
        self.assertTrue(page.focus_settings_section("record"))
        self.assertTrue(page._settings_dialog.isVisible())
        self.assertEqual(
            page._settings_tabs.currentWidget(),
            page._settings_scrolls["record"],
        )
        self.assertTrue(page.focus_settings_section("editor"))
        self.assertTrue(page._settings_dialog.isVisible())
        self.assertEqual(
            page._settings_tabs.currentWidget(),
            page._settings_scrolls["shortcuts"],
        )
        self.assertGreater(
            page._settings_scrolls["shortcuts"]
            .verticalScrollBar().value(),
            0,
        )
        self.assertFalse(page.focus_settings_section("missing"))

    def test_restore_current_tab_keeps_other_tabs(self) -> None:
        page = ScreenshotPage(
            self.temp.name,
            controller=self.controller,
        )
        self.addCleanup(page.close)
        page._fields["image_quality"].setValue(73)
        page._fields["record_fps"].setValue(12)
        page._settings_save_timer.timeout.emit()
        page._settings_tabs.setCurrentWidget(
            page._settings_scrolls["record"])
        page._settings_status_label.setText("")

        page._restore_current_settings_tab()
        self.assertEqual(settings.get("screenshot.record_fps"), 30)
        self.assertEqual(settings.get("screenshot.image_quality"), 73)
        self.assertEqual(self.controller.reload_calls, 2)
        self.assertEqual(page._settings_status_label.text(), "")
        self.assertTrue(page._settings_status_label.isHidden())

    def test_recording_controls_follow_format_quality_and_directory(self) -> None:
        page = ScreenshotPage(
            self.temp.name,
            controller=self.controller,
        )
        self.addCleanup(page.close)
        fields = page._fields
        self.assertFalse(fields["record_bitrate_kbps"].isEnabled())
        self.assertFalse(fields["record_dir"].isEnabled())
        self.assertFalse(page._browse_record_dir_button.isEnabled())

        quality = fields["record_quality"]
        quality.setCurrentIndex(quality.findData("custom"))
        self.assertTrue(fields["record_bitrate_kbps"].isEnabled())

        record_format = fields["record_format"]
        record_format.setCurrentIndex(record_format.findData("GIF"))
        self.assertFalse(fields["record_bitrate_kbps"].isEnabled())
        record_format.setCurrentIndex(record_format.findData("MP4"))
        self.assertTrue(fields["record_bitrate_kbps"].isEnabled())

        fields["record_follow_save_dir"].setChecked(False)
        self.assertTrue(fields["record_dir"].isEnabled())
        self.assertTrue(page._browse_record_dir_button.isEnabled())
        fields["record_follow_save_dir"].setChecked(True)
        self.assertFalse(fields["record_dir"].isEnabled())
        self.assertFalse(page._browse_record_dir_button.isEnabled())

    def test_open_directory_failure_is_reported(self) -> None:
        page = ScreenshotPage(
            self.temp.name,
            controller=self.controller,
        )
        self.addCleanup(page.close)
        with patch(
            "anhutoolbox.screenshot.page.QDesktopServices.openUrl",
            return_value=False,
        ):
            page._open_screenshot_directory()
        self.assertIn("无法打开截图目录", page._status_label.text())
        self.assertEqual(page._status_badge.text(), "错误")

    def test_recent_image_exposes_follow_up_actions(self) -> None:
        page = ScreenshotPage(
            self.temp.name,
            controller=self.controller,
        )
        self.addCleanup(page.close)
        image = QImage(320, 180, QImage.Format.Format_ARGB32)
        image.fill(0xFF0078D4)
        self.controller.recent_image.emit(image, "C:/temp/截图.png")
        self.assertFalse(page._recent_preview.pixmap().isNull())
        self.assertIn("320 × 180", page._recent_label.text())
        self.assertIn("截图.png", page._recent_label.text())
        for key in ("copy", "save", "pin", "ocr"):
            page._recent_actions[key].click()
        self.assertEqual(
            [name for name, _image in self.controller.image_actions],
            ["copy", "save", "pin", "ocr"],
        )

    def test_invalid_hotkey_aborts_save(self) -> None:
        page = ScreenshotPage(
            self.temp.name,
            controller=self.controller,
        )
        self.addCleanup(page.close)
        original = settings.get("screenshot.image_quality")
        page._fields["image_quality"].setValue(73)
        page._fields["hotkey_capture"].setText("Ctrl+NotAKey")
        self.assertFalse(page.save_settings())
        self.assertEqual(
            settings.get("screenshot.image_quality"), original)
        self.assertIn("无效", page._status_label.text())
        self.assertEqual(self.controller.reload_calls, 0)

    def test_duplicate_or_reserved_editor_hotkey_aborts_save(self) -> None:
        page = ScreenshotPage(
            self.temp.name,
            controller=self.controller,
        )
        self.addCleanup(page.close)
        page._fields["editor_copy"].setText("Ctrl+S")
        self.assertFalse(page.save_settings())
        self.assertIn("相同快捷键", page._status_label.text())
        page._fields["editor_copy"].setText("Ctrl+C")
        page._fields["editor_color"].setText("W")
        self.assertFalse(page.save_settings())
        self.assertIn("W、A、S、D", page._status_label.text())
        self.assertEqual(self.controller.reload_calls, 0)

    def test_settings_write_failure_is_reported(self) -> None:
        page = ScreenshotPage(
            self.temp.name,
            controller=self.controller,
        )
        self.addCleanup(page.close)
        original = settings.get("screenshot.image_quality")
        page._fields["image_quality"].setValue(41)
        with patch(
            "anhutoolbox.screenshot.page.settings.save",
            return_value=False,
        ):
            self.assertFalse(page.save_settings())
        self.assertEqual(settings.get("screenshot.image_quality"), original)
        self.assertEqual(self.controller.reload_calls, 0)
        self.assertTrue(self._status_label_is_error(page))
        self.assertIn("失败", page._status_label.text())

    def test_hotkey_errors_use_chinese_action_names(self) -> None:
        page = ScreenshotPage(
            self.temp.name,
            controller=self.controller,
        )
        self.addCleanup(page.close)
        page.set_hotkey_errors({"capture": "已被占用"})
        self.assertIn("截图：已被占用", page._status_label.text())
        self.assertNotIn("capture:", page._status_label.text())

    def test_initial_hotkey_failure_is_shown_after_connecting(self) -> None:
        self.controller.hotkey_errors_state = {"capture": "已被其他程序占用"}
        page = ScreenshotPage(
            self.temp.name,
            controller=self.controller,
        )
        self.addCleanup(page.close)
        self.assertIn("截图：已被其他程序占用", page._status_label.text())

    def test_suspended_hotkeys_are_not_reported_as_registered(self) -> None:
        self.controller.hotkeys_suspended = True
        page = ScreenshotPage(
            self.temp.name,
            controller=self.controller,
        )
        self.addCleanup(page.close)
        page.set_hotkey_errors({})
        self.assertIn("已暂停", page._status_label.text())
        self.assertNotIn("已注册", page._status_label.text())

    def test_picker_format_presents_friendly_labels_with_stable_values(
        self,
    ) -> None:
        page = ScreenshotPage(
            self.temp.name,
            controller=self.controller,
        )
        self.addCleanup(page.close)
        field = page._fields["picker_format"]
        self.assertEqual(field.itemText(0), "HEX")
        self.assertEqual(field.itemData(0), "hex")
        self.assertEqual(field.itemText(1), "RGB")
        self.assertEqual(field.itemData(1), "rgb")

    def test_recording_format_hint_describes_selected_container(self) -> None:
        page = ScreenshotPage(
            self.temp.name,
            controller=self.controller,
        )
        self.addCleanup(page.close)
        record_format = page._fields["record_format"]
        record_format.setCurrentText("WMV")
        self.assertIn("WMV/ASF", page._record_hint.text())
        record_format.setCurrentText("GIF")
        self.assertIn("动态 GIF", page._record_hint.text())
        self.assertFalse(page._fields["record_audio"].isEnabled())

    def test_ocr_dialog_exposes_table_only_when_requested(self) -> None:
        word_name = OcrWord("名称", QRect())
        word_value = OcrWord("值", QRect())
        result = OcrResult(
            text="名称\t值",
            lines=(OcrLine(
                "名称\t值", QRect(), (word_name, word_value)),),
            table_markdown="| 名称 | 值 |\n| --- | --- |",
            table_tsv="名称\t值",
            language="zh-CN",
        )
        with_table = OCRResultDialog(result, show_table=True)
        without_table = OCRResultDialog(result, show_table=False)
        self.addCleanup(with_table.close)
        self.addCleanup(without_table.close)
        self.assertEqual(with_table._tabs.count(), 2)
        self.assertEqual(without_table._tabs.count(), 1)

    def test_image_and_recording_dialogs_instantiate(self) -> None:
        image = QImage(240, 800, QImage.Format.Format_ARGB32)
        image.fill(0xFF0078D4)
        image_dialog = ImageResultDialog(image)
        recording_dialog = RecordingResultDialog(
            str(Path(self.temp.name) / "录制.mp4"), 3200)
        self.addCleanup(image_dialog.close)
        self.addCleanup(recording_dialog.close)
        image_dialog.resize(640, 480)
        self.app.processEvents()
        self.assertFalse(image_dialog._preview.pixmap().isNull())
        self.assertTrue(any(
            "3.2" in label.text()
            for label in recording_dialog.findChildren(QLabel)
        ))

    def test_tsv_export_adds_missing_suffix(self) -> None:
        result = OcrResult(
            text="名称\t值",
            lines=(),
            table_markdown="| 名称 | 值 |\n| --- | --- |",
            table_tsv="名称\t值",
            language="zh-CN",
        )
        dialog = OCRResultDialog(result)
        self.addCleanup(dialog.close)
        destination = Path(self.temp.name) / "表格"
        with patch(
            "anhutoolbox.screenshot.dialogs.QFileDialog.getSaveFileName",
            return_value=(str(destination), "TSV 表格 (*.tsv)"),
        ):
            dialog.save_table_tsv()
        exported = destination.with_suffix(".tsv")
        self.assertEqual(exported.read_text(encoding="utf-8-sig"), "名称\t值")
        self.assertIn(str(exported), dialog._status.text())

    def test_shortcut_fields_capture_pressed_key_combinations(self) -> None:
        page = ScreenshotPage(
            self.temp.name,
            controller=self.controller,
        )
        self.addCleanup(page.close)
        record = page._fields["hotkey_record"]
        editor_copy = page._fields["editor_copy"]
        self.assertTrue(record.isReadOnly())
        self.assertTrue(editor_copy.isReadOnly())

        record.setText("")
        QTest.keyClick(record, Qt.Key.Key_Control)
        QTest.keyClick(record, Qt.Key.Key_Shift)
        QTest.keyClick(
            record,
            Qt.Key.Key_R,
            Qt.KeyboardModifier.ControlModifier
            | Qt.KeyboardModifier.ShiftModifier,
        )
        self.assertEqual(record.text(), "Ctrl+Shift+R")
        page._settings_save_timer.timeout.emit()
        self.assertEqual(
            settings.get("screenshot.hotkey_record"), "Ctrl+Shift+R")

        record.clear()
        QTest.keyClick(record, Qt.Key.Key_F2)
        self.assertEqual(record.text(), "F2")
        page._settings_save_timer.timeout.emit()
        self.assertEqual(settings.get("screenshot.hotkey_record"), "F2")

        editor_copy.setText("")
        QTest.keyClick(editor_copy, Qt.Key.Key_X)
        self.assertEqual(editor_copy.text(), "X")

        rejected = []
        record.capture_rejected.connect(rejected.append)
        record.setText("F2")
        QTest.keyClick(record, Qt.Key.Key_R)
        self.assertEqual(record.text(), "F2")
        self.assertTrue(rejected)
        self.assertIn("无效", rejected[0])

        QTest.keyClick(record, Qt.Key.Key_Backspace)
        self.assertEqual(record.text(), "")
        page._settings_save_timer.timeout.emit()
        self.assertEqual(settings.get("screenshot.hotkey_record"), "")

    def test_record_shortcut_default_migrates_legacy_value_to_f2(self) -> None:
        path = Path(self.temp.name) / "settings.json"
        path.write_text(
            json.dumps({
                "screenshot": {
                    "hotkey_record": "Ctrl+Shift+R",
                    "editor_record": "Ctrl+Shift+R",
                },
            }),
            encoding="utf-8",
        )
        settings.init(str(path))
        self.assertEqual(settings.get("screenshot.hotkey_record"), "F2")
        self.assertEqual(settings.get("screenshot.editor_record"), "F2")
        self.assertTrue(
            settings.get("screenshot.shortcut_record_f2_migrated"))

    def test_record_shortcut_migration_keeps_later_custom_binding(self) -> None:
        path = Path(self.temp.name) / "settings.json"
        path.write_text(
            json.dumps({
                "screenshot": {
                    "hotkey_record": "Ctrl+Shift+R",
                    "editor_record": "F2",
                    "shortcut_record_f2_migrated": True,
                },
            }),
            encoding="utf-8",
        )
        settings.init(str(path))
        self.assertEqual(
            settings.get("screenshot.hotkey_record"), "Ctrl+Shift+R")

    @staticmethod
    def _status_label_is_error(page: ScreenshotPage) -> bool:
        return page._status_badge.text() == "错误"

    def test_overlay_text_editor_commits_multiline_annotation(self) -> None:
        image = QImage(800, 600, QImage.Format.Format_ARGB32)
        image.fill(0xFF111827)
        overlay = CaptureOverlay(DesktopFrame(
            image, QRect(0, 0, 800, 600), ()))
        self.addCleanup(overlay.cancel)
        overlay._selection = QRect(20, 20, 500, 300)
        active = Annotation(
            tool=AnnotationTool.TEXT,
            points=[QPointF(120, 120)],
            text="",
        )
        overlay._active_annotation = active
        overlay._open_text_editor(QPoint(120, 120))
        editor = overlay._text_editor
        self.assertIsInstance(editor, CaptureTextEdit)
        editor.setPlainText("第一行\n第二行")
        overlay._commit_text_editor()
        self.assertEqual(overlay._annotations[-1].text, "第一行\n第二行")


if __name__ == "__main__":
    unittest.main()

"""Regression tests for the unified settings center."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, Signal  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QLabel,
    QPushButton,
    QScrollArea,
)

from anhutoolbox.app import settings  # noqa: E402
from anhutoolbox.desktop_pet import config as pet_config  # noqa: E402
from anhutoolbox.desktop_pet.panels import SettingsDialog  # noqa: E402
from anhutoolbox.app.main_window import MainWindow  # noqa: E402


APP = QApplication.instance() or QApplication([])


class _NoopHotkeys(QObject):
    triggered = Signal(str)
    registration_changed = Signal(object)

    def __init__(self, _app=None, parent=None) -> None:
        super().__init__(parent)

    def sync(self, _bindings):
        return {}

    def shutdown(self) -> None:
        return None


class SettingsCenterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.settings_path = Path(self.temporary.name, "data", "settings.json")
        settings.init(str(self.settings_path))
        hotkeys = patch(
            "anhutoolbox.screenshot.controller.ScreenshotHotkeys",
            _NoopHotkeys,
        )
        hotkeys.start()
        self.addCleanup(hotkeys.stop)
        self.window = MainWindow(self.temporary.name)
        self.window._extra_tabs_timer.stop()
        self.addCleanup(self._close_window)

    def _close_window(self) -> None:
        self.window._close_authorized = True
        self.window.close()
        self.window.deleteLater()
        APP.processEvents()

    def test_tree_embeds_screenshot_tabs_without_legacy_save_controls(self):
        self.assertTrue(self.window.open_settings_center("screenshot"))
        center = self.window._settings_center_dialog
        self.assertTrue(center.isVisible())

        groups = [
            center._tree.topLevelItem(index).text(0)
            for index in range(center._tree.topLevelItemCount())
        ]
        self.assertEqual(groups, ["桌宠", "截图与贴图", "通用与启动"])
        self.assertIn("screenshot_record", center._section_items)
        self.assertIn("pet_plugins", center._section_items)
        self.assertNotIn("pet_about", center._section_items)
        general_root = center._tree.topLevelItem(2)
        general_labels = [
            general_root.child(index).text(0)
            for index in range(general_root.childCount())
        ]
        self.assertEqual(general_labels, ["启动与关闭", "更新", "关于"])
        self.assertIn("general_update", center._section_items)
        self.assertIn("general_about", center._section_items)
        self.assertIsNone(
            center.findChild(QLabel, "settingsCenterSubtitle"),
        )
        tree_style = center._tree.styleSheet().replace(" ", "")
        self.assertIn("show-decoration-selected:1", tree_style)
        self.assertIn("::item:selected", tree_style)
        self.assertIn("background:#E8F3FF", tree_style)
        self.assertIn("background:transparent", tree_style)

        page = self.window._ensure_screenshot_page()
        self.assertIs(page._settings_center_host, center)
        self.assertIs(center._stack.currentWidget(), center._screenshot_host)
        self.assertIs(page._settings_tabs.parentWidget(), center._screenshot_host)
        self.assertTrue(page._settings_tabs.tabBar().isHidden())
        self.assertFalse(page._settings_dialog.isVisible())
        self.assertEqual(center._last_section, "screenshot_capture")

        buttons = [
            button.text() for button in center.findChildren(QPushButton)
        ]
        self.assertNotIn("保存设置", buttons)
        self.assertNotIn("恢复默认", buttons)
        self.assertIn("完成", buttons)
        visible_labels = [
            label.text()
            for label in center.findChildren(QLabel)
            if label.isVisible()
        ]
        self.assertFalse(any("自动保存" in text for text in visible_labels))

        center._tree.setCurrentItem(center._section_items["general_update"])
        APP.processEvents()
        self.assertEqual(center._last_section, "general_update")
        self.assertIs(
            center._stack.currentWidget(),
            center._general_update_page,
        )

        self.assertTrue(center.open_section("about"))
        APP.processEvents()
        self.assertEqual(center._last_section, "general_about")
        self.assertIs(
            center._stack.currentWidget(),
            center._general_about_page,
        )
        self.assertTrue(center._general_about_button.isVisible())
        self.assertFalse(center._general_update_card.isVisible())

        self.assertTrue(center.focus_settings_section("record"))
        self.assertEqual(center._last_section, "screenshot_record")
        self.assertIs(
            page._settings_tabs.currentWidget(),
            page._settings_scrolls["record"],
        )
        self.assertIsNone(page._settings_wheel_active_control)
        APP.processEvents()
        self.assertIs(APP.focusWidget(), center._tree)

    def test_general_close_behavior_saves_immediately(self):
        self.assertTrue(self.window.open_settings_center("startup"))
        center = self.window._settings_center_dialog
        index = center._general_close_combo.findData("exit")
        self.assertGreaterEqual(index, 0)
        center._general_close_combo.setCurrentIndex(index)
        APP.processEvents()

        self.assertEqual(settings.get("window.close_behavior"), "exit")
        saved = json.loads(self.settings_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["window"]["close_behavior"], "exit")
        self.assertTrue(center._center_error.isHidden())

    def test_general_close_behavior_write_failure_remains_visible(self):
        self.assertTrue(self.window.open_settings_center("startup"))
        center = self.window._settings_center_dialog
        index = center._general_close_combo.findData("exit")
        with patch.object(settings, "save", return_value=False):
            center._general_close_combo.setCurrentIndex(index)
            APP.processEvents()

        self.assertEqual(settings.get("window.close_behavior"), "tray")
        self.assertFalse(center._center_error.isHidden())
        self.assertIn("写入配置文件失败", center._center_error.text())

    def test_pet_settings_embed_without_starting_pet_and_auto_save(self):
        self.assertTrue(self.window.open_settings_center("pet"))
        center = self.window._settings_center_dialog
        controller = self.window._pet_controller
        panel = center._pet_panel
        self.assertIsInstance(panel, SettingsDialog)
        self.assertTrue(panel._embedded)
        self.assertTrue(panel._auto_save)
        self.assertIsNone(controller._pet_app)
        self.assertTrue(panel.tabs.tabBar().isHidden())
        self.assertTrue(panel._footer.isHidden())

        button_texts = {
            button.text() for button in panel.findChildren(QPushButton)
        }
        self.assertNotIn("更改主题色…", button_texts)
        for preset in (
            "默认蓝", "淡粉", "天蓝", "嫩绿", "暖黄", "薰衣草", "珊瑚红"
        ):
            self.assertNotIn(preset, button_texts)
        self.assertTrue(panel.select_section("appearance"))
        APP.processEvents()
        scroll = panel.tabs.currentWidget()
        self.assertIsInstance(scroll, QScrollArea)
        self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)
        viewport = scroll.viewport()
        for label in (
            panel.theme_radius_label,
            panel.panel_opacity_label,
            panel.pet_opacity_label,
        ):
            self.assertTrue(label.isVisible())
            right = label.mapTo(viewport, label.rect().topRight()).x()
            self.assertLessEqual(right, viewport.width())

        panel.size.setValue(137)
        panel.flush_auto_save()
        self.assertEqual(pet_config.load_config()["size"], 137)
        self.assertTrue(center._center_error.isHidden())

        # Re-syncing the controller must not disconnect outside listeners on
        # the embedded panel while the pet is stopped.
        saved_sizes = []
        panel.settings_saved.connect(
            lambda cfg: saved_sizes.append(cfg["size"]),
        )
        controller.sync_embedded_settings(panel)
        self.assertIsNone(controller._pet_app)
        panel.size.setValue(141)
        panel.flush_auto_save()
        self.assertEqual(pet_config.load_config()["size"], 141)
        self.assertEqual(saved_sizes, [141])

    def test_pending_pet_edit_flushes_before_pet_state_changes(self):
        self.assertTrue(self.window.open_settings_center("pet"))
        center = self.window._settings_center_dialog
        panel = center._pet_panel
        panel.size.setValue(147)
        self.assertTrue(panel._auto_save_timer.isActive())

        self.window._pet_controller.set_pet_enabled(False)
        APP.processEvents()

        self.assertEqual(pet_config.load_config()["size"], 147)
        self.assertIsNone(self.window._pet_controller._pet_app)


if __name__ == "__main__":
    unittest.main()

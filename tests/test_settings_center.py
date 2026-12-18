"""Regression tests for the unified settings center."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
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
from anhutoolbox.ui.about_dialog import AboutDialog  # noqa: E402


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
        self.assertIn("screenshot_shortcuts", center._section_items)
        self.assertNotIn("screenshot_hotkeys", center._section_items)
        self.assertNotIn("screenshot_editor", center._section_items)
        screenshot_root = center._tree.topLevelItem(1)
        self.assertEqual(
            [
                screenshot_root.child(index).text(0)
                for index in range(screenshot_root.childCount())
            ],
            ["截图与保存", "贴图与 OCR", "录制", "快捷键设置"],
        )
        self.assertIn("pet_plugins", center._section_items)
        self.assertNotIn("pet_about", center._section_items)
        general_root = center._tree.topLevelItem(2)
        general_labels = [
            general_root.child(index).text(0)
            for index in range(general_root.childCount())
        ]
        self.assertEqual(general_labels, ["启动与关闭", "检查更新", "关于"])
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
        self.assertEqual(center._done_button.text(), "完成")
        self.assertTrue(center._done_button.icon().isNull())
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
        self.assertIsInstance(center._about_panel, AboutDialog)
        self.assertTrue(center._about_panel._embedded)
        self.assertTrue(center._about_panel.isVisible())
        about_labels = [
            label.text()
            for label in center._about_panel.findChildren(QLabel)
        ]
        self.assertIn("Anhu 百宝箱", about_labels)
        self.assertIn("作者：Jinchoo Zhu | Jerry Lyu", about_labels)
        self.assertTrue(center._about_panel.toolbox_button.isVisible())
        self.assertFalse(center._about_panel.check_button.isVisible())
        self.assertFalse(center._about_panel.close_button.isVisible())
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

    def test_shortcut_settings_open_inline_in_settings_center(self):
        self.assertTrue(self.window.open_settings_center("editor"))
        center = self.window._settings_center_dialog
        page = self.window._ensure_screenshot_page()
        self.assertTrue(center.isVisible())
        self.assertFalse(hasattr(page, "_shortcut_dialog"))
        self.assertIs(
            page._settings_tabs.currentWidget(),
            page._settings_scrolls["shortcuts"],
        )
        self.assertIs(
            center._tree.currentItem(),
            center._section_items["screenshot_shortcuts"],
        )
        self.assertEqual(center._last_section, "screenshot_shortcuts")
        scroll = page._settings_scrolls["shortcuts"]
        self.assertGreater(scroll.verticalScrollBar().value(), 0)
        self.assertIs(
            page._shortcut_editor_card.parentWidget(),
            scroll.widget(),
        )

        shortcut_item = center._section_items["screenshot_shortcuts"]
        center._tree.setCurrentItem(shortcut_item)
        center._tree.itemClicked.emit(shortcut_item, 0)
        APP.processEvents()
        self.assertIs(
            page._settings_tabs.currentWidget(),
            scroll,
        )
        self.assertEqual(scroll.verticalScrollBar().value(), 0)

        self.assertTrue(center.focus_settings_section("editor"))
        APP.processEvents()
        self.assertTrue(center.isVisible())
        self.assertIs(
            page._settings_tabs.currentWidget(),
            scroll,
        )
        self.assertGreater(scroll.verticalScrollBar().value(), 0)

    def test_clicking_check_update_starts_check_automatically(self):
        with patch.object(
            self.window,
            "_start_update_check",
            return_value=True,
        ) as check:
            self.assertTrue(
                self.window.open_settings_center("general_update")
            )
            center = self.window._settings_center_dialog
            APP.processEvents()
            check.assert_called_once_with(manual=True)
            self.assertEqual(
                center._general_update_status.text(),
                "正在检查更新...",
            )
            self.assertTrue(center._general_update_action.isHidden())

            item = center._section_items["general_update"]
            center._tree.itemClicked.emit(item, 0)
            APP.processEvents()
            self.assertEqual(check.call_count, 2)

        release = SimpleNamespace(
            version="1.2.2",
            installer_url="https://example.test/setup.exe",
            sha256="a" * 64,
            size=1024,
        )
        center.set_update_available(release)
        self.assertIn("V1.2.2", center._general_update_status.text())
        self.assertTrue(center._general_update_action.isVisible())
        self.assertEqual(
            center._general_update_action.text(),
            "更新到 V1.2.2",
        )
        center.set_result("当前已是最新版本", clear_update=True)
        self.assertTrue(center._general_update_action.isHidden())
        center.set_result("检查更新失败", error=True)
        self.assertTrue(center._general_update_action.isVisible())
        self.assertEqual(
            center._general_update_action.text(),
            "重新检查",
        )

    def test_update_page_receives_main_window_update_state(self):
        with patch.object(
            self.window,
            "_start_update_check",
            return_value=True,
        ):
            self.assertTrue(
                self.window.open_settings_center("general_update")
            )
            APP.processEvents()
        center = self.window._settings_center_dialog
        release = SimpleNamespace(version="9.9.9")
        self.window._on_update_available(release, manual=True)
        self.assertIn(
            "V9.9.9",
            center._general_update_status.text(),
        )
        self.assertEqual(
            center._general_update_action.text(),
            "更新到 V9.9.9",
        )
        self.assertTrue(center._general_update_action.isVisible())
        self.assertIn(
            "V9.9.9",
            center._about_panel.status.text(),
        )

        self.window._on_update_up_to_date(manual=True)
        self.assertEqual(
            center._general_update_status.text(),
            "当前已是最新版本",
        )
        self.assertTrue(center._general_update_action.isHidden())

        self.window._on_update_check_failed("network", manual=True)
        self.assertIn(
            "检查更新失败",
            center._general_update_status.text(),
        )
        self.assertEqual(
            center._general_update_action.text(),
            "重新检查",
        )
        self.assertTrue(center._general_update_action.isVisible())

    def test_update_action_closes_center_and_starts_download(self):
        with patch.object(
            self.window,
            "_start_update_check",
            return_value=True,
        ):
            self.assertTrue(
                self.window.open_settings_center("general_update")
            )
            APP.processEvents()
        center = self.window._settings_center_dialog
        release = SimpleNamespace(version="9.9.9")
        center.set_update_available(release)
        with patch.object(
            self.window,
            "_start_update_from_about",
        ) as start_update:
            center._general_update_action.click()
            APP.processEvents()
        self.assertFalse(center.isVisible())
        start_update.assert_called_once_with(release)

    def test_embedded_about_install_action_reaches_main_window(self):
        self.assertTrue(self.window.open_settings_center("about"))
        center = self.window._settings_center_dialog
        with patch.object(
            self.window,
            "_request_toolbox_install",
        ) as request_install:
            center._about_panel.install_toolbox_requested.emit()
            request_install.assert_called_once_with()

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

    def test_pet_toggle_save_failure_is_reported(self):
        self.assertTrue(self.window.open_settings_center("startup"))
        center = self.window._settings_center_dialog
        with patch.object(
            self.window._pet_controller,
            "set_pet_enabled",
            return_value=False,
        ):
            center._general_pet_check.setChecked(True)
            APP.processEvents()
        self.assertFalse(center._center_error.isHidden())
        self.assertIn("写入配置文件失败", center._center_error.text())

    def test_plugin_launch_closes_modal_center_before_opening(self):
        self.assertTrue(self.window.open_settings_center("pet_plugins"))
        center = self.window._settings_center_dialog
        controller = self.window._pet_controller
        launched = []
        fake_pet = SimpleNamespace(_launch_plugin=launched.append)
        controller._pet_app = fake_pet
        try:
            controller._launch_plugin_from_panel("farm_game")
            APP.processEvents()
        finally:
            controller._pet_app = None
        self.assertFalse(center.isVisible())
        self.assertEqual(launched, ["farm_game"])

    def test_settings_save_with_bare_filename_creates_file(self):
        original_cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as temp:
            os.chdir(temp)
            try:
                settings.init("settings.json")
                settings.set("window.close_behavior", "exit")
                self.assertTrue(settings.save())
                self.assertTrue(Path("settings.json").is_file())
            finally:
                os.chdir(original_cwd)
        settings.init(str(self.settings_path))


if __name__ == "__main__":
    unittest.main()

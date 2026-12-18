# -*- coding: utf-8 -*-
"""百宝箱内置桌宠、托盘和关闭行为的回归测试。"""

import copy
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QPointF, QRect, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QKeySequence, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication, QLabel, QMenu, QMessageBox, QPushButton, QSystemTrayIcon,
    QVBoxLayout, QWidget,
)

from anhutoolbox.app import settings as cfg
from anhutoolbox.core import version as toolbox_version
from anhutoolbox.desktop_pet import config as pet_config
from anhutoolbox.desktop_pet import assets as pet_assets
from anhutoolbox.desktop_pet import diary as pet_diary
from anhutoolbox.desktop_pet import drops as pet_drops
from anhutoolbox.desktop_pet import pet as pet_runtime
from anhutoolbox.desktop_pet.app import PetApp
from anhutoolbox.desktop_pet.effects import EffectEngine
from anhutoolbox.desktop_pet.panels import SettingsDialog
from anhutoolbox.desktop_pet.pluginapi import KNOWN_PLUGINS, PluginManager
from anhutoolbox.desktop_pet.controller import ToolboxSettingsDialog
from anhutoolbox.app.main_window import MainWindow
from anhutoolbox.app import tray_visibility


APP = QApplication.instance() or QApplication([])
ROOT = Path(__file__).resolve().parents[1]


def close_window(window):
    window.close()
    window.deleteLater()
    APP.processEvents()


class DesktopPetSettingsTests(unittest.TestCase):
    def test_defaults_are_pet_off_and_close_to_tray(self):
        with tempfile.TemporaryDirectory() as temp:
            cfg.init(str(Path(temp, "data", "settings.json")))
            self.assertFalse(cfg.get("desktop_pet.enabled"))
            self.assertEqual(cfg.get("window.close_behavior"), "tray")

    def test_toolbox_dialog_persists_pet_and_close_preferences(self):
        with tempfile.TemporaryDirectory() as temp:
            settings_path = Path(temp, "data", "settings.json")
            cfg.init(str(settings_path))
            dialog = ToolboxSettingsDialog()
            try:
                labels = [
                    label.text() for label in dialog.findChildren(QLabel)
                ]
                self.assertNotIn("系统托盘图标", labels)
                self.assertFalse(dialog.enable_pet.isChecked())
                self.assertEqual(dialog.close_behavior.currentData(), "tray")
                dialog.enable_pet.setChecked(True)
                dialog.close_behavior.setCurrentIndex(
                    dialog.close_behavior.findData("exit"))
                dialog.apply()
            finally:
                dialog.deleteLater()
                APP.processEvents()

            saved = json.loads(settings_path.read_text(encoding="utf-8"))
            self.assertTrue(saved["desktop_pet"]["enabled"])
            self.assertEqual(saved["window"]["close_behavior"], "exit")

    def test_toolbox_settings_about_is_left_of_save(self):
        dialog = ToolboxSettingsDialog()
        try:
            dialog.show()
            APP.processEvents()
            about_pos = dialog.about_button.mapTo(
                dialog, QPoint(0, 0))
            save_pos = dialog.save_button.mapTo(dialog, QPoint(0, 0))
            self.assertEqual(dialog.about_button.text(), "关于")
            self.assertLess(about_pos.x(), save_pos.x())
            self.assertEqual(about_pos.y(), save_pos.y())

            dialog.about_button.click()
            self.assertTrue(dialog.open_about)
        finally:
            dialog.deleteLater()
            APP.processEvents()


class DesktopPetDiaryTests(unittest.TestCase):
    def test_collection_pickup_message_uses_total_count(self):
        self.assertEqual(
            pet_drops.collection_pickup_message("蜗牛", "🐌", 1, 5),
            "捡到 🐌 蜗牛！收藏册共 5 件，新增 1 种~",
        )
        self.assertEqual(
            pet_drops.collection_pickup_message("蜗牛", "🐌", 2, 6),
            "捡到 🐌 蜗牛！收藏册共 6 件，同种第 2 件~",
        )

    def test_diary_records_more_events_and_adds_emo_reflection(self):
        with tempfile.TemporaryDirectory() as temp:
            db = pet_diary.DiaryDB(str(Path(temp, "diary.db"))).initialize()
            today = pet_diary._today_str()
            try:
                for kind in pet_diary.EVENT_SENTENCES:
                    db.record(kind, mood=32, energy=35)

                text = db.diary_text(today)
                shown = sum(
                    sentence in text
                    for sentence in pet_diary.EVENT_SENTENCES.values()
                )

                self.assertEqual(shown, pet_diary.DIARY_MAX_EVENTS)
                self.assertIn("3 件", text)
                self.assertIn("今天心里有点沉", text)
                self.assertTrue(any(
                    line in text for line in pet_diary._LOW_ENERGY_LINES
                ))
                self.assertTrue(any(
                    line in text for line in pet_diary._NIGHT_REFLECTIONS
                ))
                self.assertEqual(text, db.diary_text(today))
            finally:
                db.close()


class DesktopPetTrayTests(unittest.TestCase):
    def test_toolbox_settings_opens_unified_settings_center(self):
        with tempfile.TemporaryDirectory() as temp:
            window = MainWindow(temp)
            controller = window._pet_controller
            try:
                with mock.patch.object(
                        controller, "show_window"), mock.patch.object(
                            window, "open_settings_center") as open_center:
                    controller.open_toolbox_settings()
                open_center.assert_called_once_with()
            finally:
                close_window(window)

    def test_startup_restores_last_enabled_choice(self):
        with tempfile.TemporaryDirectory() as temp:
            settings_path = Path(temp, "data", "settings.json")
            cfg.init(str(settings_path))
            cfg.set("desktop_pet.enabled", True)
            cfg.save()
            window = MainWindow(temp)
            controller = window._pet_controller
            try:
                with mock.patch.object(
                        QSystemTrayIcon, "isSystemTrayAvailable",
                        return_value=True), mock.patch.object(
                            controller, "_start_pet") as start_pet:
                    controller.initialize()
                start_pet.assert_called_once_with()
            finally:
                close_window(window)

    def test_host_owns_one_tray_with_pet_settings_and_enable_action(self):
        with tempfile.TemporaryDirectory() as temp:
            window = MainWindow(temp)
            controller = window._pet_controller
            try:
                with mock.patch.object(
                        QSystemTrayIcon, "isSystemTrayAvailable",
                        return_value=True):
                    self.assertTrue(controller._ensure_tray())
                texts = [
                    action.text() for action in controller._tray_menu.actions()
                ]
                self.assertIn("显示百宝箱", texts)
                self.assertIn("设置中心…", texts)
                self.assertIn("启用桌宠", texts)
                self.assertIn("退出百宝箱", texts)
                self.assertNotIn("桌宠设置…", texts)
                self.assertIsNone(controller._pet_app)
            finally:
                close_window(window)

    def test_tray_exposes_built_in_screenshot_actions(self):
        with tempfile.TemporaryDirectory() as temp:
            window = MainWindow(temp)
            controller = window._pet_controller
            try:
                window._build_extra_tabs()
                with mock.patch.object(
                        QSystemTrayIcon, "isSystemTrayAvailable",
                        return_value=True):
                    self.assertTrue(controller._ensure_tray())
                controller._sync_menu()
                self.assertIsNotNone(controller._action_screenshot)
                self.assertTrue(controller._action_screenshot.isVisible())
                menu = controller._screenshot_menu
                self.assertIsNotNone(menu)
                labels = [action.text() for action in menu.actions()]
                self.assertIn("开始截图", labels)
                self.assertIn("屏幕取色", labels)
                self.assertIn("滚动长截图", labels)
                self.assertIn("开始/停止录屏", labels)
                self.assertIn("保存光标窗口", labels)
                self.assertIn("保存最近截图…", labels)
                self.assertIn("打开截图目录", labels)
                self.assertIn("截图与贴图设置…", labels)
                screenshot_controller = controller.window._library_pages[
                    "screenshot"].controller
                with mock.patch.object(
                        screenshot_controller, "handle_hotkey") as handle:
                    menu.actions()[0].trigger()
                handle.assert_called_once_with("capture")

                window._tab_widget.setCurrentIndex(0)
                with mock.patch.object(
                        window,
                        "open_settings_center",
                        return_value=True) as open_center:
                    menu.actions()[-1].trigger()
                open_center.assert_called_once_with("screenshot")
            finally:
                close_window(window)

    def test_enabling_pet_attaches_pet_menu_to_host_tray_action(self):
        with tempfile.TemporaryDirectory() as temp:
            window = MainWindow(temp)
            controller = window._pet_controller
            pet_menu = QMenu(window)
            fake_pet = SimpleNamespace(
                pet_menu=pet_menu,
                shutdown=mock.Mock(),
                deleteLater=mock.Mock(),
            )
            try:
                with mock.patch.object(
                        QSystemTrayIcon, "isSystemTrayAvailable",
                        return_value=True):
                    controller._ensure_tray()
                    with mock.patch.object(
                            controller, "_start_pet",
                            side_effect=lambda: setattr(
                                controller, "_pet_app", fake_pet)):
                        controller.set_pet_enabled(True)
                    self.assertIs(
                        controller._action_pet_menu.menu(), pet_menu)
                    self.assertTrue(controller._action_enable.isChecked())

                    controller.set_pet_enabled(False)
                fake_pet.shutdown.assert_called_once()
                self.assertIsNone(controller._action_pet_menu.menu())
                self.assertFalse(controller._action_enable.isChecked())
            finally:
                close_window(window)

    def test_close_button_uses_tray_without_tearing_down_services(self):
        with tempfile.TemporaryDirectory() as temp:
            window = MainWindow(temp)
            event = mock.Mock()
            event.spontaneous.return_value = True
            try:
                cfg.set("window.close_behavior", "tray")
                with mock.patch.object(
                        window._pet_controller, "hide_to_tray",
                        return_value=True) as hide:
                    window.closeEvent(event)
                hide.assert_called_once()
                event.ignore.assert_called_once()
                event.accept.assert_not_called()
                self.assertFalse(window._close_authorized)
            finally:
                close_window(window)

    def test_direct_exit_skips_confirmation_when_idle(self):
        with tempfile.TemporaryDirectory() as temp:
            window = MainWindow(temp)
            try:
                with mock.patch.object(
                        window, "_running_modules",
                        return_value=[]), mock.patch(
                            "anhutoolbox.app.main_window.ask_yes_no"
                        ) as ask:
                    self.assertTrue(window._confirm_exit())
                ask.assert_not_called()
            finally:
                close_window(window)


class TrayVisibilityTests(unittest.TestCase):
    class FakeRegistry:
        def __init__(self, entries):
            self.entries = entries
            self.promoted = []

        def matching_entries(self, _executable_path):
            return self.entries

        def set_promoted(self, subkey):
            self.promoted.append(subkey)
            return True

    def test_windows11_promotes_only_entries_without_user_choice(self):
        registry = self.FakeRegistry([
            tray_visibility.NotifyIconEntry(
                "new", r"C:\Apps\Anhu.exe", None),
        ])
        status = tray_visibility.promote_registered_icon(
            r"C:\Apps\Anhu.exe", registry)
        self.assertEqual(status, "promoted")
        self.assertEqual(registry.promoted, ["new"])

    def test_windows11_never_overrides_explicit_hidden_choice(self):
        registry = self.FakeRegistry([
            tray_visibility.NotifyIconEntry(
                "hidden", r"C:\Apps\Anhu.exe", False),
        ])
        status = tray_visibility.promote_registered_icon(
            r"C:\Apps\Anhu.exe", registry)
        self.assertEqual(status, "user-hidden")
        self.assertEqual(registry.promoted, [])

    def test_visibility_build_detection(self):
        with mock.patch.object(
                tray_visibility, "windows_build_number",
                return_value=19045):
            self.assertFalse(tray_visibility.is_windows_11())
        with mock.patch.object(
                tray_visibility, "windows_build_number",
                return_value=22631):
            self.assertTrue(tray_visibility.is_windows_11())

    def test_controller_checks_promotion_asynchronously(self):
        with tempfile.TemporaryDirectory() as temp:
            window = MainWindow(temp)
            controller = window._pet_controller
            try:
                with mock.patch.object(
                        QSystemTrayIcon, "isSystemTrayAvailable",
                        return_value=True), mock.patch.object(
                            tray_visibility, "can_auto_promote",
                            return_value=True), mock.patch.object(
                                tray_visibility,
                                "promote_default_tray_icon",
                                side_effect=[
                                    "not-found", "already-visible"]):
                    controller._ensure_tray()
                    controller._schedule_tray_visibility()
                    self.assertTrue(
                        controller._tray_visibility_timer.isActive())
                    controller._try_promote_tray_icon()
                    self.assertTrue(
                        controller._tray_visibility_timer.isActive())
                    controller._try_promote_tray_icon()
                self.assertFalse(controller._tray_visibility_running)
                self.assertFalse(
                    controller._tray_visibility_timer.isActive())
            finally:
                controller._tray_visibility_timer.stop()
                close_window(window)


class EmbeddedPetRuntimeTests(unittest.TestCase):
    def test_virtual_desktop_allows_seamless_two_screen_movement(self):
        screens = [
            SimpleNamespace(
                availableGeometry=lambda: QRect(0, 0, 1000, 800)),
            SimpleNamespace(
                availableGeometry=lambda: QRect(1000, 0, 1200, 900)),
        ]
        self.assertEqual(
            pet_runtime.virtual_desktop_geometry(screens),
            QRect(0, 0, 2200, 900),
        )
        # 窗口可以跨在两块屏幕的接缝上，不会吸附回鼠标所在单屏。
        self.assertEqual(
            pet_runtime.clamp_to_virtual_desktop(
                960, 760, 120, 120, screens),
            (960, 760),
        )
        self.assertEqual(
            pet_runtime.clamp_to_virtual_desktop(
                -30, 920, 120, 120, screens),
            (0, 780),
        )
        self.assertEqual(
            pet_runtime.nearest_screen_geometry(
                QPoint(1100, 850), screens),
            screens[1].availableGeometry(),
        )

    def test_first_run_defaults_to_duo_character_and_smooth_fps(self):
        with tempfile.TemporaryDirectory() as temp:
            pet_config.configure(data_dir=temp)
            loaded = pet_config.load_config()
            self.assertEqual(loaded["character"], "duo")
            self.assertEqual(loaded["fps_mode"], "smooth")
            self.assertEqual(loaded["follow_mode"], "timid")
            self.assertEqual(loaded["size"], 100)
            self.assertEqual(loaded["ai_model"], "")
            self.assertEqual(loaded["ai_models"], [])
            self.assertEqual(loaded["ai_temperature"], 0.5)

    def test_temperature_default_is_migrated_once_to_point_five(self):
        with tempfile.TemporaryDirectory() as temp:
            with open(
                    Path(temp, "config.json"), "w",
                    encoding="utf-8") as stream:
                json.dump({"ai_temperature": 0.7}, stream)
            pet_config.configure(data_dir=temp)
            loaded = pet_config.load_config()
            self.assertEqual(loaded["ai_temperature"], 0.5)
            self.assertTrue(loaded["ai_temperature_migrated_115"])

    def test_pet_about_uses_toolbox_version_without_license_notice(self):
        dialog = SettingsDialog(copy.deepcopy(pet_config.DEFAULT_CONFIG))
        try:
            labels = [
                label.text() for label in dialog.findChildren(QLabel)
            ]
            self.assertTrue(any(
                f"版本 v{toolbox_version.__version__}" in text
                for text in labels
            ))
            self.assertEqual(
                pet_config.APP_VERSION, toolbox_version.__version__)
            self.assertFalse(any(
                "Apache-2.0 开源项目改写" in text for text in labels
            ))
        finally:
            dialog.deleteLater()
            APP.processEvents()

    def test_pet_runtime_reuses_host_tray_and_shuts_down_cleanly(self):
        with tempfile.TemporaryDirectory() as temp:
            pet_config.configure(data_dir=temp)
            self.assertTrue(
                pet_assets.user_pets_dir().startswith(
                    str(Path(temp, "assets"))))
            self.assertTrue(
                pet_assets.sounds_dir().startswith(
                    str(Path(temp, "assets"))))
            self.assertTrue(
                pet_assets.cursor_dir().startswith(
                    str(Path(temp, "assets"))))
            tray = QSystemTrayIcon(QIcon(), None)
            closed = []
            with mock.patch(
                    "anhutoolbox.desktop_pet.app.QTimer.singleShot"), \
                    mock.patch(
                        "anhutoolbox.desktop_pet.app.winapi.register_hotkey",
                        return_value=True), \
                    mock.patch(
                        "anhutoolbox.desktop_pet.app.winapi.unregister_hotkey"):
                pet = PetApp(
                    APP,
                    host_tray=tray,
                    host_window=None,
                    on_close=lambda: closed.append(True),
                )
                try:
                    APP.processEvents()
                    self.assertIs(pet.tray, tray)
                    self.assertIsNone(tray.contextMenu())
                    self.assertIsNotNone(pet.pet_menu)
                    self.assertIsNotNone(pet._hotkey_filter)
                    menu_labels = [
                        action.text() for action in pet.pet_menu.actions()
                    ]
                    self.assertIn("🐾 狗狗收藏册…", menu_labels)
                    two_screens = [
                        QRect(0, 0, 800, 600),
                        QRect(800, 0, 1024, 700),
                    ]
                    with mock.patch.object(
                            pet, "_available_screen_geometries",
                            return_value=two_screens):
                        spots = pet._blank_candidates([], pet.pet)
                    self.assertTrue(any(x >= 800 for x, _y in spots))
                    self.assertTrue(pet.observe._timer.isActive())
                    self.assertTrue(pet.music._timer.isActive())
                    self.assertTrue(pet.night._timer.isActive())
                    pet._rebuild_extra_pets(2)
                    extra = pet.extra_pets[0]
                    extra._play("idle")
                    self.assertIsNotNone(extra.movie)
                    pet._rebuild_extra_pets(1)
                    self.assertTrue(extra._shutting_down)
                    self.assertIsNone(extra.movie)
                    self.assertFalse(extra._movies)
                    pet._request_close()
                    self.assertEqual(closed, [True])
                finally:
                    pet.shutdown()
                    APP.processEvents()
                self.assertIsNone(pet._hotkey_filter)
                self.assertFalse(pet.observe._timer.isActive())
                self.assertFalse(pet.music._timer.isActive())
                self.assertFalse(pet.night._timer.isActive())
                self.assertIsNone(pet.pet.movie)
                self.assertFalse(pet.pet._movies)
            tray.deleteLater()
            APP.processEvents()

    def test_installer_spec_bundles_pet_assets_and_license(self):
        spec = (ROOT / "AnhuToolbox.spec").read_text(encoding="utf-8")
        self.assertIn("anhutoolbox/desktop_pet/pets", spec)
        self.assertIn("anhutoolbox/desktop_pet/plugin_packages", spec)
        self.assertIn("anhutoolbox/desktop_pet/UPSTREAM_LICENSE", spec)

    def test_bundled_farm_game_installs_and_exposes_pet_menu_entry(self):
        with tempfile.TemporaryDirectory() as temp:
            pet_config.configure(data_dir=temp)
            manager = PluginManager(
                copy.deepcopy(pet_config.DEFAULT_CONFIG), {})
            farm = next(
                item for item in KNOWN_PLUGINS
                if item.get("id") == "farm_game")
            self.assertEqual(farm["version"], "2.0.1")
            package = manager.bundled_package_path("farm_game")
            self.assertTrue(package)
            self.assertTrue(Path(package).is_file())
            with zipfile.ZipFile(package) as bundled:
                for name in bundled.namelist():
                    if name.endswith(".py"):
                        self.assertNotIn(b"PyQt6", bundled.read(name))

            info = manager.install_from_path(package)
            try:
                self.assertIsNotNone(info)
                self.assertEqual(info.version, "2.0.1")
                self.assertEqual(
                    manager.menu_entries(),
                    [("farm_game", "🥕 玩种菜小游戏")],
                )
            finally:
                manager.close_all()
                APP.processEvents()

    def test_bundled_farm_game_upgrades_legacy_install(self):
        with tempfile.TemporaryDirectory() as temp:
            pet_config.configure(data_dir=temp)
            manager = PluginManager(
                copy.deepcopy(pet_config.DEFAULT_CONFIG), {})
            legacy = Path(temp, "legacy_farm_game")
            legacy.mkdir()
            (legacy / "plugin.json").write_text(
                json.dumps({
                    "id": "farm_game",
                    "name": "种菜小游戏",
                    "version": "2.0.0",
                    "entry": "farmgame.py",
                }, ensure_ascii=False),
                encoding="utf-8",
            )
            (legacy / "farmgame.py").write_text(
                "def create_view(ctx):\n    return None\n",
                encoding="utf-8",
            )
            try:
                manager.install_from_path(legacy)
                self.assertEqual(manager.get("farm_game").version, "2.0.0")
            finally:
                manager.close_all()

            upgraded = PluginManager(
                copy.deepcopy(pet_config.DEFAULT_CONFIG), {})
            try:
                info = upgraded.get("farm_game")
                self.assertIsNotNone(info)
                self.assertEqual(info.version, "2.0.1")
                source = Path(
                    info.path, "farmgame.py").read_text(encoding="utf-8")
                self.assertIn("最小化", source)
                self.assertIn("showMinimized", source)
            finally:
                upgraded.close_all()
                APP.processEvents()

    def test_active_plugin_is_restored_after_minimize(self):
        with tempfile.TemporaryDirectory() as temp:
            pet_config.configure(data_dir=temp)
            manager = PluginManager(
                copy.deepcopy(pet_config.DEFAULT_CONFIG), {})
            view = mock.Mock()
            view.isMinimized.return_value = True
            manager._installed["farm_game"] = object()
            manager._active["farm_game"] = (view, None)
            self.assertTrue(manager.launch("farm_game"))
            view.showNormal.assert_called_once_with()
            view.raise_.assert_called_once_with()
            view.activateWindow.assert_called_once_with()
            view.show.assert_not_called()

    def test_launch_from_tray_reopens_active_minimized_plugin(self):
        app = mock.Mock(spec=PetApp)
        app.plugins = mock.Mock()
        app.plugins.is_active.return_value = True
        app.plugins.launch.return_value = True
        PetApp._launch_plugin(app, "farm_game")
        app.plugins.launch.assert_called_once_with("farm_game")

    def test_collection_menu_opens_focused_collection_view(self):
        app = mock.Mock(spec=PetApp)
        app.cfg = {}
        with mock.patch(
                "anhutoolbox.desktop_pet.app.MilestoneDialog") as dialog_cls, \
                mock.patch(
                    "anhutoolbox.desktop_pet.app.QTimer.singleShot"):
            PetApp.open_collection(app)
        dialog_cls.assert_called_once_with(app.cfg, collection_view=True)
        dialog_cls.return_value.exec.assert_called_once_with()

    def test_return_to_pet_only_closes_plugin(self):
        app = mock.Mock(spec=PetApp)
        app.plugins = mock.Mock()
        PetApp._on_plugin_exit(app, "farm_game")
        app.plugins.close_plugin.assert_called_once_with("farm_game")

    def test_farm_game_never_changes_desktop_pet_visibility(self):
        with tempfile.TemporaryDirectory() as temp:
            pet_config.configure(data_dir=temp)
            tray = QSystemTrayIcon(QIcon(), None)
            with mock.patch(
                    "anhutoolbox.desktop_pet.app.QTimer.singleShot"), \
                    mock.patch(
                        "anhutoolbox.desktop_pet.app.winapi.register_hotkey",
                        return_value=True), \
                    mock.patch(
                        "anhutoolbox.desktop_pet.app.winapi.unregister_hotkey"):
                pet = PetApp(APP, host_tray=tray)
                try:
                    package = pet.plugins.bundled_package_path("farm_game")
                    pet.plugins.install_from_path(package)
                    pet._launch_plugin("farm_game")
                    APP.processEvents()
                    view = pet.plugins._active["farm_game"][0]
                    minimize = next(
                        button for button in view.findChildren(QPushButton)
                        if button.text() == "最小化"
                    )
                    self.assertTrue(pet.pet.isVisible())
                    minimize.click()
                    APP.processEvents()
                    self.assertTrue(pet.pet.isVisible())
                    self.assertTrue(pet.plugins.is_active("farm_game"))
                    pet._launch_plugin("farm_game")
                    APP.processEvents()
                    self.assertFalse(view.isMinimized())
                    self.assertTrue(pet.pet.isVisible())
                    view.ctx.request_exit()
                    APP.processEvents()
                    self.assertFalse(pet.plugins.is_active("farm_game"))
                    self.assertTrue(pet.pet.isVisible())
                finally:
                    pet.shutdown()
                    APP.processEvents()
            tray.deleteLater()
            APP.processEvents()

    def test_closing_plugin_window_with_x_keeps_pet_visible(self):
        with tempfile.TemporaryDirectory() as temp:
            pet_config.configure(data_dir=temp)
            tray = QSystemTrayIcon(QIcon(), None)
            with mock.patch(
                    "anhutoolbox.desktop_pet.app.QTimer.singleShot"), \
                    mock.patch(
                        "anhutoolbox.desktop_pet.app.winapi.register_hotkey",
                        return_value=True), \
                    mock.patch(
                        "anhutoolbox.desktop_pet.app.winapi.unregister_hotkey"):
                pet = PetApp(APP, host_tray=tray)
                try:
                    package = pet.plugins.bundled_package_path("farm_game")
                    pet.plugins.install_from_path(package)
                    pet._launch_plugin("farm_game")
                    APP.processEvents()
                    self.assertTrue(pet.pet.isVisible())

                    view = pet.plugins._active["farm_game"][0]
                    view.show()
                    APP.processEvents()
                    self.assertTrue(view.isVisible())
                    self.assertTrue(pet.pet.isVisible())
                    view.close()
                    for _ in range(5):
                        APP.processEvents()

                    self.assertFalse(
                        view.isVisible(),
                        "插件窗口关闭后仍然是可见状态",
                    )
                    self.assertFalse(pet.plugins.is_active("farm_game"))
                    self.assertTrue(pet.pet.isVisible())
                finally:
                    pet.shutdown()
                    APP.processEvents()
            tray.deleteLater()
            APP.processEvents()

    def test_plugin_update_failure_restores_previous_version(self):
        with tempfile.TemporaryDirectory() as temp:
            pet_config.configure(data_dir=temp)
            manager = PluginManager(
                copy.deepcopy(pet_config.DEFAULT_CONFIG), {})
            old_source = Path(temp, "old_plugin")
            new_source = Path(temp, "new_plugin")
            for source, version in (
                    (old_source, "1.0.0"), (new_source, "2.0.0")):
                source.mkdir()
                (source / "plugin.json").write_text(
                    json.dumps({
                        "id": "upgrade_test",
                        "name": "更新测试",
                        "version": version,
                        "entry": "main.py",
                    }),
                    encoding="utf-8",
                )
                (source / "main.py").write_text(
                    "VERSION = {!r}\n".format(version),
                    encoding="utf-8",
                )
            manager.install_from_path(old_source)
            destination = Path(temp, "plugins", "upgrade_test")
            real_replace = os.replace
            failed = []

            def fail_first_activation(source, target):
                if Path(target) == destination and not failed:
                    failed.append(True)
                    raise OSError("activation failed")
                return real_replace(source, target)

            try:
                with mock.patch(
                        "anhutoolbox.desktop_pet.pluginapi.os.replace",
                        side_effect=fail_first_activation):
                    with self.assertRaises(OSError):
                        manager.install_from_path(new_source)
                manifest = json.loads(
                    (destination / "plugin.json").read_text(
                        encoding="utf-8"))
                self.assertEqual(manifest["version"], "1.0.0")
                self.assertIn(
                    "1.0.0",
                    (destination / "main.py").read_text(encoding="utf-8"),
                )
            finally:
                manager.close_all()
                APP.processEvents()

    def test_plugin_tab_exposes_bundled_game_one_click_install(self):
        with tempfile.TemporaryDirectory() as temp:
            pet_config.configure(data_dir=temp)
            manager = PluginManager(
                copy.deepcopy(pet_config.DEFAULT_CONFIG), {})
            dialog = SettingsDialog(
                copy.deepcopy(pet_config.DEFAULT_CONFIG),
                plugins=manager,
            )
            try:
                texts = [
                    button.text()
                    for button in dialog.findChildren(QPushButton)
                ]
                self.assertIn("📦 安装并打开", texts)
                self.assertNotIn("⬇ 安装插件…", texts)
                self.assertNotIn("📤 发布插件…", texts)
                self.assertNotIn("更多 ▾", texts)
                self.assertNotIn("从本地安装", texts)
            finally:
                dialog.deleteLater()
                APP.processEvents()

    def test_app_icon_exposes_high_resolution_about_image(self):
        icon = QIcon(pet_config.app_icon_path())
        self.assertIn(QSize(128, 128), icon.availableSizes())
        self.assertIn(QSize(256, 256), icon.availableSizes())
        self.assertGreaterEqual(
            icon.pixmap(QSize(80, 80), 2.0).width(),
            160,
        )


class DesktopPetBehaviorTests(unittest.TestCase):
    def _pet(self):
        assets = SimpleNamespace(resolve=lambda *_args: "")
        pet = pet_runtime.PetWidget(
            assets, mock.Mock(), copy.deepcopy(pet_config.DEFAULT_CONFIG))
        self.addCleanup(self._cleanup_pet, pet)
        return pet

    @staticmethod
    def _cleanup_pet(pet):
        pet.shutdown()
        pet.deleteLater()
        APP.processEvents()

    def test_cursor_size_preview_does_not_prewrite_shared_config(self):
        cfg = {"cursor_size": 75}
        seen = []
        fake = SimpleNamespace(
            cfg=cfg,
            cursor_pet=SimpleNamespace(
                set_size=lambda value: seen.append(
                    (value, cfg["cursor_size"]))),
        )
        PetApp._preview_cursor_size(fake, 120)
        self.assertEqual(seen, [(120, 75)])
        self.assertEqual(cfg["cursor_size"], 75)

    def test_settings_size_slider_matches_config_range(self):
        dialog = SettingsDialog(
            copy.deepcopy(pet_config.DEFAULT_CONFIG))
        try:
            self.assertEqual(dialog.size.minimum(), 80)
            self.assertEqual(dialog.size.maximum(), 260)
        finally:
            dialog.deleteLater()
            APP.processEvents()

    def test_link_reconnect_recreates_environment_particles(self):
        layer = mock.Mock()
        layer.screen.return_value = APP.primaryScreen()
        cfg = copy.deepcopy(pet_config.DEFAULT_CONFIG)
        cfg.update({
            "fx_enabled": True,
            "fx_petals": True,
            "fx_leaves": True,
            "fx_fireflies": True,
            "fx_butterfly": True,
        })
        engine = EffectEngine(cfg, layer)
        engine.set_link_active(True)
        engine._ensure_env()
        self.assertTrue(engine._env)
        self.assertTrue(engine._flies)
        engine.set_link_active(False)
        self.assertEqual(engine._env, [])
        self.assertEqual(engine._flies, [])
        engine.set_link_active(True)
        engine._ensure_env()
        self.assertTrue(engine._env)
        self.assertTrue(engine._flies)

    def test_corner_hide_cancels_active_walk(self):
        pet = self._pet()
        pet.move(300, 300)
        pet.roam_target = QPoint(10, 10)
        pet.arrive_action = "fetch"
        pet.set_state(pet_runtime.WALK)
        pet.corner_hide(True, (0, 0, 800, 600))
        self.assertEqual(pet.state, pet_runtime.IDLE)
        self.assertIsNone(pet.roam_target)
        self.assertEqual(pet.arrive_action, "base")
        self.assertEqual(pet._extra_scale, 0.4)

    def test_pop_hide_walks_back_to_visible_area(self):
        pet = self._pet()
        pet.move(300, 300)
        pet.set_state(pet_runtime.HIDE)
        pet._pop_hide()
        self.assertEqual(pet.state, pet_runtime.WALK)
        self.assertEqual(pet.arrive_action, "base")
        self.assertIsNotNone(pet.roam_target)

    def test_refresh_bubble_style_hides_bubble_when_disabled(self):
        pet = self._pet()
        pet.bubble.show()
        pet._bubble_timer.start(1000)
        pet.cfg["bubble_on"] = False
        pet.refresh_bubble_style()
        self.assertFalse(pet.bubble.isVisible())
        self.assertFalse(pet._bubble_timer.isActive())


class DesktopPetSettingsRegressionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        pet_config.configure(data_dir=self.temp.name)

    def _panel(self, cfg=None, **kwargs):
        panel = SettingsDialog(
            copy.deepcopy(cfg or pet_config.DEFAULT_CONFIG),
            **kwargs,
        )
        self.addCleanup(self._dispose, panel)
        return panel

    @staticmethod
    def _dispose(panel):
        for name in (
            "_auto_save_timer", "_pet_count_timer", "_delete_timer",
        ):
            timer = getattr(panel, name, None)
            if timer is not None:
                timer.stop()
        panel.deleteLater()
        APP.processEvents()

    def test_loading_both_modes_does_not_prompt_or_emit_mode_signals(self):
        cfg = copy.deepcopy(pet_config.DEFAULT_CONFIG)
        cfg.update(classic_enabled=True, bongo_enabled=True)
        with mock.patch.object(QMessageBox, "question") as question:
            panel = self._panel(cfg)
            self.assertTrue(panel._bongo_group.isVisibleTo(panel))
            emitted = []
            panel.bongo_enabled_changed.connect(emitted.append)
            panel.classic_enabled_changed.connect(emitted.append)
            panel._load()
            self.assertFalse(question.called)
            self.assertEqual(emitted, [])

    def test_embedded_color_pick_auto_saves_immediately(self):
        panel = self._panel(embedded=True, auto_save=True)
        with mock.patch(
            "anhutoolbox.desktop_pet.panels.QColorDialog.getColor",
            return_value=QColor("#123456"),
        ):
            panel._pick_bubble_color()
        self.assertEqual(
            pet_config.load_config()["bubble_color"], "#123456")

    def test_invalid_hotkey_shows_hint_and_keeps_previous_binding(self):
        panel = self._panel(embedded=True, auto_save=True)
        panel.hotkey.setKeySequence(QKeySequence("F5"))
        self.assertFalse(panel.hotkey_hint.isHidden())
        self.assertIn("无效", panel.hotkey_hint.text())
        panel.flush_auto_save()
        self.assertEqual(
            pet_config.load_config()["hotkey"], "Ctrl+Alt+D")

        panel.hotkey.setKeySequence(QKeySequence("Ctrl+Alt+K"))
        self.assertTrue(panel.hotkey_hint.isHidden())
        panel.flush_auto_save()
        self.assertEqual(
            pet_config.load_config()["hotkey"], "Ctrl+Alt+K")

        panel.hotkey.setKeySequence(QKeySequence())
        self.assertFalse(panel.hotkey_hint.isHidden())
        panel.flush_auto_save()
        self.assertEqual(
            pet_config.load_config()["hotkey"], "Ctrl+Alt+D")

    def test_provider_switch_updates_default_model_but_keeps_custom(self):
        panel = self._panel()
        panel.provider.setCurrentIndex(panel.provider.findData("openai"))
        self.assertEqual(panel.ai_base.text(), "https://api.openai.com/v1")
        self.assertEqual(panel.ai_model.text(), "gpt-4o-mini")
        panel.ai_model.setText("my-custom-model")
        panel.provider.setCurrentIndex(panel.provider.findData("deepseek"))
        self.assertEqual(
            panel.ai_base.text(), "https://api.deepseek.com/v1")
        self.assertEqual(panel.ai_model.text(), "my-custom-model")

    def test_embedded_plugin_toggle_persists_config(self):
        cfg = copy.deepcopy(pet_config.DEFAULT_CONFIG)
        panel = self._panel(cfg, embedded=True, auto_save=True)

        def set_enabled(pid, on):
            disabled = set(panel.cfg.get("plugins_disabled") or [])
            if on:
                disabled.discard(pid)
            else:
                disabled.add(pid)
            panel.cfg["plugins_disabled"] = sorted(disabled)

        panel.plugins = SimpleNamespace(
            remote_note="",
            catalog=lambda: [],
            set_enabled=set_enabled,
        )
        panel._plugin_toggle("farm_game", False)
        self.assertEqual(
            pet_config.load_config()["plugins_disabled"], ["farm_game"])

    def test_wheel_over_unfocused_control_scrolls_panel(self):
        host = QWidget()
        self.addCleanup(self._dispose, host)
        layout = QVBoxLayout(host)
        layout.setContentsMargins(0, 0, 0, 0)
        panel = self._panel(parent=host, embedded=True, auto_save=True)
        layout.addWidget(panel)
        host.resize(560, 360)
        host.show()
        panel.select_section("appearance")
        APP.processEvents()
        scroll = panel.tabs.currentWidget()
        bar = scroll.verticalScrollBar()
        self.assertGreater(bar.maximum(), 0)
        spin = panel.pet_count
        editor = spin.lineEdit()
        initial = spin.value()
        bar.setValue(bar.maximum())

        def wheel(delta):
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

        QApplication.sendEvent(editor, wheel(120))
        APP.processEvents()
        self.assertEqual(spin.value(), initial)
        self.assertLess(bar.value(), bar.maximum())
        self.assertFalse(panel._auto_save_timer.isActive())

        bar.setValue(bar.minimum())
        QTest.mouseClick(
            editor, Qt.MouseButton.LeftButton, pos=QPoint(5, 5))
        APP.processEvents()
        QApplication.sendEvent(editor, wheel(120))
        APP.processEvents()
        self.assertEqual(spin.value(), initial + 1)
        self.assertTrue(panel._auto_save_timer.isActive())

    def test_reset_defaults_emits_restored_modes_and_count(self):
        cfg = copy.deepcopy(pet_config.DEFAULT_CONFIG)
        cfg.update(classic_enabled=False, bongo_enabled=True, pet_count=3)
        panel = self._panel(cfg)
        counts = []
        classic = []
        bongo = []
        panel.pet_count_changed.connect(counts.append)
        panel.classic_enabled_changed.connect(classic.append)
        panel.bongo_enabled_changed.connect(bongo.append)
        with mock.patch.object(
            QMessageBox, "question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            panel._reset_defaults()
        self.assertEqual(counts, [1])
        self.assertEqual(classic, [True])
        self.assertEqual(bongo, [False])
        self.assertEqual(panel.cfg["classic_enabled"], True)
        self.assertEqual(panel.cfg["bongo_enabled"], False)
        self.assertEqual(panel.cfg["pet_count"], 1)

    def test_cancel_restores_bongo_and_mode_preview_values(self):
        cfg = copy.deepcopy(pet_config.DEFAULT_CONFIG)
        cfg.update(bongo_size=440, bongo_opacity=1.0, pet_count=2)
        panel = self._panel(cfg)
        panel.bongo_size.setValue(520)
        panel.bongo_opacity.setValue(60)
        panel.pet_count.blockSignals(True)
        panel.pet_count.setValue(4)
        panel.pet_count.blockSignals(False)
        panel.cfg.update(
            bongo_size=520, bongo_opacity=0.6, pet_count=4)
        sizes = []
        panel.bongo_size_changed.connect(sizes.append)
        panel._reject_restore()
        self.assertEqual(panel.cfg["bongo_size"], 440)
        self.assertEqual(panel.cfg["bongo_opacity"], 1.0)
        self.assertEqual(panel.cfg["pet_count"], 2)
        self.assertIn(440, sizes)

    def test_flush_auto_save_commits_pending_pet_count(self):
        panel = self._panel(embedded=True, auto_save=True)
        counts = []
        panel.pet_count_changed.connect(counts.append)
        panel.pet_count.setValue(2)
        panel.flush_auto_save()
        self.assertEqual(counts, [2])
        self.assertEqual(pet_config.load_config()["pet_count"], 2)

    def test_toggle_pet_respects_bongo_only_mode(self):
        class FakePet:
            def __init__(self):
                self.visible = False

            def isVisible(self):
                return self.visible

            def setVisible(self, value):
                self.visible = value

            def raise_(self):
                pass

        class FakeBongo:
            def __init__(self):
                self.visible = False

            def isVisible(self):
                return self.visible

            def set_enabled(self, on):
                self.visible = bool(on)

        labels = []
        fake = SimpleNamespace(
            cfg={"classic_enabled": False, "bongo_enabled": True},
            pet=FakePet(),
            extra_pets=[],
            bongo=FakeBongo(),
            act_visibility=SimpleNamespace(setText=labels.append),
        )
        fake.set_pet_visible = lambda vis: PetApp.set_pet_visible(fake, vis)
        fake._pet_modes_shown = lambda: PetApp._pet_modes_shown(fake)
        PetApp.set_pet_visible(fake, True)
        self.assertFalse(fake.pet.visible)
        self.assertTrue(fake.bongo.visible)
        self.assertEqual(labels[-1], "隐藏")

        PetApp.toggle_pet(fake)
        self.assertFalse(fake.bongo.visible)
        self.assertFalse(fake.pet.visible)
        self.assertEqual(labels[-1], "显示")


if __name__ == "__main__":
    unittest.main()

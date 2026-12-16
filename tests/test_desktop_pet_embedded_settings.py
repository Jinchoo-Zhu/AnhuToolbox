"""Tests for embedding desktop-pet settings in the settings center."""

from __future__ import annotations

import copy
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QDialog,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from anhutoolbox.desktop_pet import config as pet_config  # noqa: E402
from anhutoolbox.desktop_pet.app import PetApp  # noqa: E402
from anhutoolbox.desktop_pet.panels import SettingsDialog, ToggleSwitch  # noqa: E402
from anhutoolbox.ui.ui_tokens import (  # noqa: E402
    COLOR_PRIMARY,
    COLOR_SURFACE,
    COLOR_TEXT_SECONDARY,
)


APP = QApplication.instance() or QApplication([])


class DesktopPetEmbeddedSettingsTests(unittest.TestCase):
    def test_embedded_mode_hides_dialog_chrome_and_exposes_sections(self):
        with tempfile.TemporaryDirectory() as temp:
            pet_config.configure(data_dir=temp)
            host = QWidget()
            panel = SettingsDialog(
                copy.deepcopy(pet_config.DEFAULT_CONFIG),
                parent=host,
                embedded=True,
                auto_save=True,
            )
            try:
                self.assertFalse(panel.isWindow())
                self.assertIsNone(panel._header_widget)
                self.assertTrue(panel.tabs.tabBar().isHidden())
                self.assertTrue(panel._footer.isHidden())
                self.assertEqual(
                    [key for key, _label in panel.section_specs()],
                    [
                        "appearance",
                        "interaction",
                        "sense",
                        "ai",
                        "link_fx",
                        "plugins",
                    ],
                )
                self.assertTrue(panel.select_section("plugins"))
                self.assertEqual(panel.current_section_key(), "plugins")
                self.assertFalse(panel.select_section("about"))
                self.assertFalse(panel.select_section("pet_about"))
                self.assertFalse(panel.select_section("missing"))
            finally:
                panel.deleteLater()
                host.deleteLater()
                APP.processEvents()

    def test_embedded_mode_uses_neutral_theme_without_changing_pet_theme(self):
        with tempfile.TemporaryDirectory() as temp:
            pet_config.configure(data_dir=temp)
            cfg = copy.deepcopy(pet_config.DEFAULT_CONFIG)
            cfg["theme_color"] = "#ff96bb"
            cfg["dark_mode"] = True
            host = QWidget()
            panel = SettingsDialog(
                cfg,
                parent=host,
                embedded=True,
                auto_save=True,
            )
            try:
                style = panel.styleSheet().lower()
                self.assertNotIn("#ff96bb", style)
                self.assertIn(COLOR_SURFACE.lower(), style)
                self.assertIn(
                    COLOR_TEXT_SECONDARY.lower(),
                    panel.char_status.styleSheet().lower(),
                )
                switches = panel.findChildren(ToggleSwitch)
                self.assertTrue(switches)
                for switch in switches:
                    self.assertEqual(switch._accent.name(), COLOR_PRIMARY.lower())
                self.assertEqual(panel.cfg["theme_color"], "#ff96bb")
                self.assertTrue(panel.cfg["dark_mode"])

                panel.bubble_on.setChecked(not panel.bubble_on.isChecked())
                panel.flush_auto_save()
                saved = pet_config.load_config()
                self.assertEqual(saved["theme_color"], "#ff96bb")
                self.assertTrue(saved["dark_mode"])
            finally:
                panel.deleteLater()
                host.deleteLater()
                APP.processEvents()

    def test_embedded_auto_save_persists_and_supports_plugin_requests(self):
        with tempfile.TemporaryDirectory() as temp:
            pet_config.configure(data_dir=temp)
            host = QWidget()
            panel = SettingsDialog(
                copy.deepcopy(pet_config.DEFAULT_CONFIG),
                parent=host,
                embedded=True,
                auto_save=True,
            )
            saved = []
            launched = []
            panel.settings_saved.connect(lambda cfg: saved.append(cfg["size"]))
            panel.launch_plugin_requested.connect(launched.append)
            try:
                panel.size.setValue(133)
                self.assertTrue(panel._auto_save_timer.isActive())
                panel.flush_auto_save()
                self.assertEqual(pet_config.load_config()["size"], 133)
                self.assertEqual(saved, [133])

                panel._plugin_open("farm_game")
                self.assertEqual(launched, ["farm_game"])
                self.assertFalse(panel.isVisible())
                self.assertNotEqual(
                    panel.result(),
                    QDialog.DialogCode.Accepted,
                )
            finally:
                panel.deleteLater()
                host.deleteLater()
                APP.processEvents()

    def test_standalone_dialog_keeps_original_chrome(self):
        panel = SettingsDialog(copy.deepcopy(pet_config.DEFAULT_CONFIG))
        try:
            self.assertTrue(panel.isWindow())
            self.assertIsNotNone(panel._header_widget)
            self.assertFalse(panel.tabs.tabBar().isHidden())
            self.assertFalse(panel._footer.isHidden())
            self.assertNotEqual(panel.windowType(), Qt.WindowType.Widget)
            self.assertIn("about", [key for key, _label in panel.section_specs()])
            self.assertTrue(panel.select_section("about"))
            self.assertIn(
                pet_config.DEFAULT_THEME_COLOR.lower(),
                panel.styleSheet().lower(),
            )
            switches = panel.findChildren(ToggleSwitch)
            self.assertTrue(switches)
            for switch in switches:
                self.assertEqual(
                    switch._accent.name().lower(),
                    pet_config.DEFAULT_THEME_COLOR.lower(),
                )

            button_texts = {
                button.text() for button in panel.findChildren(QPushButton)
            }
            self.assertNotIn("更改主题色…", button_texts)
            for preset in (
                "默认蓝", "淡粉", "天蓝", "嫩绿", "暖黄", "薰衣草", "珊瑚红"
            ):
                self.assertNotIn(preset, button_texts)
            self.assertFalse(hasattr(panel, "theme_swatch"))
            self.assertTrue(hasattr(panel, "theme_radius"))
            self.assertTrue(hasattr(panel, "panel_opacity"))
            self.assertTrue(hasattr(panel, "pet_opacity"))
            panel._toggle_dark()
            self.assertIn(
                pet_config.DEFAULT_THEME_COLOR.lower(),
                panel.styleSheet().lower(),
            )
        finally:
            panel.deleteLater()
            APP.processEvents()

    def test_legacy_default_theme_migrates_without_overwriting_custom_theme(self):
        with tempfile.TemporaryDirectory() as temp:
            pet_config.configure(data_dir=temp)
            path = Path(temp, "config.json")
            path.write_text(
                json.dumps({"theme_color": "#ff96bb"}),
                encoding="utf-8",
            )
            loaded = pet_config.load_config()
            self.assertEqual(
                loaded["theme_color"],
                pet_config.DEFAULT_THEME_COLOR,
            )
            self.assertEqual(loaded["theme_color_schema"], 2)

            path.write_text(
                json.dumps({"theme_color": "#c55091"}),
                encoding="utf-8",
            )
            self.assertEqual(
                pet_config.load_config()["theme_color"],
                "#c55091",
            )

            path.write_text(
                json.dumps({
                    "theme_color": "#ff96bb",
                    "theme_color_schema": 2,
                }),
                encoding="utf-8",
            )
            self.assertEqual(
                pet_config.load_config()["theme_color"],
                "#ff96bb",
            )

    def test_embedded_appearance_removes_theme_presets_and_fits_sliders(self):
        with tempfile.TemporaryDirectory() as temp:
            pet_config.configure(data_dir=temp)
            host = QWidget()
            layout = QVBoxLayout(host)
            layout.setContentsMargins(0, 0, 0, 0)
            panel = SettingsDialog(
                copy.deepcopy(pet_config.DEFAULT_CONFIG),
                parent=host,
                embedded=True,
                auto_save=True,
            )
            layout.addWidget(panel)
            try:
                host.resize(560, 700)
                host.show()
                self.assertTrue(panel.select_section("appearance"))
                APP.processEvents()

                button_texts = {
                    button.text() for button in panel.findChildren(QPushButton)
                }
                self.assertNotIn("更改主题色…", button_texts)
                for preset in (
                    "默认蓝", "淡粉", "天蓝", "嫩绿", "暖黄", "薰衣草", "珊瑚红"
                ):
                    self.assertNotIn(preset, button_texts)
                self.assertFalse(hasattr(panel, "theme_swatch"))

                scroll = panel.tabs.currentWidget()
                self.assertIsInstance(scroll, QScrollArea)
                viewport = scroll.viewport()
                self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)
                for label in (
                    panel.theme_radius_label,
                    panel.panel_opacity_label,
                    panel.pet_opacity_label,
                ):
                    self.assertTrue(label.isVisible())
                    right = label.mapTo(
                        viewport, label.rect().topRight()
                    ).x()
                    self.assertLessEqual(right, viewport.width())

                panel.theme_radius.setValue(14)
                panel.panel_opacity.setValue(80)
                panel.pet_opacity.setValue(70)
                panel.flush_auto_save()

                saved = pet_config.load_config()
                self.assertEqual(saved["theme_radius"], 14)
                self.assertEqual(saved["panel_opacity"], 0.8)
                self.assertEqual(saved["pet_opacity"], 0.7)
            finally:
                panel.deleteLater()
                host.deleteLater()
                APP.processEvents()

    def test_pet_app_settings_open_the_unified_center_section(self):
        center = mock.Mock(return_value=True)
        host = SimpleNamespace(open_settings_center=center)
        pet_app = SimpleNamespace(host_window=host)

        PetApp.open_settings(pet_app, focus_tab="plugin")

        center.assert_called_once_with("pet_plugins")


if __name__ == "__main__":
    unittest.main()

"""Filename and capture-option behavior tests."""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QImage  # noqa: E402

from anhutoolbox.screenshot.image_io import (  # noqa: E402
    application_name_prefix,
    application_title_prefix,
    filename_stem,
    save_image,
    screenshot_filename,
    unique_screenshot_path,
)
from anhutoolbox.app.main_window import MainWindow  # noqa: E402


class FilenameTemplateTests(unittest.TestCase):
    def test_supported_placeholders_expand_in_local_time_fields(self) -> None:
        moment = datetime(2026, 12, 15, 2, 3, 4)
        self.assertEqual(
            filename_stem(
                "{year}-{month}-{day}_{hour}{minute}{second}",
                moment,
            ),
            "2026-12-15_020304",
        )
        self.assertEqual(
            screenshot_filename("JPEG", moment, template="截图_{date}_{time}"),
            "截图_20261215_020304.jpg",
        )

    def test_invalid_template_and_characters_fall_back_safely(self) -> None:
        moment = datetime(2026, 12, 15, 2, 3, 4)
        self.assertEqual(
            filename_stem("   ", moment),
            "截图_20261215_020304",
        )
        self.assertEqual(
            filename_stem("{missing}", moment),
            "截图_20261215_020304",
        )
        self.assertEqual(
            filename_stem('bad<>name:"/|?*', moment),
            "bad_name_",
        )

    def test_duplicate_template_names_get_stable_suffixes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            path = unique_screenshot_path(
                folder,
                "PNG",
                datetime(2026, 12, 15, 2, 3, 4),
                template="shot",
            )
            self.assertEqual(path.name, "shot.png")
            path.touch()
            second = unique_screenshot_path(
                folder,
                "PNG",
                datetime(2026, 12, 15, 2, 3, 4),
                template="shot",
            )
            self.assertEqual(second.name, "shot_2.png")

    def test_save_image_uses_configured_template(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            image = QImage(24, 18, QImage.Format.Format_ARGB32)
            image.fill(0xFF224466)
            path = save_image(
                image,
                directory,
                configured_dir=directory,
                image_format="PNG",
                filename_template="capture_{year}",
            )
            self.assertEqual(path.name, f"capture_{datetime.now().year}.png")
            self.assertTrue(path.is_file())

    def test_application_prefix_is_sanitized_and_applied_to_saved_name(self) -> None:
        self.assertEqual(
            application_name_prefix(str(Path("Program Files") / "Demo App.EXE")),
            "Demo App_",
        )
        self.assertEqual(
            application_name_prefix("bad<>name.exe"),
            "bad_name_",
        )
        self.assertEqual(application_name_prefix(".exe"), "")
        self.assertEqual(
            application_title_prefix("报表: 第四季度 / 草稿"),
            "报表_ 第四季度 _ 草稿_",
        )
        self.assertEqual(application_title_prefix("   "), "")

        with tempfile.TemporaryDirectory() as directory:
            image = QImage(24, 18, QImage.Format.Format_ARGB32)
            image.fill(0xFF224466)
            path = save_image(
                image,
                directory,
                configured_dir=directory,
                image_format="PNG",
                filename_template="capture_{year}",
                filename_prefix="Demo_",
            )
            self.assertEqual(
                path.name,
                f"Demo_capture_{datetime.now().year}.png",
            )
            self.assertTrue(path.is_file())

    def test_launch_capture_builds_tabs_and_uses_screenshot_controller(self) -> None:
        capture = Mock()
        fake = SimpleNamespace(
            _extra_tabs_built=False,
            _library_pages={},
        )

        def build_tabs() -> None:
            fake._extra_tabs_built = True
            fake._library_pages["screenshot"] = SimpleNamespace(
                controller=SimpleNamespace(capture_interactive=capture),
            )

        fake._build_extra_tabs = build_tabs
        MainWindow._capture_on_launch(fake)
        capture.assert_called_once_with()

    def test_launch_capture_is_scheduled_once_only_when_enabled(self) -> None:
        capture = Mock()
        fake = SimpleNamespace(_capture_on_launch=capture)
        with patch(
            "anhutoolbox.app.main_window.cfg.get",
            return_value=True,
        ), patch("anhutoolbox.app.main_window.QTimer.singleShot") as single_shot:
            MainWindow._maybe_start_capture_on_launch(fake)
            MainWindow._maybe_start_capture_on_launch(fake)
        single_shot.assert_called_once_with(0, capture)

        disabled = SimpleNamespace(_capture_on_launch=Mock())
        with patch(
            "anhutoolbox.app.main_window.cfg.get",
            return_value=False,
        ), patch("anhutoolbox.app.main_window.QTimer.singleShot") as single_shot:
            MainWindow._maybe_start_capture_on_launch(disabled)
        single_shot.assert_not_called()


if __name__ == "__main__":
    unittest.main()

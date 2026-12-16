"""Tests for the frozen-desktop color picker and clipboard integration."""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QPointF, QRect, Qt  # noqa: E402
from PySide6.QtGui import QColor, QImage  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from anhutoolbox.app import settings  # noqa: E402
from anhutoolbox.screenshot.controller import ScreenshotController  # noqa: E402
from anhutoolbox.screenshot.monitors import DesktopFrame  # noqa: E402
from anhutoolbox.screenshot.picker import (  # noqa: E402
    ColorPickerOverlay,
    format_picker_color,
    picker_magnifier_geometry,
)


def _image() -> QImage:
    image = QImage(80, 60, QImage.Format.Format_ARGB32)
    image.fill(QColor("#112233"))
    image.setPixelColor(12, 9, QColor("#0080FF"))
    return image


def _frame() -> DesktopFrame:
    return DesktopFrame(
        _image(),
        QRect(100, 50, 80, 60),
        (),
    )


class ColorPickerCoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_formats_hex_and_rgb(self) -> None:
        color = QColor(0, 128, 255)
        self.assertEqual(format_picker_color(color, "hex"), "#0080FF")
        self.assertEqual(
            format_picker_color(color, "rgb"),
            "rgb(0, 128, 255)",
        )

    def test_zoom_changes_rendered_magnifier_scale(self) -> None:
        low_cells, low_size = picker_magnifier_geometry(3)
        high_cells, high_size = picker_magnifier_geometry(20)
        self.assertEqual(low_size, low_cells * 3)
        self.assertEqual(high_size, high_cells * 20)
        self.assertNotEqual(low_cells, high_cells)
        self.assertGreaterEqual(low_size, 90)
        self.assertGreaterEqual(high_size, 90)

    def test_click_copies_pixel_color_and_emits_result(self) -> None:
        picker = ColorPickerOverlay(_frame(), output_format="hex")
        self.addCleanup(picker.cancel)
        picked = []
        picker.color_picked.connect(
            lambda value, color: picked.append((value, color)))
        picker.show()
        self.app.processEvents()
        picker._update_cursor(QPointF(12, 9))
        QTest.mouseClick(
            picker,
            Qt.MouseButton.LeftButton,
            pos=QPoint(12, 9),
        )
        self.assertEqual(len(picked), 1)
        self.assertEqual(picked[0][0], "#0080FF")
        self.assertEqual(picked[0][1].name(), "#0080ff")

    def test_right_click_cancels_without_picking(self) -> None:
        picker = ColorPickerOverlay(_frame())
        self.addCleanup(picker.cancel)
        picked = []
        canceled = []
        picker.color_picked.connect(lambda *args: picked.append(args))
        picker.canceled.connect(lambda: canceled.append(True))
        picker.show()
        self.app.processEvents()
        QTest.mouseClick(
            picker,
            Qt.MouseButton.RightButton,
            pos=QPoint(12, 9),
        )
        self.assertEqual(picked, [])
        self.assertEqual(canceled, [True])

    def test_live_picker_starts_stops_and_refreshes_before_sampling(self) -> None:
        frozen = _frame()
        live_image = QImage(80, 60, QImage.Format.Format_ARGB32)
        live_image.fill(QColor("#112233"))
        live_image.setPixelColor(12, 9, QColor("#FF00FF"))
        live = DesktopFrame(live_image, QRect(100, 50, 80, 60), ())
        use_live = False

        def provider() -> DesktopFrame:
            return live if use_live else frozen

        picker = ColorPickerOverlay(
            frozen,
            live=True,
            frame_provider=provider,
        )
        self.addCleanup(picker.cancel)
        picked = []
        picker.color_picked.connect(
            lambda value, color: picked.append((value, color)))
        with patch(
            "anhutoolbox.screenshot.picker.exclude_window_from_capture",
        ) as exclude:
            picker.show()
            self.app.processEvents()
        exclude.assert_called_once_with(picker)
        self.assertTrue(picker.live_refreshing)
        picker._live_timer.stop()
        use_live = True
        QTest.mouseClick(
            picker,
            Qt.MouseButton.LeftButton,
            pos=QPoint(12, 9),
        )
        self.assertEqual(picked[0][0], "#FF00FF")
        self.assertFalse(picker.isVisible())

        second = ColorPickerOverlay(
            frozen,
            live=True,
            frame_provider=provider,
        )
        self.addCleanup(second.cancel)
        with patch(
            "anhutoolbox.screenshot.picker.exclude_window_from_capture",
        ):
            second.show()
            self.app.processEvents()
            self.assertTrue(second.live_refreshing)
            second.hide()
            self.app.processEvents()
        self.assertFalse(second.live_refreshing)


class ColorPickerControllerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        settings.init(str(Path(self.temp.name) / "settings.json"))
        self.host = QWidget()
        self.host.resize(240, 160)
        self.addCleanup(self.host.close)
        self.host.show()
        self.app.processEvents()
        with patch(
            "anhutoolbox.screenshot.controller.ScreenshotHotkeys",
            return_value=None,
        ):
            self.controller = ScreenshotController(
                self.temp.name,
                parent=self.host,
            )
        self.addCleanup(self.controller.shutdown)

    def _wait_for(self, attribute: str, timeout: float = 2.0):
        deadline = time.monotonic() + timeout
        value = None
        while time.monotonic() < deadline:
            self.app.processEvents()
            value = getattr(self.controller, attribute)
            if value is not None:
                break
            time.sleep(0.01)
        return value

    def test_picker_copies_hex_and_restores_host(self) -> None:
        settings.set("screenshot.hide_toolbox_on_capture", True)
        with patch(
            "anhutoolbox.screenshot.controller.capture_virtual_desktop",
            return_value=_frame(),
        ):
            self.controller.pick_color()
            picker = self._wait_for("picker")
        self.assertIsNotNone(picker)
        self.assertFalse(self.host.isVisible())
        picker.color_picked.emit("#0080FF", QColor("#0080FF"))
        self.app.processEvents()
        self.assertEqual(
            QApplication.clipboard().text(),
            "#0080FF",
        )
        self.assertIsNone(self.controller.picker)
        self.assertTrue(self.host.isVisible())

    def test_rgb_setting_is_used_for_picker_output(self) -> None:
        settings.set("screenshot.picker_format", "rgb")
        with patch(
            "anhutoolbox.screenshot.controller.capture_virtual_desktop",
            return_value=_frame(),
        ):
            self.controller.pick_color()
            picker = self._wait_for("picker")
        self.assertIsNotNone(picker)
        self.assertEqual(picker.output_format, "rgb")
        picker.cancel()
        self.app.processEvents()
        self.assertTrue(self.host.isVisible())

    def test_live_picker_uses_controller_desktop_provider(self) -> None:
        settings.set("screenshot.picker_live", True)
        with patch(
            "anhutoolbox.screenshot.controller.capture_virtual_desktop",
            return_value=_frame(),
        ):
            self.controller.pick_color()
            picker = self._wait_for("picker")
        self.assertIsNotNone(picker)
        self.assertTrue(picker.live_refreshing)
        self.assertTrue(picker._live_enabled)
        self.assertIsNotNone(picker._live_frame_provider)
        picker.cancel()
        self.app.processEvents()
        self.assertTrue(self.host.isVisible())


if __name__ == "__main__":
    unittest.main()

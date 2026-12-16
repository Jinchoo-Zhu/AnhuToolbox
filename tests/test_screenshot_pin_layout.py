"""Pin sizing regressions for long clipboard content and small screens."""

from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSize  # noqa: E402
from PySide6.QtGui import QImage  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from anhutoolbox.screenshot.pin import (  # noqa: E402
    ImagePinWindow,
    PinManager,
    TextPinWindow,
)


APP = QApplication.instance() or QApplication([])


class TextPinLayoutTests(unittest.TestCase):
    def test_long_text_expands_initial_height(self) -> None:
        text = " ".join(f"片段{index}" for index in range(260))
        pin = TextPinWindow(text)
        try:
            self.assertGreater(pin.height(), 220)
            self.assertLessEqual(pin.height(), 520)
            self.assertLessEqual(pin.width(), 480)
        finally:
            pin.close()
            pin.deleteLater()
            APP.processEvents()

    def test_fit_initial_size_stays_inside_available_screen(self) -> None:
        screen = APP.primaryScreen()
        if screen is None:
            self.skipTest("没有可用的 Qt 屏幕")
        pin = TextPinWindow("\n".join(["文字贴图" * 20] * 80))
        try:
            pin.fit_initial_size(screen)
            available = screen.availableGeometry()
            self.assertLessEqual(
                pin.width(),
                max(180, int(available.width() * 0.72)),
            )
            self.assertLessEqual(
                pin.height(),
                max(120, int(available.height() * 0.72)),
            )
        finally:
            pin.close()
            pin.deleteLater()
            APP.processEvents()

    def test_text_pin_can_update_content_and_resize(self) -> None:
        pin = TextPinWindow("短文字")
        try:
            original_height = pin.height()
            changed = pin.update_text("\n".join(["较长的文字内容"] * 40))
            self.assertTrue(changed)
            self.assertFalse(pin.update_text(pin.text))
            self.assertGreater(pin.height(), original_height)
        finally:
            pin.close()
            pin.deleteLater()
            APP.processEvents()

    def test_image_pin_passes_snapshot_to_ocr_callback(self) -> None:
        calls: list[QImage] = []
        pin = ImagePinWindow(
            QImage(20, 20, QImage.Format.Format_ARGB32),
            ocr_callback=calls.append,
        )
        try:
            self.assertTrue(pin.request_ocr())
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0].size(), QSize(20, 20))
        finally:
            pin.close()
            pin.deleteLater()
            APP.processEvents()

    def test_manager_wires_ocr_callback(self) -> None:
        calls: list[QImage] = []
        manager = PinManager(image_ocr_callback=calls.append)
        try:
            pin = manager.show_image(
                QImage(24, 18, QImage.Format.Format_ARGB32))
            self.assertTrue(pin.request_ocr())
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0].size(), QSize(24, 18))
        finally:
            manager.close_all()
            APP.processEvents()


if __name__ == "__main__":
    unittest.main()

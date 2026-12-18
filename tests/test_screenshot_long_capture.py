"""Lifecycle regressions for scrolling long captures."""

from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QRect  # noqa: E402
from PySide6.QtGui import QColor, QImage  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from anhutoolbox.screenshot.long_capture import (  # noqa: E402
    LongCaptureController,
    LongCaptureHud,
    ScrollStitcher,
)


APP = QApplication.instance() or QApplication([])


def _frame() -> QImage:
    image = QImage(50, 40, QImage.Format.Format_ARGB32)
    image.fill(QColor("#336699"))
    return image


def _rows(*codes: int) -> QImage:
    image = QImage(
        50,
        len(codes),
        QImage.Format.Format_ARGB32,
    )
    for y, code in enumerate(codes):
        image.setPixelColor(0, y, QColor(code, code, code))
        for x in range(1, image.width()):
            image.setPixelColor(x, y, QColor(code, code, code))
    return image


class LongCaptureLifecycleTests(unittest.TestCase):
    def test_stitcher_prepends_new_rows_when_scrolling_up(self) -> None:
        stitcher = ScrollStitcher()
        initial_rows = list(range(10, 30))
        stitcher.append(_rows(*initial_rows))
        added = stitcher.prepend(_rows(7, 8, 9, *initial_rows[:18]))
        self.assertEqual(added, 3)
        self.assertEqual(stitcher.last_overlap, 18)
        image = stitcher.finish()
        self.assertEqual(
            [image.pixelColor(0, y).red() for y in range(image.height())],
            [7, 8, 9, *initial_rows],
        )

    def test_direction_controls_scroll_sign_and_hud_toggle(self) -> None:
        notches: list[int] = []
        controller = LongCaptureController(
            QRect(100, 120, 50, 40),
            frame_provider=lambda _region: _frame(),
            scroll_sender=notches.append,
            cursor_getter=lambda: QPoint(5, 6),
            cursor_mover=lambda _point: None,
            focuser=lambda _point: None,
            direction="down",
        )
        hud = LongCaptureHud(QImage(), direction="down")
        changes: list[str] = []
        locked: list[bool] = []
        hud.direction_changed.connect(changes.append)
        controller.direction_locked.connect(lambda: locked.append(True))
        controller.direction_locked.connect(hud.lock_direction)
        self.addCleanup(hud.close)
        try:
            controller.start()
            controller._timer.stop()
            hud._direction_button.click()
            self.assertEqual(changes, ["up"])
            self.assertTrue(controller.set_direction("up"))
            self.assertEqual(controller.direction, "up")
            controller._send_scroll()
            self.assertEqual(notches, [5])
            self.assertEqual(locked, [True])
            self.assertFalse(hud._direction_button.isEnabled())
            self.assertFalse(controller.set_direction("down"))
            controller._send_scroll()
            self.assertEqual(notches, [5, 5])
        finally:
            controller.stop()
            controller.deleteLater()
            APP.processEvents()

    def test_scroll_error_fails_once_without_finished_image(self) -> None:
        region = QRect(100, 120, 50, 40)
        moves: list[QPoint] = []
        failures: list[str] = []
        finished: list[QImage] = []

        def fail_scroll(_notches: int) -> None:
            raise OSError("scroll unavailable")

        controller = LongCaptureController(
            region,
            frame_provider=lambda _region: _frame(),
            scroll_sender=fail_scroll,
            cursor_getter=lambda: QPoint(5, 6),
            cursor_mover=moves.append,
            focuser=lambda _point: None,
            interval_ms=150,
            max_frames=3,
        )
        try:
            controller.failed.connect(failures.append)
            controller.finished.connect(finished.append)
            controller.start()
            self.assertTrue(controller.running)
            QTest.qWait(220)
            self.assertFalse(controller.running)
            self.assertEqual(failures, ["scroll unavailable"])
            self.assertEqual(finished, [])
            self.assertEqual(moves[-1], QPoint(5, 6))
        finally:
            controller.cancel()
            controller.deleteLater()
            APP.processEvents()

    def test_cancel_stops_pending_frame_capture(self) -> None:
        region = QRect(100, 120, 50, 40)
        frames = 0
        moves: list[QPoint] = []
        failures: list[str] = []
        finished: list[QImage] = []

        def provide(_region: QRect) -> QImage:
            nonlocal frames
            frames += 1
            return _frame()

        controller = LongCaptureController(
            region,
            frame_provider=provide,
            scroll_sender=lambda _notches: None,
            cursor_getter=lambda: QPoint(5, 6),
            cursor_mover=moves.append,
            focuser=lambda _point: None,
            interval_ms=150,
            max_frames=3,
        )
        try:
            controller.failed.connect(failures.append)
            controller.finished.connect(finished.append)
            controller.start()
            QTest.qWait(180)
            controller.cancel()
            QTest.qWait(200)
            self.assertEqual(frames, 1)
            self.assertEqual(failures, [])
            self.assertEqual(finished, [])
            self.assertFalse(controller.running)
            self.assertEqual(moves[-1], QPoint(5, 6))
        finally:
            controller.cancel()
            controller.deleteLater()
            APP.processEvents()


class LongCaptureProgressTests(unittest.TestCase):
    def test_progress_emits_latest_frame_instead_of_stitched_canvas(self) -> None:
        frames = [
            _rows(*range(10, 50)),
            _rows(*range(50, 90)),
        ]
        index = 0

        def provide(_region: QRect) -> QImage:
            nonlocal index
            frame = frames[min(index, len(frames) - 1)]
            index += 1
            return frame

        controller = LongCaptureController(
            QRect(0, 0, 50, 40),
            frame_provider=provide,
            scroll_sender=lambda _notches: None,
            cursor_getter=lambda: QPoint(5, 6),
            cursor_mover=lambda _point: None,
            focuser=lambda _point: None,
            interval_ms=150,
            max_frames=5,
        )
        progress: list[tuple[QImage, int]] = []
        controller.progress.connect(
            lambda image, rows: progress.append((QImage(image), rows)))
        self.addCleanup(controller.deleteLater)
        self.addCleanup(APP.processEvents)
        try:
            controller.start()
            controller._timer.stop()
            controller._capture_frame()
            controller._timer.stop()
            self.assertEqual(len(progress), 2)
            self.assertGreater(controller._stitcher.row_count, 40)
            self.assertEqual(progress[0][0].height(), 40)
            self.assertEqual(progress[1][0].height(), 40)
            self.assertEqual(progress[1][1], controller._stitcher.row_count)
        finally:
            controller.stop()
            APP.processEvents()


if __name__ == "__main__":
    unittest.main()

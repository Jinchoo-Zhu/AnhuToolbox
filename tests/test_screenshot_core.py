# -*- coding: utf-8 -*-
"""Screenshot models, annotation, hotkey, monitor, and pin regressions."""

import ctypes
import math
import os
import tempfile
import unittest
from ctypes import wintypes
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtCore import QByteArray, QPoint, QPointF, QRect, QSize
from PySide6.QtGui import QColor, QImage, QPixmap
from PySide6.QtTest import QSignalSpy
from PySide6.QtWidgets import QApplication

from anhutoolbox.app import settings
from anhutoolbox.desktop_pet import winapi
from anhutoolbox.screenshot.annotation import Annotation, compose_selection
from anhutoolbox.screenshot.hotkeys import (
    HotkeyParseError,
    HotkeyBinding,
    ScreenshotHotkeys,
    parse_hotkey,
)
from anhutoolbox.screenshot.image_io import (
    ScreenshotSaveError,
    save_image,
)
from anhutoolbox.screenshot.long_capture import (
    LongCaptureController,
    ScrollStitcher,
)
from anhutoolbox.screenshot.models import (
    AnnotationTool,
    CaptureIntent,
    MonitorSpec,
)
from anhutoolbox.screenshot.monitors import (
    DesktopFrame,
    capture_virtual_desktop,
    logical_point_to_physical,
    physical_point_to_logical,
    physical_rect_to_logical,
)
from anhutoolbox.screenshot.overlay import CaptureOverlay
from anhutoolbox.screenshot.ocr import (
    OcrLine,
    OcrResult,
    OcrWord,
    _line_from_winrt,
    _ocr_scale,
    _OcrImageGeometry,
    _prepare_ocr_image,
    clean_ocr_text,
    ocr_table,
    recognize_image,
)
from anhutoolbox.screenshot.pin import ImagePinWindow, PinManager


APP = QApplication.instance() or QApplication([])


def make_image(width=160, height=120):
    image = QImage(width, height, QImage.Format.Format_ARGB32)
    image.fill(QColor("#F8FAFC"))
    return image


class _FakeCaptureScreen:
    def __init__(
        self,
        name: str,
        geometry: QRect,
        native_size: QSize,
        ratio: float,
        color: QColor,
    ) -> None:
        self._name = name
        self._geometry = QRect(geometry)
        self._native_size = QSize(native_size)
        self._ratio = float(ratio)
        self._color = QColor(color)

    def name(self) -> str:
        return self._name

    def geometry(self) -> QRect:
        return QRect(self._geometry)

    def devicePixelRatio(self) -> float:
        return self._ratio

    def grabWindow(self, _window_id=0) -> QPixmap:
        pixmap = QPixmap(self._native_size)
        pixmap.fill(self._color)
        pixmap.setDevicePixelRatio(self._ratio)
        return pixmap


class AnnotationTests(unittest.TestCase):
    def test_rectangle_and_arrow_change_only_the_composed_selection(self):
        source = make_image()
        rectangle = Annotation(
            AnnotationTool.RECTANGLE,
            [QPointF(18, 18), QPointF(90, 70)],
            color="#E11D48",
            width=4,
        )
        arrow = Annotation(
            AnnotationTool.ARROW,
            [QPointF(35, 95), QPointF(135, 35)],
            color="#2563EB",
            width=4,
        )
        composed = compose_selection(
            source, QRect(0, 0, 160, 120), [rectangle, arrow])
        self.assertNotEqual(
            composed.pixelColor(18, 18).name(),
            source.pixelColor(18, 18).name(),
        )
        self.assertEqual(
            composed.pixelColor(4, 4).name(),
            source.pixelColor(4, 4).name(),
        )

    def test_mosaic_and_spotlight_paint_inside_annotation_bounds(self):
        source = QImage(180, 120, QImage.Format.Format_ARGB32)
        for y in range(source.height()):
            for x in range(source.width()):
                source.setPixelColor(x, y, QColor(x * 3 % 255, y * 5 % 255, 80))
        mosaic = Annotation(
            AnnotationTool.MOSAIC,
            [QPointF(10, 10), QPointF(90, 70)],
        )
        spotlight = Annotation(
            AnnotationTool.SPOTLIGHT,
            [QPointF(100, 18), QPointF(165, 90)],
        )
        composed = compose_selection(
            source, QRect(0, 0, 180, 120), [mosaic, spotlight])
        self.assertNotEqual(
            composed.pixelColor(14, 14), source.pixelColor(14, 14))
        self.assertNotEqual(
            composed.pixelColor(102, 20), source.pixelColor(102, 20))

    def test_translated_annotation_keeps_geometry_and_style(self):
        annotation = Annotation(
            AnnotationTool.LINE,
            [QPointF(1, 2), QPointF(20, 30)],
            color="#22C55E",
            width=8,
            line_style="dash",
        )
        translated = annotation.translated(QPointF(10, 15))
        self.assertEqual(translated.points[0], QPointF(11, 17))
        self.assertEqual(translated.points[1], QPointF(30, 45))
        self.assertEqual(translated.width, 8)
        self.assertEqual(translated.line_style, "dash")


class OverlayTests(unittest.TestCase):
    def tearDown(self):
        APP.processEvents()

    def test_complete_returns_composed_image_and_source_region(self):
        image = make_image(320, 240)
        frame = DesktopFrame(image, QRect(-100, 20, 320, 240), ())
        overlay = CaptureOverlay(frame)
        try:
            overlay._set_selection(QRect(20, 30, 100, 80))
            overlay._annotations.append(
                Annotation(
                    AnnotationTool.RECTANGLE,
                    [QPointF(25, 35), QPointF(80, 70)],
                    color="#E11D48",
                )
            )
            spy = QSignalSpy(overlay.completed)
            overlay._complete(CaptureIntent.COPY)
            self.assertEqual(spy.count(), 1)
            result = spy.at(0)[0]
            self.assertEqual(result.image.size().width(), 100)
            self.assertEqual(result.image.size().height(), 80)
            self.assertEqual(result.source_image.size().width(), 100)
            self.assertEqual(result.bounds, QRect(-80, 50, 100, 80))
            self.assertEqual(result.intent, CaptureIntent.COPY)
        finally:
            overlay.deleteLater()
            APP.processEvents()

    def test_undo_redo_and_delete_annotation(self):
        overlay = CaptureOverlay(
            DesktopFrame(make_image(), QRect(0, 0, 160, 120), ()))
        try:
            overlay._set_selection(QRect(10, 10, 120, 90))
            annotation = Annotation(
                AnnotationTool.NUMBER,
                [QPointF(30, 30), QPointF(30, 30)],
                number=1,
            )
            overlay._checkpoint()
            overlay._annotations.append(annotation)
            overlay._selected_annotation = annotation
            overlay._on_annotation_action("undo")
            self.assertEqual(overlay.annotations, ())
            overlay._on_annotation_action("redo")
            self.assertEqual(len(overlay.annotations), 1)
            overlay._selected_annotation = overlay.annotations[0]
            self.assertTrue(overlay._delete_selected_annotation())
            self.assertEqual(overlay.annotations, ())
        finally:
            overlay.deleteLater()
            APP.processEvents()


class CoordinateAndHotkeyTests(unittest.TestCase):
    def test_scaled_monitor_keeps_native_pixels_for_export(self):
        screen = _FakeCaptureScreen(
            "native-150",
            QRect(0, 0, 100, 80),
            QSize(150, 120),
            1.5,
            QColor("#F8FAFC"),
        )
        frame = capture_virtual_desktop([screen])
        self.assertEqual(frame.image.size(), QSize(100, 80))
        self.assertEqual(len(frame.native_monitors), 1)
        native = frame.native_monitors[0].image
        self.assertEqual(native.size(), QSize(150, 120))
        native.fill(QColor("#2563EB"))
        native.setPixelColor(15, 30, QColor("#F97316"))

        image, scale_x, scale_y = frame.capture_native_selection(
            QRect(10, 20, 40, 30)
        )

        self.assertEqual(image.size(), QSize(60, 45))
        self.assertEqual((scale_x, scale_y), (1.5, 1.5))
        self.assertEqual(
            image.pixelColor(0, 0).name(),
            "#f97316",
        )

    def test_cross_monitor_mixed_dpi_uses_highest_scale(self):
        frame = capture_virtual_desktop([
            _FakeCaptureScreen(
                "left-150",
                QRect(0, 0, 100, 100),
                QSize(150, 150),
                1.5,
                QColor("#EF4444"),
            ),
            _FakeCaptureScreen(
                "right-125",
                QRect(100, 0, 120, 100),
                QSize(150, 125),
                1.25,
                QColor("#2563EB"),
            ),
        ])

        image, scale_x, scale_y = frame.capture_native_selection(
            QRect(80, 10, 60, 40)
        )

        self.assertEqual(image.size(), QSize(90, 60))
        self.assertEqual((scale_x, scale_y), (1.5, 1.5))
        self.assertEqual(image.pixelColor(10, 10).name(), "#ef4444")
        self.assertEqual(image.pixelColor(60, 10).name(), "#2563eb")

    def test_overlay_exports_scaled_annotations_at_native_resolution(self):
        frame = capture_virtual_desktop([
            _FakeCaptureScreen(
                "native-150",
                QRect(0, 0, 100, 80),
                QSize(150, 120),
                1.5,
                QColor("#F8FAFC"),
            )
        ])
        overlay = CaptureOverlay(frame)
        try:
            overlay._set_selection(QRect(10, 20, 40, 30))
            overlay._annotations.append(
                Annotation(
                    AnnotationTool.RECTANGLE,
                    [QPointF(12, 22), QPointF(42, 42)],
                    color="#E11D48",
                    width=4,
                    filled=True,
                )
            )
            spy = QSignalSpy(overlay.completed)
            overlay._complete(CaptureIntent.COPY)
            result = spy.at(0)[0]
            self.assertEqual(result.image.size(), QSize(60, 45))
            self.assertEqual(result.source_image.size(), QSize(60, 45))
            self.assertAlmostEqual(result.image.devicePixelRatio(), 1.5)
            self.assertEqual(result.bounds, QRect(10, 20, 40, 30))
            self.assertEqual(
                result.image.pixelColor(4, 4).name(),
                "#e11d48",
            )
        finally:
            overlay.deleteLater()
            APP.processEvents()

    def test_mixed_dpi_monitor_conversion(self):
        monitors = (
            MonitorSpec(
                "left",
                QRect(0, 0, 1280, 720),
                QRect(0, 0, 1920, 1080),
                1.5,
            ),
            MonitorSpec(
                "right",
                QRect(1280, 0, 1024, 768),
                QRect(1920, 0, 1280, 960),
                1.25,
            ),
        )
        self.assertEqual(
            physical_point_to_logical(
                monitors, QPoint(2880, 600)),
            QPoint(2048, 480),
        )
        self.assertEqual(
            logical_point_to_physical(
                monitors, QPoint(2048, 480)),
            QPoint(2880, 600),
        )
        self.assertEqual(
            physical_rect_to_logical(
                monitors, QRect(1920, 0, 1280, 960)),
            QRect(1280, 0, 1024, 768),
        )

    def test_hotkey_parser_allows_function_keys_only_without_modifiers(self):
        self.assertEqual(parse_hotkey("F1"), (0, 0x70))
        self.assertEqual(parse_hotkey("Ctrl+Shift+R"), (0x6, ord("R")))
        with self.assertRaises(HotkeyParseError):
            parse_hotkey("A")

    def test_empty_hotkey_disables_binding(self):
        hotkeys = ScreenshotHotkeys(APP)
        try:
            errors = hotkeys.sync([
                HotkeyBinding("capture", ""),
                HotkeyBinding("ocr", "   "),
            ])
            self.assertEqual(errors, {})
            self.assertEqual(hotkeys.registered_actions, ())
        finally:
            hotkeys.shutdown()

    def test_native_hotkey_filter_accepts_qt_byte_array_event_type(self):
        hotkeys = ScreenshotHotkeys(APP)
        try:
            hotkeys._registered[hotkeys.FIRST_ID] = "capture"
            triggered = QSignalSpy(hotkeys.triggered)
            message = wintypes.MSG()
            message.message = winapi.WM_HOTKEY
            message.wParam = hotkeys.FIRST_ID
            handled = hotkeys._filter.nativeEventFilter(
                QByteArray(b"windows_generic_MSG"),
                ctypes.addressof(message),
            )
            self.assertEqual(handled, (True, 0))
            self.assertEqual(triggered.count(), 1)
            self.assertEqual(triggered.at(0), ["capture"])
        finally:
            hotkeys.shutdown()


class OcrAndLongCaptureTests(unittest.TestCase):
    def test_clean_ocr_text_removes_spaces_around_chinese_punctuation(self):
        self.assertEqual(
            clean_ocr_text(
                "默认格式、 目录、\n"
                "标注样式， 选区吸附。\n"
                "（ 测试 ）\n"
                "Name, Age"
            ),
            "默认格式、目录、\n"
            "标注样式，选区吸附。\n"
            "（测试）\n"
            "Name, Age",
        )

    def test_ocr_geometry_maps_processed_rectangles_to_source_pixels(self):
        geometry = _OcrImageGeometry(
            width=100,
            height=80,
            scale_x=4.0,
            scale_y=4.0,
            padding=16,
        )
        self.assertEqual(
            geometry.map_rect(QRect(56, 36, 80, 40)),
            QRect(10, 5, 20, 10),
        )
        self.assertEqual(
            geometry.map_rect(QRect(16, 16, 400, 320)),
            QRect(0, 0, 100, 80),
        )
        self.assertTrue(geometry.map_rect(QRect(0, 0, 4, 4)).isNull())
        self.assertEqual(
            _ocr_scale(60, 30),
            4.0,
        )
        self.assertLessEqual(
            _ocr_scale(1920, 1080),
            math.sqrt(12_000_000 / (1920 * 1080)),
        )
        dimension_scale = (10_000 - 32) / 12_000
        self.assertAlmostEqual(
            _ocr_scale(12_000, 100),
            dimension_scale,
        )

    def test_prepare_ocr_image_upscales_grayscale_and_composites_alpha(self):
        with tempfile.TemporaryDirectory() as temporary:
            source_path = Path(temporary) / "transparent.png"
            Image.new(
                "RGBA",
                (60, 30),
                (0, 0, 0, 0),
            ).save(source_path)
            prepared_path, geometry = _prepare_ocr_image(str(source_path))
            try:
                self.assertEqual(geometry.width, 60)
                self.assertEqual(geometry.height, 30)
                self.assertEqual(geometry.scale_x, 4.0)
                self.assertEqual(geometry.scale_y, 4.0)
                self.assertEqual(geometry.padding, 16)
                with Image.open(prepared_path) as prepared:
                    self.assertEqual(prepared.mode, "L")
                    self.assertEqual(
                        prepared.size,
                        (60 * 4 + 32, 30 * 4 + 32),
                    )
                    self.assertEqual(prepared.getpixel((0, 0)), 255)
                    self.assertEqual(prepared.getpixel((100, 80)), 255)
            finally:
                try:
                    os.remove(prepared_path)
                except OSError:
                    pass

    def test_line_from_winrt_uses_configured_coordinate_geometry(self):
        geometry = _OcrImageGeometry(
            width=100,
            height=80,
            scale_x=4.0,
            scale_y=4.0,
            padding=16,
        )
        raw = SimpleNamespace(
            text="测试",
            words=(
                SimpleNamespace(
                    text="测试",
                    bounding_rect=SimpleNamespace(
                        x=56,
                        y=36,
                        width=80,
                        height=40,
                    ),
                ),
            ),
        )
        line = _line_from_winrt(raw, geometry)
        self.assertEqual(line.rect, QRect(10, 5, 20, 10))
        self.assertEqual(line.words[0].rect, QRect(10, 5, 20, 10))

    def test_recognize_image_preprocesses_and_removes_its_temp_file(self):
        image = QImage(120, 48, QImage.Format.Format_ARGB32)
        image.fill(QColor(0, 0, 0, 0))
        observed = {}

        async def fake_recognize(path, language, geometry=None):
            observed["path"] = path
            observed["language"] = language
            observed["geometry"] = geometry
            with Image.open(path) as prepared:
                observed["mode"] = prepared.mode
                observed["size"] = prepared.size
                observed["background"] = prepared.getpixel((100, 100))
            return OcrResult(text="识别结果", language="zh-Hans-CN"), (
                "zh-Hans-CN"
            )

        with patch(
            "anhutoolbox.screenshot.ocr._recognize_image_bytes",
            fake_recognize,
        ):
            result = recognize_image(image, "zh-Hans-CN")

        self.assertEqual(result.text, "识别结果")
        self.assertEqual(observed["language"], "zh-Hans-CN")
        self.assertEqual(observed["mode"], "L")
        self.assertEqual(observed["size"], (120 * 4 + 32, 48 * 4 + 32))
        self.assertEqual(observed["background"], 255)
        self.assertFalse(Path(observed["path"]).exists())

    def test_ocr_table_requires_and_formats_aligned_columns(self):
        lines = (
            OcrLine(
                "名称 数量",
                QRect(0, 0, 200, 24),
                (
                    OcrWord("名称", QRect(10, 0, 60, 24)),
                    OcrWord("数量", QRect(120, 0, 50, 24)),
                ),
            ),
            OcrLine(
                "交换机 12",
                QRect(0, 30, 200, 24),
                (
                    OcrWord("交换机", QRect(10, 30, 70, 24)),
                    OcrWord("12", QRect(120, 30, 30, 24)),
                ),
            ),
        )
        markdown, tsv = ocr_table(lines)
        self.assertIn("| 名称 | 数量 |", markdown)
        self.assertIn("| 交换机 | 12 |", markdown)
        self.assertEqual(tsv.splitlines()[1], "交换机\t12")

    def test_scroll_stitcher_uses_overlap_and_skips_duplicate(self):
        source = QImage(100, 2000, QImage.Format.Format_ARGB32)
        for y in range(source.height()):
            color = QColor.fromRgb((y * 2654435761) & 0xFFFFFF)
            for x in range(source.width()):
                source.setPixelColor(x, y, color)
        stitcher = ScrollStitcher()
        self.assertEqual(
            stitcher.append(source.copy(0, 0, 100, 1000)), 1000)
        self.assertEqual(
            stitcher.append(source.copy(0, 700, 100, 1000)), 700)
        self.assertEqual(
            stitcher.append(source.copy(0, 1400, 100, 600)), 300)
        self.assertEqual(stitcher.append(source.copy(0, 1400, 100, 600)), 0)
        result = stitcher.finish()
        self.assertEqual(result.size().width(), 100)
        self.assertEqual(result.height(), 2000)
        self.assertEqual(
            result.pixelColor(50, 1500),
            source.pixelColor(50, 1500),
        )

    def test_long_capture_moves_to_region_and_restores_cursor(self):
        region = QRect(100, 120, 50, 40)
        moves = []
        focused = []
        scrolls = []
        controller = LongCaptureController(
            region,
            frame_provider=lambda _region: make_image(50, 40),
            scroll_sender=scrolls.append,
            cursor_getter=lambda: QPoint(5, 6),
            cursor_mover=moves.append,
            focuser=focused.append,
            max_frames=3,
        )
        try:
            controller.start()
            self.assertTrue(controller.running)
            self.assertEqual(moves, [region.center()])
            self.assertEqual(focused, [region.center()])
            controller._send_scroll()
            self.assertEqual(scrolls, [-5])
            self.assertEqual(moves[-1], region.center())
            controller.stop()
            self.assertEqual(moves[-1], QPoint(5, 6))
        finally:
            controller.deleteLater()
            APP.processEvents()


class PinAndPersistenceTests(unittest.TestCase):
    def test_image_pin_zoom_preserves_aspect_ratio(self):
        pin = ImagePinWindow(make_image(800, 400))
        try:
            pin.set_zoom(0.25)
            self.assertAlmostEqual(pin.width(), 206, delta=2)
            self.assertAlmostEqual(pin.height(), 106, delta=2)
        finally:
            pin.close()
            pin.deleteLater()
            APP.processEvents()

    def test_save_image_uses_explicit_target(self):
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp, "capture.png")
            saved = save_image(
                make_image(20, 10),
                temp,
                target=target,
            )
            self.assertEqual(saved, target.resolve())
            self.assertTrue(target.is_file())
            self.assertGreater(target.stat().st_size, 20)

    def test_explicit_suffix_controls_written_image_format(self):
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp, "capture.png")
            save_image(
                make_image(20, 10),
                temp,
                image_format="JPEG",
                target=target,
            )
            self.assertTrue(target.read_bytes().startswith(b"\x89PNG"))
            with self.assertRaises(ScreenshotSaveError):
                save_image(
                    make_image(20, 10),
                    temp,
                    target=Path(temp, "capture.gif"),
                )

    def test_new_pin_exits_hidden_mode_and_honors_shadow_setting(self):
        manager = PinManager()
        try:
            first = manager.show_text("第一条")
            self.assertTrue(manager.toggle_visible())
            self.assertFalse(first.isVisible())
            second = manager.show_text(
                "第二条", shadow=False)
            self.assertFalse(manager.hidden)
            self.assertTrue(first.isVisible())
            self.assertTrue(second.isVisible())
            self.assertFalse(second._shadow)
        finally:
            manager.close_all()
            APP.processEvents()

    def test_screenshot_defaults_are_migrated(self):
        with tempfile.TemporaryDirectory() as temp:
            settings.init(str(Path(temp, "settings.json")))
            self.assertTrue(settings.get("screenshot.auto_copy"))
            self.assertEqual(settings.get("screenshot.hotkey_capture"), "F1")
            self.assertEqual(settings.get("screenshot.record_fps"), 30)


if __name__ == "__main__":
    unittest.main()

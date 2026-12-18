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
from unittest.mock import MagicMock, patch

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
    OcrError,
    OcrLine,
    OcrResult,
    OcrWord,
    _lines_from_rapidocr_output,
    _line_from_winrt,
    _ocr_scale,
    _OcrImageGeometry,
    _prepare_ocr_image,
    _prepare_rapidocr_image,
    _rapidocr_scale,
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

    def test_text_bubble_paints_background_and_separate_text_color(self):
        source = make_image(220, 120)
        text = Annotation(
            AnnotationTool.TEXT,
            [QPointF(30, 60), QPointF(30, 60)],
            color="#FFEE00",
            background_color="#1D4ED8",
            text="测试",
            font_size=36,
            bold=True,
            shadow=False,
            outline=False,
        )
        bubble = text.text_bubble_rect()
        self.assertGreater(
            bubble.width(),
            text.text_bounds().width(),
        )
        self.assertGreater(
            bubble.height(),
            text.text_bounds().height(),
        )
        composed = compose_selection(
            source, QRect(0, 0, 220, 120), [text])
        background = composed.pixelColor(
            int(bubble.left()) + 2,
            int(bubble.center().y()),
        )
        self.assertEqual(
            background.rgb(),
            QColor("#1D4ED8").rgb(),
        )
        yellow = QColor("#FFEE00")
        yellow_pixels = sum(
            composed.pixelColor(x, y).rgb() == yellow.rgb()
            for y in range(composed.height())
            for x in range(composed.width())
        )
        self.assertGreater(yellow_pixels, 10)
        self.assertEqual(
            text.translated(QPointF(5, 7)).background_color,
            "#1D4ED8",
        )
        self.assertEqual(
            text.scaled_to_canvas(
                QPointF(), 1.5, 1.5).background_color,
            "#1D4ED8",
        )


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

    def test_hotkey_sync_retries_only_failed_binding(self):
        user32 = MagicMock()
        user32.RegisterHotKey.side_effect = [True, False, True]
        hotkeys = ScreenshotHotkeys(APP)
        bindings = [
            HotkeyBinding("capture", "F1"),
            HotkeyBinding("pin", "F2"),
        ]
        try:
            with (
                patch(
                    "anhutoolbox.screenshot.hotkeys.winapi.IS_WINDOWS",
                    True,
                ),
                patch(
                    "anhutoolbox.screenshot.hotkeys.ctypes.windll.user32",
                    user32,
                ),
            ):
                first = hotkeys.sync(bindings)
                self.assertIn("pin", first)
                self.assertNotIn("capture", first)
                self.assertEqual(hotkeys.registered_actions, ("capture",))
                user32.UnregisterHotKey.reset_mock()

                second = hotkeys.sync(bindings)
                self.assertEqual(second, {})
                self.assertEqual(
                    hotkeys.registered_actions,
                    ("capture", "pin"),
                )
                user32.UnregisterHotKey.assert_not_called()
                self.assertEqual(user32.RegisterHotKey.call_count, 3)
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
        self.assertEqual(
            _ocr_scale(399, 389),
            1.5,
        )
        self.assertAlmostEqual(
            _ocr_scale(229, 44),
            400 / 229,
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

    def test_rapidocr_preprocessing_keeps_rgb_and_upscales_small_crops(self):
        with tempfile.TemporaryDirectory() as temporary:
            source_path = Path(temporary) / "transparent.png"
            Image.new(
                "RGBA",
                (60, 30),
                (0, 0, 0, 0),
            ).save(source_path)
            prepared, geometry = _prepare_rapidocr_image(str(source_path))
            self.assertEqual(prepared.mode, "RGB")
            self.assertEqual(prepared.size, (120, 60))
            self.assertEqual(prepared.getpixel((10, 10)), (255, 255, 255))
            self.assertEqual(geometry.width, 60)
            self.assertEqual(geometry.height, 30)
            self.assertEqual(geometry.scale_x, 2.0)
            self.assertEqual(geometry.scale_y, 2.0)
            self.assertEqual(geometry.padding, 0)
        self.assertEqual(_rapidocr_scale(312, 26), 2.0)
        self.assertEqual(_rapidocr_scale(1920, 1080), 1.0)

    def test_rapidocr_lines_preserve_mixed_text_and_table_columns(self):
        geometry = _OcrImageGeometry(
            width=320,
            height=80,
            scale_x=2.0,
            scale_y=2.0,
            padding=0,
        )
        mixed = SimpleNamespace(
            boxes=[
                [[2, 4], [18, 4], [18, 28], [2, 28]],
                [[16, 4], [180, 4], [180, 28], [16, 28]],
                [[174, 4], [300, 4], [300, 28], [174, 28]],
            ],
            txts=(
                "2、",
                "MySQL-更新文档及安装包",
                "(mysql8和navicat17)",
            ),
            scores=(0.99, 0.99, 0.99),
        )
        lines = _lines_from_rapidocr_output(mixed, geometry)
        self.assertEqual(
            lines[0].text,
            "2、MySQL-更新文档及安装包 (mysql8和navicat17)",
        )

        table = SimpleNamespace(
            boxes=[
                [[20, 10], [70, 10], [70, 30], [20, 30]],
                [[120, 10], [160, 10], [160, 30], [120, 30]],
                [[20, 50], [90, 50], [90, 70], [20, 70]],
                [[120, 50], [150, 50], [150, 70], [120, 70]],
            ],
            txts=("名称", "数量", "交换机", "12"),
            scores=(0.99, 0.99, 0.99, 0.99),
        )
        table_lines = _lines_from_rapidocr_output(table, geometry)
        markdown, tsv = ocr_table(table_lines)
        self.assertIn("| 名称 | 数量 |", markdown)
        self.assertEqual(tsv.splitlines()[1], "交换机\t12")

    def test_rapidocr_lines_remove_duplicate_overlapping_boundary_token(self):
        geometry = _OcrImageGeometry(
            width=230,
            height=40,
            scale_x=2.0,
            scale_y=2.0,
            padding=0,
        )
        output = SimpleNamespace(
            boxes=[
                [[5, 8], [80, 11], [78, 49], [3, 46]],
                [[118, 6], [313, 6], [313, 53], [118, 53]],
                [[290, 8], [421, 8], [421, 53], [290, 52]],
                [[3, 46], [105, 45], [105, 79], [3, 79]],
                [[123, 48], [211, 48], [211, 79], [123, 79]],
            ],
            txts=(
                "作者：",
                "Jinchoo Zhu | J",
                "Jerry Lyu",
                "版本号：",
                "V1.2.2",
            ),
            scores=(0.99, 0.99, 0.99, 0.99, 0.99),
            word_results=(
                (
                    ("作", 0.99, [[15, 8], [37, 9], [36, 47], [14, 46]]),
                    ("者", 0.99, [[40, 9], [61, 10], [59, 48], [39, 47]]),
                    ("：", 0.99, [[61, 10], [79, 11], [78, 49], [59, 48]]),
                ),
                (
                    ("Jinchoo", 0.99, [[122, 6], [223, 6], [223, 53], [122, 53]]),
                    ("Zhu", 0.99, [[231, 6], [278, 6], [278, 53], [231, 53]]),
                    ("|", 0.99, [[286, 6], [301, 6], [301, 53], [286, 53]]),
                    ("J", 0.99, [[302, 6], [313, 6], [313, 53], [302, 53]]),
                ),
                (
                    ("Jerry", 0.99, [[301, 8], [359, 8], [359, 53], [301, 53]]),
                    ("Lyu", 0.99, [[368, 8], [411, 8], [411, 53], [368, 53]]),
                ),
                (
                    ("版", 0.99, [[9, 45], [34, 45], [34, 80], [9, 80]]),
                    ("本", 0.99, [[37, 45], [61, 45], [61, 80], [37, 80]]),
                    ("号", 0.99, [[61, 45], [84, 45], [84, 80], [61, 80]]),
                    ("：", 0.99, [[84, 45], [105, 45], [105, 80], [84, 80]]),
                ),
                (
                    ("V1.2.2", 0.99, [[135, 48], [203, 48], [203, 79], [135, 79]]),
                ),
            ),
        )

        lines = _lines_from_rapidocr_output(output, geometry)

        self.assertEqual(
            lines[0].text,
            "作者：Jinchoo Zhu | Jerry Lyu",
        )
        self.assertEqual(lines[1].text, "版本号：V1.2.2")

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

    def test_recognize_image_uses_rapidocr_primary(self):
        image = QImage(120, 48, QImage.Format.Format_ARGB32)
        image.fill(QColor(0, 0, 0, 0))
        observed = {}

        class FakeEngine:
            def __call__(self, prepared, **kwargs):
                observed["mode"] = prepared.mode
                observed["size"] = prepared.size
                observed["return_word_box"] = kwargs.get("return_word_box")
                return SimpleNamespace(
                    boxes=[
                        [[20, 10], [70, 10], [70, 30], [20, 30]],
                        [[120, 10], [160, 10], [160, 30], [120, 30]],
                        [[20, 50], [90, 50], [90, 70], [20, 70]],
                        [[120, 50], [150, 50], [150, 70], [120, 70]],
                    ],
                    txts=("名称", "数量", "交换机", "12"),
                    scores=(0.99, 0.99, 0.99, 0.99),
                )

        with (
            patch(
                "anhutoolbox.screenshot.ocr._get_rapidocr_engine",
                return_value=FakeEngine(),
            ),
            patch(
                "anhutoolbox.screenshot.ocr._recognize_image_bytes",
            ) as windows_recognize,
        ):
            result = recognize_image(image)

        self.assertEqual(result.engine, "rapidocr")
        self.assertEqual(result.text, "名称数量\n交换机 12")
        self.assertEqual(result.language, "zh-Hans-CN")
        self.assertIn("| 名称 | 数量 |", result.table_markdown)
        self.assertEqual(result.table_tsv.splitlines()[1], "交换机\t12")
        self.assertEqual(observed["mode"], "RGB")
        self.assertEqual(observed["size"], (240, 96))
        self.assertTrue(observed["return_word_box"])
        windows_recognize.assert_not_called()

    def test_recognize_image_falls_back_to_windows_on_rapidocr_error(self):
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

        with (
            patch(
                "anhutoolbox.screenshot.ocr._recognize_with_rapidocr",
                side_effect=RuntimeError("rapidocr model missing"),
            ),
            patch(
                "anhutoolbox.screenshot.ocr._recognize_image_bytes",
                fake_recognize,
            ),
        ):
            result = recognize_image(image, "zh-Hans-CN")

        self.assertEqual(result.text, "识别结果")
        self.assertEqual(result.engine, "windows")
        self.assertIn("rapidocr model missing", result.warnings[-1])
        self.assertEqual(observed["language"], "zh-Hans-CN")
        self.assertEqual(observed["mode"], "L")
        self.assertEqual(observed["size"], (432, 192))
        self.assertEqual(observed["background"], 255)
        self.assertFalse(Path(observed["path"]).exists())

    def test_recognize_image_reports_both_engine_failures(self):
        image = QImage(40, 20, QImage.Format.Format_ARGB32)
        image.fill(QColor("white"))
        with (
            patch(
                "anhutoolbox.screenshot.ocr._recognize_with_rapidocr",
                side_effect=RuntimeError("模型缺失"),
            ),
            patch(
                "anhutoolbox.screenshot.ocr._recognize_image_bytes",
                side_effect=OcrError("系统未安装语言包"),
            ),
        ):
            with self.assertRaisesRegex(
                OcrError,
                "内置 OCR 不可用",
            ):
                recognize_image(image)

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


class HighDpiNativeSamplingTests(unittest.TestCase):
    def test_native_color_and_magnifier_use_native_pixels_when_scaled(self):
        screen = _FakeCaptureScreen(
            "scaled-150",
            QRect(0, 0, 100, 80),
            QSize(150, 120),
            1.5,
            QColor("#0000FF"),
        )
        frame = capture_virtual_desktop([screen])
        native = frame.native_monitors[0].image
        native.setPixelColor(16, 16, QColor("#FF00FF"))
        point = QPoint(11, 11)
        self.assertEqual(
            frame.color_at_local(point).name(),
            "#ff00ff",
        )
        source_image, source, ratio = frame.magnifier_source(point, 11)
        self.assertEqual(source_image.size(), native.size())
        self.assertEqual(source_image.pixelColor(16, 16).name(), "#ff00ff")
        self.assertEqual(source.width() % 2, 1)
        self.assertEqual(
            source_image.pixelColor(
                source.center()).name(),
            "#ff00ff",
        )

        from anhutoolbox.screenshot.picker import ColorPickerOverlay

        picker = ColorPickerOverlay(frame)
        self.assertEqual(picker.color_at(point).name(), "#ff00ff")

    def test_paint_desktop_prefers_native_monitor_images(self):
        screen = _FakeCaptureScreen(
            "scaled-150",
            QRect(0, 0, 100, 80),
            QSize(150, 120),
            1.5,
            QColor("#2563EB"),
        )
        frame = capture_virtual_desktop([screen])
        target = QImage(
            100, 80, QImage.Format.Format_ARGB32_Premultiplied)
        target.fill(QColor("#000000"))
        from PySide6.QtGui import QPainter

        painter = QPainter(target)
        self.assertTrue(frame.paint_desktop(painter))
        painter.end()
        self.assertNotEqual(
            target.pixelColor(50, 40).name(),
            "#000000",
        )


if __name__ == "__main__":
    unittest.main()

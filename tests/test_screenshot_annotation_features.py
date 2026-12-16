"""Property coverage for non-destructive annotation rendering."""

from __future__ import annotations

import os
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPointF, QRect  # noqa: E402
from PySide6.QtGui import QColor, QImage  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from anhutoolbox.screenshot.annotation import (  # noqa: E402
    Annotation,
    compose_selection,
)
from anhutoolbox.screenshot.models import AnnotationTool  # noqa: E402


APP = QApplication.instance() or QApplication([])


def _source() -> QImage:
    image = QImage(120, 120, QImage.Format.Format_ARGB32)
    for y in range(120):
        for x in range(120):
            image.setPixelColor(
                x,
                y,
                QColor((x * 7) % 256, (y * 11) % 256, (x * y) % 256),
            )
    return image


class AnnotationPropertyTests(unittest.TestCase):
    def test_mosaic_width_changes_pixel_block_size(self) -> None:
        source = _source()
        selection = QRect(0, 0, 120, 120)
        points = [QPointF(20, 20), QPointF(100, 100)]
        low = Annotation(
            AnnotationTool.MOSAIC,
            list(points),
            width=4,
        )
        high = Annotation(
            AnnotationTool.MOSAIC,
            list(points),
            width=20,
        )
        low_image = compose_selection(source, selection, [low])
        high_image = compose_selection(source, selection, [high])
        self.assertNotEqual(low_image, high_image)

    def test_spotlight_outline_width_is_applied(self) -> None:
        source = _source()
        selection = QRect(0, 0, 120, 120)
        points = [QPointF(30, 30), QPointF(90, 90)]
        thin = Annotation(
            AnnotationTool.SPOTLIGHT,
            list(points),
            width=2,
        )
        thick = Annotation(
            AnnotationTool.SPOTLIGHT,
            list(points),
            width=12,
        )
        self.assertNotEqual(
            compose_selection(source, selection, [thin]),
            compose_selection(source, selection, [thick]),
        )

    def test_lens_width_controls_magnification(self) -> None:
        source = _source()
        selection = QRect(0, 0, 120, 120)
        points = [QPointF(20, 20), QPointF(100, 100)]
        low = Annotation(
            AnnotationTool.LENS,
            list(points),
            width=4,
        )
        high = Annotation(
            AnnotationTool.LENS,
            list(points),
            width=12,
        )
        self.assertNotEqual(
            compose_selection(source, selection, [low]),
            compose_selection(source, selection, [high]),
        )

    def test_text_shadow_and_outline_are_independent_options(self) -> None:
        source = _source()
        selection = QRect(0, 0, 120, 120)
        common = {
            "tool": AnnotationTool.TEXT,
            "points": [QPointF(22, 68)],
            "text": "Aa",
            "font_size": 28,
        }
        plain = compose_selection(
            source,
            selection,
            [Annotation(**common, shadow=False, outline=False)],
        )
        shadow = compose_selection(
            source,
            selection,
            [Annotation(**common, shadow=True, outline=False)],
        )
        outline = compose_selection(
            source,
            selection,
            [Annotation(**common, shadow=False, outline=True)],
        )
        self.assertNotEqual(plain, shadow)
        self.assertNotEqual(plain, outline)

    def test_uniform_arrow_keeps_constant_shaft_and_survives_transform(self) -> None:
        source = _source()
        selection = QRect(0, 0, 120, 120)
        points = [QPointF(20, 60), QPointF(100, 60)]
        tapered = Annotation(
            AnnotationTool.ARROW,
            list(points),
            width=8,
            uniform_arrow=False,
        )
        uniform = Annotation(
            AnnotationTool.ARROW,
            list(points),
            width=8,
            uniform_arrow=True,
        )
        self.assertNotEqual(
            compose_selection(source, selection, [tapered]),
            compose_selection(source, selection, [uniform]),
        )
        self.assertTrue(
            uniform.translated(QPointF(3, 4)).uniform_arrow,
        )

    def test_text_style_survives_geometry_transforms(self) -> None:
        annotation = Annotation(
            AnnotationTool.TEXT,
            [QPointF(20, 40), QPointF(20, 40)],
            text="样式",
            bold=False,
            italic=True,
            shadow=False,
            outline=True,
        )
        translated = annotation.translated(QPointF(4, 5))
        scaled = annotation.scaled_to_canvas(QPointF(0, 0), 2.0, 2.0)
        for transformed in (translated, scaled):
            self.assertFalse(transformed.bold)
            self.assertTrue(transformed.italic)
            self.assertFalse(transformed.shadow)
            self.assertTrue(transformed.outline)

        fake_font = Mock()
        fake_metrics = Mock()
        fake_metrics.lineSpacing.return_value = 30.0
        fake_path = Mock()
        with patch(
            "anhutoolbox.screenshot.annotation.QFont",
            return_value=fake_font,
        ) as font_class, patch(
            "anhutoolbox.screenshot.annotation.QFontMetricsF",
            return_value=fake_metrics,
        ), patch(
            "anhutoolbox.screenshot.annotation.QPainterPath",
            return_value=fake_path,
        ):
            annotation._paint_text(Mock(), QColor("#FFFFFF"))
        font_class.assert_called_once_with("Microsoft YaHei UI", 24)
        fake_font.setBold.assert_called_once_with(False)
        fake_font.setItalic.assert_called_once_with(True)


if __name__ == "__main__":
    unittest.main()

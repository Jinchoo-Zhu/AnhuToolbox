"""Tests for editing annotations on an existing image pin."""

from __future__ import annotations

import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPointF, Qt  # noqa: E402
from PySide6.QtGui import QColor, QImage  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialog  # noqa: E402

from anhutoolbox.screenshot.annotation import Annotation  # noqa: E402
from anhutoolbox.screenshot.image_editor import (  # noqa: E402
    ImageAnnotationEditor,
    _rotate_point_about,
)
from anhutoolbox.screenshot.models import AnnotationTool  # noqa: E402
from anhutoolbox.screenshot.pin import (  # noqa: E402
    ImagePinWindow,
    PinManager,
    TextPinWindow,
)


APP = QApplication.instance() or QApplication([])


def _solid_image(
    width: int = 120,
    height: int = 80,
    color: str = "#FFFFFF",
    *,
    pixel_ratio: float = 1.0,
) -> QImage:
    image = QImage(
        width,
        height,
        QImage.Format.Format_ARGB32_Premultiplied,
    )
    image.fill(QColor(color))
    image.setDevicePixelRatio(pixel_ratio)
    return image


class ImageAnnotationEditorTests(unittest.TestCase):
    def _new_dialog(self, image: QImage) -> ImageAnnotationEditor:
        dialog = ImageAnnotationEditor(image)
        dialog.resize(900, 680)
        dialog.show()
        APP.processEvents()
        self.addCleanup(self._close_dialog, dialog)
        return dialog

    @staticmethod
    def _close_dialog(dialog: ImageAnnotationEditor) -> None:
        dialog.close()
        dialog.deleteLater()
        APP.processEvents()

    def test_editor_exposes_all_screenshot_annotation_tools(self) -> None:
        dialog = self._new_dialog(_solid_image())
        available = set(dialog.toolbar._tool_buttons)
        expected = {
            AnnotationTool.RECTANGLE,
            AnnotationTool.ELLIPSE,
            AnnotationTool.LINE,
            AnnotationTool.ARROW,
            AnnotationTool.PEN,
            AnnotationTool.MARKER,
            AnnotationTool.MOSAIC,
            AnnotationTool.TEXT,
            AnnotationTool.NUMBER,
            AnnotationTool.SPOTLIGHT,
            AnnotationTool.LENS,
            AnnotationTool.STAR,
        }
        self.assertEqual(expected, available)
        self.assertIs(
            dialog.canvas.current_tool,
            AnnotationTool.RECTANGLE,
        )
        self.assertTrue(
            dialog.toolbar._tool_buttons[
                AnnotationTool.RECTANGLE
            ].isChecked()
        )

    def test_image_editor_hides_recognize_text_action(self) -> None:
        dialog = self._new_dialog(_solid_image())
        button, _tooltip = dialog.toolbar._image_action_buttons["ocr"]
        self.assertEqual(button.text(), "识别文字")
        self.assertTrue(button.isHidden())
        self.assertTrue(dialog.toolbar.close_button.isHidden())
        self.assertTrue(dialog.toolbar.confirm_button.isHidden())
        self.assertFalse(
            dialog.toolbar.undo_button.icon().isNull())
        self.assertFalse(
            dialog.toolbar._tool_buttons[
                AnnotationTool.RECTANGLE
            ].icon().isNull())

    def test_drag_draw_exports_annotated_image_at_original_pixel_ratio(
        self,
    ) -> None:
        original = _solid_image(pixel_ratio=1.5)
        dialog = self._new_dialog(original)
        dialog.select_tool(AnnotationTool.RECTANGLE)
        canvas = dialog.canvas
        start = canvas.image_to_widget(QPointF(10.0, 10.0)).toPoint()
        end = canvas.image_to_widget(QPointF(70.0, 50.0)).toPoint()
        QTest.mousePress(
            canvas,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
            start,
        )
        QTest.mouseMove(canvas, end)
        QTest.mouseRelease(
            canvas,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
            end,
        )
        APP.processEvents()

        self.assertEqual(canvas.annotation_count, 1)
        dialog.accept()
        edited = dialog.edited_image()
        self.assertEqual(edited.size(), original.size())
        self.assertAlmostEqual(edited.devicePixelRatio(), 1.5)
        self.assertNotEqual(edited.pixel(10, 30), original.pixel(10, 30))
        self.assertEqual(dialog.result(), ImageAnnotationEditor.DialogCode.Accepted)

    def test_all_annotation_kinds_render_in_the_pin_editor(self) -> None:
        original = _solid_image(360, 240, color="#E2E8F0")
        dialog = self._new_dialog(original)
        annotations = (
            Annotation(
                AnnotationTool.RECTANGLE,
                [QPointF(12, 12), QPointF(46, 34)],
            ),
            Annotation(
                AnnotationTool.ELLIPSE,
                [QPointF(56, 12), QPointF(90, 34)],
            ),
            Annotation(
                AnnotationTool.LINE,
                [QPointF(100, 12), QPointF(132, 34)],
            ),
            Annotation(
                AnnotationTool.ARROW,
                [QPointF(142, 12), QPointF(174, 34)],
            ),
            Annotation(
                AnnotationTool.PEN,
                [QPointF(184, 12), QPointF(196, 24), QPointF(210, 16)],
            ),
            Annotation(
                AnnotationTool.MARKER,
                [QPointF(220, 14), QPointF(252, 26)],
            ),
            Annotation(
                AnnotationTool.MOSAIC,
                [QPointF(20, 60), QPointF(90, 108)],
            ),
            Annotation(
                AnnotationTool.TEXT,
                [QPointF(110, 82), QPointF(110, 82)],
                text="贴图编辑",
                font_size=22,
                outline=True,
            ),
            Annotation(
                AnnotationTool.NUMBER,
                [QPointF(270, 80), QPointF(270, 80)],
                number=1,
            ),
            Annotation(
                AnnotationTool.SPOTLIGHT,
                [QPointF(40, 130), QPointF(120, 200)],
            ),
            Annotation(
                AnnotationTool.LENS,
                [QPointF(150, 130), QPointF(230, 200)],
            ),
            Annotation(
                AnnotationTool.STAR,
                [QPointF(270, 130), QPointF(330, 190)],
            ),
        )
        for annotation in annotations:
            dialog.add_annotation(annotation)
        dialog.accept()
        edited = dialog.edited_image()
        self.assertEqual(edited.size(), original.size())
        changed = sum(
            edited.pixel(x, y) != original.pixel(x, y)
            for y in range(0, edited.height(), 4)
            for x in range(0, edited.width(), 4)
        )
        self.assertGreater(changed, 20)

    def test_text_tool_uses_configured_style(self) -> None:
        original = _solid_image(360, 240, color="#E2E8F0")
        dialog = ImageAnnotationEditor(
            original,
            text_bold=False,
            text_italic=True,
            text_shadow=False,
            text_outline=True,
        )
        dialog.resize(900, 680)
        dialog.show()
        APP.processEvents()
        self.addCleanup(self._close_dialog, dialog)
        dialog.select_tool(AnnotationTool.TEXT)
        canvas = dialog.canvas
        point = canvas.image_to_widget(QPointF(70.0, 80.0)).toPoint()
        QTest.mouseClick(
            canvas,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
            point,
        )
        editor = canvas._text_editor
        self.assertIsNotNone(editor)
        editor.setPlainText("样式文字")
        self.assertTrue(canvas.commit_text_editor())
        APP.processEvents()
        self.assertEqual(canvas.annotation_count, 1)
        annotation = canvas.annotations[0]
        self.assertFalse(annotation.bold)
        self.assertTrue(annotation.italic)
        self.assertFalse(annotation.shadow)
        self.assertTrue(annotation.outline)
        self.assertEqual(annotation.text, "样式文字")
        self.assertTrue(annotation.background_color)

    def test_text_editor_is_inline_and_double_click_edits_in_place(self) -> None:
        original = _solid_image(360, 240, color="#E2E8F0")
        dialog = self._new_dialog(original)
        dialog.select_tool(AnnotationTool.TEXT)
        canvas = dialog.canvas
        point = canvas.image_to_widget(QPointF(70.0, 80.0)).toPoint()
        QTest.mouseClick(
            canvas,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
            point,
        )
        editor = canvas._text_editor
        self.assertIsNotNone(editor)
        self.assertIn("background: #e11d48", editor.styleSheet())
        editor.setPlainText("原位文字")
        APP.processEvents()
        self.assertTrue(canvas.commit_text_editor())
        self.assertEqual(canvas.annotation_count, 1)
        annotation = canvas.annotations[0]
        self.assertEqual(annotation.background_color, "#E11D48")
        self.assertEqual(annotation.color, "#FFFFFF")

        center = canvas.image_to_widget(
            annotation.text_bubble_rect().center(),
        ).toPoint()
        QTest.mouseDClick(
            canvas,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
            center,
        )
        APP.processEvents()
        editor = canvas._text_editor
        self.assertIsNotNone(editor)
        self.assertEqual(editor.toPlainText(), "原位文字")
        self.assertIn("background: #e11d48", editor.styleSheet())
        editor.setPlainText("直接修改")
        self.assertTrue(canvas.commit_text_editor())
        APP.processEvents()
        self.assertEqual(canvas.annotation_count, 1)
        self.assertEqual(canvas.annotations[0].text, "直接修改")
        self.assertEqual(
            canvas.annotations[0].background_color,
            "#E11D48",
        )

    def test_clicking_blank_area_creates_separate_text_annotations(self) -> None:
        dialog = self._new_dialog(_solid_image(360, 240))
        dialog.select_tool(AnnotationTool.TEXT)
        canvas = dialog.canvas
        APP.processEvents()

        def click(x, y):
            point = canvas.image_to_widget(QPointF(x, y)).toPoint()
            QTest.mouseClick(
                canvas,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
                point,
            )
            APP.processEvents()

        click(70, 80)
        self.assertIsNotNone(canvas._text_editor)
        self.assertEqual(canvas._text_editor.toPlainText(), "")
        canvas._text_editor.setPlainText("第一段")
        APP.processEvents()

        click(230, 160)
        self.assertEqual(
            [item.text for item in canvas.annotations],
            ["第一段"],
        )
        self.assertIsNotNone(canvas._text_editor)
        self.assertEqual(canvas._text_editor.toPlainText(), "")

        canvas._text_editor.setPlainText("第二段")
        APP.processEvents()
        click(280, 60)
        self.assertEqual(
            [item.text for item in canvas.annotations],
            ["第一段", "第二段"],
        )
        self.assertIsNotNone(canvas._text_editor)
        self.assertEqual(canvas._text_editor.toPlainText(), "")

    def test_editor_uses_configured_tool_and_undo_shortcuts(self) -> None:
        original = _solid_image(360, 240, color="#E2E8F0")
        dialog = ImageAnnotationEditor(
            original,
            editor_shortcuts={
                "rect": "R",
                "ellipse": "E",
            },
        )
        dialog.resize(900, 680)
        dialog.show()
        APP.processEvents()
        self.addCleanup(self._close_dialog, dialog)
        canvas = dialog.canvas
        canvas.setFocus()
        QTest.keyClick(canvas, Qt.Key.Key_R)
        APP.processEvents()
        self.assertEqual(canvas.current_tool, AnnotationTool.RECTANGLE)
        start = canvas.image_to_widget(QPointF(20.0, 20.0)).toPoint()
        end = canvas.image_to_widget(QPointF(80.0, 60.0)).toPoint()
        QTest.mousePress(
            canvas,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
            start,
        )
        QTest.mouseMove(canvas, end)
        QTest.mouseRelease(
            canvas,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
            end,
        )
        self.assertEqual(canvas.annotation_count, 1)
        QTest.keyClick(
            canvas,
            Qt.Key.Key_Z,
            Qt.KeyboardModifier.ControlModifier,
        )
        self.assertEqual(canvas.annotation_count, 0)

    def test_undo_redo_and_delete(self) -> None:
        dialog = self._new_dialog(_solid_image())
        dialog.add_annotation(
            Annotation(
                tool=AnnotationTool.RECTANGLE,
                points=[QPointF(10, 10), QPointF(40, 30)],
                color="#EF4444",
            )
        )
        dialog.add_annotation(
            Annotation(
                tool=AnnotationTool.ELLIPSE,
                points=[QPointF(50, 15), QPointF(90, 45)],
                color="#22C55E",
            ),
            select=True,
        )
        canvas = dialog.canvas
        self.assertEqual(canvas.annotation_count, 2)
        self.assertTrue(canvas.delete_selected())
        self.assertEqual(canvas.annotation_count, 1)
        self.assertTrue(canvas.undo())
        self.assertEqual(canvas.annotation_count, 2)
        self.assertTrue(canvas.redo())
        self.assertEqual(canvas.annotation_count, 1)
        self.assertTrue(canvas.undo())
        self.assertTrue(canvas.selected_annotation is not None)

    def test_direct_border_drag_moves_an_existing_annotation_and_undoes(
        self,
    ) -> None:
        dialog = self._new_dialog(_solid_image())
        dialog.add_annotation(
            Annotation(
                tool=AnnotationTool.RECTANGLE,
                points=[QPointF(20, 20), QPointF(60, 50)],
                color="#EF4444",
            )
        )
        canvas = dialog.canvas
        start = canvas.image_to_widget(QPointF(30, 20)).toPoint()
        end = canvas.image_to_widget(QPointF(50, 38)).toPoint()
        QTest.mousePress(
            canvas,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
            start,
        )
        QTest.mouseMove(canvas, end)
        QTest.mouseRelease(
            canvas,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
            end,
        )
        APP.processEvents()
        moved = canvas.annotations[0].start
        self.assertGreater(moved.x(), 20.0)
        self.assertGreater(moved.y(), 20.0)
        self.assertTrue(canvas.undo())
        restored = canvas.annotations[0].start
        self.assertAlmostEqual(restored.x(), 20.0)
        self.assertAlmostEqual(restored.y(), 20.0)

    def test_selected_annotation_resizes_from_handle_and_undoes(
        self,
    ) -> None:
        dialog = self._new_dialog(_solid_image())
        dialog.add_annotation(
            Annotation(
                tool=AnnotationTool.RECTANGLE,
                points=[QPointF(20, 20), QPointF(60, 50)],
                color="#EF4444",
            ),
            select=True,
        )
        canvas = dialog.canvas
        start = canvas.image_to_widget(QPointF(60, 50)).toPoint()
        end = canvas.image_to_widget(QPointF(90, 70)).toPoint()
        QTest.mousePress(
            canvas,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
            start,
        )
        QTest.mouseMove(canvas, end)
        QTest.mouseRelease(
            canvas,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
            end,
        )
        APP.processEvents()
        resized = canvas.annotations[0].geometry_bounds()
        self.assertAlmostEqual(resized.left(), 20.0)
        self.assertAlmostEqual(resized.top(), 20.0)
        self.assertAlmostEqual(resized.right(), 90.0, delta=0.2)
        self.assertAlmostEqual(resized.bottom(), 70.0, delta=0.2)
        self.assertTrue(canvas.undo())
        restored = canvas.annotations[0].geometry_bounds()
        self.assertAlmostEqual(restored.width(), 40.0)
        self.assertAlmostEqual(restored.height(), 30.0)

    def test_rotated_annotation_resize_uses_rotation_local_coordinates(
        self,
    ) -> None:
        dialog = self._new_dialog(_solid_image())
        annotation = Annotation(
            tool=AnnotationTool.RECTANGLE,
            points=[QPointF(30, 30), QPointF(70, 50)],
            color="#EF4444",
            rotation=90,
        )
        dialog.add_annotation(annotation, select=True)
        canvas = dialog.canvas
        center = annotation.rotation_bounds().center()
        start_point = canvas._selection_handle_points(annotation)[2]
        target_local = QPointF(80, 55)
        target_point = _rotate_point_about(
            target_local, center, annotation.rotation)
        start = canvas.image_to_widget(start_point).toPoint()
        end = canvas.image_to_widget(target_point).toPoint()
        QTest.mousePress(
            canvas,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
            start,
        )
        QTest.mouseMove(canvas, end)
        QTest.mouseRelease(
            canvas,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
            end,
        )
        APP.processEvents()
        bounds = canvas.annotations[0].geometry_bounds()
        self.assertAlmostEqual(bounds.width(), 50.0, delta=1.5)
        self.assertAlmostEqual(bounds.height(), 25.0, delta=1.5)
        self.assertAlmostEqual(canvas.annotations[0].rotation, 90.0)

    def test_annotation_resize_tracks_each_mouse_move_without_accumulating(
        self,
    ) -> None:
        dialog = self._new_dialog(_solid_image())
        dialog.add_annotation(
            Annotation(
                tool=AnnotationTool.RECTANGLE,
                points=[QPointF(20, 20), QPointF(60, 50)],
                color="#EF4444",
            ),
            select=True,
        )
        canvas = dialog.canvas
        start = canvas.image_to_widget(QPointF(60, 50)).toPoint()
        QTest.mousePress(
            canvas,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
            start,
        )
        for image_point in (
            QPointF(90, 65),
            QPointF(110, 75),
            QPointF(75, 60),
            QPointF(100, 70),
        ):
            target = canvas.image_to_widget(image_point).toPoint()
            QTest.mouseMove(canvas, target)
            APP.processEvents()
            bounds = canvas.annotations[0].geometry_bounds()
            self.assertAlmostEqual(bounds.right(), image_point.x(), delta=0.8)
            self.assertAlmostEqual(bounds.bottom(), image_point.y(), delta=0.8)
        QTest.mouseRelease(
            canvas,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
            canvas.image_to_widget(QPointF(100, 70)).toPoint(),
        )
        APP.processEvents()

    def test_selected_annotation_rotates_and_snaps_to_right_angle(self) -> None:
        dialog = self._new_dialog(_solid_image())
        dialog.add_annotation(
            Annotation(
                tool=AnnotationTool.RECTANGLE,
                points=[QPointF(20, 20), QPointF(60, 50)],
                color="#EF4444",
            ),
            select=True,
        )
        canvas = dialog.canvas
        center = QPointF(40, 35)
        rotation_point = canvas._rotation_handle_point(
            canvas._selected()
        )
        assert rotation_point is not None
        distance = abs(rotation_point.y() - center.y())
        target = QPointF(center.x() + distance, center.y())
        start = canvas.image_to_widget(rotation_point).toPoint()
        end = canvas.image_to_widget(target).toPoint()
        QTest.mousePress(
            canvas,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
            start,
        )
        QTest.mouseMove(canvas, end)
        QTest.mouseRelease(
            canvas,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
            end,
        )
        APP.processEvents()
        self.assertAlmostEqual(canvas.annotations[0].rotation, 90.0)
        self.assertTrue(canvas.undo())
        self.assertAlmostEqual(canvas.annotations[0].rotation, 0.0)

    def test_legacy_select_tool_falls_back_to_rectangle(self) -> None:
        dialog = self._new_dialog(_solid_image())
        dialog.select_tool(AnnotationTool.SELECT)
        self.assertIs(
            dialog.canvas.current_tool,
            AnnotationTool.RECTANGLE,
        )
        self.assertTrue(
            dialog.toolbar._tool_buttons[
                AnnotationTool.RECTANGLE
            ].isChecked()
        )

    def test_hovering_outline_and_handles_shows_move_and_resize_cursors(
        self,
    ) -> None:
        dialog = self._new_dialog(_solid_image())
        dialog.add_annotation(
            Annotation(
                tool=AnnotationTool.RECTANGLE,
                points=[QPointF(20, 20), QPointF(60, 50)],
                color="#EF4444",
            )
        )
        canvas = dialog.canvas
        border = canvas.image_to_widget(QPointF(30, 20)).toPoint()
        QTest.mouseMove(canvas, border)
        APP.processEvents()
        self.assertEqual(
            canvas.cursor().shape(),
            Qt.CursorShape.SizeAllCursor,
        )

        interior = canvas.image_to_widget(QPointF(40, 35)).toPoint()
        QTest.mouseMove(canvas, interior)
        APP.processEvents()
        self.assertEqual(
            canvas.cursor().shape(),
            Qt.CursorShape.CrossCursor,
        )

        QTest.mousePress(
            canvas,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
            border,
        )
        QTest.mouseRelease(
            canvas,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
            border,
        )
        self.assertIsNotNone(canvas.selected_annotation)
        corner = canvas.image_to_widget(QPointF(60, 50)).toPoint()
        QTest.mouseMove(canvas, corner)
        APP.processEvents()
        self.assertEqual(
            canvas.cursor().shape(),
            Qt.CursorShape.SizeFDiagCursor,
        )

    def test_escape_closes_editor_even_with_annotation_selected(self) -> None:
        dialog = self._new_dialog(_solid_image())
        dialog.add_annotation(
            Annotation(
                tool=AnnotationTool.RECTANGLE,
                points=[QPointF(20, 20), QPointF(60, 50)],
                color="#EF4444",
            ),
            select=True,
        )
        dialog.canvas.setFocus()
        QTest.keyClick(dialog.canvas, Qt.Key.Key_Escape)
        APP.processEvents()
        self.assertEqual(
            dialog.result(),
            QDialog.DialogCode.Rejected,
        )

    def test_cancel_keeps_original_image(self) -> None:
        original = _solid_image(color="#FFFFFF")
        dialog = self._new_dialog(original)
        dialog.add_annotation(
            Annotation(
                tool=AnnotationTool.RECTANGLE,
                points=[QPointF(10, 10), QPointF(60, 50)],
                color="#EF4444",
            )
        )
        dialog.reject()
        self.assertEqual(dialog.edited_image().pixel(20, 20), original.pixel(20, 20))
        self.assertEqual(
            dialog.result(),
            ImageAnnotationEditor.DialogCode.Rejected,
        )


class ImagePinEditingTests(unittest.TestCase):
    def _close_pin(self, pin: ImagePinWindow) -> None:
        pin.close()
        pin.deleteLater()
        APP.processEvents()

    def test_cancel_callback_leaves_image_unchanged(self) -> None:
        original = _solid_image(color="#FFFFFF")
        calls: list[tuple[ImagePinWindow, QImage]] = []

        def cancel(_pin, image):
            calls.append((_pin, image))

        pin = ImagePinWindow(original, image_editor_callback=cancel)
        self.addCleanup(self._close_pin, pin)
        self.assertFalse(pin.edit_image())
        self.assertEqual(len(calls), 1)
        self.assertEqual(pin.image.pixel(20, 20), original.pixel(20, 20))

    def test_edit_replaces_image_and_preserves_pin_state(self) -> None:
        original = _solid_image(color="#FFFFFF", pixel_ratio=2.0)
        edited = _solid_image(color="#DBEAFE", pixel_ratio=2.0)
        calls: list[QImage] = []
        ocr_images: list[QImage] = []

        def edit(_pin, image):
            calls.append(QImage(image))
            return edited

        pin = ImagePinWindow(
            original,
            topmost=True,
            shadow=False,
            opacity=0.75,
            ocr_callback=ocr_images.append,
            image_editor_callback=edit,
        )
        self.addCleanup(self._close_pin, pin)
        pin.move(140, 160)
        old_position = pin.pos()
        old_size = pin.size()
        old_zoom = pin.zoom
        old_flags = pin.windowFlags()

        self.assertTrue(pin.edit_image())

        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].size(), original.size())
        self.assertEqual(pin.image.pixel(10, 10), edited.pixel(10, 10))
        self.assertEqual(pin.pos(), old_position)
        self.assertEqual(pin.size(), old_size)
        self.assertAlmostEqual(pin.zoom, old_zoom)
        self.assertEqual(pin.pixel_ratio, 2.0)
        self.assertTrue(
            pin.windowFlags() & Qt.WindowType.WindowStaysOnTopHint
        )
        self.assertEqual(pin.windowFlags(), old_flags)
        self.assertFalse(pin._shadow)
        self.assertAlmostEqual(pin._opacity, 0.75)
        self.assertTrue(pin.request_ocr())
        self.assertEqual(ocr_images[-1].pixel(10, 10), edited.pixel(10, 10))

    def test_context_menu_edit_action_uses_injected_callback(self) -> None:
        original = _solid_image(color="#FFFFFF")
        edited = _solid_image(color="#FDE68A")
        calls: list[QImage] = []

        def edit(_pin, image):
            calls.append(QImage(image))
            return edited

        pin = ImagePinWindow(original, image_editor_callback=edit)
        self.addCleanup(self._close_pin, pin)
        menu = pin._build_context_menu()
        self.addCleanup(menu.deleteLater)
        action = next(
            item for item in menu.actions()
            if item.text() == "编辑图片…"
        )
        action.trigger()
        self.assertEqual(len(calls), 1)
        self.assertEqual(pin.image.pixel(10, 10), edited.pixel(10, 10))

    def test_manager_wires_editor_callback_and_rejects_other_pins(self) -> None:
        calls: list[QImage] = []
        edited = _solid_image(color="#FCA5A5")

        def edit(_pin, image):
            calls.append(QImage(image))
            return edited

        manager = PinManager(image_editor_callback=edit)
        pin = manager.show_image(_solid_image(color="#FFFFFF"))
        other = ImagePinWindow(_solid_image(color="#FFFFFF"))
        text_pin = TextPinWindow("文字")
        self.addCleanup(manager.close_all)
        self.addCleanup(self._close_pin, other)
        self.addCleanup(self._close_pin, text_pin)
        try:
            self.assertTrue(manager.edit_image(pin))
            self.assertEqual(len(calls), 1)
            self.assertEqual(pin.image.pixel(10, 10), edited.pixel(10, 10))
            self.assertFalse(manager.edit_image(other))
            self.assertFalse(manager.edit_image(text_pin))
        finally:
            APP.processEvents()

    def test_default_editor_path_replaces_the_pin_image(self) -> None:
        original = _solid_image(color="#FFFFFF")
        pin = ImagePinWindow(original)
        self.addCleanup(self._close_pin, pin)
        old_zoom = pin.zoom

        def accept_with_annotation(dialog):
            dialog.add_annotation(
                Annotation(
                    tool=AnnotationTool.RECTANGLE,
                    points=[QPointF(12, 12), QPointF(60, 45)],
                    color="#E11D48",
                )
            )
            dialog.accept()
            return QDialog.DialogCode.Accepted

        with patch(
            "anhutoolbox.screenshot.image_editor.ImageAnnotationEditor.exec",
            new=accept_with_annotation,
        ):
            self.assertTrue(pin.edit_image())
        self.assertNotEqual(pin.image.pixel(12, 30), original.pixel(12, 30))
        self.assertAlmostEqual(pin.zoom, old_zoom)


class AdditionalPinEditorRegressionTests(unittest.TestCase):
    @staticmethod
    def _close_pin(pin: ImagePinWindow) -> None:
        pin.close()
        pin.deleteLater()
        APP.processEvents()

    def _new_dialog(self, image: QImage) -> ImageAnnotationEditor:
        dialog = ImageAnnotationEditor(image)
        dialog.resize(900, 680)
        dialog.show()
        APP.processEvents()
        self.addCleanup(self._close_dialog, dialog)
        return dialog

    @staticmethod
    def _close_dialog(dialog: ImageAnnotationEditor) -> None:
        dialog.close()
        dialog.deleteLater()
        APP.processEvents()

    def test_rotated_resize_keeps_fixed_corner_and_tracks_cursor(self) -> None:
        dialog = self._new_dialog(_solid_image(200, 150))
        annotation = Annotation(
            tool=AnnotationTool.RECTANGLE,
            points=[QPointF(30, 30), QPointF(70, 50)],
            rotation=90.0,
        )
        dialog.add_annotation(annotation, select=True)
        canvas = dialog.canvas
        center = annotation.rotation_bounds().center()
        fixed_world_before = _rotate_point_about(
            annotation.rotation_bounds().topLeft(), center, 90.0)
        handle = canvas._selection_handle_points(annotation)[2]
        target_world = _rotate_point_about(
            QPointF(80, 55), center, 90.0)
        canvas._begin_transform(
            "resize:2",
            canvas.image_to_widget(handle),
        )
        canvas._drag_resize(canvas.image_to_widget(target_world))
        canvas._clear_drag()

        resized = canvas.annotations[0]
        bounds = resized.rotation_bounds()
        new_center = bounds.center()
        fixed_world_after = _rotate_point_about(
            bounds.topLeft(), new_center, resized.rotation)
        dragged_world_after = _rotate_point_about(
            bounds.bottomRight(), new_center, resized.rotation)
        self.assertAlmostEqual(
            fixed_world_after.x(), fixed_world_before.x(), delta=0.05)
        self.assertAlmostEqual(
            fixed_world_after.y(), fixed_world_before.y(), delta=0.05)
        self.assertAlmostEqual(
            dragged_world_after.x(), target_world.x(), delta=0.05)
        self.assertAlmostEqual(
            dragged_world_after.y(), target_world.y(), delta=0.05)
        self.assertAlmostEqual(bounds.width(), 50.0, delta=0.1)
        self.assertAlmostEqual(bounds.height(), 25.0, delta=0.1)

    def test_toolbar_mouse_click_updates_property_visibility(self) -> None:
        dialog = self._new_dialog(_solid_image(200, 150))
        toolbar = dialog.toolbar
        canvas = dialog.canvas
        toolbar._tool_buttons[AnnotationTool.PEN].click()
        APP.processEvents()
        self.assertIs(canvas.current_tool, AnnotationTool.PEN)
        self.assertIs(toolbar._current_tool, AnnotationTool.PEN)
        self.assertTrue(toolbar.fill_button.isHidden())
        self.assertTrue(toolbar.style_combo.isHidden())
        self.assertFalse(toolbar.width_combo.isHidden())

        toolbar._tool_buttons[AnnotationTool.TEXT].click()
        APP.processEvents()
        self.assertIs(canvas.current_tool, AnnotationTool.TEXT)
        self.assertIs(toolbar._current_tool, AnnotationTool.TEXT)
        self.assertFalse(toolbar.text_color_button.isHidden())
        self.assertFalse(toolbar.font_combo.isHidden())
        self.assertTrue(toolbar.width_combo.isHidden())
        self.assertTrue(toolbar.fill_button.isHidden())

    def test_pin_100_percent_respects_pixel_ratio_and_update_lowers_ratio(
        self,
    ) -> None:
        original = _solid_image(300, 200, "#FFFFFF", pixel_ratio=2.0)
        pin = ImagePinWindow(original)
        self.addCleanup(self._close_pin, pin)
        natural_size = pin.size()
        pin.set_zoom(1.0)
        self.assertGreater(pin.width(), natural_size.width())
        menu = pin._build_context_menu()
        self.addCleanup(menu.deleteLater)
        zoom_menu = next(
            item.menu() for item in menu.actions() if item.text() == "缩放"
        )
        action = next(
            item for item in zoom_menu.actions() if item.text() == "100%"
        )
        action.trigger()
        self.assertAlmostEqual(pin.zoom, 0.5)
        self.assertEqual(pin.size(), natural_size)

        replacement = _solid_image(300, 200, "#FFFFFF", pixel_ratio=1.0)
        self.assertTrue(pin.update_image(replacement))
        self.assertAlmostEqual(pin.pixel_ratio, 1.0)


if __name__ == "__main__":
    unittest.main()

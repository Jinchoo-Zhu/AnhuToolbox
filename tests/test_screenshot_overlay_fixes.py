# -*- coding: utf-8 -*-
"""Regression coverage for capture overlay interaction and snapping fixes."""

import os
import unittest
from math import cos, hypot, radians, sin
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import (
    QEvent,
    QObject,
    QPoint,
    QPointF,
    QRect,
    QSize,
    Qt,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFocusEvent,
    QIcon,
    QImage,
    QKeyEvent,
    QMouseEvent,
    QPainter,
)
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

from anhutoolbox.screenshot.annotation import Annotation
from anhutoolbox.screenshot.models import (
    AnnotationTool,
    CaptureIntent,
    MonitorSpec,
)
from anhutoolbox.screenshot.monitors import (
    DesktopFrame,
    NativeMonitorFrame,
)
from anhutoolbox.screenshot.overlay import (
    CaptureSizeDialog,
    CaptureOverlay,
    CaptureTextEdit,
    _magnifier_sample_count,
)
from anhutoolbox.screenshot.uia_snap import UiaControlTarget
from anhutoolbox.screenshot.window_snap import (
    SnapTarget,
    WindowSnapProvider,
    WindowsWindowSnapProvider,
)


APP = QApplication.instance() or QApplication([])


def make_image(width=320, height=240):
    image = QImage(width, height, QImage.Format.Format_ARGB32)
    for y in range(height):
        for x in range(width):
            image.setPixelColor(
                x,
                y,
                QColor((x * 7 + y) % 256, (y * 5 + x) % 256, (x + y) % 256),
            )
    return image


def make_quadrant_image(width=320, height=240):
    image = QImage(width, height, QImage.Format.Format_ARGB32)
    for y in range(height):
        for x in range(width):
            image.setPixelColor(
                x,
                y,
                QColor(
                    255 if x < 70 else 0,
                    255 if x >= 70 else 0,
                    255 if y < 60 else 0,
                ),
            )
    return image


def mouse_event(
    kind: QEvent.Type,
    position: QPointF,
    *,
    button: Qt.MouseButton = Qt.MouseButton.LeftButton,
    buttons: Qt.MouseButton | None = None,
    modifiers: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier,
) -> QMouseEvent:
    if buttons is None:
        buttons = button
    return QMouseEvent(
        kind,
        position,
        position,
        button,
        buttons,
        modifiers,
    )


class _FakeSnapProvider(WindowsWindowSnapProvider):
    def __init__(self, windows, controls):
        self._enabled = True
        self._windows = windows
        self._controls = controls
        self.control_calls: list[int] = []

    def _top_windows(self):
        return list(self._windows)

    def _control_at(self, root_hwnd, native_point):
        self.control_calls.append(root_hwnd)
        return self._controls.get(root_hwnd)


class _FakeUiaService(QObject):
    resolved = Signal(int, object)

    def __init__(self):
        super().__init__()
        self.calls: list[tuple[QPoint, int]] = []
        self.stopped = False
        self._token = 0

    def lookup(self, point, *, root_hwnd):
        self.calls.append((QPoint(point), int(root_hwnd)))
        self._token += 1
        return self._token

    def stop(self):
        self.stopped = True


class WindowSnapRegressionTests(unittest.TestCase):
    def test_deepest_then_smallest_child_control_wins(self):
        selected = WindowsWindowSnapProvider._pick_child_candidate(
            [
                (101, 1, QRect(0, 0, 200, 100)),
                (102, 2, QRect(10, 10, 80, 40)),
                (103, 2, QRect(10, 10, 40, 20)),
                (104, 3, QRect(12, 12, 4, 4)),
            ]
        )
        self.assertEqual(selected, (103, QRect(10, 10, 40, 20)))

    def test_target_uses_z_order_and_descendant_control(self):
        provider = _FakeSnapProvider(
            [
                (202, "Front", QRect(100, 50, 100, 80)),
                (101, "Back", QRect(0, 0, 300, 200)),
            ],
            {202: (303, QRect(110, 60, 32, 24))},
        )
        target = provider.target_at(QPoint(115, 70), ())
        self.assertIsNotNone(target)
        self.assertEqual(target.window_id, 202)
        self.assertEqual(target.title, "Front")
        self.assertEqual(target.rect, QRect(110, 60, 32, 24))
        self.assertEqual(target.kind, "control")
        self.assertEqual(provider.control_calls, [202])

    def test_windows_detect_mode_stops_at_top_level_window(self):
        provider = _FakeSnapProvider(
            [(202, "Front", QRect(100, 50, 100, 80))],
            {202: (303, QRect(110, 60, 32, 24))},
        )
        target = provider.target_at(
            QPoint(115, 70),
            (),
            detect_mode="windows",
        )
        self.assertIsNotNone(target)
        self.assertEqual(target.rect, QRect(100, 50, 100, 80))
        self.assertEqual(target.kind, "window")
        self.assertEqual(provider.control_calls, [])


class OverlayRegressionTests(unittest.TestCase):
    def make_overlay(self, **kwargs):
        overlay = CaptureOverlay(
            DesktopFrame(make_image(), QRect(0, 0, 320, 240), ()),
            **kwargs,
        )
        self.addCleanup(self._dispose, overlay)
        return overlay

    @staticmethod
    def _dispose(widget) -> None:
        widget.deleteLater()
        APP.processEvents()

    def test_dragging_selection_translates_annotations_and_undoes(self):
        overlay = self.make_overlay()
        overlay._set_selection(QRect(20, 20, 120, 100))
        reference = Annotation(
            AnnotationTool.RECTANGLE,
            [QPointF(40, 40), QPointF(80, 70)],
        )
        cursor = Annotation(
            AnnotationTool.LINE,
            [QPointF(45, 50), QPointF(70, 60)],
        )
        overlay._annotations.extend([reference, cursor])

        overlay.mousePressEvent(mouse_event(QEvent.Type.MouseButtonPress, QPointF(100, 20)))
        overlay.mouseMoveEvent(mouse_event(QEvent.Type.MouseMove, QPointF(112, 32)))
        overlay.mouseReleaseEvent(
            mouse_event(
                QEvent.Type.MouseButtonRelease,
                QPointF(112, 32),
                buttons=Qt.MouseButton.NoButton,
            )
        )

        self.assertEqual(overlay.selection, QRect(32, 32, 120, 100))
        self.assertEqual(overlay.annotations[0].points[0], QPointF(52, 52))
        self.assertEqual(overlay.annotations[0].points[1], QPointF(92, 82))
        self.assertEqual(overlay.annotations[1].points[0], QPointF(57, 62))

        overlay._on_annotation_action("undo")
        self.assertEqual(overlay.selection, QRect(20, 20, 120, 100))
        self.assertEqual(overlay.annotations[0].points[0], QPointF(40, 40))
        self.assertEqual(overlay.annotations[1].points[1], QPointF(70, 60))

    def test_keyboard_selection_move_translates_annotations_and_undoes(self):
        overlay = self.make_overlay()
        overlay._set_selection(QRect(20, 20, 120, 100))
        overlay._annotations.append(
            Annotation(
                AnnotationTool.ELLIPSE,
                [QPointF(40, 40), QPointF(80, 70)],
            )
        )
        overlay.keyPressEvent(
            QKeyEvent(
                QEvent.Type.KeyPress,
                Qt.Key.Key_Right,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        self.assertEqual(overlay.selection, QRect(21, 20, 120, 100))
        self.assertEqual(overlay.annotations[0].points[0], QPointF(41, 40))
        overlay._on_annotation_action("undo")
        self.assertEqual(overlay.selection, QRect(20, 20, 120, 100))
        self.assertEqual(overlay.annotations[0].points[0], QPointF(40, 40))

    def test_selected_rectangle_resizes_from_handles_and_undoes(self):
        overlay = self.make_overlay()
        overlay._set_selection(QRect(10, 10, 220, 170))
        annotation = Annotation(
            AnnotationTool.RECTANGLE,
            [QPointF(40, 40), QPointF(90, 80)],
        )
        overlay._annotations.append(annotation)
        overlay._selected_annotation = annotation
        self.assertEqual(
            len(overlay._annotation_handle_rects()),
            8,
        )

        overlay.mousePressEvent(
            mouse_event(
                QEvent.Type.MouseButtonPress,
                QPointF(90, 80),
            )
        )
        overlay.mouseMoveEvent(
            mouse_event(
                QEvent.Type.MouseMove,
                QPointF(140, 120),
            )
        )
        overlay.mouseReleaseEvent(
            mouse_event(
                QEvent.Type.MouseButtonRelease,
                QPointF(140, 120),
                buttons=Qt.MouseButton.NoButton,
            )
        )
        self.assertEqual(
            overlay.annotations[0].points,
            [QPointF(40, 40), QPointF(140, 120)],
        )

        overlay._on_annotation_action("undo")
        self.assertEqual(
            overlay.annotations[0].points,
            [QPointF(40, 40), QPointF(90, 80)],
        )

    def test_corner_resize_tracks_multiple_mouse_moves_without_accumulating(
        self,
    ):
        overlay = self.make_overlay()
        overlay._set_selection(QRect(10, 10, 260, 200))
        annotation = Annotation(
            AnnotationTool.RECTANGLE,
            [QPointF(40, 40), QPointF(90, 80)],
        )
        overlay._annotations.append(annotation)
        overlay._selected_annotation = annotation
        overlay.mousePressEvent(
            mouse_event(
                QEvent.Type.MouseButtonPress,
                QPointF(90, 80),
            )
        )
        for target in (
            QPointF(120, 100),
            QPointF(150, 125),
            QPointF(100, 90),
            QPointF(70, 65),
        ):
            overlay.mouseMoveEvent(
                mouse_event(QEvent.Type.MouseMove, target)
            )
            end = overlay.annotations[0].end
            self.assertAlmostEqual(end.x(), target.x(), delta=0.1)
            self.assertAlmostEqual(end.y(), target.y(), delta=0.1)
        overlay.mouseMoveEvent(
            mouse_event(
                QEvent.Type.MouseMove,
                QPointF(20, 20),
            )
        )
        minimum_end = overlay.annotations[0].end
        self.assertAlmostEqual(minimum_end.x(), 46.0, delta=0.1)
        self.assertAlmostEqual(minimum_end.y(), 46.0, delta=0.1)
        overlay.mouseMoveEvent(
            mouse_event(
                QEvent.Type.MouseMove,
                QPointF(120, 100),
            )
        )
        recovered_end = overlay.annotations[0].end
        self.assertAlmostEqual(recovered_end.x(), 120.0, delta=0.1)
        self.assertAlmostEqual(recovered_end.y(), 100.0, delta=0.1)
        overlay.mouseReleaseEvent(
            mouse_event(
                QEvent.Type.MouseButtonRelease,
                QPointF(120, 100),
                buttons=Qt.MouseButton.NoButton,
            )
        )

    def test_clicking_annotation_without_drag_does_not_change_history(self):
        overlay = self.make_overlay()
        overlay._set_selection(QRect(10, 10, 220, 170))
        annotation = Annotation(
            AnnotationTool.RECTANGLE,
            [QPointF(40, 40), QPointF(90, 80)],
        )
        overlay._annotations.append(annotation)
        redo_marker = object()
        overlay._redo_stack.append(redo_marker)
        overlay.mousePressEvent(
            mouse_event(
                QEvent.Type.MouseButtonPress,
                QPointF(60, 40),
            )
        )
        overlay.mouseReleaseEvent(
            mouse_event(
                QEvent.Type.MouseButtonRelease,
                QPointF(60, 40),
                buttons=Qt.MouseButton.NoButton,
            )
        )
        self.assertIs(overlay._selected_annotation, annotation)
        self.assertEqual(overlay._undo_stack, [])
        self.assertEqual(overlay._redo_stack, [redo_marker])

    def test_annotation_resize_respects_minimum_size(self):
        overlay = self.make_overlay()
        overlay._set_selection(QRect(10, 10, 220, 170))
        annotation = Annotation(
            AnnotationTool.ELLIPSE,
            [QPointF(40, 40), QPointF(100, 90)],
        )
        overlay._annotations.append(annotation)
        overlay._selected_annotation = annotation
        overlay.mousePressEvent(
            mouse_event(
                QEvent.Type.MouseButtonPress,
                QPointF(100, 90),
            )
        )
        overlay.mouseMoveEvent(
            mouse_event(
                QEvent.Type.MouseMove,
                QPointF(0, 0),
            )
        )
        end = overlay.annotations[0].end
        self.assertAlmostEqual(end.x() - overlay.annotations[0].start.x(), 6.0)
        self.assertAlmostEqual(end.y() - overlay.annotations[0].start.y(), 6.0)

    def test_every_box_resize_tool_stays_inside_selection(self):
        tools = (
            AnnotationTool.RECTANGLE,
            AnnotationTool.ELLIPSE,
            AnnotationTool.STAR,
            AnnotationTool.MOSAIC,
            AnnotationTool.SPOTLIGHT,
            AnnotationTool.LENS,
            AnnotationTool.PEN,
            AnnotationTool.MARKER,
        )
        for tool in tools:
            with self.subTest(tool=tool.value):
                overlay = self.make_overlay()
                overlay._set_selection(QRect(10, 10, 220, 170))
                points = (
                    [QPointF(50, 50), QPointF(90, 80), QPointF(100, 65)]
                    if tool in {
                        AnnotationTool.PEN,
                        AnnotationTool.MARKER,
                    }
                    else [QPointF(50, 50), QPointF(100, 90)]
                )
                annotation = Annotation(tool, points)
                overlay._annotations.append(annotation)
                overlay._selected_annotation = annotation
                handle = overlay._annotation_handle_rects()[4].center()
                overlay.mousePressEvent(
                    mouse_event(
                        QEvent.Type.MouseButtonPress,
                        QPointF(handle),
                    )
                )
                for target in (
                    QPointF(150, 120),
                    QPointF(160, 130),
                ):
                    overlay.mouseMoveEvent(
                        mouse_event(
                            QEvent.Type.MouseMove,
                            target,
                        )
                    )
                    resized = overlay.annotations[0].geometry_bounds()
                    self.assertAlmostEqual(
                        resized.right(), target.x(), delta=0.2)
                    self.assertAlmostEqual(
                        resized.bottom(), target.y(), delta=0.2)
                overlay.mouseMoveEvent(
                    mouse_event(
                        QEvent.Type.MouseMove,
                        QPointF(280, 220),
                    )
                )
                overlay.mouseReleaseEvent(
                    mouse_event(
                        QEvent.Type.MouseButtonRelease,
                        QPointF(280, 220),
                        buttons=Qt.MouseButton.NoButton,
                    )
                )
                bounds = overlay.annotations[0].geometry_bounds()
                self.assertLessEqual(bounds.right(), 230.05)
                self.assertLessEqual(bounds.bottom(), 180.05)

    def test_rotated_annotation_resize_cannot_leave_rotated_selection(self):
        overlay = self.make_overlay()
        overlay._set_selection(QRect(20, 20, 200, 150))
        overlay._selection_rotation = 30.0
        annotation = Annotation(
            AnnotationTool.RECTANGLE,
            [QPointF(70, 60), QPointF(140, 110)],
            rotation=45,
        )
        overlay._annotations.append(annotation)
        overlay._selected_annotation = annotation
        self.assertTrue(overlay._annotation_inside_selection(annotation))
        handle = overlay._annotation_handle_rects()[4].center()
        overlay.mousePressEvent(
            mouse_event(
                QEvent.Type.MouseButtonPress,
                QPointF(handle),
            )
        )
        overlay.mouseMoveEvent(
            mouse_event(
                QEvent.Type.MouseMove,
                QPointF(300, 230),
            )
        )
        overlay.mouseReleaseEvent(
            mouse_event(
                QEvent.Type.MouseButtonRelease,
                QPointF(300, 230),
                buttons=Qt.MouseButton.NoButton,
            )
        )
        self.assertTrue(
            overlay._annotation_inside_selection(
                overlay.annotations[0]))

    def test_all_pointer_drawn_annotations_stay_inside_selection(self):
        tools = (
            AnnotationTool.RECTANGLE,
            AnnotationTool.ELLIPSE,
            AnnotationTool.LINE,
            AnnotationTool.ARROW,
            AnnotationTool.PEN,
            AnnotationTool.MARKER,
            AnnotationTool.MOSAIC,
            AnnotationTool.STAR,
            AnnotationTool.SPOTLIGHT,
            AnnotationTool.LENS,
            AnnotationTool.NUMBER,
        )
        for tool in tools:
            with self.subTest(tool=tool.value):
                overlay = self.make_overlay()
                overlay._set_selection(QRect(10, 10, 220, 170))
                overlay._activate_tool(tool, remember=False)
                overlay.mousePressEvent(
                    mouse_event(
                        QEvent.Type.MouseButtonPress,
                        QPointF(60, 60),
                    )
                )
                overlay.mouseMoveEvent(
                    mouse_event(
                        QEvent.Type.MouseMove,
                        QPointF(300, 230),
                    )
                )
                overlay.mouseReleaseEvent(
                    mouse_event(
                        QEvent.Type.MouseButtonRelease,
                        QPointF(300, 230),
                        buttons=Qt.MouseButton.NoButton,
                    )
                )
                self.assertEqual(len(overlay.annotations), 1)
                annotation = overlay.annotations[0]
                for point in annotation.points:
                    self.assertTrue(
                        overlay._point_in_selection(point),
                        f"{tool.value}: {point}",
                    )

    def test_moving_annotation_and_line_endpoints_stick_to_selection(self):
        overlay = self.make_overlay()
        overlay._set_selection(QRect(10, 10, 220, 170))
        rectangle = Annotation(
            AnnotationTool.RECTANGLE,
            [QPointF(50, 50), QPointF(100, 80)],
        )
        overlay._annotations.append(rectangle)
        overlay.mousePressEvent(
            mouse_event(
                QEvent.Type.MouseButtonPress,
                QPointF(60, 50),
            )
        )
        overlay.mouseMoveEvent(
            mouse_event(
                QEvent.Type.MouseMove,
                QPointF(280, 220),
            )
        )
        overlay.mouseReleaseEvent(
            mouse_event(
                QEvent.Type.MouseButtonRelease,
                QPointF(280, 220),
                buttons=Qt.MouseButton.NoButton,
            )
        )
        bounds = overlay.annotations[0].geometry_bounds()
        self.assertLessEqual(bounds.right(), 230.05)
        self.assertLessEqual(bounds.bottom(), 180.05)

        overlay._annotations.clear()
        line = Annotation(
            AnnotationTool.LINE,
            [QPointF(60, 60), QPointF(120, 90)],
        )
        overlay._annotations.append(line)
        overlay._selected_annotation = line
        overlay.mousePressEvent(
            mouse_event(
                QEvent.Type.MouseButtonPress,
                QPointF(120, 90),
            )
        )
        overlay.mouseMoveEvent(
            mouse_event(
                QEvent.Type.MouseMove,
                QPointF(300, 230),
            )
        )
        overlay.mouseReleaseEvent(
            mouse_event(
                QEvent.Type.MouseButtonRelease,
                QPointF(300, 230),
                buttons=Qt.MouseButton.NoButton,
            )
        )
        end = overlay.annotations[0].end
        self.assertTrue(overlay._point_in_selection(end))

    def test_cancel_editing_existing_text_restores_object_and_order(self):
        overlay = self.make_overlay()
        overlay._set_selection(QRect(10, 10, 220, 170))
        first = Annotation(
            AnnotationTool.TEXT,
            [QPointF(30, 50), QPointF(30, 50)],
            text="first",
            font_size=16,
        )
        second = Annotation(
            AnnotationTool.TEXT,
            [QPointF(120, 70), QPointF(120, 70)],
            text="second",
            font_size=16,
        )
        overlay._annotations.extend([first, second])
        overlay.mouseDoubleClickEvent(
            mouse_event(QEvent.Type.MouseButtonDblClick, QPointF(45, 45))
        )
        self.assertIsNotNone(overlay._text_editor)
        self.assertEqual(
            [item.text for item in overlay.annotations],
            ["second"],
        )
        overlay._cancel_text_editor(overlay._text_editor)
        self.assertEqual(
            [item.text for item in overlay.annotations],
            ["first", "second"],
        )
        self.assertIsNone(overlay._text_editor)

    def test_stale_text_editor_signal_does_not_commit_new_editor(self):
        overlay = self.make_overlay()
        overlay._set_selection(QRect(10, 10, 220, 170))
        first = Annotation(
            AnnotationTool.TEXT,
            [QPointF(30, 50), QPointF(30, 50)],
            text="first",
            font_size=16,
        )
        second = Annotation(
            AnnotationTool.TEXT,
            [QPointF(120, 70), QPointF(120, 70)],
            text="second",
            font_size=16,
        )
        overlay._annotations.extend([first, second])

        overlay.mouseDoubleClickEvent(
            mouse_event(QEvent.Type.MouseButtonDblClick, QPointF(45, 45))
        )
        stale_editor = overlay._text_editor
        stale_editor.setPlainText("edited")
        stale_editor.commit_requested.emit()
        self.assertEqual(overlay.annotations[0].text, "edited")

        overlay.mouseDoubleClickEvent(
            mouse_event(QEvent.Type.MouseButtonDblClick, QPointF(130, 64))
        )
        current_editor = overlay._text_editor
        self.assertIsNotNone(current_editor)
        self.assertIsNot(current_editor, stale_editor)

        stale_editor.commit_requested.emit()
        self.assertIs(overlay._text_editor, current_editor)
        self.assertEqual(
            [item.text for item in overlay.annotations],
            ["edited"],
        )
        overlay._cancel_text_editor(current_editor)
        self.assertEqual(
            [item.text for item in overlay.annotations],
            ["edited", "second"],
        )

    def test_delayed_focus_out_from_disposed_editor_is_ignored(self):
        overlay = self.make_overlay()
        overlay._set_selection(QRect(10, 10, 220, 170))
        overlay._tool = AnnotationTool.TEXT
        overlay._begin_annotation(QPointF(30, 50))
        stale_editor = overlay._text_editor
        self.assertIsInstance(stale_editor, CaptureTextEdit)
        stale_editor.setPlainText("old")
        stale_editor.focusOutEvent(
            QFocusEvent(QEvent.Type.FocusOut, Qt.FocusReason.OtherFocusReason)
        )
        overlay._commit_text_editor(stale_editor)

        overlay._begin_annotation(QPointF(120, 70))
        current_editor = overlay._text_editor
        APP.processEvents()
        self.assertIs(overlay._text_editor, current_editor)
        overlay._cancel_text_editor(current_editor)
        self.assertEqual(
            [item.text for item in overlay.annotations],
            ["old"],
        )

    def test_focus_out_from_active_editor_commits_once(self):
        overlay = self.make_overlay()
        overlay._set_selection(QRect(10, 10, 220, 170))
        overlay._tool = AnnotationTool.TEXT
        overlay._begin_annotation(QPointF(30, 50))
        editor = overlay._text_editor
        self.assertIsInstance(editor, CaptureTextEdit)
        editor.setPlainText("first line\nsecond line")
        editor.focusOutEvent(
            QFocusEvent(QEvent.Type.FocusOut, Qt.FocusReason.OtherFocusReason)
        )
        APP.processEvents()
        self.assertIsNone(overlay._text_editor)
        self.assertEqual(
            [item.text for item in overlay.annotations],
            ["first line\nsecond line"],
        )

    def test_double_click_copy_respects_setting_and_annotations(self):
        overlay = self.make_overlay(auto_copy_on_double_click=False)
        overlay._set_selection(QRect(10, 10, 180, 120))
        with patch.object(overlay, "_complete") as complete:
            overlay.mouseDoubleClickEvent(
                mouse_event(
                    QEvent.Type.MouseButtonDblClick,
                    QPointF(150, 110),
                )
            )
        complete.assert_not_called()

        overlay = self.make_overlay(auto_copy_on_double_click=True)
        overlay._set_selection(QRect(10, 10, 180, 120))
        overlay._annotations.append(
            Annotation(
                AnnotationTool.RECTANGLE,
                [QPointF(20, 20), QPointF(100, 80)],
            )
        )
        with patch.object(overlay, "_complete") as complete:
            overlay.mouseDoubleClickEvent(
                mouse_event(
                    QEvent.Type.MouseButtonDblClick,
                    QPointF(50, 50),
                )
            )
            complete.assert_not_called()
            overlay.mouseDoubleClickEvent(
                mouse_event(
                    QEvent.Type.MouseButtonDblClick,
                    QPointF(150, 110),
                )
            )
        complete.assert_called_once_with(CaptureIntent.COPY)

    def test_enter_confirms_copy_except_in_text_editor_or_ime(self):
        overlay = self.make_overlay()
        overlay._set_selection(QRect(10, 10, 180, 120))
        with patch.object(overlay, "_complete") as complete:
            for key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                overlay.keyPressEvent(
                    QKeyEvent(
                        QEvent.Type.KeyPress,
                        key,
                        Qt.KeyboardModifier.NoModifier,
                    )
                )
            self.assertEqual(
                complete.call_args_list,
                [((CaptureIntent.COPY,),), ((CaptureIntent.COPY,),)],
            )
            complete.reset_mock()
            overlay.keyPressEvent(
                QKeyEvent(
                    QEvent.Type.KeyPress,
                    Qt.Key.Key_Return,
                    Qt.KeyboardModifier.ControlModifier,
                )
            )
            complete.assert_not_called()

            overlay._tool = AnnotationTool.TEXT
            overlay._begin_annotation(QPointF(30, 50))
            overlay.keyPressEvent(
                QKeyEvent(
                    QEvent.Type.KeyPress,
                    Qt.Key.Key_Return,
                    Qt.KeyboardModifier.NoModifier,
                )
            )
            complete.assert_not_called()
            overlay._cancel_text_editor()

            with patch(
                "anhutoolbox.screenshot.overlay.QGuiApplication.inputMethod",
            ) as input_method:
                input_method.return_value.isVisible.return_value = True
                overlay.keyPressEvent(
                    QKeyEvent(
                        QEvent.Type.KeyPress,
                        Qt.Key.Key_Return,
                        Qt.KeyboardModifier.NoModifier,
                    )
                )
            complete.assert_not_called()

    def test_middle_click_pins_selection_directly(self):
        overlay = self.make_overlay()
        overlay._set_selection(QRect(10, 10, 180, 120))
        with patch.object(overlay, "_complete") as complete:
            overlay.mousePressEvent(
                mouse_event(
                    QEvent.Type.MouseButtonPress,
                    QPointF(80, 70),
                    button=Qt.MouseButton.MiddleButton,
                )
            )
        complete.assert_called_once_with(CaptureIntent.PIN)

    def test_configured_text_style_reaches_new_text_annotation(self):
        overlay = self.make_overlay(
            text_bold=False,
            text_italic=True,
            text_shadow=False,
            text_outline=True,
        )
        overlay._set_selection(QRect(10, 10, 180, 120))
        overlay._tool = AnnotationTool.TEXT
        overlay._begin_annotation(QPointF(30, 50))
        annotation = overlay._active_annotation
        self.assertIsNotNone(annotation)
        self.assertFalse(annotation.bold)
        self.assertTrue(annotation.italic)
        self.assertFalse(annotation.shadow)
        self.assertTrue(annotation.outline)
        self.assertEqual(annotation.color, "#FFFFFF")
        self.assertEqual(annotation.background_color, overlay._color)
        overlay._cancel_text_editor()

    def test_text_tool_edits_in_place_with_colored_bubble(self):
        overlay = self.make_overlay()
        overlay._set_selection(QRect(10, 10, 240, 170))
        overlay._activate_tool(AnnotationTool.TEXT, remember=False)
        overlay._begin_annotation(QPointF(60, 80))
        editor = overlay._text_editor
        self.assertIsNotNone(editor)
        self.assertEqual(editor.objectName(), "CaptureTextEditor")
        self.assertIn("background: #e11d48", editor.styleSheet())
        self.assertEqual(editor.geometry().topLeft(), QPoint(60, 80))

        editor.setPlainText("钉钉风格文字")
        APP.processEvents()
        self.assertLessEqual(editor.geometry().left(), 60)
        self.assertLessEqual(editor.geometry().right(), 248)
        self.assertTrue(overlay._commit_text_editor())
        annotation = overlay._annotations[-1]
        self.assertEqual(annotation.text, "钉钉风格文字")
        self.assertEqual(annotation.color, "#FFFFFF")
        self.assertEqual(annotation.background_color, "#E11D48")
        bubble = annotation.text_bubble_rect()
        self.assertEqual(bubble.top(), 80.0)
        self.assertLessEqual(bubble.left(), 60.0)
        self.assertLessEqual(bubble.right(), 248.0)

    def test_clicking_blank_area_starts_new_empty_text_annotation(self):
        overlay = self.make_overlay()
        overlay.show()
        overlay._set_selection(QRect(10, 10, 260, 180))
        overlay._activate_tool(AnnotationTool.TEXT, remember=False)
        APP.processEvents()

        def click(position):
            overlay.mousePressEvent(
                mouse_event(
                    QEvent.Type.MouseButtonPress,
                    position,
                )
            )
            overlay.mouseReleaseEvent(
                mouse_event(
                    QEvent.Type.MouseButtonRelease,
                    position,
                    buttons=Qt.MouseButton.NoButton,
                )
            )
            APP.processEvents()

        click(QPointF(40, 50))
        self.assertEqual(overlay._text_editor.toPlainText(), "")
        overlay._text_editor.setPlainText("第一段")
        APP.processEvents()

        click(QPointF(180, 120))
        self.assertEqual(
            [item.text for item in overlay.annotations],
            ["第一段"],
        )
        self.assertIsNotNone(overlay._text_editor)
        self.assertEqual(overlay._text_editor.toPlainText(), "")

        overlay._text_editor.setPlainText("第二段")
        APP.processEvents()
        click(QPointF(50, 160))
        self.assertEqual(
            [item.text for item in overlay.annotations],
            ["第一段", "第二段"],
        )
        self.assertEqual(overlay._text_editor.toPlainText(), "")

    def test_selected_text_uses_separate_background_and_font_colors(self):
        overlay = self.make_overlay()
        overlay._set_selection(QRect(10, 10, 240, 170))
        overlay._activate_tool(AnnotationTool.TEXT, remember=False)
        overlay._begin_annotation(QPointF(40, 60))
        overlay._text_editor.setPlainText("文字")
        overlay._commit_text_editor()
        annotation = overlay._annotations[-1]
        overlay._selected_annotation = annotation
        overlay._sync_annotation_actions()

        overlay._on_text_background_changed("#2563EB")
        overlay._on_text_color_changed("#FDE047")
        self.assertEqual(annotation.background_color, "#2563EB")
        self.assertEqual(annotation.color, "#FDE047")
        self.assertFalse(
            overlay._toolbar.text_background_button.isHidden())
        self.assertFalse(
            overlay._toolbar.text_color_button.isHidden())
        self.assertTrue(overlay._toolbar.color_button.isHidden())

    def test_ocr_toolbar_action_uses_recognize_text_label(self):
        overlay = self.make_overlay()
        button, tooltip = overlay._toolbar._image_action_buttons["ocr"]
        self.assertEqual(button.text(), "识别文字")
        self.assertIn("识别文字", tooltip)

    def test_font_size_choices_cover_ten_to_forty_step_two(self):
        overlay = self.make_overlay()
        combo = overlay._toolbar.font_combo
        self.assertEqual(
            [
                int(combo.itemData(index))
                for index in range(combo.count())
            ],
            list(range(10, 41, 2)),
        )
        self.assertEqual(int(combo.currentData()), 24)

        overlay._set_selection(QRect(10, 10, 220, 170))
        overlay._activate_tool(AnnotationTool.TEXT, remember=False)
        combo.setCurrentIndex(combo.findData(10))
        self.assertEqual(overlay._font_size, 10)
        combo.setCurrentIndex(combo.findData(40))
        self.assertEqual(overlay._font_size, 40)

    def test_width_choices_cover_two_to_twelve_step_one(self):
        overlay = self.make_overlay(default_width=4)
        combo = overlay._toolbar.width_combo
        self.assertEqual(
            [
                int(combo.itemData(index))
                for index in range(combo.count())
            ],
            list(range(2, 13)),
        )
        self.assertEqual(int(combo.currentData()), 4)

        overlay._set_selection(QRect(10, 10, 220, 170))
        overlay._activate_tool(AnnotationTool.PEN, remember=False)
        combo.setCurrentIndex(combo.findData(2))
        self.assertEqual(overlay._width, 2)
        combo.setCurrentIndex(combo.findData(12))
        self.assertEqual(overlay._width, 12)

    def test_capture_can_start_with_no_selected_tool_button(self):
        overlay = self.make_overlay(start_without_tool=True)
        self.assertIsNone(overlay.active_tool)
        self.assertFalse(any(
            button.isChecked()
            for button in overlay._toolbar._tool_buttons.values()
        ))

        overlay._set_selection(QRect(10, 10, 200, 150))
        overlay.mousePressEvent(
            mouse_event(QEvent.Type.MouseButtonPress, QPointF(50, 50))
        )
        overlay.mouseReleaseEvent(
            mouse_event(
                QEvent.Type.MouseButtonRelease,
                QPointF(50, 50),
                buttons=Qt.MouseButton.NoButton,
            )
        )
        self.assertEqual(overlay.annotations, ())

        overlay._on_tool_changed("pen")
        self.assertIs(overlay.active_tool, AnnotationTool.PEN)
        self.assertTrue(
            overlay._toolbar._tool_buttons[AnnotationTool.PEN].isChecked()
        )

    def test_switching_tools_resizes_toolbar_for_visible_properties(self):
        overlay = self.make_overlay(
            initial_tool=AnnotationTool.SPOTLIGHT,
        )
        overlay.show()
        overlay._set_selection(QRect(10, 10, 220, 170))
        APP.processEvents()
        before_width = overlay._toolbar.width()

        overlay._activate_tool(AnnotationTool.STAR, remember=False)
        APP.processEvents()
        toolbar = overlay._toolbar

        self.assertEqual(
            toolbar.width(),
            toolbar.sizeHint().width(),
        )
        self.assertGreater(toolbar.width(), before_width)
        self.assertFalse(toolbar.fill_button.isHidden())
        for button, _tooltip in toolbar._image_action_buttons.values():
            self.assertGreaterEqual(
                button.width(),
                button.sizeHint().width(),
            )

    def test_clearing_text_selection_restores_current_tool_properties(self):
        overlay = self.make_overlay()
        overlay._set_selection(QRect(10, 10, 220, 170))
        overlay._activate_tool(AnnotationTool.STAR, remember=False)
        annotation = Annotation(
            AnnotationTool.TEXT,
            [QPointF(40, 50), QPointF(40, 50)],
            text="文字",
        )
        overlay._annotations.append(annotation)
        overlay._selected_annotation = annotation
        overlay._sync_annotation_actions()
        self.assertFalse(
            overlay._toolbar.text_color_button.isHidden())
        self.assertTrue(overlay._toolbar.fill_button.isHidden())

        overlay._selected_annotation = None
        overlay._sync_annotation_actions()
        self.assertTrue(
            overlay._toolbar.text_color_button.isHidden())
        self.assertFalse(overlay._toolbar.fill_button.isHidden())

    def test_toolbar_uses_stateful_svg_icons(self):
        overlay = self.make_overlay()
        toolbar = overlay._toolbar
        self.assertEqual(
            [
                tool
                for tool, _label, _tip in toolbar._TOOLS
            ],
            [
                AnnotationTool.RECTANGLE,
                AnnotationTool.ELLIPSE,
                AnnotationTool.STAR,
                AnnotationTool.LINE,
                AnnotationTool.ARROW,
                AnnotationTool.PEN,
                AnnotationTool.MARKER,
                AnnotationTool.MOSAIC,
                AnnotationTool.TEXT,
                AnnotationTool.NUMBER,
                AnnotationTool.SPOTLIGHT,
                AnnotationTool.LENS,
            ],
        )
        self.assertFalse(hasattr(toolbar, "front_button"))
        self.assertFalse(hasattr(toolbar, "back_button"))
        for tool, button in toolbar._tool_buttons.items():
            with self.subTest(tool=tool.value):
                self.assertFalse(button.icon().isNull())
                self.assertEqual(button.text(), "")
                self.assertEqual(button.iconSize(), QSize(18, 18))
                self.assertEqual(
                    button.toolButtonStyle(),
                    Qt.ToolButtonStyle.ToolButtonIconOnly,
                )

        rectangle_icon = toolbar._tool_buttons[
            AnnotationTool.RECTANGLE
        ].icon()

        def has_color(mode, state, color):
            image = rectangle_icon.pixmap(
                QSize(18, 18), mode, state).toImage()
            expected = QColor(color)
            return any(
                image.pixelColor(x, y).alpha() > 0
                and abs(
                    image.pixelColor(x, y).red()
                    - expected.red()
                ) <= 4
                and abs(
                    image.pixelColor(x, y).green()
                    - expected.green()
                ) <= 4
                and abs(
                    image.pixelColor(x, y).blue()
                    - expected.blue()
                ) <= 4
                for y in range(image.height())
                for x in range(image.width())
            )

        self.assertTrue(has_color(
            QIcon.Mode.Normal, QIcon.State.Off, "#5F6B7A"))
        self.assertTrue(has_color(
            QIcon.Mode.Normal, QIcon.State.On, "#0078D4"))
        self.assertTrue(has_color(
            QIcon.Mode.Active, QIcon.State.Off, "#0078D4"))
        self.assertTrue(has_color(
            QIcon.Mode.Disabled, QIcon.State.Off, "#8A96A3"))
        self.assertFalse(toolbar.undo_button.icon().isNull())
        self.assertFalse(toolbar.redo_button.icon().isNull())
        self.assertEqual(toolbar.undo_button.iconSize(), QSize(22, 22))
        self.assertEqual(toolbar.redo_button.iconSize(), QSize(18, 18))
        self.assertFalse(toolbar.close_button.icon().isNull())
        self.assertFalse(toolbar.confirm_button.icon().isNull())
        self.assertEqual(toolbar.close_button.iconSize(), QSize(15, 15))
        self.assertEqual(toolbar.confirm_button.iconSize(), QSize(21, 21))
        self.assertEqual(toolbar.close_button.size(), QSize(30, 28))
        self.assertEqual(toolbar.confirm_button.size(), QSize(30, 28))

        def visible_bbox(icon, size):
            image = icon.pixmap(
                QSize(size, size)).toImage()
            points = [
                (x, y)
                for y in range(image.height())
                for x in range(image.width())
                if image.pixelColor(x, y).alpha() > 0
            ]
            xs = [point[0] for point in points]
            ys = [point[1] for point in points]
            return (
                max(xs) - min(xs) + 1,
                max(ys) - min(ys) + 1,
            )

        close_box = visible_bbox(
            toolbar.close_button.icon(),
            toolbar.close_button.iconSize().width(),
        )
        confirm_box = visible_bbox(
            toolbar.confirm_button.icon(),
            toolbar.confirm_button.iconSize().width(),
        )
        self.assertLessEqual(
            abs(close_box[0] - confirm_box[0]), 3)
        self.assertLessEqual(
            abs(close_box[1] - confirm_box[1]), 3)

    def test_every_tool_toolbar_controls_are_not_compressed(self):
        overlay = self.make_overlay(
            initial_tool=AnnotationTool.SPOTLIGHT,
        )
        overlay.show()
        overlay._set_selection(QRect(10, 10, 220, 170))
        APP.processEvents()
        toolbar = overlay._toolbar
        for tool, _label, _tip in toolbar._TOOLS:
            with self.subTest(tool=tool.value):
                overlay._activate_tool(tool, remember=False)
                APP.processEvents()
                self.assertEqual(
                    toolbar.width(),
                    toolbar.sizeHint().width(),
                )
                for button, _tooltip in (
                    toolbar._image_action_buttons.values()
                ):
                    if not button.isHidden():
                        self.assertGreaterEqual(
                            button.width(),
                            button.sizeHint().width(),
                        )
                if not toolbar.fill_button.isHidden():
                    self.assertGreaterEqual(
                        toolbar.fill_button.width(),
                        toolbar.fill_button.sizeHint().width(),
                    )
                for combo in (
                    toolbar.width_combo,
                    toolbar.style_combo,
                ):
                    if not combo.isHidden():
                        self.assertGreaterEqual(
                            combo.width(),
                            combo.minimumSizeHint().width(),
                        )

    def test_disabled_rotation_and_ocr_only_block_those_controls(self):
        overlay = self.make_overlay(
            rotate_selection=False,
            ocr_enabled=False,
        )
        overlay._set_selection(QRect(30, 30, 180, 120))
        annotation = Annotation(
            AnnotationTool.RECTANGLE,
            [QPointF(50, 50), QPointF(110, 90)],
        )
        overlay._annotations.append(annotation)
        overlay._selected_annotation = annotation

        self.assertFalse(overlay.rotate_selection_by(90))
        self.assertAlmostEqual(overlay.selection_rotation, 0.0)
        self.assertIsNone(overlay._selection_rotation_handle_point())
        self.assertIsNotNone(
            overlay._annotation_rotation_handle_point(annotation),
        )
        self.assertFalse(
            overlay._toolbar._image_action_buttons["rotate"][0].isEnabled(),
        )
        self.assertFalse(
            overlay._toolbar._image_action_buttons["ocr"][0].isEnabled(),
        )
        self.assertFalse(overlay._handle_editor_action("ocr"))
        completed = []
        overlay.completed.connect(completed.append)
        overlay._on_image_action("ocr")
        self.assertEqual(completed, [])

    def test_right_click_deletes_selected_annotation_not_last(self):
        overlay = self.make_overlay()
        overlay._set_selection(QRect(10, 10, 220, 170))
        first = Annotation(
            AnnotationTool.RECTANGLE,
            [QPointF(20, 20), QPointF(50, 50)],
            text="first",
        )
        middle = Annotation(
            AnnotationTool.RECTANGLE,
            [QPointF(60, 20), QPointF(90, 50)],
            text="middle",
        )
        last = Annotation(
            AnnotationTool.RECTANGLE,
            [QPointF(100, 20), QPointF(130, 50)],
            text="last",
        )
        overlay._annotations.extend([first, middle, last])
        overlay._selected_annotation = middle
        overlay.mousePressEvent(
            mouse_event(
                QEvent.Type.MouseButtonPress,
                QPointF(70, 30),
                button=Qt.MouseButton.RightButton,
            )
        )
        self.assertEqual(
            [item.text for item in overlay.annotations],
            ["first", "last"],
        )

    def test_marker_uses_custom_width_and_toolbar_preserves_it(self):
        overlay = self.make_overlay(default_width=17)
        overlay._set_selection(QRect(10, 10, 200, 150))
        overlay._tool = AnnotationTool.MARKER
        overlay._width = 17
        overlay._begin_annotation(QPointF(40, 40))
        self.assertEqual(overlay._active_annotation.width, 17)
        overlay._selected_annotation = Annotation(
            AnnotationTool.MARKER,
            [QPointF(45, 45), QPointF(80, 60)],
            width=31,
        )
        overlay._sync_annotation_actions()
        self.assertEqual(
            overlay._toolbar.width_combo.currentData(),
            31,
        )

    def test_magnifier_zoom_changes_rendering(self):
        overlay = self.make_overlay(magnifier_zoom=2)
        overlay._cursor_point = QPoint(80, 60)
        rendered = []
        for zoom in (2, 24):
            overlay._magnifier_zoom = zoom
            image = QImage(200, 200, QImage.Format.Format_ARGB32)
            image.fill(Qt.GlobalColor.transparent)
            painter = QPainter(image)
            overlay._paint_magnifier(painter)
            painter.end()
            rendered.append(image)
        self.assertNotEqual(
            _magnifier_sample_count(2),
            _magnifier_sample_count(24),
        )
        self.assertNotEqual(rendered[0], rendered[1])

    def test_editor_shortcuts_use_configured_bindings_and_empty_disables(self):
        overlay = self.make_overlay(
            editor_shortcuts={"save": "Control+F8", "copy": ""},
        )
        overlay._set_selection(QRect(20, 20, 100, 60))
        self.assertIn(
            "Control+F8",
            overlay._toolbar._image_action_buttons["save"][0].toolTip(),
        )
        self.assertEqual(
            overlay._toolbar._image_action_buttons["copy"][0].toolTip(),
            "复制",
        )
        with patch.object(overlay, "_complete") as complete:
            overlay.keyPressEvent(
                QKeyEvent(
                    QEvent.Type.KeyPress,
                    Qt.Key.Key_F8,
                    Qt.KeyboardModifier.ControlModifier,
                )
            )
            complete.assert_called_once_with(CaptureIntent.SAVE)
            complete.reset_mock()
            overlay.keyPressEvent(
                QKeyEvent(
                    QEvent.Type.KeyPress,
                    Qt.Key.Key_S,
                    Qt.KeyboardModifier.ControlModifier,
                )
            )
            overlay.keyPressEvent(
                QKeyEvent(
                    QEvent.Type.KeyPress,
                    Qt.Key.Key_C,
                    Qt.KeyboardModifier.ControlModifier,
                )
            )
            complete.assert_not_called()

    def test_editor_tool_shortcut_uses_unmodified_key_and_remembers_tool(self):
        overlay = self.make_overlay(
            editor_shortcuts={"rect": "Q"},
            remember_tools=True,
        )
        remembered: list[str] = []
        overlay.tool_remembered.connect(remembered.append)
        overlay.keyPressEvent(
            QKeyEvent(
                QEvent.Type.KeyPress,
                Qt.Key.Key_Q,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        self.assertEqual(overlay.active_tool, AnnotationTool.RECTANGLE)
        overlay._set_selection(QRect(20, 20, 100, 60))
        overlay.keyPressEvent(
            QKeyEvent(
                QEvent.Type.KeyPress,
                Qt.Key.Key_Q,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        self.assertEqual(overlay.active_tool, AnnotationTool.RECTANGLE)
        self.assertEqual(remembered, ["rectangle"])
        overlay._on_tool_changed("arrow")
        self.assertEqual(remembered, ["rectangle", "arrow"])

    def test_gif_and_ocr_copy_shortcuts_dispatch_configured_intents(self):
        overlay = self.make_overlay()
        overlay._set_selection(QRect(20, 20, 100, 60))
        with patch.object(overlay, "_complete") as complete:
            overlay.keyPressEvent(
                QKeyEvent(
                    QEvent.Type.KeyPress,
                    Qt.Key.Key_G,
                    Qt.KeyboardModifier.ControlModifier
                    | Qt.KeyboardModifier.ShiftModifier,
                )
            )
            complete.assert_called_once_with(CaptureIntent.RECORD_GIF)
            complete.reset_mock()
            overlay.keyPressEvent(
                QKeyEvent(
                    QEvent.Type.KeyPress,
                    Qt.Key.Key_C,
                    Qt.KeyboardModifier.ControlModifier
                    | Qt.KeyboardModifier.ShiftModifier,
                )
            )
            complete.assert_called_once_with(CaptureIntent.OCR_COPY)

    def test_default_intent_shortcuts_cover_every_capture_action(self):
        overlay = self.make_overlay()
        overlay._set_selection(QRect(20, 20, 100, 60))
        ctrl = Qt.KeyboardModifier.ControlModifier
        ctrl_shift = ctrl | Qt.KeyboardModifier.ShiftModifier
        cases = (
            (Qt.Key.Key_C, ctrl, CaptureIntent.COPY),
            (Qt.Key.Key_S, ctrl, CaptureIntent.SAVE),
            (Qt.Key.Key_T, ctrl, CaptureIntent.PIN),
            (Qt.Key.Key_O, ctrl, CaptureIntent.OCR),
            (Qt.Key.Key_C, ctrl_shift, CaptureIntent.OCR_COPY),
            (Qt.Key.Key_L, ctrl, CaptureIntent.LONG),
            (Qt.Key.Key_R, ctrl_shift, CaptureIntent.RECORD),
            (Qt.Key.Key_G, ctrl_shift, CaptureIntent.RECORD_GIF),
        )
        with patch.object(overlay, "_complete") as complete:
            for key, modifiers, intent in cases:
                complete.reset_mock()
                overlay.keyPressEvent(
                    QKeyEvent(
                        QEvent.Type.KeyPress,
                        key,
                        modifiers,
                    )
                )
                complete.assert_called_once_with(intent)

    def test_editor_tool_shortcuts_cover_every_configured_annotation_tool(self):
        bindings = {
            "rect": "F2",
            "ellipse": "F3",
            "line": "F4",
            "arrow": "F5",
            "pen": "F6",
            "marker": "F7",
            "mosaic": "F8",
            "text": "F9",
            "number": "F10",
            "spotlight": "F11",
            "lens": "F12",
        }
        overlay = self.make_overlay(editor_shortcuts=bindings)
        overlay._set_selection(QRect(20, 20, 180, 120))
        expected_tools = (
            (Qt.Key.Key_F2, AnnotationTool.RECTANGLE),
            (Qt.Key.Key_F3, AnnotationTool.ELLIPSE),
            (Qt.Key.Key_F4, AnnotationTool.LINE),
            (Qt.Key.Key_F5, AnnotationTool.ARROW),
            (Qt.Key.Key_F6, AnnotationTool.PEN),
            (Qt.Key.Key_F7, AnnotationTool.MARKER),
            (Qt.Key.Key_F8, AnnotationTool.MOSAIC),
            (Qt.Key.Key_F9, AnnotationTool.TEXT),
            (Qt.Key.Key_F10, AnnotationTool.NUMBER),
            (Qt.Key.Key_F11, AnnotationTool.SPOTLIGHT),
            (Qt.Key.Key_F12, AnnotationTool.LENS),
        )
        for key, expected in expected_tools:
            overlay.keyPressEvent(
                QKeyEvent(
                    QEvent.Type.KeyPress,
                    key,
                    Qt.KeyboardModifier.NoModifier,
                )
            )
            self.assertEqual(overlay.active_tool, expected)

    def test_text_editor_keeps_keyboard_shortcuts_for_typing(self):
        overlay = self.make_overlay()
        overlay._set_selection(QRect(20, 20, 160, 100))
        overlay._open_text_editor(QPoint(40, 40))
        with patch.object(overlay, "_complete") as complete:
            overlay.keyPressEvent(
                QKeyEvent(
                    QEvent.Type.KeyPress,
                    Qt.Key.Key_C,
                    Qt.KeyboardModifier.ControlModifier,
                )
            )
        complete.assert_not_called()
        self.assertIsNotNone(overlay._text_editor)

    def test_visible_input_method_blocks_editor_shortcuts(self):
        overlay = self.make_overlay()
        overlay._set_selection(QRect(20, 20, 160, 100))
        with patch(
            "anhutoolbox.screenshot.overlay.QGuiApplication",
        ) as gui_application, patch.object(
            overlay,
            "_complete",
        ) as complete:
            gui_application.inputMethod.return_value.isVisible.return_value = True
            overlay.keyPressEvent(
                QKeyEvent(
                    QEvent.Type.KeyPress,
                    Qt.Key.Key_C,
                    Qt.KeyboardModifier.ControlModifier,
                )
            )
        complete.assert_not_called()

    def test_all_shortcut_selects_current_monitor_and_size_editor_applies(self):
        image = make_image(400, 300)
        geometry = QRect(0, 0, 400, 300)
        monitors = (
            MonitorSpec("left", QRect(0, 0, 200, 300), QRect(0, 0, 200, 300), 1.0),
            MonitorSpec("right", QRect(200, 0, 200, 300), QRect(200, 0, 200, 300), 1.0),
        )
        overlay = CaptureOverlay(
            DesktopFrame(image, geometry, monitors),
        )
        self.addCleanup(self._dispose, overlay)
        overlay._cursor_point = QPoint(250, 100)
        overlay.keyPressEvent(
            QKeyEvent(
                QEvent.Type.KeyPress,
                Qt.Key.Key_A,
                Qt.KeyboardModifier.ControlModifier,
            )
        )
        self.assertEqual(overlay.selection, QRect(200, 0, 200, 300))
        with patch.object(overlay, "mapToGlobal", return_value=QPoint(250, 100)):
            self.assertTrue(overlay._apply_selection_size(120, 80))
        self.assertEqual(overlay.selection, QRect(200, 0, 120, 80))

    def test_size_dialog_clamps_dimensions_to_overlay_size(self):
        dialog = CaptureSizeDialog(100, 50, 320, 240)
        self.addCleanup(dialog.deleteLater)
        self.assertEqual(dialog.selected_size(), QSize(100, 50))
        dialog._width.setValue(999)
        dialog._height.setValue(1)
        self.assertEqual(dialog.selected_size(), QSize(320, 8))

    def test_rotated_selection_color_sampling_accepts_rotated_interior(self):
        overlay = self.make_overlay()
        overlay._set_selection(QRect(80, 70, 160, 100))
        overlay._apply_selection_rotation(45.0)
        point = QPoint(160, 190)
        self.assertTrue(overlay._selection_contains(QPointF(point)))
        self.assertFalse(overlay._selection.contains(point))
        self.assertTrue(overlay._sample_color_at(point))
        self.assertEqual(
            overlay._color,
            overlay._image.pixelColor(point).name().upper())
        self.assertFalse(overlay._sampling_color)

    def test_color_shortcut_samples_pixel_for_current_annotation(self):
        overlay = self.make_overlay()
        overlay._set_selection(QRect(20, 20, 180, 120))
        annotation = Annotation(
            AnnotationTool.RECTANGLE,
            [QPointF(30, 30), QPointF(80, 70)],
            color="#000000",
        )
        overlay._annotations.append(annotation)
        overlay._selected_annotation = annotation
        overlay.keyPressEvent(
            QKeyEvent(
                QEvent.Type.KeyPress,
                Qt.Key.Key_C,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        self.assertTrue(overlay._sampling_color)
        expected = overlay._image.pixelColor(QPoint(50, 50)).name().upper()
        overlay.mousePressEvent(
            mouse_event(
                QEvent.Type.MouseButtonPress,
                QPointF(50, 50),
            )
        )
        self.assertFalse(overlay._sampling_color)
        self.assertEqual(annotation.color, expected)
        self.assertEqual(len(overlay._undo_stack), 1)

    def test_wasd_and_arrow_shortcuts_nudge_selection(self):
        overlay = self.make_overlay()
        overlay._set_selection(QRect(50, 50, 80, 60))
        overlay.keyPressEvent(
            QKeyEvent(
                QEvent.Type.KeyPress,
                Qt.Key.Key_A,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        self.assertEqual(overlay.selection.x(), 49)
        overlay.keyPressEvent(
            QKeyEvent(
                QEvent.Type.KeyPress,
                Qt.Key.Key_D,
                Qt.KeyboardModifier.ShiftModifier,
            )
        )
        self.assertEqual(overlay.selection.x(), 59)

    def test_uia_lookup_is_scaled_translated_stale_safe_and_stopped(self):
        geometry = QRect(100, 100, 320, 240)
        monitor = MonitorSpec(
            "scaled",
            geometry,
            QRect(200, 200, 640, 480),
            2.0,
        )
        provider = _FakeSnapProvider(
            [(202, "Window", QRect(240, 240, 200, 160))],
            {},
        )
        service = _FakeUiaService()
        overlay = CaptureOverlay(
            DesktopFrame(make_image(), geometry, (monitor,)),
            snap_provider=provider,
            uia_service=service,
            uia_debounce_ms=-1,
            detect_mode="elements",
        )
        self.addCleanup(self._dispose, overlay)
        overlay._cursor_point = QPoint(60, 60)
        with patch.object(
            overlay,
            "mapToGlobal",
            return_value=QPoint(160, 160),
        ):
            overlay._refresh_hover()
            self.assertEqual(
                overlay._base_hover_target.rect,
                QRect(20, 20, 100, 80),
            )
            overlay._dispatch_uia_lookup()
            self.assertEqual(service.calls[0], (QPoint(320, 320), 202))
            stale_token = overlay._uia_pending_token
            overlay._refresh_hover()
            service.resolved.emit(
                stale_token,
                UiaControlTarget(
                    QRect(300, 300, 120, 60),
                    "Stale",
                    50000,
                    202,
                ),
            )
            self.assertEqual(
                overlay._hover_target.rect,
                QRect(20, 20, 100, 80),
            )
            overlay._dispatch_uia_lookup()
            service.resolved.emit(
                overlay._uia_pending_token,
                UiaControlTarget(
                    QRect(300, 300, 120, 60),
                    "Button",
                    50000,
                    202,
                ),
            )
            self.assertEqual(
                overlay._hover_target.rect,
                QRect(50, 50, 60, 30),
            )
            self.assertEqual(overlay._hover_target.title, "Button")
        overlay.cancel()
        self.assertTrue(service.stopped)


class RotationRegressionTests(unittest.TestCase):
    def make_overlay(self, **kwargs):
        overlay = CaptureOverlay(
            DesktopFrame(make_image(), QRect(0, 0, 320, 240), ()),
            **kwargs,
        )
        self.addCleanup(self._dispose, overlay)
        return overlay

    @staticmethod
    def _dispose(widget) -> None:
        widget.deleteLater()
        APP.processEvents()

    def test_annotation_rotation_drives_bounds_hit_and_painting(self):
        rectangle = Annotation(
            AnnotationTool.RECTANGLE,
            [QPointF(20, 20), QPointF(60, 40)],
            color="#FF0000",
            width=2,
            filled=True,
        )
        rectangle.rotate_about(QPointF(40, 30), 90)
        self.assertAlmostEqual(rectangle.rotation, 90.0)
        self.assertEqual(rectangle.bounds(), QRect(30, 10, 20, 40))
        self.assertTrue(rectangle.contains(QPointF(40, 15)))
        self.assertFalse(rectangle.contains(QPointF(15, 30)))

        image = QImage(100, 100, QImage.Format.Format_ARGB32)
        image.fill(QColor("#FFFFFF"))
        painter = QPainter(image)
        rectangle.paint(
            painter,
            image,
            QRect(0, 0, 100, 100),
        )
        painter.end()
        rendered = image.pixelColor(40, 15)
        self.assertEqual(rendered.red(), 255)
        self.assertLess(rendered.green(), 255)
        self.assertLess(rendered.blue(), 255)

        oriented = Annotation(
            AnnotationTool.RECTANGLE,
            [QPointF(20, 20), QPointF(60, 40)],
            color="#0000FF",
            width=2,
            filled=True,
            rotation=90,
        )
        image.fill(QColor("#FFFFFF"))
        painter = QPainter(image)
        oriented.paint(painter, image, QRect(0, 0, 100, 100))
        painter.end()
        rendered = image.pixelColor(40, 15)
        self.assertLess(rendered.red(), 255)
        self.assertLess(rendered.green(), 255)
        self.assertEqual(rendered.blue(), 255)

        shifted = Annotation(
            AnnotationTool.RECTANGLE,
            [QPointF(20, 20), QPointF(60, 40)],
        )
        shifted.rotate_about(QPointF(20, 20), 90)
        self.assertEqual(shifted.rotation, 90.0)
        self.assertEqual(shifted.start, QPointF(-10, 30))
        self.assertEqual(shifted.end, QPointF(30, 50))
        self.assertEqual(shifted.bounds(), QRect(0, 20, 20, 40))

    def test_text_rotation_keeps_visual_center_and_adds_orientation(self):
        text = Annotation(
            AnnotationTool.TEXT,
            [QPointF(30, 40), QPointF(30, 40)],
            text="rotate",
            rotation=10,
        )
        before = text.bounds().center()
        pivot = QPointF(100, 100)
        radians_value = radians(90)
        expected = QPointF(
            pivot.x()
            + (before.x() - pivot.x()) * cos(radians_value)
            - (before.y() - pivot.y()) * sin(radians_value),
            pivot.y()
            + (before.x() - pivot.x()) * sin(radians_value)
            + (before.y() - pivot.y()) * cos(radians_value),
        )
        text.rotate_about(pivot, 90)
        self.assertAlmostEqual(text.rotation, 100.0)
        self.assertAlmostEqual(text.bounds().center().x(), expected.x(), places=5)
        self.assertAlmostEqual(text.bounds().center().y(), expected.y(), places=5)

    def test_rotated_to_canvas_maps_strokes_and_boxes(self):
        line = Annotation(
            AnnotationTool.LINE,
            [QPointF(30, 50), QPointF(70, 50)],
            rotation=30,
        )
        mapped_line = line.rotated_to_canvas(
            QPointF(50, 50),
            90,
            2,
            2,
            QPointF(50, 50),
        )
        self.assertAlmostEqual(mapped_line.start.x(), 30.0, places=4)
        self.assertAlmostEqual(mapped_line.start.y(), 84.641, places=3)
        self.assertAlmostEqual(mapped_line.end.x(), 70.0, places=4)
        self.assertAlmostEqual(mapped_line.end.y(), 15.359, places=3)
        self.assertAlmostEqual(mapped_line.rotation, 0.0)

        box = Annotation(
            AnnotationTool.RECTANGLE,
            [QPointF(40, 40), QPointF(60, 60)],
            rotation=30,
        )
        mapped_box = box.rotated_to_canvas(
            QPointF(50, 50),
            90,
            2,
            2,
            QPointF(50, 50),
        )
        self.assertEqual(mapped_box.geometry_bounds(), QRect(30, 30, 40, 40))
        self.assertAlmostEqual(mapped_box.rotation, -60.0)

    def test_selection_rotation_is_undoable_and_ctrl_r_opens_size_editor(self):
        overlay = self.make_overlay()
        overlay._set_selection(QRect(60, 50, 100, 60))
        annotation = Annotation(
            AnnotationTool.RECTANGLE,
            [QPointF(75, 65), QPointF(110, 85)],
        )
        overlay._annotations.append(annotation)

        overlay._on_image_action("rotate")
        self.assertAlmostEqual(overlay.selection_rotation, 90.0)
        self.assertEqual(
            overlay.annotations[0].points,
            [QPointF(75, 65), QPointF(110, 85)],
        )
        self.assertAlmostEqual(overlay.annotations[0].rotation, 0.0)

        overlay._on_annotation_action("undo")
        self.assertAlmostEqual(overlay.selection_rotation, 0.0)
        overlay._on_annotation_action("redo")
        self.assertAlmostEqual(overlay.selection_rotation, 90.0)

        with patch.object(
            overlay,
            "open_size_editor",
            return_value=False,
        ) as open_size:
            overlay.keyPressEvent(
                QKeyEvent(
                    QEvent.Type.KeyPress,
                    Qt.Key.Key_R,
                    Qt.KeyboardModifier.ControlModifier,
                )
            )
        open_size.assert_called_once_with()
        self.assertAlmostEqual(overlay.selection_rotation, 90.0)

    def test_selection_rotation_handle_snaps_with_shift(self):
        overlay = self.make_overlay()
        overlay._set_selection(QRect(60, 70, 120, 80))
        center = overlay._selection_rectf().center()
        handle = overlay._selection_rotation_handle_point()
        self.assertIsNotNone(handle)
        target = QPointF(
            center.x() + 60 * cos(radians(-55)),
            center.y() + 60 * sin(radians(-55)),
        )
        overlay.mousePressEvent(
            mouse_event(QEvent.Type.MouseButtonPress, handle)
        )
        overlay.mouseMoveEvent(
            mouse_event(
                QEvent.Type.MouseMove,
                target,
                modifiers=Qt.KeyboardModifier.ShiftModifier,
            )
        )
        overlay.mouseReleaseEvent(
            mouse_event(
                QEvent.Type.MouseButtonRelease,
                target,
                buttons=Qt.MouseButton.NoButton,
                modifiers=Qt.KeyboardModifier.ShiftModifier,
            )
        )
        self.assertAlmostEqual(overlay.selection_rotation, 30.0, delta=0.05)
        self.assertEqual(len(overlay._undo_stack), 1)
        overlay._on_annotation_action("undo")
        self.assertAlmostEqual(overlay.selection_rotation, 0.0)

    def test_rotated_selection_resize_keeps_anchor_and_undoes(self):
        overlay = self.make_overlay()
        original = QRect(100, 70, 120, 80)
        overlay._set_selection(original)
        overlay.rotate_selection_by(90)
        handles = overlay._handle_rects()
        fixed_handle = handles[0].center()
        moving_handle = handles[4].center()
        overlay.mousePressEvent(
            mouse_event(
                QEvent.Type.MouseButtonPress,
                QPointF(moving_handle),
            )
        )
        overlay.mouseMoveEvent(
            mouse_event(
                QEvent.Type.MouseMove,
                QPointF(moving_handle.x() - 10, moving_handle.y() + 12),
            )
        )
        overlay.mouseReleaseEvent(
            mouse_event(
                QEvent.Type.MouseButtonRelease,
                QPointF(moving_handle.x() - 10, moving_handle.y() + 12),
                buttons=Qt.MouseButton.NoButton,
            )
        )
        self.assertAlmostEqual(overlay.selection.width(), 132, delta=1.5)
        self.assertAlmostEqual(overlay.selection.height(), 90, delta=1.5)
        self.assertAlmostEqual(overlay.selection_rotation, 90.0)
        fixed_after = overlay._handle_rects()[0].center()
        self.assertLessEqual(
            hypot(fixed_after.x() - fixed_handle.x(), fixed_after.y() - fixed_handle.y()),
            1.5,
        )
        overlay._on_annotation_action("undo")
        self.assertEqual(overlay.selection, original)
        self.assertAlmostEqual(overlay.selection_rotation, 90.0)

    def test_rotated_selection_moves_with_arrow_and_undoes(self):
        overlay = self.make_overlay()
        original = QRect(110, 80, 100, 60)
        overlay._set_selection(original)
        overlay._apply_selection_rotation(45.0)
        annotation = Annotation(
            AnnotationTool.RECTANGLE,
            [QPointF(130, 95), QPointF(170, 120)],
        )
        overlay._annotations.append(annotation)
        overlay.keyPressEvent(
            QKeyEvent(
                QEvent.Type.KeyPress,
                Qt.Key.Key_Right,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        self.assertEqual(overlay.selection, original.translated(1, 0))
        self.assertEqual(
            overlay.annotations[0].points,
            [QPointF(131, 95), QPointF(171, 120)],
        )
        self.assertAlmostEqual(overlay.selection_rotation, 45.0)
        overlay._on_annotation_action("undo")
        self.assertEqual(overlay.selection, original)
        self.assertEqual(overlay.annotations[0].points[0], QPointF(130, 95))

    def test_annotation_rotation_handle_changes_angle_and_undoes(self):
        overlay = self.make_overlay()
        overlay._set_selection(QRect(10, 10, 280, 200))
        annotation = Annotation(
            AnnotationTool.RECTANGLE,
            [QPointF(80, 60), QPointF(180, 100)],
        )
        overlay._annotations.append(annotation)
        overlay._selected_annotation = annotation
        center = annotation.rotation_bounds().center()
        handle = overlay._annotation_rotation_handle_point()
        self.assertIsNotNone(handle)
        target = QPointF(
            center.x() + 60 * cos(radians(-60)),
            center.y() + 60 * sin(radians(-60)),
        )
        overlay.mousePressEvent(
            mouse_event(QEvent.Type.MouseButtonPress, handle)
        )
        overlay.mouseMoveEvent(
            mouse_event(QEvent.Type.MouseMove, target)
        )
        overlay.mouseReleaseEvent(
            mouse_event(
                QEvent.Type.MouseButtonRelease,
                target,
                buttons=Qt.MouseButton.NoButton,
            )
        )
        self.assertAlmostEqual(
            overlay.annotations[0].rotation,
            30.0,
            delta=0.05,
        )
        self.assertEqual(len(overlay._undo_stack), 1)
        overlay._on_annotation_action("undo")
        self.assertAlmostEqual(overlay.annotations[0].rotation, 0.0)
        overlay._on_annotation_action("redo")
        self.assertAlmostEqual(
            overlay.annotations[0].rotation,
            30.0,
            delta=0.05,
        )

    def test_vertical_line_has_annotation_rotation_handle(self):
        overlay = self.make_overlay()
        overlay._set_selection(QRect(10, 10, 260, 220))
        line = Annotation(
            AnnotationTool.LINE,
            [QPointF(120, 70), QPointF(120, 180)],
        )
        overlay._annotations.append(line)
        overlay._selected_annotation = line

        bounds = line.rotation_bounds()
        self.assertEqual(bounds.width(), 0.0)
        self.assertGreater(bounds.height(), 0.0)
        handle = overlay._annotation_rotation_handle_point()
        self.assertIsNotNone(handle)
        self.assertLess(handle.y(), bounds.top())

    def test_rotated_annotation_resize_keeps_opposite_handle(self):
        overlay = self.make_overlay()
        overlay._set_selection(QRect(10, 10, 300, 220))
        annotation = Annotation(
            AnnotationTool.RECTANGLE,
            [QPointF(80, 60), QPointF(180, 100)],
            rotation=45,
        )
        overlay._annotations.append(annotation)
        overlay._selected_annotation = annotation
        handles = overlay._annotation_handle_rects()
        fixed = handles[0].center()
        moving = handles[4].center()
        overlay.mousePressEvent(
            mouse_event(
                QEvent.Type.MouseButtonPress,
                QPointF(moving),
            )
        )
        delta = QPointF(
            20 * cos(radians(45)),
            20 * sin(radians(45)),
        )
        target = QPointF(moving) + delta
        overlay.mouseMoveEvent(
            mouse_event(QEvent.Type.MouseMove, target)
        )
        overlay.mouseReleaseEvent(
            mouse_event(
                QEvent.Type.MouseButtonRelease,
                target,
                buttons=Qt.MouseButton.NoButton,
            )
        )
        self.assertAlmostEqual(
            overlay.annotations[0].geometry_bounds().width(),
            120,
            delta=3.0,
        )
        self.assertAlmostEqual(
            overlay.annotations[0].geometry_bounds().height(),
            40,
            delta=1.0,
        )
        self.assertAlmostEqual(overlay.annotations[0].rotation, 45.0)
        fixed_after = overlay._annotation_handle_rects()[0].center()
        self.assertLessEqual(
            hypot(fixed_after.x() - fixed.x(), fixed_after.y() - fixed.y()),
            1.5,
        )
        overlay._on_annotation_action("undo")
        self.assertEqual(
            overlay.annotations[0].geometry_bounds(),
            QRect(80, 60, 100, 40),
        )

    def test_rotated_line_endpoint_drag_bakes_other_endpoint(self):
        overlay = self.make_overlay()
        overlay._set_selection(QRect(10, 10, 300, 220))
        annotation = Annotation(
            AnnotationTool.LINE,
            [QPointF(80, 80), QPointF(180, 80)],
            rotation=90,
        )
        overlay._annotations.append(annotation)
        overlay._selected_annotation = annotation
        overlay.mousePressEvent(
            mouse_event(
                QEvent.Type.MouseButtonPress,
                QPointF(130, 130),
            )
        )
        overlay.mouseMoveEvent(
            mouse_event(
                QEvent.Type.MouseMove,
                QPointF(150, 140),
            )
        )
        overlay.mouseReleaseEvent(
            mouse_event(
                QEvent.Type.MouseButtonRelease,
                QPointF(150, 140),
                buttons=Qt.MouseButton.NoButton,
            )
        )
        self.assertAlmostEqual(overlay.annotations[0].rotation, 0.0)
        self.assertAlmostEqual(overlay.annotations[0].start.x(), 130.0)
        self.assertAlmostEqual(overlay.annotations[0].start.y(), 30.0)
        self.assertEqual(overlay.annotations[0].end, QPointF(150, 140))

    def test_rotated_export_rotates_pixels_and_annotations_together(self):
        frame = DesktopFrame(
            make_quadrant_image(),
            QRect(0, 0, 320, 240),
            (),
        )
        overlay = CaptureOverlay(frame)
        self.addCleanup(self._dispose, overlay)
        selection = QRect(20, 30, 100, 60)
        overlay._set_selection(selection)
        overlay._apply_selection_rotation(90.0)
        overlay._annotations.append(
            Annotation(
                AnnotationTool.RECTANGLE,
                [QPointF(80, 20), QPointF(90, 50)],
                color="#FF00FF",
                width=1,
                filled=True,
            )
        )
        results = []
        overlay.completed.connect(results.append)
        overlay._complete(CaptureIntent.COPY)
        self.assertEqual(len(results), 1)
        result = results[0]
        self.assertEqual(result.image.width(), 100)
        self.assertEqual(result.image.height(), 60)
        self.assertEqual(result.source_image.width(), 100)
        self.assertEqual(result.source_image.height(), 60)
        self.assertEqual(result.bounds, QRect(40, 10, 60, 100))
        self.assertEqual(
            result.source_image.pixelColor(75, 15),
            QColor(0, 255, 0),
        )
        self.assertEqual(
            result.source_image.pixelColor(25, 45),
            QColor(255, 0, 255),
        )
        self.assertEqual(
            result.source_image.pixelColor(75, 45),
            QColor(255, 0, 0),
        )
        source_pixel = result.source_image.pixelColor(25, 15)
        annotated_pixel = result.image.pixelColor(25, 15)
        self.assertEqual(source_pixel, QColor(0, 255, 255))
        self.assertGreater(annotated_pixel.red(), 20)
        self.assertGreater(annotated_pixel.green(), 180)
        self.assertEqual(annotated_pixel.blue(), 255)

    def test_rotated_export_preserves_high_dpi_and_native_size(self):
        logical = make_quadrant_image(320, 240)
        native = make_quadrant_image(480, 360)
        monitor = MonitorSpec(
            "scaled",
            QRect(0, 0, 320, 240),
            QRect(0, 0, 480, 360),
            1.5,
        )
        frame = DesktopFrame(
            logical,
            QRect(0, 0, 320, 240),
            (monitor,),
            (NativeMonitorFrame(monitor, native),),
        )
        overlay = CaptureOverlay(frame)
        self.addCleanup(self._dispose, overlay)
        overlay._set_selection(QRect(20, 30, 100, 60))
        overlay._apply_selection_rotation(90.0)
        results = []
        overlay.completed.connect(results.append)
        overlay._complete(CaptureIntent.COPY)
        result = results[0]
        self.assertEqual(result.image.width(), 150)
        self.assertEqual(result.image.height(), 90)
        self.assertAlmostEqual(result.image.devicePixelRatio(), 1.5)
        self.assertEqual(result.image.pixelColor(75, 45).alpha(), 255)

    def test_rotated_export_at_45_degrees_keeps_interior_and_annotation(self):
        logical = QImage(320, 240, QImage.Format.Format_ARGB32)
        logical.fill(QColor("#0044FF"))
        overlay = CaptureOverlay(
            DesktopFrame(logical, QRect(0, 0, 320, 240), ())
        )
        self.addCleanup(self._dispose, overlay)
        overlay._set_selection(QRect(20, 30, 100, 60))
        overlay._apply_selection_rotation(45.0)
        overlay._annotations.append(
            Annotation(
                AnnotationTool.RECTANGLE,
                [QPointF(50, 50), QPointF(90, 70)],
                color="#FF0000",
                width=1,
                filled=True,
            )
        )
        results = []
        overlay.completed.connect(results.append)
        overlay._complete(CaptureIntent.COPY)
        result = results[0]
        self.assertEqual(result.image.width(), 100)
        self.assertEqual(result.image.height(), 60)
        self.assertEqual(result.source_image.pixelColor(50, 30), QColor("#0044FF"))
        annotated = result.image.pixelColor(50, 30)
        self.assertGreater(annotated.red(), 20)
        self.assertGreater(annotated.blue(), 180)
        for x, y in ((2, 2), (97, 2), (2, 57), (97, 57)):
            self.assertGreater(result.image.pixelColor(x, y).alpha(), 245)

    def test_rotated_long_capture_uses_axis_aligned_fallback(self):
        overlay = self.make_overlay()
        selection = QRect(20, 30, 100, 60)
        overlay._set_selection(selection)
        overlay._apply_selection_rotation(45.0)
        results = []
        overlay.completed.connect(results.append)
        overlay._complete(CaptureIntent.LONG)
        self.assertEqual(len(results), 1)
        result = results[0]
        self.assertEqual(result.intent, CaptureIntent.LONG)
        self.assertEqual(result.image.size(), selection.size())
        self.assertEqual(result.bounds, selection)

    def test_exit_confirmation_modes_only_cancel_after_yes(self):
        expected = {
            "never": (False, False),
            "esc": (False, False),
            "right": (False, True),
            "both": (False, True),
        }
        for mode, values in expected.items():
            overlay = self.make_overlay(exit_ask_mode=mode)
            self.assertEqual(
                overlay._cancel_needs_confirmation(right_click=False),
                values[0],
            )
            self.assertEqual(
                overlay._cancel_needs_confirmation(right_click=True),
                values[1],
            )

        event = QKeyEvent(
            QEvent.Type.KeyPress,
            Qt.Key.Key_Escape,
            Qt.KeyboardModifier.NoModifier,
        )
        for mode in ("never", "esc", "right", "both"):
            overlay = self.make_overlay(exit_ask_mode=mode)
            canceled = []

            def record_cancel(_value=None, bucket=canceled):
                bucket.append(True)

            overlay.canceled.connect(record_cancel)
            with patch(
                "anhutoolbox.screenshot.overlay.QMessageBox.question"
            ) as question:
                overlay.keyPressEvent(event)
            self.assertEqual(canceled, [True], mode)
            question.assert_not_called()

        overlay = self.make_overlay(exit_ask_mode="right")
        canceled = []
        overlay.canceled.connect(lambda: canceled.append(True))
        with patch(
            "anhutoolbox.screenshot.overlay.QMessageBox.question",
            return_value=QMessageBox.StandardButton.No,
        ) as question:
            overlay._request_cancel(right_click=True)
        self.assertEqual(canceled, [])
        question.assert_called_once()

    def test_escape_closes_overlay_immediately_from_any_interaction_state(self):
        def selected_annotation(overlay):
            overlay._set_selection(QRect(10, 10, 220, 170))
            annotation = Annotation(
                AnnotationTool.RECTANGLE,
                [QPointF(40, 40), QPointF(90, 80)],
            )
            overlay._annotations.append(annotation)
            overlay._selected_annotation = annotation

        def active_drawing(overlay):
            overlay._set_selection(QRect(10, 10, 220, 170))
            overlay._begin_annotation(QPointF(40, 40))
            overlay.mouseMoveEvent(
                mouse_event(QEvent.Type.MouseMove, QPointF(80, 70))
            )

        def color_sampling(overlay):
            overlay._set_selection(QRect(10, 10, 220, 170))
            overlay._toggle_color_sampling()

        def text_editing(overlay):
            overlay._set_selection(QRect(10, 10, 220, 170))
            overlay._activate_tool(AnnotationTool.TEXT, remember=False)
            overlay._begin_annotation(QPointF(40, 40))

        def assert_direct_escape(setup, *, via_editor=False):
            overlay = self.make_overlay(exit_ask_mode="right")
            canceled = []
            completed = []
            overlay.canceled.connect(
                lambda bucket=canceled: bucket.append(True)
            )
            overlay.completed.connect(completed.append)
            setup(overlay)
            target = overlay._text_editor if via_editor else overlay
            self.assertIsNotNone(target)
            event = QKeyEvent(
                QEvent.Type.KeyPress,
                Qt.Key.Key_Escape,
                Qt.KeyboardModifier.NoModifier,
            )
            with patch(
                "anhutoolbox.screenshot.overlay.QMessageBox.question"
            ) as question:
                target.keyPressEvent(event)
            self.assertEqual(canceled, [True])
            self.assertEqual(completed, [])
            self.assertTrue(overlay._completed)
            self.assertIsNone(overlay._text_editor)
            question.assert_not_called()

        assert_direct_escape(selected_annotation)
        assert_direct_escape(active_drawing)
        assert_direct_escape(color_sampling)
        assert_direct_escape(text_editing, via_editor=True)

    def test_uniform_arrow_preference_reaches_new_annotations(self):
        overlay = self.make_overlay(uniform_arrow=True)
        overlay._set_selection(QRect(10, 10, 220, 180))
        overlay._activate_tool(AnnotationTool.ARROW, remember=False)
        overlay.mousePressEvent(
            mouse_event(QEvent.Type.MouseButtonPress, QPointF(40, 50))
        )
        overlay.mouseMoveEvent(
            mouse_event(QEvent.Type.MouseMove, QPointF(150, 110))
        )
        overlay.mouseReleaseEvent(
            mouse_event(
                QEvent.Type.MouseButtonRelease,
                QPointF(150, 110),
                buttons=Qt.MouseButton.NoButton,
            )
        )
        self.assertEqual(len(overlay.annotations), 1)
        self.assertTrue(overlay.annotations[0].uniform_arrow)

    def test_windows_detect_mode_skips_child_controls_and_uia(self):
        provider = _FakeSnapProvider(
            [(202, "Front", QRect(100, 50, 100, 80))],
            {202: (303, QRect(110, 60, 32, 24))},
        )
        uia = _FakeUiaService()
        overlay = self.make_overlay(
            snap_provider=provider,
            uia_service=uia,
            detect_mode="windows",
        )
        overlay._cursor_point = QPoint(115, 70)
        overlay._refresh_hover()
        self.assertIsNotNone(overlay._hover_target)
        self.assertEqual(overlay._hover_target.kind, "window")
        self.assertEqual(provider.control_calls, [])
        self.assertEqual(uia.calls, [])

    def test_capture_result_carries_application_prefix(self):
        overlay = self.make_overlay(application_name="Demo_")
        overlay._set_selection(QRect(20, 20, 80, 60))
        results = []
        overlay.completed.connect(results.append)
        overlay._complete(CaptureIntent.COPY)
        self.assertEqual(results[0].application_name, "Demo_")

    def test_confirm_button_completes_copy_with_light_toolbar(self):
        overlay = self.make_overlay()
        overlay._set_selection(QRect(10, 20, 120, 80))
        results = []
        overlay.completed.connect(results.append)
        toolbar = overlay._toolbar
        style = toolbar.styleSheet().lower()
        self.assertIn("#f8fafc", style)
        self.assertNotIn("#111827", style)
        self.assertEqual(
            toolbar.confirm_button.objectName(),
            "CaptureConfirmButton",
        )
        property_row = toolbar.layout().itemAt(1).layout()
        self.assertLess(
            property_row.indexOf(toolbar.close_button),
            property_row.indexOf(toolbar.confirm_button),
        )
        toolbar.confirm_button.click()
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].intent, CaptureIntent.COPY)

    def test_drawing_tool_can_move_its_selected_arrow_and_pen(self):
        overlay = self.make_overlay()
        overlay._set_selection(QRect(10, 10, 280, 200))
        overlay._activate_tool(AnnotationTool.ARROW, remember=False)
        overlay.mousePressEvent(
            mouse_event(QEvent.Type.MouseButtonPress, QPointF(40, 50))
        )
        overlay.mouseMoveEvent(
            mouse_event(QEvent.Type.MouseMove, QPointF(130, 50))
        )
        overlay.mouseReleaseEvent(
            mouse_event(
                QEvent.Type.MouseButtonRelease,
                QPointF(130, 50),
                buttons=Qt.MouseButton.NoButton,
            )
        )
        self.assertEqual(len(overlay.annotations), 1)
        arrow = overlay.annotations[0]
        self.assertIs(overlay._selected_annotation, arrow)

        overlay.mousePressEvent(
            mouse_event(QEvent.Type.MouseButtonPress, QPointF(85, 50))
        )
        overlay.mouseMoveEvent(
            mouse_event(QEvent.Type.MouseMove, QPointF(100, 65))
        )
        overlay.mouseReleaseEvent(
            mouse_event(
                QEvent.Type.MouseButtonRelease,
                QPointF(100, 65),
                buttons=Qt.MouseButton.NoButton,
            )
        )
        self.assertEqual(overlay._tool, AnnotationTool.ARROW)
        self.assertEqual(arrow.points[0], QPointF(55, 65))
        self.assertEqual(arrow.points[1], QPointF(145, 65))
        self.assertEqual(len(overlay.annotations), 1)

        overlay._activate_tool(AnnotationTool.PEN, remember=False)
        overlay.mousePressEvent(
            mouse_event(QEvent.Type.MouseButtonPress, QPointF(40, 110))
        )
        overlay.mouseMoveEvent(
            mouse_event(QEvent.Type.MouseMove, QPointF(80, 110))
        )
        overlay.mouseMoveEvent(
            mouse_event(QEvent.Type.MouseMove, QPointF(120, 110))
        )
        overlay.mouseReleaseEvent(
            mouse_event(
                QEvent.Type.MouseButtonRelease,
                QPointF(120, 110),
                buttons=Qt.MouseButton.NoButton,
            )
        )
        self.assertEqual(len(overlay.annotations), 2)
        pen = overlay.annotations[1]
        self.assertIs(overlay._selected_annotation, pen)
        original_pen_points = [QPointF(point) for point in pen.points]

        overlay.mousePressEvent(
            mouse_event(QEvent.Type.MouseButtonPress, QPointF(60, 110))
        )
        overlay.mouseMoveEvent(
            mouse_event(QEvent.Type.MouseMove, QPointF(72, 122))
        )
        overlay.mouseReleaseEvent(
            mouse_event(
                QEvent.Type.MouseButtonRelease,
                QPointF(72, 122),
                buttons=Qt.MouseButton.NoButton,
            )
        )
        self.assertEqual(overlay._tool, AnnotationTool.PEN)
        self.assertEqual(
            pen.points,
            [
                QPointF(point.x() + 12, point.y() + 12)
                for point in original_pen_points
            ],
        )
        self.assertEqual(len(overlay.annotations), 2)

    def test_removed_select_tool_normalizes_legacy_configuration(self):
        overlay = self.make_overlay(initial_tool="select")
        self.assertNotIn(
            AnnotationTool.SELECT,
            overlay._toolbar._tool_buttons,
        )
        self.assertNotIn(
            AnnotationTool.SELECT,
            [tool for tool, _label, _tip in overlay._toolbar._TOOLS],
        )
        self.assertIs(overlay.active_tool, AnnotationTool.RECTANGLE)
        overlay._activate_tool(AnnotationTool.SELECT, remember=False)
        self.assertIs(overlay.active_tool, AnnotationTool.RECTANGLE)

    def test_outline_hover_and_drag_directly_move_an_unselected_shape(self):
        overlay = self.make_overlay()
        overlay._set_selection(QRect(10, 10, 260, 180))
        annotation = Annotation(
            AnnotationTool.RECTANGLE,
            [QPointF(40, 40), QPointF(100, 80)],
        )
        overlay._annotations.append(annotation)

        overlay.mouseMoveEvent(
            mouse_event(
                QEvent.Type.MouseMove,
                QPointF(70, 40),
                button=Qt.MouseButton.NoButton,
                buttons=Qt.MouseButton.NoButton,
            )
        )
        self.assertEqual(
            overlay.cursor().shape(),
            Qt.CursorShape.SizeAllCursor,
        )
        overlay.mousePressEvent(
            mouse_event(QEvent.Type.MouseButtonPress, QPointF(70, 40))
        )
        overlay.mouseMoveEvent(
            mouse_event(QEvent.Type.MouseMove, QPointF(82, 52))
        )
        overlay.mouseReleaseEvent(
            mouse_event(
                QEvent.Type.MouseButtonRelease,
                QPointF(82, 52),
                buttons=Qt.MouseButton.NoButton,
            )
        )
        self.assertIs(overlay._selected_annotation, annotation)
        self.assertIs(overlay._tool, AnnotationTool.RECTANGLE)
        self.assertEqual(
            annotation.points,
            [QPointF(52, 52), QPointF(112, 92)],
        )

        overlay._set_selection(QRect(150, 50, 80, 80))
        overlay.mouseMoveEvent(
            mouse_event(
                QEvent.Type.MouseMove,
                QPointF(70, 52),
                button=Qt.MouseButton.NoButton,
                buttons=Qt.MouseButton.NoButton,
            )
        )
        self.assertEqual(
            overlay.cursor().shape(),
            Qt.CursorShape.CrossCursor,
        )

    def test_shape_interior_remains_available_for_drawing(self):
        overlay = self.make_overlay()
        overlay._set_selection(QRect(10, 10, 260, 180))
        existing = Annotation(
            AnnotationTool.RECTANGLE,
            [QPointF(40, 40), QPointF(120, 100)],
        )
        overlay._annotations.append(existing)

        overlay.mouseMoveEvent(
            mouse_event(
                QEvent.Type.MouseMove,
                QPointF(70, 70),
                button=Qt.MouseButton.NoButton,
                buttons=Qt.MouseButton.NoButton,
            )
        )
        self.assertEqual(
            overlay.cursor().shape(),
            Qt.CursorShape.CrossCursor,
        )
        overlay.mousePressEvent(
            mouse_event(QEvent.Type.MouseButtonPress, QPointF(70, 70))
        )
        overlay.mouseMoveEvent(
            mouse_event(QEvent.Type.MouseMove, QPointF(90, 90))
        )
        overlay.mouseReleaseEvent(
            mouse_event(
                QEvent.Type.MouseButtonRelease,
                QPointF(90, 90),
                buttons=Qt.MouseButton.NoButton,
            )
        )
        self.assertEqual(len(overlay.annotations), 2)
        self.assertEqual(
            existing.points,
            [QPointF(40, 40), QPointF(120, 100)],
        )
        self.assertIs(overlay._tool, AnnotationTool.RECTANGLE)
        self.assertEqual(
            overlay.annotations[-1].points,
            [QPointF(70, 70), QPointF(90, 90)],
        )

    def test_annotation_handles_show_directional_resize_cursors(self):
        overlay = self.make_overlay()
        overlay._set_selection(QRect(10, 10, 260, 180))
        annotation = Annotation(
            AnnotationTool.RECTANGLE,
            [QPointF(40, 40), QPointF(100, 80)],
        )
        overlay._annotations.append(annotation)
        overlay._selected_annotation = annotation

        overlay.mouseMoveEvent(
            mouse_event(
                QEvent.Type.MouseMove,
                QPointF(70, 40),
                button=Qt.MouseButton.NoButton,
                buttons=Qt.MouseButton.NoButton,
            )
        )
        self.assertEqual(
            overlay.cursor().shape(),
            Qt.CursorShape.SizeVerCursor,
        )
        overlay.mouseMoveEvent(
            mouse_event(
                QEvent.Type.MouseMove,
                QPointF(100, 80),
                button=Qt.MouseButton.NoButton,
                buttons=Qt.MouseButton.NoButton,
            )
        )
        self.assertEqual(
            overlay.cursor().shape(),
            Qt.CursorShape.SizeFDiagCursor,
        )


class OverlayPolishRegressionTests(unittest.TestCase):
    def make_overlay(self, **kwargs):
        overlay = CaptureOverlay(
            DesktopFrame(make_image(), QRect(0, 0, 320, 240), ()),
            **kwargs,
        )
        self.addCleanup(self._dispose, overlay)
        return overlay

    @staticmethod
    def _dispose(widget) -> None:
        widget.deleteLater()
        APP.processEvents()

    def test_magnifier_center_shows_source_pixel_even_at_screen_edges(self):
        image = QImage(200, 200, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(QColor("#336699"))
        image.setPixelColor(0, 0, QColor("#FF0000"))
        image.setPixelColor(100, 100, QColor("#00FF00"))
        overlay = CaptureOverlay(
            DesktopFrame(
                image,
                QRect(0, 0, 200, 200),
                (),
            )
        )
        self.addCleanup(self._dispose, overlay)
        for point, expected in (
            (QPoint(0, 0), "#ff0000"),
            (QPoint(100, 100), "#00ff00"),
        ):
            with self.subTest(point=point):
                overlay._cursor_point = point
                target = QImage(
                    300,
                    300,
                    QImage.Format.Format_ARGB32_Premultiplied,
                )
                target.fill(Qt.GlobalColor.transparent)
                painter = QPainter(target)
                overlay._paint_magnifier(painter)
                painter.end()
                rect = overlay._magnifier_target_rect(point)
                center = rect.center()
                color = target.pixelColor(center.x(), center.y())
                self.assertEqual(color.name(), expected)

    def test_outside_click_preserves_annotations_and_tiny_drag_restores(self):
        overlay = self.make_overlay()
        overlay._set_selection(QRect(100, 60, 200, 150))
        overlay._toolbar.show()
        annotation = Annotation(
            AnnotationTool.RECTANGLE,
            [QPointF(120, 80), QPointF(200, 140)],
        )
        overlay._annotations.append(annotation)
        overlay._selected_annotation = annotation
        overlay._undo_stack.append((
            [],
            QRect(100, 60, 200, 150),
            0.0,
        ))

        overlay.mousePressEvent(
            mouse_event(QEvent.Type.MouseButtonPress, QPointF(20, 20))
        )
        overlay.mouseReleaseEvent(
            mouse_event(
                QEvent.Type.MouseButtonRelease,
                QPointF(20, 20),
                buttons=Qt.MouseButton.NoButton,
            )
        )
        self.assertEqual(len(overlay.annotations), 1)
        self.assertEqual(len(overlay._undo_stack), 1)
        self.assertEqual(overlay.selection, QRect(100, 60, 200, 150))

        overlay.mousePressEvent(
            mouse_event(QEvent.Type.MouseButtonPress, QPointF(20, 20))
        )
        overlay.mouseMoveEvent(
            mouse_event(
                QEvent.Type.MouseMove,
                QPointF(24, 22),
                buttons=Qt.MouseButton.LeftButton,
            )
        )
        overlay.mouseReleaseEvent(
            mouse_event(
                QEvent.Type.MouseButtonRelease,
                QPointF(24, 22),
                buttons=Qt.MouseButton.NoButton,
            )
        )
        self.assertEqual(len(overlay.annotations), 1)
        self.assertEqual(overlay.selection, QRect(100, 60, 200, 150))
        self.assertEqual(len(overlay._undo_stack), 1)

        overlay.mousePressEvent(
            mouse_event(QEvent.Type.MouseButtonPress, QPointF(10, 10))
        )
        overlay.mouseMoveEvent(
            mouse_event(
                QEvent.Type.MouseMove,
                QPointF(60, 60),
                buttons=Qt.MouseButton.LeftButton,
            )
        )
        overlay.mouseReleaseEvent(
            mouse_event(
                QEvent.Type.MouseButtonRelease,
                QPointF(60, 60),
                buttons=Qt.MouseButton.NoButton,
            )
        )
        self.assertEqual(len(overlay.annotations), 0)
        self.assertEqual(overlay.selection, QRect(10, 10, 50, 50))

    def test_toolbar_defaults_restore_after_deselecting_annotation(self):
        overlay = self.make_overlay()
        overlay._set_selection(QRect(10, 10, 300, 220))
        overlay._toolbar.show()
        annotation = Annotation(
            AnnotationTool.RECTANGLE,
            [QPointF(30, 30), QPointF(100, 80)],
            color="#06B6D4",
            width=9,
            filled=True,
            line_style="dash",
        )
        overlay._annotations.append(annotation)
        overlay._selected_annotation = annotation
        overlay._sync_annotation_actions()
        overlay._selected_annotation = None
        overlay._sync_annotation_actions()

        toolbar = overlay._toolbar
        self.assertEqual(
            toolbar._color.name().lower(), overlay._color.lower())
        self.assertEqual(toolbar.fill_button.isChecked(), overlay._filled)
        self.assertEqual(
            toolbar.style_combo.currentData(), overlay._line_style)

        overlay._activate_tool(AnnotationTool.TEXT, remember=False)
        font_index = toolbar.font_combo.findData(30)
        self.assertGreaterEqual(font_index, 0)
        toolbar.font_combo.setCurrentIndex(font_index)
        self.assertEqual(overlay._font_size, 30)
        text_annotation = Annotation(
            AnnotationTool.TEXT,
            [QPointF(50, 50)],
            text="Test",
            font_size=18,
        )
        overlay._annotations.append(text_annotation)
        overlay._selected_annotation = text_annotation
        overlay._sync_annotation_actions()
        overlay._selected_annotation = None
        overlay._sync_annotation_actions()
        self.assertEqual(toolbar.font_combo.currentData(), 30)
        self.assertEqual(overlay._font_size, 30)

    def test_hover_lookup_is_throttled_and_show_initializes_hover(self):
        class CountingProvider(WindowSnapProvider):
            def __init__(self) -> None:
                self.calls = 0

            def target_at(self, point, monitors, *, detect_mode="controls"):
                self.calls += 1
                return SnapTarget(7, "Window", QRect(0, 0, 320, 240), "window")

        provider = CountingProvider()
        overlay = self.make_overlay(snap_provider=provider)
        overlay._cursor_point = QPoint(10, 10)
        overlay._refresh_hover()
        for index in range(40):
            overlay.mouseMoveEvent(
                mouse_event(
                    QEvent.Type.MouseMove,
                    QPointF(10 + index % 40, 20),
                    button=Qt.MouseButton.NoButton,
                    buttons=Qt.MouseButton.NoButton,
                )
            )
        self.assertLessEqual(provider.calls, 2)
        QTest.qWait(45)
        APP.processEvents()
        self.assertIsNotNone(overlay._hover_target)
        self.assertLessEqual(provider.calls, 3)

        shown_provider = CountingProvider()
        shown = self.make_overlay(snap_provider=shown_provider)
        shown.show()
        APP.processEvents()
        self.assertIsNotNone(shown._hover_target)
        self.assertGreaterEqual(shown_provider.calls, 1)
        shown.hide()

    def test_toolbar_layout_is_compact_and_consistent(self):
        overlay = self.make_overlay()
        toolbar = overlay._toolbar
        toolbar.adjustSize()
        self.assertLessEqual(toolbar.sizeHint().width(), 720)
        self.assertLessEqual(toolbar.sizeHint().height(), 84)
        self.assertEqual(toolbar.fill_button.objectName(), "CaptureFillButton")
        self.assertEqual(
            toolbar.fill_button.toolButtonStyle(),
            Qt.ToolButtonStyle.ToolButtonTextOnly,
        )


if __name__ == "__main__":
    unittest.main()

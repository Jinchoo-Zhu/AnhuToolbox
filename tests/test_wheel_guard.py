# -*- coding: utf-8 -*-
"""应用级输入控件滚轮保护回归。"""

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDoubleSpinBox,
    QLabel,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from anhutoolbox.ui.wheel_guard import install_application_wheel_guard


APP = QApplication.instance() or QApplication([])


def _wheel(delta: int) -> QWheelEvent:
    return QWheelEvent(
        QPointF(5, 5),
        QPointF(5, 5),
        QPoint(),
        QPoint(0, delta),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )


class ApplicationWheelGuardTests(unittest.TestCase):
    def setUp(self):
        self.guard = install_application_wheel_guard(APP)
        self.assertTrue(self.guard is not None)
        self.guard._set_active_control(None)

        self.window = QWidget()
        root = QVBoxLayout(self.window)
        self.focus_button = QPushButton("focus")
        root.addWidget(self.focus_button)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        root.addWidget(self.scroll)
        content = QWidget()
        layout = QVBoxLayout(content)

        self.spin = QSpinBox()
        self.spin.setRange(0, 100)
        self.spin.setValue(10)
        layout.addWidget(self.spin)

        self.double_spin = QDoubleSpinBox()
        self.double_spin.setRange(0, 100)
        self.double_spin.setValue(10)
        layout.addWidget(self.double_spin)

        self.combo = QComboBox()
        self.combo.addItems(["zero", "one", "two"])
        layout.addWidget(self.combo)

        self.editable_combo = QComboBox()
        self.editable_combo.setEditable(True)
        self.editable_combo.addItems(["115200", "57600", "9600"])
        layout.addWidget(self.editable_combo)

        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, 100)
        self.slider.setValue(50)
        layout.addWidget(self.slider)

        self.background = QLabel("页面空白")
        layout.addWidget(self.background)
        for index in range(36):
            layout.addWidget(QLabel(f"filler {index}"))

        self.scroll.setWidget(content)
        self.window.resize(360, 240)
        self.window.show()
        self.window.activateWindow()
        APP.processEvents()
        self.focus_button.setFocus(Qt.FocusReason.OtherFocusReason)
        APP.processEvents()
        self.assertGreater(
            self.scroll.verticalScrollBar().maximum(),
            self.scroll.verticalScrollBar().minimum(),
        )

    def tearDown(self):
        self.window.close()
        APP.processEvents()
        self.guard._set_active_control(None)

    def _wheel(self, target, delta: int) -> None:
        QApplication.sendEvent(target, _wheel(delta))
        APP.processEvents()

    def _click(self, target) -> None:
        QTest.mouseClick(
            target,
            Qt.MouseButton.LeftButton,
            pos=target.rect().center(),
        )
        APP.processEvents()

    def test_unclicked_controls_never_receive_wheel_or_focus(self):
        bar = self.scroll.verticalScrollBar()
        cases = [
            (self.spin, self.spin.lineEdit(), lambda: self.spin.value()),
            (
                self.double_spin,
                self.double_spin.lineEdit(),
                lambda: self.double_spin.value(),
            ),
            (self.combo, self.combo, lambda: self.combo.currentIndex()),
            (
                self.editable_combo,
                self.editable_combo.lineEdit(),
                lambda: self.editable_combo.currentIndex(),
            ),
            (self.slider, self.slider, lambda: self.slider.value()),
        ]
        for control, target, read_value in cases:
            with self.subTest(control=type(control).__name__):
                self._click(self.focus_button)
                APP.processEvents()
                focus_before = APP.focusWidget()
                self.assertIs(focus_before, self.focus_button)
                before = read_value()
                position = bar.maximum()
                bar.setValue(position)
                self._wheel(target, 120)
                self.assertEqual(read_value(), before)
                self.assertLess(bar.value(), position)
                self.assertFalse(control.hasFocus())
                self.assertIsNot(APP.focusWidget(), control)
                self.assertIs(APP.focusWidget(), focus_before)

    def test_installing_the_guard_is_idempotent(self):
        self.assertIs(install_application_wheel_guard(APP), self.guard)

    def test_tab_focus_does_not_bypass_left_click_gate(self):
        bar = self.scroll.verticalScrollBar()
        self.spin.setFocus(Qt.FocusReason.TabFocusReason)
        APP.processEvents()
        self.assertTrue(self.spin.hasFocus())
        bar.setValue(bar.maximum())
        before = self.spin.value()
        self._wheel(self.spin.lineEdit(), 120)
        self.assertEqual(self.spin.value(), before)
        self.assertLess(bar.value(), bar.maximum())
        self.assertFalse(self.spin.hasFocus())
        self.assertIsNone(self.guard.active_control)

    def test_left_click_arms_only_the_clicked_control_until_click_away(self):
        bar = self.scroll.verticalScrollBar()

        self._click(self.spin.lineEdit())
        self.assertIs(self.guard.active_control, self.spin)
        before = self.spin.value()
        self._wheel(self.spin.lineEdit(), 120)
        self.assertNotEqual(self.spin.value(), before)

        editable_before = self.editable_combo.currentIndex()
        bar.setValue(bar.maximum())
        self._wheel(self.editable_combo.lineEdit(), 120)
        self.assertEqual(self.editable_combo.currentIndex(), editable_before)
        self.assertLess(bar.value(), bar.maximum())

        self._click(self.background)
        self.assertIsNone(self.guard.active_control)
        self.spin.setFocus(Qt.FocusReason.TabFocusReason)
        APP.processEvents()
        before = self.spin.value()
        bar.setValue(bar.maximum())
        self._wheel(self.spin.lineEdit(), 120)
        self.assertEqual(self.spin.value(), before)
        self.assertLess(bar.value(), bar.maximum())

        self._click(self.slider)
        self.assertIs(self.guard.active_control, self.slider)
        slider_before = self.slider.value()
        self._wheel(self.slider, 120)
        self.assertNotEqual(self.slider.value(), slider_before)

    def test_combo_popup_keeps_arm_and_editable_combo_works_after_click(self):
        self._click(self.combo)
        self.assertTrue(self.combo.view().isVisible())
        self.assertIs(self.guard.active_control, self.combo)
        QTest.keyClick(self.combo.view(), Qt.Key.Key_Down)
        QTest.keyClick(self.combo.view(), Qt.Key.Key_Return)
        APP.processEvents()
        self.assertFalse(self.combo.view().isVisible())
        self.assertIs(self.guard.active_control, self.combo)
        selected = self.combo.currentIndex()
        self._wheel(self.combo, -120)
        self.assertEqual(self.combo.currentIndex(), selected + 1)

        self._click(self.background)
        self._click(self.editable_combo.lineEdit())
        self.editable_combo.hidePopup()
        APP.processEvents()
        self.assertIs(self.guard.active_control, self.editable_combo)
        selected = self.editable_combo.currentIndex()
        self._wheel(self.editable_combo.lineEdit(), -120)
        self.assertEqual(self.editable_combo.currentIndex(), selected + 1)

    def test_application_deactivate_clears_clicked_control(self):
        self._click(self.spin.lineEdit())
        self.assertIs(self.guard.active_control, self.spin)
        QApplication.sendEvent(APP, QEvent(QEvent.Type.ApplicationDeactivate))
        self.assertIsNone(self.guard.active_control)

    def test_window_routed_wheel_scrolls_instead_of_changing_combo(self):
        handle = self.window.windowHandle()
        self.assertIsNotNone(handle)
        bar = self.scroll.verticalScrollBar()
        bar.setValue(bar.minimum())
        local = self.combo.mapTo(
            self.window, self.combo.rect().center()
        )
        global_pos = self.combo.mapToGlobal(self.combo.rect().center())
        before_index = self.combo.currentIndex()
        before_value = self.combo.currentText()
        focus_before = APP.focusWidget()
        event = QWheelEvent(
            QPointF(local),
            QPointF(global_pos),
            QPoint(),
            QPoint(0, -120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        QApplication.sendEvent(handle, event)
        APP.processEvents()
        self.assertEqual(self.combo.currentIndex(), before_index)
        self.assertEqual(self.combo.currentText(), before_value)
        self.assertFalse(self.combo.hasFocus())
        self.assertIs(APP.focusWidget(), focus_before)
        self.assertGreater(bar.value(), bar.minimum())

    def test_moving_focus_elsewhere_ends_the_click_authorization(self):
        self._click(self.spin.lineEdit())
        self.assertIs(self.guard.active_control, self.spin)
        self.focus_button.setFocus(Qt.FocusReason.TabFocusReason)
        APP.processEvents()
        self.assertIsNone(self.guard.active_control)
        before = self.spin.value()
        self._wheel(self.spin.lineEdit(), 120)
        self.assertEqual(self.spin.value(), before)

    def test_hiding_or_closing_active_window_clears_clicked_control(self):
        self._click(self.spin.lineEdit())
        self.assertIs(self.guard.active_control, self.spin)
        self.window.hide()
        APP.processEvents()
        self.assertIsNone(self.guard.active_control)

        self.window.show()
        self.window.activateWindow()
        APP.processEvents()
        self._click(self.spin.lineEdit())
        self.assertIs(self.guard.active_control, self.spin)
        QApplication.sendEvent(self.window, QEvent(QEvent.Type.Close))
        self.assertIsNone(self.guard.active_control)

    def test_open_combo_popup_handles_wheel_without_host_override(self):
        self._click(self.combo)
        self.assertTrue(self.combo.view().isVisible())
        self.assertIs(self.guard.active_control, self.combo)
        combos_are_updated = []
        original = self.combo.wheelEvent

        def record_wheel(event):
            combos_are_updated.append(True)
            original(event)

        self.combo.wheelEvent = record_wheel
        event = _wheel(-120)
        consumed = self.guard.eventFilter(self.combo.view(), event)
        self.assertFalse(consumed)
        self.assertEqual(combos_are_updated, [])
        self.assertEqual(self.guard.active_control, self.combo)


if __name__ == "__main__":
    unittest.main()

# -*- coding: utf-8 -*-
"""Application-wide wheel protection for value-editing controls.

Scrolling a page must never change a combo box, spin box, or slider just
because the pointer happened to stop above it.  These controls become
wheel-active only after a real left click; otherwise the wheel scrolls the
nearest scrollable ancestor.
"""

from __future__ import annotations

import weakref

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtWidgets import (
    QAbstractScrollArea,
    QAbstractSlider,
    QAbstractSpinBox,
    QApplication,
    QComboBox,
    QScrollBar,
    QWidget,
)


def _wheel_control(widget: QWidget) -> QWidget | None:
    current: QWidget | None = widget
    while current is not None:
        if isinstance(current, (QComboBox, QAbstractSpinBox)):
            return current
        if isinstance(current, QAbstractSlider) and not isinstance(
            current, QScrollBar
        ):
            return current
        current = current.parentWidget()
    return None


class ApplicationWheelGuard(QObject):
    """Keep value controls inert to the wheel until they are clicked."""

    def __init__(self, application: QApplication) -> None:
        super().__init__(application)
        self._application = application
        self._active_control_ref: weakref.ReferenceType[QWidget] | None = None

    @property
    def active_control(self) -> QWidget | None:
        if self._active_control_ref is None:
            return None
        return self._active_control_ref()

    def _set_active_control(self, control: QWidget | None) -> None:
        self._active_control_ref = (
            weakref.ref(control) if control is not None else None
        )

    def _is_combo_popup_click(
        self, watched: QObject, active: QWidget | None
    ) -> bool:
        if not isinstance(active, QComboBox) or not isinstance(watched, QWidget):
            return False
        view = active.view()
        if view is None:
            return False
        popup = view.window()
        current: QWidget | None = watched
        while current is not None:
            if current is popup or current is view:
                return True
            current = current.parentWidget()
        return False

    @staticmethod
    def _scroll_bar_for(widget: QWidget, horizontal: bool) -> QScrollBar | None:
        current = widget.parentWidget()
        while current is not None:
            if isinstance(current, QAbstractScrollArea):
                bar = (
                    current.horizontalScrollBar()
                    if horizontal
                    else current.verticalScrollBar()
                )
                if bar is not None and bar.maximum() > bar.minimum():
                    return bar
            current = current.parentWidget()
        return None

    @staticmethod
    def _scroll_by(
        bar: QScrollBar, angle_delta: int, pixel_delta: int
    ) -> None:
        if pixel_delta:
            bar.setValue(bar.value() - pixel_delta)
            return
        if not angle_delta:
            return
        lines = QApplication.wheelScrollLines()
        if lines < 0:
            step = bar.pageStep()
        else:
            step = bar.singleStep() * max(1, lines)
        amount = int(round(angle_delta / 120.0 * step))
        if amount == 0 and angle_delta:
            amount = 1 if angle_delta > 0 else -1
        bar.setValue(bar.value() - amount)

    def _scroll_ancestor(self, watched: QWidget, event) -> None:
        angle = event.angleDelta()
        pixels = event.pixelDelta()
        angle_x, angle_y = angle.x(), angle.y()
        pixel_x, pixel_y = pixels.x(), pixels.y()
        shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        horizontal = shift or (
            abs(angle_x) + abs(pixel_x) > abs(angle_y) + abs(pixel_y)
        )
        if horizontal and not shift and not angle_x and not pixel_x:
            horizontal = False
        if shift and not angle_x and not pixel_x:
            angle_x, angle_y = angle_y, 0
            pixel_x, pixel_y = pixel_y, 0
        bar = self._scroll_bar_for(watched, horizontal)
        if bar is not None:
            if horizontal:
                self._scroll_by(bar, angle_x, pixel_x)
            else:
                self._scroll_by(bar, angle_y, pixel_y)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        event_type = event.type()
        if event_type == QEvent.Type.ApplicationDeactivate:
            self._set_active_control(None)
            return False
        if event_type in (QEvent.Type.Hide, QEvent.Type.Close):
            active = self.active_control
            if (
                active is not None
                and isinstance(watched, QWidget)
                and (watched is active or watched.isAncestorOf(active))
            ):
                self._set_active_control(None)
            return False
        if event_type == QEvent.Type.FocusIn:
            active = self.active_control
            if (
                active is not None
                and isinstance(watched, QWidget)
                and not (
                    watched is active
                    or active.isAncestorOf(watched)
                    or self._is_combo_popup_click(watched, active)
                )
            ):
                # Moving focus elsewhere ends the click authorization.  Focus
                # itself never activates a value control.
                self._set_active_control(None)
            return False
        if event_type not in (
            QEvent.Type.MouseButtonPress,
            QEvent.Type.Wheel,
        ):
            return False
        if not isinstance(watched, QWidget):
            return False

        if (
            event_type == QEvent.Type.Wheel
            and self._is_combo_popup_click(watched, self.active_control)
        ):
            # An open popup owns the wheel just like it owns clicks.  Letting
            # the host combo handle it would close/overwrite the list action.
            return False
        control = _wheel_control(watched)
        if event_type == QEvent.Type.MouseButtonPress:
            if event.button() == Qt.MouseButton.LeftButton:
                if control is not None and control.isEnabled():
                    self._set_active_control(control)
                elif not self._is_combo_popup_click(
                    watched, self.active_control
                ):
                    self._set_active_control(None)
            elif not self._is_combo_popup_click(
                watched, self.active_control
            ):
                self._set_active_control(None)
            return False

        if control is None:
            return False
        active = self.active_control
        if active is control and control.isEnabled():
            control.wheelEvent(event)
            event.accept()
            return True

        if control.hasFocus():
            control.clearFocus()
        self._scroll_ancestor(watched, event)
        event.accept()
        return True


def install_application_wheel_guard(
    application: QApplication | None = None,
) -> ApplicationWheelGuard | None:
    """Install one shared guard on the active QApplication."""

    if application is None:
        instance = QApplication.instance()
        if not isinstance(instance, QApplication):
            return None
        application = instance
    existing = getattr(application, "_anhu_wheel_guard", None)
    if isinstance(existing, ApplicationWheelGuard):
        return existing
    guard = ApplicationWheelGuard(application)
    application.installEventFilter(guard)
    application._anhu_wheel_guard = guard
    return guard

# -*- coding: utf-8 -*-
"""按键盘直接录入截图快捷键的输入框。"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import QLineEdit

from .hotkeys import HotkeyParseError, parse_hotkey


_MODIFIER_KEYS = {
    Qt.Key.Key_Control,
    Qt.Key.Key_Shift,
    Qt.Key.Key_Alt,
    Qt.Key.Key_Meta,
    Qt.Key.Key_AltGr,
}


class HotkeyCaptureEdit(QLineEdit):
    """点击后按下按键即可录入组合键，而不是手动输入文本。

    修饰键按下时保持等待；主按键按下后格式化为 Qt 的可移植字符串
    （例如 ``Ctrl+Shift+R``）。按 Backspace 或 Delete 清空以停用快捷键。
    """

    capture_rejected = Signal(str)

    def __init__(
            self,
            *,
            allow_unmodified: bool = False,
            parent=None,
    ) -> None:
        super().__init__(parent)
        self._allow_unmodified = bool(allow_unmodified)
        self.setReadOnly(True)
        self.setClearButtonEnabled(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setToolTip(
            "点击后直接按下快捷键，例如 F2 或 Ctrl+Shift+R；"
            "按 Backspace 或 Delete 清空。"
        )

    def keyPressEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        key = event.key()
        modifiers = event.modifiers()
        if key in _MODIFIER_KEYS:
            event.accept()
            return
        if (
            key in (Qt.Key.Key_Backspace, Qt.Key.Key_Delete)
            and modifiers == Qt.KeyboardModifier.NoModifier
        ):
            self.clear()
            event.accept()
            return
        sequence = QKeySequence(
            event.keyCombination()
        ).toString(QKeySequence.SequenceFormat.PortableText)
        if not sequence:
            event.accept()
            return
        try:
            parse_hotkey(
                sequence,
                allow_unmodified=self._allow_unmodified,
            )
        except HotkeyParseError as exc:
            self.capture_rejected.emit(f"快捷键“{sequence}”无效：{exc}")
            event.accept()
            return
        self.setText(sequence)
        event.accept()

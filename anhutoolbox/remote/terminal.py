# -*- coding: utf-8 -*-
"""ANSI/VT terminal screen and keyboard bridge for remote SSH sessions."""

from dataclasses import dataclass

import pyte
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontDatabase,
    QFontMetrics,
    QKeyEvent,
    QPainter,
    QPalette,
    QPixmap,
    QTextCharFormat,
    QTextCursor,
)
from PySide6.QtWidgets import QApplication, QMenu, QPlainTextEdit

_ANSI_COLORS = {
    # The terminal surface is always dark, so even ANSI black has to be
    # readable. Backgrounds use the darker palette below to preserve reverse
    # video and coloured highlights.
    "black": "#ADB8C4",
    "red": "#F07178",
    "green": "#A7D17A",
    "brown": "#E6C07B",
    "blue": "#82B7F5",
    "magenta": "#D19AE8",
    "cyan": "#79D3D5",
    "white": "#E8EDF2",
    "brightblack": "#C9D2DB",
    "brightred": "#FF8C92",
    "brightgreen": "#C4E89A",
    "brightyellow": "#FFE09A",
    "brightblue": "#A7CEFF",
    "brightmagenta": "#E7B5F5",
    "brightcyan": "#A5ECEF",
    "brightwhite": "#FFFFFF",
}

_ANSI_BACKGROUND_COLORS = {
    "black": "#20242B",
    "red": "#8E3339",
    "green": "#356B3E",
    "brown": "#78551F",
    "blue": "#31578C",
    "magenta": "#704080",
    "cyan": "#2E6971",
    "white": "#C8CDD4",
    "brightblack": "#59626E",
    "brightred": "#C84E56",
    "brightgreen": "#4F8A59",
    "brightyellow": "#A57B31",
    "brightblue": "#4772B2",
    "brightmagenta": "#8E57A5",
    "brightcyan": "#438D98",
    "brightwhite": "#F0F2F5",
}


@dataclass(frozen=True)
class TerminalCellLine:
    """One terminal row prepared for rendering."""

    chars: tuple
    screen_row: int = -1


class TerminalBuffer:
    """Small testable wrapper around pyte's history screen."""

    def __init__(self, columns=120, rows=36, *, history=3000):
        self.columns = max(20, int(columns))
        self.rows = max(5, int(rows))
        self.screen = pyte.HistoryScreen(
            self.columns, self.rows, history=max(200, int(history)))
        self.stream = pyte.ByteStream(self.screen)

    def feed(self, data):
        if data:
            self.stream.feed(bytes(data))

    def resize(self, columns, rows):
        columns = max(20, int(columns))
        rows = max(5, int(rows))
        if columns == self.columns and rows == self.rows:
            return False
        self.columns = columns
        self.rows = rows
        self.screen.resize(rows, columns)
        return True

    def clear(self):
        self.screen.reset()
        self.screen.history.top.clear()
        self.screen.history.bottom.clear()

    def lines(self):
        result = []
        for mapping in self.screen.history.top:
            result.append(TerminalCellLine(self._mapping_chars(mapping)))
        for row in range(self.rows):
            mapping = self.screen.buffer[row]
            result.append(TerminalCellLine(
                self._mapping_chars(mapping), screen_row=row))
        for mapping in self.screen.history.bottom:
            result.append(TerminalCellLine(self._mapping_chars(mapping)))
        return result

    def visible_lines(self):
        """Trim unused blank rows around the actual terminal content."""
        lines = self.lines()
        if not lines:
            return lines
        content_rows = [
            index
            for index, line in enumerate(lines)
            if any(char.data.strip() for char in line.chars)
        ]
        cursor_rows = [
            index
            for index, line in enumerate(lines)
            if line.screen_row == self.cursor.y
        ]
        cursor_row = cursor_rows[0] if cursor_rows else None
        if content_rows:
            first = content_rows[0]
            last = content_rows[-1]
            if cursor_row is not None:
                first = min(first, cursor_row)
                last = max(last, cursor_row)
        elif cursor_row is not None:
            first = last = cursor_row
        else:
            first = last = 0
        return lines[first:last + 1]

    def _mapping_chars(self, mapping):
        return tuple(
            mapping.get(column, self.screen.default_char)
            for column in range(self.columns)
        )

    @property
    def cursor(self):
        return self.screen.cursor


def _terminal_font(point_size=10):
    family = "Cascadia Mono"
    available = set(QFontDatabase.families())
    if family not in available:
        family = QFontDatabase.systemFont(
            QFontDatabase.SystemFont.FixedFont).family()
    font = QFont(family)
    font.setStyleHint(QFont.StyleHint.Monospace)
    font.setFixedPitch(True)
    font.setPointSize(max(8, int(point_size)))
    return font


def _normalize_paste(text):
    text = str(text or "")
    if not text:
        return b""
    text = text.replace("\r\n", "\r").replace("\n", "\r")
    return text.encode("utf-8", errors="replace")


def encode_key_event(event: QKeyEvent):
    """Translate a Qt key event to bytes expected by a remote PTY."""

    key = event.key()
    modifiers = event.modifiers()
    ctrl = bool(modifiers & Qt.KeyboardModifier.ControlModifier)
    shift = bool(modifiers & Qt.KeyboardModifier.ShiftModifier)
    alt = bool(modifiers & Qt.KeyboardModifier.AltModifier)

    if ctrl and shift and key in (Qt.Key.Key_C, Qt.Key.Key_V):
        return b""
    if ctrl and Qt.Key.Key_A <= key <= Qt.Key.Key_Z:
        value = bytes([(key - Qt.Key.Key_A) + 1])
        return (b"\x1b" + value) if alt else value
    if ctrl and key in (Qt.Key.Key_Space, Qt.Key.Key_At):
        return b"\x00"
    if ctrl and key == Qt.Key.Key_BracketLeft:
        return b"\x1b"
    if ctrl and key == Qt.Key.Key_Backslash:
        return b"\x1c"
    if ctrl and key == Qt.Key.Key_BracketRight:
        return b"\x1d"
    if ctrl and key == Qt.Key.Key_AsciiCircum:
        return b"\x1e"
    if ctrl and key == Qt.Key.Key_Underscore:
        return b"\x1f"

    sequences = {
        Qt.Key.Key_Return: b"\r",
        Qt.Key.Key_Enter: b"\r",
        Qt.Key.Key_Backspace: b"\x7f",
        Qt.Key.Key_Escape: b"\x1b",
        Qt.Key.Key_Tab: b"\x1b[Z" if shift else b"\t",
        # Windows/X11 的 Qt 会把 Shift+Tab 映射成 Key_Backtab。
        Qt.Key.Key_Backtab: b"\x1b[Z",
        Qt.Key.Key_Up: b"\x1b[1;2A" if shift else b"\x1b[A",
        Qt.Key.Key_Down: b"\x1b[1;2B" if shift else b"\x1b[B",
        Qt.Key.Key_Right: b"\x1b[1;2C" if shift else b"\x1b[C",
        Qt.Key.Key_Left: b"\x1b[1;2D" if shift else b"\x1b[D",
        Qt.Key.Key_Home: b"\x1b[1;2H" if shift else b"\x1b[H",
        Qt.Key.Key_End: b"\x1b[1;2F" if shift else b"\x1b[F",
        Qt.Key.Key_PageUp: b"\x1b[5~",
        Qt.Key.Key_PageDown: b"\x1b[6~",
        Qt.Key.Key_Insert: b"\x1b[2~",
        Qt.Key.Key_Delete: b"\x1b[3~",
        Qt.Key.Key_F1: b"\x1bOP",
        Qt.Key.Key_F2: b"\x1bOQ",
        Qt.Key.Key_F3: b"\x1bOR",
        Qt.Key.Key_F4: b"\x1bOS",
        Qt.Key.Key_F5: b"\x1b[15~",
        Qt.Key.Key_F6: b"\x1b[17~",
        Qt.Key.Key_F7: b"\x1b[18~",
        Qt.Key.Key_F8: b"\x1b[19~",
        Qt.Key.Key_F9: b"\x1b[20~",
        Qt.Key.Key_F10: b"\x1b[21~",
        Qt.Key.Key_F11: b"\x1b[23~",
        Qt.Key.Key_F12: b"\x1b[24~",
    }
    sequence = sequences.get(key)
    if sequence is not None:
        return (b"\x1b" + sequence) if alt and not sequence.startswith(b"\x1b") else sequence

    text = event.text()
    if text and all(ord(char) >= 32 or char in "\t" for char in text):
        payload = text.encode("utf-8", errors="replace")
        return (b"\x1b" + payload) if alt else payload
    return b""


class TerminalWidget(QPlainTextEdit):
    """Read-only rich terminal surface with scrollback and raw key input."""

    data_input = Signal(bytes)
    size_changed = Signal(int, int)
    background_requested = Signal()
    background_cleared = Signal()

    def __init__(self, parent=None, *, columns=120, rows=36):
        super().__init__(parent)
        self._buffer = TerminalBuffer(columns, rows)
        self._columns = columns
        self._rows = rows
        self._connected = False
        self._last_size = None
        self._rendered_line_signatures = []
        self._background_pixmap = None
        self._background_active = False
        self._background_timer = QTimer(self)
        self._background_timer.setSingleShot(True)
        self._background_timer.setInterval(30)
        self._background_timer.timeout.connect(self._sync_background_image)
        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.setInterval(16)
        self._render_timer.timeout.connect(self.render_now)
        self.setReadOnly(True)
        self.setUndoRedoEnabled(False)
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        # The terminal renders its own ANSI-aware block cursor. Hide Qt's
        # native caret so the two cursors do not overlap.
        self.setCursorWidth(0)
        self.setFont(_terminal_font())
        self.document().setMaximumBlockCount(5000)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setObjectName("remoteTerminalSurface")
        self.setProperty("backgroundImage", False)
        self.viewport().setAutoFillBackground(True)
        self.setStyleSheet(
            "QPlainTextEdit#remoteTerminalSurface {"
            " color: #F0F4F7;"
            " border: 0; border-radius: 0; padding: 12px 14px;"
            " selection-background-color: #315B8A;"
            " selection-color: #FFFFFF;"
            "}"
            "QPlainTextEdit#remoteTerminalSurface[backgroundImage=\"false\"] {"
            " background: qlineargradient("
            " x1:0, y1:0, x2:1, y2:1,"
            " stop:0 #244A60, stop:0.55 #1C3A4F, stop:1 #173248);"
            "}"
            "QPlainTextEdit#remoteTerminalSurface QScrollBar:vertical {"
            " background: #FFFFFF; width: 8px; margin: 0;"
            " border: 0; border-radius: 4px;"
            "}"
            "QPlainTextEdit#remoteTerminalSurface "
            "QScrollBar::handle:vertical {"
            " background: #71818C; min-height: 30px;"
            " border: 0; border-radius: 4px;"
            "}"
            "QPlainTextEdit#remoteTerminalSurface "
            "QScrollBar::handle:vertical:hover {"
            " background: #566B77;"
            "}"
            "QPlainTextEdit#remoteTerminalSurface "
            "QScrollBar::add-line:vertical, "
            "QPlainTextEdit#remoteTerminalSurface "
            "QScrollBar::sub-line:vertical {"
            " height: 0; border: 0; background: transparent;"
            "}"
            "QPlainTextEdit#remoteTerminalSurface "
            "QScrollBar::add-page:vertical, "
            "QPlainTextEdit#remoteTerminalSurface "
            "QScrollBar::sub-page:vertical {"
            " background: transparent;"
            "}"
            "QPlainTextEdit#remoteTerminalSurface QScrollBar:horizontal {"
            " background: #FFFFFF; height: 8px; margin: 0;"
            " border: 0; border-radius: 4px;"
            "}"
            "QPlainTextEdit#remoteTerminalSurface "
            "QScrollBar::handle:horizontal {"
            " background: #71818C; min-width: 30px;"
            " border: 0; border-radius: 4px;"
            "}"
            "QPlainTextEdit#remoteTerminalSurface "
            "QScrollBar::handle:horizontal:hover {"
            " background: #566B77;"
            "}"
            "QPlainTextEdit#remoteTerminalSurface "
            "QScrollBar::add-line:horizontal, "
            "QPlainTextEdit#remoteTerminalSurface "
            "QScrollBar::sub-line:horizontal {"
            " width: 0; border: 0; background: transparent;"
            "}"
            "QPlainTextEdit#remoteTerminalSurface "
            "QScrollBar::add-page:horizontal, "
            "QPlainTextEdit#remoteTerminalSurface "
            "QScrollBar::sub-page:horizontal {"
            " background: transparent;"
            "}"
        )
        self._sync_terminal_size()

    @property
    def has_background_image(self):
        return self._background_active

    def set_background_image(self, path):
        """Use a local image behind the terminal while keeping text readable."""
        pixmap = QPixmap(str(path or ""))
        if pixmap.isNull():
            return False
        self._background_pixmap = pixmap
        self._background_active = True
        self.setProperty("backgroundImage", True)
        self._repolish_background()
        self._sync_background_image()
        return True

    def clear_background_image(self):
        self._background_timer.stop()
        self._background_pixmap = None
        self._background_active = False
        self.setProperty("backgroundImage", False)
        self._repolish_background()
        palette = self.viewport().palette()
        palette.setBrush(QPalette.ColorRole.Base, QBrush())
        self.viewport().setPalette(palette)
        self.viewport().update()

    def _repolish_background(self):
        for widget in (self, self.viewport()):
            style = widget.style()
            style.unpolish(widget)
            style.polish(widget)
            widget.update()

    def _sync_background_image(self):
        if not self._background_active or self._background_pixmap is None:
            return
        size = self.viewport().size()
        if size.width() <= 0 or size.height() <= 0:
            return
        scaled = self._background_pixmap.scaled(
            size,
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation,
        )
        x = max(0, (scaled.width() - size.width()) // 2)
        y = max(0, (scaled.height() - size.height()) // 2)
        canvas = scaled.copy(x, y, size.width(), size.height())
        painter = QPainter(canvas)
        try:
            # A restrained dark veil keeps bright photos from washing out
            # terminal text and ANSI colors.
            painter.fillRect(canvas.rect(), QColor(8, 22, 32, 92))
        finally:
            painter.end()
        palette = self.viewport().palette()
        palette.setBrush(QPalette.ColorRole.Base, QBrush(canvas))
        self.viewport().setPalette(palette)
        self.viewport().update()

    @property
    def buffer(self):
        return self._buffer

    @property
    def connected(self):
        return self._connected

    def terminal_size(self):
        return self._buffer.columns, self._buffer.rows

    def set_connected(self, connected):
        self._connected = bool(connected)
        self.viewport().setCursor(
            Qt.CursorShape.IBeamCursor
            if self._connected else Qt.CursorShape.ArrowCursor)

    def reset_terminal(self, columns=None, rows=None):
        self._buffer = TerminalBuffer(
            columns or self._columns,
            rows or self._rows,
        )
        self._columns = self._buffer.columns
        self._rows = self._buffer.rows
        self.clear()
        self._last_size = None
        self._sync_terminal_size(force=True)
        self.schedule_render()

    def clear(self):
        super().clear()
        if hasattr(self, "_rendered_line_signatures"):
            self._rendered_line_signatures = []

    def feed(self, data):
        if not data:
            return
        self._buffer.feed(data)
        self.schedule_render()

    def schedule_render(self):
        if not self._render_timer.isActive():
            self._render_timer.start()

    def render_now(self):
        self._render_timer.stop()
        bar = self.verticalScrollBar()
        at_bottom = bar.value() >= bar.maximum() - 2
        old_maximum = max(1, bar.maximum())
        old_ratio = bar.value() / old_maximum
        lines = self._buffer.visible_lines()
        if len(lines) > 5000:
            lines = lines[-5000:]
        cursor = self._buffer.cursor
        signatures = [
            self._terminal_line_signature(
                line,
                cursor.x if line.screen_row == cursor.y else None,
            )
            for line in lines
        ]
        if signatures == self._rendered_line_signatures:
            return
        self._render_changed_lines(lines, signatures, cursor)
        self._rendered_line_signatures = signatures
        self.viewport().update()
        if at_bottom:
            bar.setValue(bar.maximum())
        else:
            bar.setValue(round(old_ratio * bar.maximum()))

    @staticmethod
    def _terminal_line_signature(line, cursor_x):
        # pyte cells are immutable and hashable. Keeping their tuple as the
        # signature lets C-level tuple comparison skip unchanged lines without
        # rebuilding Python tuples for every terminal cell on each render.
        return cursor_x, line.chars

    def _render_changed_lines(self, lines, signatures, cursor):
        document = self.document()
        previous = self._rendered_line_signatures
        self.setUpdatesEnabled(False)
        try:
            document_cursor = QTextCursor(document)
            document_cursor.beginEditBlock()
            if not previous or document.blockCount() != len(previous):
                document_cursor.select(QTextCursor.SelectionType.Document)
                document_cursor.removeSelectedText()
                document_cursor.movePosition(QTextCursor.MoveOperation.Start)
                self._insert_terminal_lines(
                    document_cursor, lines, 0, len(lines), cursor)
            else:
                prefix = 0
                shared = min(len(previous), len(signatures))
                while prefix < shared and previous[prefix] == signatures[prefix]:
                    prefix += 1
                suffix = 0
                while (
                    suffix < shared - prefix
                    and previous[-1 - suffix] == signatures[-1 - suffix]
                ):
                    suffix += 1
                old_end = len(previous) - suffix
                new_end = len(signatures) - suffix
                self._replace_terminal_lines(
                    document_cursor,
                    lines,
                    prefix,
                    old_end,
                    new_end,
                    cursor,
                )
            document_cursor.endEditBlock()
        finally:
            self.setUpdatesEnabled(True)

    def _replace_terminal_lines(
        self,
        document_cursor,
        lines,
        first,
        old_end,
        new_end,
        cursor,
    ):
        document = self.document()
        block_count = document.blockCount()
        if first >= block_count:
            document_cursor.movePosition(QTextCursor.MoveOperation.End)
        else:
            document_cursor.setPosition(
                document.findBlockByNumber(first).position())
        if old_end > first:
            if old_end < block_count:
                end_position = document.findBlockByNumber(old_end).position()
            else:
                end_position = document.characterCount() - 1
            document_cursor.setPosition(
                end_position, QTextCursor.MoveMode.KeepAnchor)

        inserted_count = new_end - first
        if inserted_count:
            if first == len(self._rendered_line_signatures):
                document_cursor.insertText("\n")
            self._insert_terminal_lines(
                document_cursor, lines, first, new_end, cursor)
            if old_end < len(self._rendered_line_signatures):
                document_cursor.insertText("\n")
        elif not document_cursor.hasSelection():
            return
        document_cursor.removeSelectedText()
        if not inserted_count:
            return

    def _insert_terminal_lines(self, document_cursor, lines, start, end, cursor):
        for line_index in range(start, end):
            if line_index != start:
                document_cursor.insertText("\n")
            line = lines[line_index]
            self._insert_terminal_line(
                document_cursor,
                line,
                cursor if line.screen_row == cursor.y else None,
            )

    def _insert_terminal_line(self, document_cursor, line, cursor):
        chars = list(line.chars)
        trailing = len(chars)
        while trailing > 0 and chars[trailing - 1].data == " ":
            trailing -= 1
        if cursor is not None:
            trailing = max(trailing, min(len(chars), cursor.x + 1))
        text = "".join(char.data for char in chars[:trailing])
        if cursor is not None and cursor.x >= trailing:
            text += " " * (cursor.x + 1 - trailing)

        index = 0
        while index < len(text):
            char = chars[index] if index < len(chars) else self._buffer.screen.default_char
            start = index
            index += 1
            while index < len(text) and self._same_style(
                    char, chars[index] if index < len(chars)
                    else self._buffer.screen.default_char):
                index += 1
            text_format = self._format_for_char(char)
            if cursor is not None and start <= cursor.x < index:
                cursor_format = QTextCharFormat(text_format)
                cursor_format.setForeground(QColor("#FFFFFF"))
                cursor_format.setBackground(QColor("#3D7CC9"))
                prefix = text[start:cursor.x]
                if prefix:
                    document_cursor.insertText(prefix, text_format)
                document_cursor.insertText(
                    text[cursor.x:cursor.x + 1] or " ", cursor_format)
                if cursor.x + 1 < index:
                    document_cursor.insertText(
                        text[cursor.x + 1:index], text_format)
            else:
                document_cursor.insertText(text[start:index], text_format)

    @staticmethod
    def _same_style(left, right):
        return (
            left.fg == right.fg
            and left.bg == right.bg
            and left.bold == right.bold
            and left.italics == right.italics
            and left.underscore == right.underscore
            and left.strikethrough == right.strikethrough
            and left.reverse == right.reverse
        )

    def _format_for_char(self, char):
        foreground = self._color(char.fg, is_background=False)
        background = self._color(char.bg, is_background=True)
        if char.reverse:
            foreground, background = (
                background if background is not None else QColor("#1B394E"),
                foreground if foreground is not None else QColor("#F0F4F7"),
            )
        text_format = QTextCharFormat()
        text_format.setFontFamilies([self.font().family()])
        text_format.setFontPointSize(self.font().pointSizeF())
        text_format.setForeground(
            foreground or self.palette().color(QPalette.ColorRole.Text))
        if background is not None:
            text_format.setBackground(background)
        text_format.setFontWeight(
            QFont.Weight.DemiBold if char.bold else QFont.Weight.Normal)
        text_format.setFontItalic(char.italics)
        text_format.setFontUnderline(char.underscore)
        text_format.setFontStrikeOut(char.strikethrough)
        return text_format

    @staticmethod
    def _color(name, *, is_background):
        if not name or name == "default":
            return None
        if name.startswith("#"):
            color = QColor(name)
        else:
            palette = (
                _ANSI_BACKGROUND_COLORS
                if is_background
                else _ANSI_COLORS
            )
            fallback = "#59626E" if is_background else "#D7DCE3"
            color = QColor(palette.get(str(name).lower(), fallback))
        if not color.isValid():
            return None
        if is_background and color.lightnessF() > 0.9:
            color = color.darker(125)
        return color

    def _sync_terminal_size(self, *, force=False):
        metrics = QFontMetrics(self.font())
        viewport = self.viewport().size()
        available_width = max(20 * max(1, metrics.averageCharWidth()),
                              viewport.width() - 24)
        available_height = max(5 * max(1, metrics.height()),
                               viewport.height() - 24)
        columns = max(20, available_width // max(1, metrics.averageCharWidth()))
        rows = max(5, available_height // max(1, metrics.lineSpacing()))
        size = (int(columns), int(rows))
        if force or size != self._last_size:
            self._last_size = size
            self._columns, self._rows = size
            self._buffer.resize(*size)
            self.schedule_render()
            self.size_changed.emit(*size)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._background_active:
            self._background_timer.start()
        self._sync_terminal_size()

    def focusNextPrevChild(self, next):
        # QTabWidget and QPlainTextEdit otherwise consume Tab for focus
        # traversal before it reaches the remote shell. Keep the terminal
        # focused while connected so Tab/Shift+Tab can perform completion
        # and reverse completion in the server-side shell.
        if self._connected:
            return False
        return super().focusNextPrevChild(next)

    def keyPressEvent(self, event):
        if not self._connected:
            return super().keyPressEvent(event)
        modifiers = event.modifiers()
        ctrl = bool(modifiers & Qt.KeyboardModifier.ControlModifier)
        shift = bool(modifiers & Qt.KeyboardModifier.ShiftModifier)
        if ctrl and shift and event.key() == Qt.Key.Key_C:
            self.copy()
            event.accept()
            return
        if ctrl and shift and event.key() == Qt.Key.Key_V:
            self.paste_remote()
            event.accept()
            return
        if ctrl and event.key() == Qt.Key.Key_V:
            self.paste_remote()
            event.accept()
            return
        if shift and event.key() == Qt.Key.Key_Insert:
            self.paste_remote()
            event.accept()
            return
        payload = encode_key_event(event)
        if payload:
            self.data_input.emit(payload)
            event.accept()
            return
        event.ignore()

    def inputMethodEvent(self, event):
        text = event.commitString()
        if text and self._connected:
            self.data_input.emit(text.encode("utf-8", errors="replace"))
        event.accept()

    def paste_remote(self):
        payload = _normalize_paste(QApplication.clipboard().text())
        if payload and self._connected:
            self.data_input.emit(payload)

    def _build_context_menu(self):
        menu = QMenu(self)
        copy_action = menu.addAction("复制 (Ctrl+Shift+C)")
        copy_action.setEnabled(bool(self.textCursor().hasSelection()))
        copy_action.triggered.connect(self.copy)
        paste_action = menu.addAction("粘贴 (Ctrl+Shift+V)")
        mime_data = QApplication.clipboard().mimeData()
        has_text = bool(mime_data is not None and mime_data.hasText())
        paste_action.setEnabled(self._connected and has_text)
        paste_action.triggered.connect(self.paste_remote)
        menu.addSeparator()
        background_action = menu.addAction("选择背景图片…")
        background_action.triggered.connect(self.background_requested)
        clear_action = menu.addAction("恢复默认背景")
        clear_action.setEnabled(self._background_active)
        clear_action.triggered.connect(self.background_cleared)
        return menu

    def contextMenuEvent(self, event):
        self._build_context_menu().exec(event.globalPos())
        event.accept()

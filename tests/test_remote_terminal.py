# -*- coding: utf-8 -*-
"""Remote terminal emulation and keyboard translation tests."""

import os
import subprocess
import sys
import tempfile
import unittest

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QColor, QImage, QKeyEvent, QTextCursor
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication


os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
APP = QApplication.instance() or QApplication([])

from anhutoolbox.remote.terminal import (  # noqa: E402
    TerminalBuffer,
    TerminalWidget,
    _normalize_paste,
    encode_key_event,
)


class RemoteTerminalTests(unittest.TestCase):
    def test_import_does_not_force_an_offscreen_qt_platform(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        environment = dict(os.environ)
        environment.pop("QT_QPA_PLATFORM", None)
        completed = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    "import os; import anhutoolbox.remote.terminal; "
                    "print(os.environ.get('QT_QPA_PLATFORM', ''))"
                ),
            ],
            cwd=root,
            env=environment,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(completed.stdout.strip(), "")

    def test_buffer_handles_ansi_colors_cursor_and_clear(self):
        buffer = TerminalBuffer(20, 4, history=10)
        buffer.feed(b"\x1b[31mred\x1b[0m normal\r\nsecond")
        self.assertEqual(buffer.screen.display[0], "red normal          ")
        self.assertEqual(buffer.screen.display[1], "second              ")
        self.assertEqual(buffer.screen.buffer[0][0].fg, "red")
        self.assertEqual(buffer.cursor.x, 6)
        self.assertEqual(buffer.cursor.y, 1)
        buffer.feed(b"\x1b[2J\x1b[Hclean")
        self.assertEqual(buffer.screen.display[0], "clean               ")

    def test_ansi_black_foreground_stays_readable_on_dark_surface(self):
        foreground = TerminalWidget._color("black", is_background=False)
        background = TerminalWidget._color("black", is_background=True)
        self.assertIsNotNone(foreground)
        self.assertIsNotNone(background)
        self.assertGreater(foreground.lightnessF(), 0.45)
        self.assertLess(background.lightnessF(), 0.35)

    def test_history_resize_and_clear_keep_screen_bounded(self):
        buffer = TerminalBuffer(12, 6, history=8)
        buffer.feed(
            b"one\r\ntwo\r\nthree\r\nfour\r\nfive\r\nsix\r\nseven\r\neight")
        self.assertGreaterEqual(len(buffer.screen.history.top), 1)
        buffer.resize(24, 5)
        self.assertEqual((buffer.columns, buffer.rows), (24, 5))
        self.assertEqual(len(buffer.screen.display), 5)
        buffer.clear()
        self.assertTrue(all(not line.strip() for line in buffer.screen.display))

    def test_key_encoding_covers_shell_and_navigation_sequences(self):
        cases = [
            (Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier, "\r", b"\r"),
            (Qt.Key.Key_Backspace, Qt.KeyboardModifier.NoModifier, "", b"\x7f"),
            (Qt.Key.Key_Up, Qt.KeyboardModifier.NoModifier, "", b"\x1b[A"),
            (Qt.Key.Key_Left, Qt.KeyboardModifier.ShiftModifier, "", b"\x1b[1;2D"),
            (Qt.Key.Key_Tab, Qt.KeyboardModifier.ShiftModifier, "", b"\x1b[Z"),
            (Qt.Key.Key_Backtab, Qt.KeyboardModifier.ShiftModifier, "\t", b"\x1b[Z"),
            (Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier, "\x03", b"\x03"),
            (Qt.Key.Key_F5, Qt.KeyboardModifier.NoModifier, "", b"\x1b[15~"),
            (Qt.Key.Key_X, Qt.KeyboardModifier.AltModifier, "x", b"\x1bx"),
        ]
        for key, modifiers, text, expected in cases:
            event = QKeyEvent(
                QEvent.Type.KeyPress, key, modifiers, text)
            self.assertEqual(encode_key_event(event), expected, key)

    def test_keyboard_input_emits_raw_bytes_only_when_connected(self):
        terminal = TerminalWidget(columns=80, rows=24)
        spy = QSignalSpy(terminal.data_input)
        try:
            terminal.resize(640, 400)
            APP.processEvents()
            terminal.setFocus()
            QTest.keyClick(terminal, Qt.Key.Key_A)
            APP.processEvents()
            self.assertEqual(spy.count(), 0)

            terminal.set_connected(True)
            terminal.setFocus()
            QTest.keyClicks(terminal, "ls")
            QTest.keyClick(terminal, Qt.Key.Key_Return)
            QTest.keyClick(terminal, Qt.Key.Key_Tab)
            QTest.keyClick(
                terminal,
                Qt.Key.Key_Tab,
                Qt.KeyboardModifier.ShiftModifier,
            )
            APP.processEvents()
            values = [bytes(spy.at(index)[0]) for index in range(spy.count())]
            self.assertEqual(b"".join(values), b"ls\r\t\x1b[Z")
        finally:
            terminal.close()
            terminal.deleteLater()
            APP.processEvents()

    def test_widget_renders_history_and_keeps_cursor_visible(self):
        terminal = TerminalWidget(columns=30, rows=5)
        try:
            terminal.feed(
                b"first\r\nsecond\r\nthird\r\nfourth\r\nfifth\r\nsixth\r\ncursor")
            terminal.render_now()
            text = terminal.toPlainText()
            self.assertIn("first", text)
            self.assertIn("cursor", text)
            cursor = terminal._buffer.cursor
            self.assertGreaterEqual(cursor.y, 0)
            self.assertLess(cursor.y, terminal._buffer.rows)
            cursor_line = next(
                line for line in terminal._buffer.lines()
                if line.screen_row == cursor.y)
            self.assertIn(
                "cursor",
                "".join(char.data for char in cursor_line.chars).strip())
        finally:
            terminal.close()
            terminal.deleteLater()
            APP.processEvents()

    def test_terminal_does_not_render_unused_blank_rows_above_the_prompt(self):
        terminal = TerminalWidget(columns=80, rows=24)
        try:
            terminal.feed(b"\x1b[7;1H[root@localhost ~]# ")
            terminal.render_now()

            blocks = []
            block = terminal.document().firstBlock()
            while block.isValid():
                blocks.append(block.text())
                block = block.next()
            self.assertEqual(blocks, ["[root@localhost ~]#  "])
        finally:
            terminal.close()
            terminal.deleteLater()
            APP.processEvents()

    def test_login_banner_and_last_login_text_are_preserved(self):
        buffer = TerminalBuffer(100, 20, history=20)
        buffer.feed(
            b"Authorized users only. All activities may be monitored.\r\n"
            b"Activate the web console with: systemctl enable cockpit.socket"
            b"\r\n\r\n"
            b"Last login: Mon Dec 14 14:31:56 2026 from 192.168.2.188\r\n"
            b"[root@localhost ~]# "
        )
        text = "\n".join(
            "".join(char.data for char in line.chars).rstrip()
            for line in buffer.visible_lines()
        )
        self.assertIn("Authorized users only", text)
        self.assertIn("Activate the web console", text)
        self.assertIn("Last login:", text)
        self.assertIn("[root@localhost ~]#", text)

    def test_repeated_enter_updates_only_the_changed_terminal_tail(self):
        terminal = TerminalWidget(columns=80, rows=24)
        try:
            prompt = b"\r\n[root@localhost ~]# "
            terminal.feed(prompt * 20)
            terminal.render_now()
            before = terminal.toPlainText()
            changes = []
            terminal.document().contentsChange.connect(
                lambda position, removed, added:
                changes.append((position, removed, added))
            )

            terminal.feed(prompt)
            terminal.render_now()

            self.assertEqual(
                terminal.toPlainText().count("[root@localhost ~]#"), 21)
            self.assertTrue(changes)
            self.assertGreater(changes[0][0], len(before) // 2)
            self.assertLess(
                sum(removed for _, removed, _ in changes),
                len(before),
            )
        finally:
            terminal.close()
            terminal.deleteLater()
            APP.processEvents()

    def test_terminal_scrollbars_use_deep_visible_colors(self):
        terminal = TerminalWidget(columns=80, rows=24)
        try:
            style = terminal.styleSheet()
            self.assertIn(
                "QPlainTextEdit#remoteTerminalSurface QScrollBar:vertical",
                style,
            )
            self.assertIn(
                "QPlainTextEdit#remoteTerminalSurface "
                "QScrollBar::handle:vertical",
                style,
            )
            self.assertIn("background: #FFFFFF", style)
            self.assertIn("background: #71818C", style)
            self.assertIn("background: #566B77", style)
        finally:
            terminal.close()
            terminal.deleteLater()
            APP.processEvents()

    def test_selected_background_image_is_rendered_behind_terminal_content(self):
        terminal = TerminalWidget(columns=80, rows=24)
        with tempfile.TemporaryDirectory() as directory:
            image_path = os.path.join(directory, "background.png")
            image = QImage(80, 60, QImage.Format.Format_RGB32)
            image.fill(QColor("#C84A3A"))
            self.assertTrue(image.save(image_path))
            try:
                terminal.resize(320, 220)
                terminal.show()
                APP.processEvents()

                self.assertTrue(terminal.set_background_image(image_path))
                APP.processEvents()
                rendered = terminal.viewport().grab().toImage()
                sample = rendered.pixelColor(6, 6)

                self.assertEqual(sample.alpha(), 255)
                self.assertGreater(sample.red(), sample.blue())
                menu = terminal._build_context_menu()
                actions = {
                    action.text(): action for action in menu.actions()
                }
                self.assertTrue(actions["恢复默认背景"].isEnabled())
                cleared = QSignalSpy(terminal.background_cleared)
                actions["恢复默认背景"].trigger()
                APP.processEvents()
                self.assertEqual(cleared.count(), 1)
            finally:
                terminal.close()
                terminal.deleteLater()
                APP.processEvents()

    def test_widget_hides_the_native_text_caret(self):
        terminal = TerminalWidget(columns=80, rows=24)
        try:
            self.assertEqual(terminal.cursorWidth(), 0)
            terminal.set_connected(True)
            terminal.show()
            terminal.setFocus()
            APP.processEvents()
            self.assertTrue(terminal.hasFocus())
            self.assertEqual(terminal.cursorWidth(), 0)
        finally:
            terminal.close()
            terminal.deleteLater()
            APP.processEvents()

    def test_widget_draws_only_one_block_cursor_row(self):
        terminal = TerminalWidget(columns=40, rows=6)
        try:
            terminal.feed(b"first\r\n[root@localhost ~]# ")
            terminal.render_now()
            cursor_row = terminal._buffer.cursor.y
            highlighted_rows = []
            block = terminal.document().firstBlock()
            while block.isValid():
                row_cursor = QTextCursor(block)
                for offset in range(max(0, block.length() - 1)):
                    row_cursor.setPosition(block.position() + offset + 1)
                    background = row_cursor.charFormat().background().color()
                    if background.name() == "#3d7cc9":
                        highlighted_rows.append(block.blockNumber())
                        break
                block = block.next()
            self.assertEqual(highlighted_rows, [cursor_row])
        finally:
            terminal.close()
            terminal.deleteLater()
            APP.processEvents()

    def test_paste_normalization_uses_terminal_newlines(self):
        self.assertEqual(
            _normalize_paste("a\r\nb\nc\r"),
            b"a\rb\rc\r",
        )

    def test_terminal_supports_ctrl_v_and_context_menu_paste(self):
        terminal = TerminalWidget(columns=80, rows=24)
        clipboard = QApplication.clipboard()
        previous_text = clipboard.text()
        spy = QSignalSpy(terminal.data_input)
        try:
            clipboard.setText("echo pasted\nnext")
            terminal.set_connected(True)
            terminal.show()
            terminal.setFocus()
            APP.processEvents()

            QTest.keyClick(
                terminal,
                Qt.Key.Key_V,
                Qt.KeyboardModifier.ControlModifier,
            )
            APP.processEvents()
            self.assertEqual(bytes(spy.at(0)[0]), b"echo pasted\rnext")

            menu = terminal._build_context_menu()
            actions = {action.text(): action for action in menu.actions()}
            self.assertIn("复制 (Ctrl+Shift+C)", actions)
            self.assertIn("粘贴 (Ctrl+Shift+V)", actions)
            self.assertIn("选择背景图片…", actions)
            self.assertIn("恢复默认背景", actions)
            self.assertFalse(actions["复制 (Ctrl+Shift+C)"].isEnabled())
            self.assertTrue(actions["粘贴 (Ctrl+Shift+V)"].isEnabled())
            self.assertFalse(actions["恢复默认背景"].isEnabled())
            requested = QSignalSpy(terminal.background_requested)
            actions["选择背景图片…"].trigger()
            APP.processEvents()
            self.assertEqual(requested.count(), 1)
            actions["粘贴 (Ctrl+Shift+V)"].trigger()
            APP.processEvents()
            self.assertEqual(bytes(spy.at(1)[0]), b"echo pasted\rnext")
        finally:
            clipboard.setText(previous_text)
            terminal.close()
            terminal.deleteLater()
            APP.processEvents()


if __name__ == "__main__":
    unittest.main()

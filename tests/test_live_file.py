# -*- coding: utf-8 -*-
"""实时日志工具的增量读取和窗口布局回归。"""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from anhutoolbox.toolbox.live_file import (
    LiveFileError, LiveFileReader, LiveFileTool,
)
from anhutoolbox.app.main_window import MainWindow


APP = QApplication.instance() or QApplication([])


def _wait_until(predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        APP.processEvents()
        if predicate():
            return True
        time.sleep(0.02)
    APP.processEvents()
    return predicate()


class LiveFileReaderTests(unittest.TestCase):
    def test_reader_loads_tail_and_appends_new_content(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "app.log"
            path.write_text(
                "".join("old-{}\n".format(index) for index in range(400)),
                encoding="utf-8",
            )
            reader = LiveFileReader(path, initial_lines=5)
            try:
                self.assertEqual(
                    reader.initial_content.splitlines(),
                    ["old-395", "old-396", "old-397", "old-398", "old-399"],
                )
                with path.open("a", encoding="utf-8") as stream:
                    stream.write("new-line 中文\n")
                result = reader.poll()
                self.assertFalse(result.reset)
                self.assertIn("new-line 中文", result.content)
                self.assertEqual(result.status, "following")
            finally:
                reader.close()

    def test_reader_reloads_after_file_is_truncated(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "rotating.log"
            path.write_text("old content that will disappear\n", encoding="utf-8")
            reader = LiveFileReader(path)
            try:
                path.write_text("new\n", encoding="utf-8")
                result = reader.poll()
                self.assertTrue(result.reset)
                self.assertEqual(result.content.strip(), "new")
                self.assertEqual(result.status, "reloaded")
            finally:
                reader.close()

    def test_reader_decodes_gb18030_and_keeps_multibyte_chunks(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "legacy.log"
            path.write_bytes("开始\n".encode("gb18030"))
            reader = LiveFileReader(path)
            try:
                self.assertEqual(reader.initial_content, "开始\n")
                with path.open("ab") as stream:
                    stream.write("结束\n".encode("gb18030"))
                result = reader.poll()
                self.assertEqual(result.content, "结束\n")
                self.assertEqual(result.encoding, "gb18030")
            finally:
                reader.close()

    def test_reader_rejects_binary_file(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "binary.bin"
            path.write_bytes(b"header\x00binary")
            with self.assertRaisesRegex(LiveFileError, "二进制"):
                LiveFileReader(path)


class LiveFileToolTests(unittest.TestCase):
    def test_single_dual_quad_layouts_show_four_independent_panes(self):
        tool = LiveFileTool()
        try:
            self.assertEqual(tool._layout_mode, "single")
            self.assertEqual(tool.layout_combo.currentData(), "single")
            self.assertEqual(tool.visible_indices(), [0])
            self.assertFalse(tool.panes[0].isHidden())
            self.assertTrue(tool.panes[1].isHidden())

            tool.set_layout("dual")
            self.assertEqual(tool.visible_indices(), [0, 1])
            self.assertFalse(tool.panes[1].isHidden())
            self.assertTrue(tool.panes[2].isHidden())

            tool.set_layout("quad")
            self.assertEqual(tool.visible_indices(), [0, 1, 2, 3])
            self.assertTrue(all(not pane.isHidden() for pane in tool.panes))
            self.assertIs(tool.grid.itemAtPosition(1, 1).widget(), tool.panes[3])
        finally:
            tool.cleanup()
            tool.deleteLater()
            APP.processEvents()

    def test_single_layout_does_not_show_window_selection_state(self):
        tool = LiveFileTool()
        try:
            tool.resize(900, 600)
            tool.show()
            APP.processEvents()
            self.assertFalse(tool.panes[0].property("active"))
            self.assertTrue(tool.active_label.isHidden())

            editor = tool.panes[0]._editor
            QTest.mouseClick(
                editor.viewport(),
                Qt.MouseButton.LeftButton,
                pos=editor.viewport().rect().center(),
            )
            APP.processEvents()
            self.assertTrue(editor.hasFocus())
            focus_border = editor.grab().toImage().pixelColor(
                0, editor.height() // 2)
            self.assertNotEqual(focus_border.name().upper(), "#0078D4")
            self.assertFalse(tool.panes[0].property("active"))

            tool.set_layout("dual")
            tool.set_active(1)
            self.assertFalse(tool.panes[0].property("active"))
            self.assertTrue(tool.panes[1].property("active"))
            self.assertFalse(tool.active_label.isHidden())

            tool.set_layout("single")
            self.assertEqual(tool._active_index, 0)
            self.assertTrue(all(
                not pane.property("active") for pane in tool.panes))
            self.assertTrue(tool.active_label.isHidden())
        finally:
            tool.cleanup()
            tool.deleteLater()
            APP.processEvents()

    def test_all_layouts_use_compact_editor_and_follow_latest_line(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "dense.log"
            path.write_text(
                "".join("line-{}\n".format(index) for index in range(100)),
                encoding="utf-8",
            )
            for mode, count in (("single", 1), ("dual", 2), ("quad", 4)):
                tool = LiveFileTool()
                tool.resize(1280, 760)
                tool.set_layout(mode)
                tool.show()
                try:
                    for index in range(count):
                        tool.set_file(index, path, start_worker=False)
                    QTest.qWait(100)
                    for pane in tool.panes[:count]:
                        editor = pane._editor
                        self.assertEqual(editor.placeholderText(), "")
                        self.assertEqual(editor.font().pixelSize(), 12)
                        self.assertLessEqual(
                            editor.fontMetrics().lineSpacing(), 14)
                        self.assertEqual(
                            editor.document().blockCount(), 100)
                        self.assertFalse(
                            editor.toPlainText().endswith(("\r", "\n")))
                        editor.verticalScrollBar().setValue(
                            editor.verticalScrollBar().maximum())
                        bottom = editor.cursorForPosition(
                            editor.viewport().rect().bottomLeft()).blockNumber()
                        self.assertEqual(
                            bottom, editor.document().blockCount() - 1)
                        self.assertEqual(
                            editor.document().findBlockByNumber(bottom).text(),
                            "line-99",
                        )
                        end_cursor = editor.textCursor()
                        end_cursor.movePosition(QTextCursor.MoveOperation.End)
                        end_rect = editor.cursorRect(end_cursor)
                        self.assertLessEqual(end_rect.bottom(), editor.height())
                        self.assertLess(
                            editor.height() - end_rect.bottom(),
                            editor.fontMetrics().lineSpacing(),
                        )
                finally:
                    tool.cleanup()
                    tool.deleteLater()
                    APP.processEvents()

    def test_layout_switch_keeps_following_log_at_bottom(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "switch.log"
            path.write_text(
                "".join("line-{}\n".format(index) for index in range(300)),
                encoding="utf-8",
            )
            tool = LiveFileTool()
            tool.resize(1280, 760)
            tool.show()
            try:
                for mode, count in (("single", 1), ("dual", 2), ("quad", 4)):
                    tool.set_layout(mode)
                    for index in range(count):
                        tool.set_file(index, path, start_worker=False)
                    QTest.qWait(50)
                    for pane in tool.panes[:count]:
                        editor = pane._editor
                        scrollbar = editor.verticalScrollBar()
                        self.assertEqual(scrollbar.value(), scrollbar.maximum())
                        cursor = editor.textCursor()
                        cursor.movePosition(QTextCursor.MoveOperation.End)
                        self.assertTrue(
                            editor.cursorRect(cursor).bottom() <=
                            editor.height()
                        )
            finally:
                tool.cleanup()
                tool.deleteLater()
                APP.processEvents()

    def test_scrolling_up_is_not_forced_to_follow_layout_or_new_content(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "history.log"
            path.write_text(
                "".join("line-{}\n".format(index) for index in range(300)),
                encoding="utf-8",
            )
            tool = LiveFileTool()
            tool.resize(1280, 760)
            tool.show()
            try:
                tool.set_file(0, path, start_worker=False)
                QTest.qWait(50)
                editor = tool.panes[0]._editor
                editor.verticalScrollBar().setValue(5)
                QTest.qWait(20)
                tool.set_layout("dual", active=0)
                tool.set_layout("single", active=0)
                tool.panes[0]._on_result(
                    None,
                    "new-line\n",
                    False,
                    {"status": "following", "message": ""},
                )
                QTest.qWait(50)
                self.assertEqual(editor.verticalScrollBar().value(), 5)
                self.assertIn("new-line", editor.toPlainText())
            finally:
                tool.cleanup()
                tool.deleteLater()
                APP.processEvents()

    def test_incremental_log_does_not_create_a_terminal_blank_line(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "live.log"
            path.write_text("first\n", encoding="utf-8")
            tool = LiveFileTool()
            try:
                tool.set_file(0, path, start_worker=False)
                pane = tool.panes[0]
                info = {"status": "following", "message": "实时跟随中。"}
                pane._on_result(None, "second\n", False, info)
                pane._on_result(None, "third", False, info)
                self.assertEqual(
                    pane._editor.toPlainText(), "first\nsecond\nthird")
                self.assertEqual(pane._editor.document().blockCount(), 3)
            finally:
                tool.cleanup()
                tool.deleteLater()
                APP.processEvents()

    def test_each_window_can_follow_a_different_file(self):
        with tempfile.TemporaryDirectory() as temp:
            tool = LiveFileTool()
            tool.set_layout("quad")
            paths = []
            try:
                for index in range(4):
                    path = Path(temp) / "stream-{}.log".format(index + 1)
                    path.write_text("file-{}\n".format(index + 1), encoding="utf-8")
                    paths.append(path)
                    tool.set_file(index, path, start_worker=False)
                for index, path in enumerate(paths):
                    self.assertEqual(tool.panes[index].path, str(path))
                    self.assertIn("file-{}".format(index + 1), tool.panes[index].text())
            finally:
                tool.cleanup()
                tool.deleteLater()
                APP.processEvents()

    def test_background_worker_appends_new_log_content(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "live.log"
            path.write_text("first\n", encoding="utf-8")
            tool = LiveFileTool()
            try:
                tool.set_file(0, path)
                self.assertIn("first", tool.panes[0].text())
                with path.open("a", encoding="utf-8") as stream:
                    stream.write("appended-live-content\n")
                self.assertTrue(_wait_until(
                    lambda: "appended-live-content" in tool.panes[0].text()))
            finally:
                tool.cleanup()
                tool.deleteLater()
                APP.processEvents()

    def test_old_worker_result_cannot_append_to_a_new_file(self):
        with tempfile.TemporaryDirectory() as temp:
            first = Path(temp) / "first.log"
            second = Path(temp) / "second.log"
            first.write_text("first-only\n", encoding="utf-8")
            second.write_text("second-only\n", encoding="utf-8")
            tool = LiveFileTool()
            try:
                tool.set_file(0, first, start_worker=False)
                tool.set_file(0, second, start_worker=False)
                tool.panes[0]._on_result(
                    object(), "stale-content\n", False,
                    {"status": "following", "message": ""})
                self.assertNotIn("stale-content", tool.panes[0].text())
                self.assertIn("second-only", tool.panes[0].text())
            finally:
                tool.cleanup()
                tool.deleteLater()
                APP.processEvents()

    def test_shared_toolbar_controls_only_the_active_window(self):
        with tempfile.TemporaryDirectory() as temp:
            first = Path(temp) / "first.log"
            second = Path(temp) / "second.log"
            replacement = Path(temp) / "replacement.log"
            first.write_text("first-content\n", encoding="utf-8")
            second.write_text("second-content\n", encoding="utf-8")
            replacement.write_text("replacement-content\n", encoding="utf-8")
            tool = LiveFileTool()
            tool.set_layout("quad")
            tool.resize(1280, 760)
            tool.show()
            APP.processEvents()
            try:
                tool.set_file(0, first, start_worker=False)
                tool.set_file(1, second, start_worker=False)

                self.assertEqual(
                    {
                        button.objectName()
                        for button in tool.findChildren(QPushButton)
                        if button.objectName()
                    },
                    {
                        "liveFileFindButton",
                        "liveFilePauseButton",
                        "liveFileClearButton",
                        "liveFileOpenButton",
                        "liveFileRemoveButton",
                        "liveFileRevealButton",
                        "liveFileFindPrevious",
                        "liveFileFindNext",
                    },
                )
                self.assertIsNone(
                    tool.findChild(QLabel, "liveFileFindHint"))
                self.assertIsNone(
                    tool.findChild(QPushButton, "liveFileFindClose"))
                for button in (
                    tool.open_button,
                    tool.remove_button,
                    tool.reveal_button,
                ):
                    self.assertTrue(
                        tool._header_actions.isAncestorOf(button))
                self.assertFalse(
                    tool._header_actions.isAncestorOf(tool.pause_button))
                self.assertFalse(
                    tool._header_actions.isAncestorOf(tool.clear_button))
                layout_label = tool.findChild(QLabel, "liveFileToolbarLabel")
                window_label = tool.findChild(QLabel, "liveFileWindow")
                self.assertIsNotNone(layout_label)
                self.assertIsNotNone(window_label)
                self.assertEqual(
                    layout_label.mapTo(tool, layout_label.rect().topLeft()).x(),
                    window_label.mapTo(tool, window_label.rect().topLeft()).x(),
                )
                for pane in tool.panes:
                    self.assertEqual(pane.findChildren(QPushButton), [])

                QTest.mouseClick(
                    tool.panes[1]._editor.viewport(),
                    Qt.MouseButton.LeftButton)
                self.assertEqual(tool._active_index, 1)
                self.assertIs(
                    tool.active_header_layout.itemAt(0).widget(),
                    tool.panes[1].header,
                )
                self.assertEqual(
                    tool.panes[0].layout().indexOf(tool.panes[0].header),
                    -1,
                )

                with patch(
                    "anhutoolbox.toolbox.live_file.QFileDialog.getOpenFileName",
                    return_value=(str(replacement), ""),
                ):
                    tool.open_button.click()
                self.assertEqual(tool.panes[1].path, str(replacement))

                tool.pause_button.click()
                self.assertTrue(tool.panes[1].paused)
                self.assertFalse(tool.panes[0].paused)
                self.assertEqual(tool.pause_button.text(), "恢复页面刷新")

                tool.clear_button.click()
                self.assertEqual(tool.panes[1].text(), "")
                self.assertIn("first-content", tool.panes[0].text())

                with patch("anhutoolbox.toolbox.live_file.reveal_path") as reveal:
                    tool.reveal_button.click()
                reveal.assert_called_once_with(str(replacement))

                tool.remove_button.click()
                self.assertEqual(tool.panes[1].path, "")
                self.assertEqual(tool.panes[1].reader, None)
                self.assertEqual(tool.panes[1].text(), "")
                self.assertEqual(
                    tool.panes[1]._name_label.text(), "未选择文件")
                self.assertEqual(tool.panes[1]._status.text(), "")
                self.assertTrue(tool.panes[1]._status.isHidden())
                self.assertFalse(tool.remove_button.isEnabled())
                self.assertIn("first-content", tool.panes[0].text())
                self.assertTrue(first.exists())
                self.assertTrue(replacement.exists())
            finally:
                tool.cleanup()
                tool.deleteLater()
                APP.processEvents()

    def test_find_popup_highlights_and_cycles_in_active_window(self):
        with tempfile.TemporaryDirectory() as temp:
            first = Path(temp) / "first.log"
            second = Path(temp) / "second.log"
            first.write_text(
                "before\nneedle first\nneedle second\nneedle third\n",
                encoding="utf-8",
            )
            second.write_text(
                "needle alpha\nbetween\nneedle beta\n",
                encoding="utf-8",
            )
            tool = LiveFileTool()
            tool.resize(1280, 760)
            tool.set_layout("dual")
            tool.show()
            try:
                tool.set_file(0, first, start_worker=False)
                tool.set_file(1, second, start_worker=False)
                tool.set_active(0)
                tool.activateWindow()
                tool.panes[0]._editor.setFocus()
                QTest.qWait(20)
                QTest.keyClick(
                    tool.panes[0]._editor,
                    Qt.Key.Key_F,
                    Qt.KeyboardModifier.ControlModifier,
                )
                APP.processEvents()
                self.assertTrue(tool.find_popup.isVisible())
                self.assertTrue(
                    tool.find_popup.windowFlags()
                    & Qt.WindowType.FramelessWindowHint)
                self.assertIs(tool.find_popup.parentWidget(), tool)
                self.assertTrue(tool.find_popup.isWindow())
                self.assertFalse(tool.find_popup.isModal())
                self.assertEqual(
                    tool.find_popup.title_label.text(), "查找内容")
                self.assertEqual(
                    tool.find_popup.close_button.toolTip(), "关闭")
                self.assertFalse(
                    tool.find_popup.close_button.icon().isNull())
                self.assertIn(
                    "QDialog#liveFileFindPopup",
                    tool.find_popup.styleSheet(),
                )
                self.assertIn(
                    "QCheckBox::indicator",
                    tool.find_popup.styleSheet(),
                )
                self.assertIn(
                    "checkbox_check.svg",
                    tool.find_popup.styleSheet(),
                )
                self.assertIn(
                    "QLabel#liveFileFindBoundary",
                    tool.find_popup.styleSheet(),
                )
                self.assertIn(
                    "color: #C42B1C;",
                    tool.find_popup.styleSheet(),
                )
                self.assertIn(
                    "QWidget#liveFileFindTitleBar",
                    tool.find_popup.styleSheet(),
                )
                self.assertIn(
                    "background-color: #E8EDF3;",
                    tool.find_popup.styleSheet(),
                )
                self.assertEqual(
                    tool.find_popup.loop_checkbox.text(), "循环查找")
                self.assertTrue(
                    tool.find_popup.loop_checkbox.isChecked())
                self.assertTrue(
                    tool.find_popup.boundary_label.isHidden())
                self.assertTrue(tool.find_popup.status_label.isHidden())
                self.assertEqual(
                    tool.panes[0].header.layout().contentsMargins().right(),
                    5,
                )
                root = Path(__file__).resolve().parents[1]
                self.assertTrue(
                    (root / "anhutoolbox" / "assets"
                     / "live_find_close.svg").is_file())
                self.assertIn(
                    "anhutoolbox/assets/live_find_close.svg",
                    (root / "AnhuToolbox.spec").read_text(encoding="utf-8"),
                )

                tool.find_popup.query_edit.setText("needle")
                tool._refresh_find(
                    preserve_current=False, scroll_to_current=True)
                self.assertEqual(len(tool._search_matches), 3)
                self.assertEqual(tool._search_index, 0)
                selections = tool.panes[0]._editor.extraSelections()
                self.assertEqual(len(selections), 3)
                self.assertEqual(
                    selections[0].format.background().color().name(),
                    "#8fd9a0",
                )
                self.assertEqual(
                    selections[1].format.background().color().name(),
                    "#ddf5e3",
                )
                self.assertEqual(
                    tool.find_popup.status_label.text(), "1/3")
                self.assertFalse(tool.find_popup.status_label.isHidden())

                tool._find_next(1)
                self.assertEqual(tool._search_index, 1)
                tool._find_next(-1)
                self.assertEqual(tool._search_index, 0)
                tool._find_next(-1)
                self.assertEqual(tool._search_index, 2)
                tool._find_next(1)
                self.assertEqual(tool._search_index, 0)

                tool.find_popup.loop_checkbox.setChecked(False)
                tool._search_index = 2
                tool._find_next(1)
                self.assertEqual(tool._search_index, 2)
                self.assertEqual(
                    tool.find_popup.boundary_label.text(), "到底啦")
                self.assertFalse(
                    tool.find_popup.boundary_label.isHidden())
                tool._find_next(-1)
                self.assertEqual(tool._search_index, 1)
                self.assertTrue(
                    tool.find_popup.boundary_label.isHidden())
                tool._search_index = 0
                tool._find_next(-1)
                self.assertEqual(tool._search_index, 0)
                self.assertEqual(
                    tool.find_popup.boundary_label.text(), "到顶啦")
                tool.find_popup.loop_checkbox.setChecked(True)
                self.assertTrue(
                    tool.find_popup.boundary_label.isHidden())
                tool._find_next(-1)
                self.assertEqual(tool._search_index, 2)

                tool.set_active(1)
                tool._refresh_find(
                    preserve_current=False, scroll_to_current=True)
                self.assertIs(
                    tool._search_editor, tool.panes[1]._editor)
                self.assertEqual(len(tool._search_matches), 2)
                self.assertEqual(
                    tool.panes[0]._editor.extraSelections(), [])
                self.assertEqual(
                    len(tool.panes[1]._editor.extraSelections()), 2)

                tool.panes[1]._on_result(
                    None,
                    "needle gamma\n",
                    False,
                    {"status": "following", "message": "实时跟随中。"},
                )
                QTest.qWait(220)
                self.assertEqual(len(tool._search_matches), 3)

                tool._hide_find()
                APP.processEvents()
                self.assertTrue(tool.find_popup.isHidden())
                self.assertEqual(
                    tool.panes[1]._editor.extraSelections(), [])

                tool.find_button.click()
                APP.processEvents()
                self.assertTrue(tool.find_popup.isVisible())
                tool.find_popup.close_button.click()
                APP.processEvents()
                self.assertTrue(tool.find_popup.isHidden())
                tool.find_button.click()
                APP.processEvents()
                self.assertTrue(tool.find_popup.isVisible())
                tool.hide()
                APP.processEvents()
                self.assertFalse(tool.find_popup.isVisible())
            finally:
                tool.cleanup()
                tool.deleteLater()
                APP.processEvents()

    def test_live_file_page_is_registered_without_project_storage(self):
        with tempfile.TemporaryDirectory() as temp:
            window = MainWindow(temp)
            try:
                window._extra_tabs_timer.stop()
                window._build_extra_tabs()
                page = window._library_pages["live_file"]
                self.assertIsInstance(page, LiveFileTool)
                self.assertTrue(any(
                    label.text() == "实时日志"
                    for label in page.findChildren(QLabel)))
                self.assertIn(
                    "live_file", window.sidebar._library_groups_map["文本处理"])
                window._on_library_item("live_file")
                self.assertIs(window._library_stack.currentWidget(), page)
            finally:
                if hasattr(window, "_library_pages"):
                    page = window._library_pages.get("live_file")
                    if page is not None:
                        page.cleanup()
                window.close()
                window.deleteLater()
                APP.processEvents()


if __name__ == "__main__":
    unittest.main()

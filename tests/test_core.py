# -*- coding: utf-8 -*-
"""核心回归测试：不访问真实串口或用户数据。"""

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import serial
from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QGroupBox, QLabel, QSplitter, QWidget

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from anhutoolbox.app.main_window import MainWindow, _profile_bool, _profile_int
from anhutoolbox.app.sidebar import Sidebar
from anhutoolbox.core.app_paths import (
    choose_data_root, ensure_default_agent_workspace,
)
from anhutoolbox.ui import dialogs
from anhutoolbox.toolbox import manager as toolbox
from anhutoolbox.ui.dialogs import AnhuInputDialog
from anhutoolbox.toolbox.live_file import LiveFileTool
from anhutoolbox.ui.panels import LogPanel, PresetPanel, SendBar, parse_hex_bytes
from anhutoolbox.communication.log_writer import AsyncLogWriter
from anhutoolbox.app.projects import ProjectManager
from anhutoolbox.core.secrets_guard import contains_sensitive_values
from anhutoolbox.core.process_metrics import ProcessMetrics, ProcessUsage
from anhutoolbox.toolbox.pages import (
    AmountTool, BarcodeTool, BaseTool, ChecksumTool, DiffTool, EncodeTool,
    HardwareInfoPage, JsonTool, NetworkTool, PacketCaptureTool, QRTool,
    RegexTool, SortTool, TimestampTool, chinese_to_amount,
)
from anhutoolbox.communication.workers import (
    SerialReadWorker, TCPClientWorker, TCPServerWorker, _send_all,
)

# GUI 回归测试不启动真实 PowerShell/CIM 硬件探测，避免测试结束时
# 仍有后台子进程与 Qt 事件循环交错。
_HARDWARE_TEST_PATCH = mock.patch(
    "anhutoolbox.toolbox.hardware.collect_hardware_info",
    return_value={},
)
_HARDWARE_TEST_PATCH.start()


APP = QApplication.instance() or QApplication([])
ROOT = Path(__file__).resolve().parents[1]


def close_window(window):
    window.close()
    window.deleteLater()
    APP.processEvents()


class NonBlockingSendTests(unittest.TestCase):
    def test_send_all_retries_partial_and_blocking_sends(self):
        class FakeSocket:
            def __init__(self):
                self.output = bytearray()
                self.calls = 0

            def send(self, data):
                self.calls += 1
                if self.calls == 1:
                    raise InterruptedError()
                if self.calls == 2:
                    raise BlockingIOError()
                chunk = bytes(data[:2])
                self.output.extend(chunk)
                return len(chunk)

        sock = FakeSocket()
        with mock.patch(
            "anhutoolbox.communication.workers.select.select",
            return_value=([], [sock], []),
        ):
            sent = _send_all(sock, b"abcdef", timeout=1.0)
        self.assertEqual(sent, 6)
        self.assertEqual(bytes(sock.output), b"abcdef")

    def test_send_all_reports_broken_connection(self):
        sock = mock.Mock()
        sock.send.return_value = 0
        with self.assertRaises(ConnectionError):
            _send_all(sock, b"abc", timeout=0.1)


class ToolTests(unittest.TestCase):
    def test_qr_preview_caps_bulk_generation_but_keeps_all_saved_lines(self):
        tool = QRTool()
        pixmap = QPixmap(4, 4)
        pixmap.fill(Qt.GlobalColor.white)
        try:
            tool._qr_input.setPlainText(
                "\n".join(str(index) for index in range(250)))
            with mock.patch.object(
                    tool, "_make_qr_pixmap",
                    return_value=(pixmap, None)) as make_pixmap:
                tool._generate()
            self.assertEqual(make_pixmap.call_count, 200)
            self.assertEqual(len(tool._lines), 250)
            self.assertIn("仅预览前 200 条", tool._lbl_qr_count.text())
        finally:
            tool.close()

    def test_process_metrics_report_memory_and_cpu(self):
        usage = ProcessMetrics().sample()
        self.assertGreater(usage.memory_bytes, 0)
        self.assertGreaterEqual(usage.cpu_percent, 0.0)
        self.assertLessEqual(usage.cpu_percent, 100.0)

    def test_async_log_writer_flushes_before_close(self):
        with tempfile.TemporaryDirectory() as temp:
            path = os.path.join(temp, "save.log")
            writer = AsyncLogWriter(path)
            self.assertTrue(writer.write_text("第一条\n"))
            self.assertTrue(writer.write_text("第二条\n"))
            self.assertTrue(writer.flush())
            writer.close()
            self.assertEqual(
                Path(path).read_text(encoding="utf-8"),
                "第一条\n第二条\n",
            )

    def test_timestamp_seconds_milliseconds_and_formats(self):
        tool = TimestampTool()
        try:
            tool._ts_input.setText("1700000000")
            APP.processEvents()
            self.assertEqual(tool._ts_result.text(), "2023-11-15 06:13:20")

            tool._ts_input.setText("1700000000000")
            APP.processEvents()
            self.assertEqual(tool._ts_result.text(), "2023-11-15 06:13:20")

            tool._dt_input.setText("2026/08/03 14:30:00")
            APP.processEvents()
            self.assertNotEqual(tool._dt_ts.text(), "格式错误")

            tool._dt_input.setText("2026-08-03")
            APP.processEvents()
            self.assertNotEqual(tool._dt_ts.text(), "格式错误")
        finally:
            tool.stop_timer()

    def test_diff_with_equal_lines(self):
        tool = DiffTool()
        tool._left_text.setPlainText("A\nB")
        tool._right_text.setPlainText("A\nC")
        tool._compare()
        self.assertGreaterEqual(len(tool._left_text.extraSelections()), 1)
        self.assertGreaterEqual(len(tool._right_text.extraSelections()), 1)

    def test_base_conversion_supports_negative_numbers(self):
        tool = BaseTool()
        tool._base_input.setText("-1")
        APP.processEvents()
        self.assertEqual(tool._results[2].text(), "-1")
        self.assertEqual(tool._results[8].text(), "-1")
        self.assertEqual(tool._results[16].text(), "-1")

    def test_native_style_message_icons(self):
        with mock.patch(
                "anhutoolbox.ui.dialogs._native_message",
                return_value=dialogs.IDYES) as message_box:
            self.assertTrue(dialogs.ask_yes_no(None, "确认", "继续吗？"))
        message_box.assert_called_once_with(
            None, "确认", "继续吗？", dialogs.MB_ICONQUESTION, dialogs.MB_YESNO)

        with mock.patch(
                "anhutoolbox.ui.dialogs._native_message",
                return_value=dialogs.IDOK) as message_box:
            dialogs.show_error(None, "错误", "发生错误")
        message_box.assert_called_once_with(
            None, "错误", "发生错误", dialogs.MB_ICONERROR, dialogs.MB_OK)

    def test_input_dialog_matches_simulator_simple_layout(self):
        dialog = AnhuInputDialog(
            None, "新建项目", "项目名称", "默认项目")
        try:
            self.assertEqual(dialog.windowTitle(), "新建项目")
            self.assertEqual(dialog.input.text(), "默认项目")
            self.assertFalse(
                dialog.windowFlags() & Qt.WindowType.FramelessWindowHint)
            self.assertGreaterEqual(dialog.minimumWidth(), 470)
            self.assertIn("min-height:34px", dialog.styleSheet())
            dialog.show()
            APP.processEvents()
            self.assertEqual(dialog.input.height(), 36)
        finally:
            dialog.close()

    def test_qr_layout_and_batch_save_use_current_input(self):
        tool = QRTool()
        tool._qr_input.setPlainText("001\n002\n005")
        tool._generate()
        self.assertEqual(
            tool._grid.count(), tool._grid.rowCount() * tool.COLS)
        tool._qr_input.setPlainText("003\n002")
        with tempfile.TemporaryDirectory() as temp:
            path = os.path.join(temp, "qr.zip")
            with mock.patch(
                    "anhutoolbox.toolbox.pages.QFileDialog.getSaveFileName",
                    return_value=(path, "")) as save_dialog, \
                    mock.patch("anhutoolbox.toolbox.pages.show_success"):
                tool._batch_save()
            self.assertEqual(save_dialog.call_args.args[2], "二维码.zip")
            with zipfile.ZipFile(path) as archive:
                self.assertEqual(
                    archive.namelist(), ["003.png", "002.png"])
        self.assertEqual(tool._lines, ["003", "002"])

    def test_preset_text_send_uses_crlf_but_hex_send_does_not(self):
        send_bar = SendBar()
        try:
            send_bar.cb_checksum.setCurrentText("None")
            send_bar.chk_crlf.setChecked(True)
            self.assertEqual(
                send_bar._build_data_for_preset(
                    b"C95CABA835ED 1234", hex_mode=False),
                b"C95CABA835ED 1234\r\n",
            )
            self.assertEqual(
                send_bar._build_data_for_preset(
                    b"\x01\x02", hex_mode=True),
                b"\x01\x02",
            )
            send_bar.chk_crlf.setChecked(False)
            self.assertEqual(
                send_bar._build_data_for_preset(
                    b"C95CABA835ED 1234", hex_mode=False),
                b"C95CABA835ED 1234",
            )
        finally:
            send_bar.close()

    def test_preset_panel_reports_text_and_hex_modes(self):
        panel = PresetPanel()
        sent = []
        panel.send_preset.connect(
            lambda data, hex_mode:
            sent.append((data, hex_mode)))
        try:
            panel.load_from_project([
                {"name": "文本", "data": "1234", "hex_mode": False},
                {"name": "HEX", "data": "01 02 03 04", "hex_mode": True},
            ])
            panel._send_one(0)
            panel._send_one(1)
            self.assertEqual(
                sent,
                [(b"1234", False), (b"\x01\x02\x03\x04", True)],
            )
        finally:
            panel.stop_timer()
            panel.close()

    def test_barcode_page_reuses_qr_layout_and_selects_format(self):
        tool = BarcodeTool()
        try:
            self.assertTrue(tool._barcode_mode)
            self.assertIsNotNone(tool._barcode_format)
            self.assertEqual(tool._barcode_format.count(), 5)
            self.assertEqual(
                tool._barcode_format.currentData(), "code128")
            self.assertEqual(tool.objectName(), "toolPage")
            self.assertIn("QWidget#toolPage", tool.styleSheet())
            self.assertIsNotNone(
                tool.findChild(QLabel, "toolPageSubtitle"))
            self.assertIsNotNone(tool._qr_scroll)
            self.assertIsNotNone(tool._qr_preview_overlay)

            pixmap, error = tool._make_qr_pixmap("ABC-123")
            self.assertIsNone(error)
            self.assertFalse(pixmap.isNull())
            self.assertGreater(pixmap.width(), pixmap.height())

            ean_index = tool._barcode_format.findData("ean13")
            tool._barcode_format.setCurrentIndex(ean_index)
            pixmap, error = tool._make_qr_pixmap("590123412345")
            self.assertIsNone(error)
            self.assertFalse(pixmap.isNull())

            for code_name, value in (
                    ("code39", "ABC-123"),
                    ("ean8", "9638507"),
                    ("upca", "01234567890")):
                index = tool._barcode_format.findData(code_name)
                tool._barcode_format.setCurrentIndex(index)
                pixmap, error = tool._make_qr_pixmap(value)
                self.assertIsNone(error)
                self.assertFalse(pixmap.isNull())

            _pixmap, error = tool._make_qr_pixmap("中文")
            self.assertIsNotNone(error)
        finally:
            tool.close()

    def test_barcode_batch_save_uses_selected_format(self):
        tool = BarcodeTool()
        tool._qr_input.setPlainText("ABC-123\nXYZ-9")
        try:
            with tempfile.TemporaryDirectory() as temp:
                path = os.path.join(temp, "barcode.zip")
                with mock.patch(
                        "anhutoolbox.toolbox.pages.QFileDialog.getSaveFileName",
                        return_value=(path, "")) as save_dialog, \
                        mock.patch("anhutoolbox.toolbox.pages.show_success"):
                    tool._batch_save()
                self.assertEqual(
                    save_dialog.call_args.args[2], "条形码.zip")
                with zipfile.ZipFile(path) as archive:
                    self.assertEqual(
                        archive.namelist(),
                        ["ABC-123.png", "XYZ-9.png"],
                    )
                    self.assertTrue(all(
                        archive.read(name).startswith(b"\x89PNG")
                        for name in archive.namelist()
                    ))
        finally:
            tool.close()

    def test_changing_barcode_format_refreshes_generated_preview(self):
        tool = BarcodeTool()
        pixmap = QPixmap(8, 4)
        pixmap.fill(Qt.GlobalColor.white)
        try:
            tool._qr_input.setPlainText("590123412345")
            tool._generate()
            ean_index = tool._barcode_format.findData("ean13")
            with mock.patch.object(
                    tool, "_make_qr_pixmap",
                    return_value=(pixmap, None)) as make_pixmap:
                tool._barcode_format.setCurrentIndex(ean_index)
            make_pixmap.assert_called_once_with("590123412345")
        finally:
            tool.close()

    def test_copy_toast_reuses_indicator_widget(self):
        tool = AmountTool()
        tool._amount_input.setText("1.00")
        APP.processEvents()
        for _ in range(3):
            tool._copy_upper()
            APP.processEvents()
        ticks = [
            child for child in tool._copy_toast.findChildren(QWidget)
            if child.objectName() == "copy_toast_tick"
        ]
        self.assertEqual(len(ticks), 1)
        tool.close()

    def test_network_scans_are_mutually_exclusive(self):
        tool = NetworkTool()
        tool._scan_running = True
        tool._port_host.setText("127.0.0.1")
        with mock.patch("anhutoolbox.toolbox.pages.show_warning") as warning:
            tool._start_port_scan()
        warning.assert_called_once()
        tool.stop_tasks()

    def test_full_port_scan_limits_submitted_futures(self):
        entered_wait = threading.Event()
        release_wait = threading.Event()
        submitted = []
        shutdowns = []

        class FakeFuture:
            def cancel(self):
                return True

        class FakeExecutor:
            def __init__(self, max_workers):
                self.max_workers = max_workers

            def submit(self, _fn, _port):
                future = FakeFuture()
                submitted.append(future)
                return future

            def shutdown(self, **_kwargs):
                shutdowns.append(True)

        def fake_wait(futures, **_kwargs):
            entered_wait.set()
            release_wait.wait(1)
            return set(futures), set()

        tool = NetworkTool()
        try:
            tool._port_host.setText("127.0.0.1")
            tool._port_preset.setCurrentIndex(4)
            with mock.patch(
                    "concurrent.futures.ThreadPoolExecutor", FakeExecutor), \
                    mock.patch("concurrent.futures.wait", fake_wait):
                started = time.perf_counter()
                tool._start_port_scan()
                elapsed = time.perf_counter() - started
                self.assertTrue(entered_wait.wait(1))
                self.assertLess(elapsed, 0.3)
                self.assertEqual(len(submitted), 1000)
                tool.stop_tasks()
                release_wait.set()
                end = time.monotonic() + 1
                while not shutdowns and time.monotonic() < end:
                    APP.processEvents()
                    threading.Event().wait(0.01)
                self.assertTrue(shutdowns)
        finally:
            release_wait.set()
            tool.stop_tasks()
            tool.close()
            tool.deleteLater()
            APP.processEvents()

    def test_all_library_pages_use_the_shared_workspace_layout(self):
        page_classes = (
            HardwareInfoPage, TimestampTool, BaseTool, EncodeTool,
            ChecksumTool, AmountTool, JsonTool, RegexTool, DiffTool,
            SortTool, LiveFileTool, QRTool, BarcodeTool, NetworkTool,
            PacketCaptureTool,
        )
        for page_class in page_classes:
            page = page_class()
            try:
                self.assertEqual(page.objectName(), "toolPage")
                self.assertIn("QWidget#toolPage", page.styleSheet())
                self.assertEqual(page.findChildren(QGroupBox), [])
                subtitle = page.findChild(QLabel, "toolPageSubtitle")
                self.assertIsNotNone(subtitle)
                self.assertFalse(subtitle.wordWrap())
                for card_subtitle in page.findChildren(
                        QLabel, "toolCardSubtitle"):
                    self.assertFalse(card_subtitle.wordWrap())
            finally:
                if hasattr(page, "stop_timer"):
                    page.stop_timer()
                if hasattr(page, "stop_tasks"):
                    page.stop_tasks()
                if hasattr(page, "cleanup"):
                    page.cleanup()
                page.close()
                page.deleteLater()
        APP.processEvents()

    def test_barcode_generation_page_is_below_qr_in_library(self):
        with tempfile.TemporaryDirectory() as temp:
            window = MainWindow(temp)
            try:
                window._extra_tabs_timer.stop()
                window._build_extra_tabs()
                page = window._library_pages["barcode"]
                self.assertIsInstance(page, BarcodeTool)
                window._on_library_item("barcode")
                self.assertIs(window._library_stack.currentWidget(), page)
                self.assertEqual(
                    window.sidebar._library_groups_map["生成工具"],
                    ["qr", "barcode"],
                )
            finally:
                close_window(window)

    def test_qr_preview_fits_minimum_main_window_width(self):
        with tempfile.TemporaryDirectory() as temp:
            window = MainWindow(temp)
            try:
                window._extra_tabs_timer.stop()
                window._build_extra_tabs()
                window.resize(1100, 720)
                window.show()
                window._tab_widget.setCurrentWidget(window._library_stack)
                page = window._library_pages["qr"]
                window._on_library_item("qr")
                page._qr_input.setPlainText("001\n002\n003\n004\n005")
                page._generate()
                APP.processEvents()
                self.assertEqual(
                    page._qr_scroll.horizontalScrollBar().maximum(), 0)
                window.resize(1500, 1080)
                APP.processEvents()
                qr_widths = [
                    label.pixmap().width()
                    for label in page.findChildren(
                        QLabel, "qrImage")
                    if label.pixmap() is not None
                    and not label.pixmap().isNull()
                ]
                self.assertTrue(qr_widths)
                self.assertGreater(max(qr_widths), 120)
            finally:
                close_window(window)

    def test_qr_grid_keeps_fixed_rows_and_scrolls_instead_of_shrinking(self):
        with tempfile.TemporaryDirectory() as temp:
            window = MainWindow(temp)
            try:
                window._extra_tabs_timer.stop()
                window._build_extra_tabs()
                window.resize(1500, 1080)
                window.show()
                window._tab_widget.setCurrentWidget(window._library_stack)
                page = window._library_pages["qr"]
                window._on_library_item("qr")

                page._qr_input.setPlainText(
                    "\n".join(str(index) for index in range(1, 8)))
                top_levels_before = {
                    id(widget) for widget in APP.topLevelWidgets()}
                with mock.patch(
                        "anhutoolbox.toolbox.pages.show_information") as information, \
                        mock.patch(
                            "anhutoolbox.toolbox.pages.show_success") as success, \
                        mock.patch(
                            "anhutoolbox.toolbox.pages.show_error") as error:
                    page._btn_gen.click()
                    APP.processEvents()
                information.assert_not_called()
                success.assert_not_called()
                error.assert_not_called()
                unexpected_windows = [
                    widget for widget in APP.topLevelWidgets()
                    if id(widget) not in top_levels_before
                    and widget.isVisible()
                ]
                self.assertEqual(unexpected_windows, [])

                self.assertEqual(page._grid.rowCount(), 2)
                self.assertEqual(page._grid.count(), 10)
                first_cell = page._grid.itemAtPosition(0, 0).widget()
                second_cell = page._grid.itemAtPosition(1, 0).widget()
                fixed_row_height = first_cell.height()
                self.assertEqual(second_cell.height(), fixed_row_height)

                # 从 11 条缩回 10 条时，旧网格的第三行最小高度不能残留。
                page._qr_input.setPlainText(
                    "\n".join(str(index) for index in range(1, 12)))
                page._generate()
                APP.processEvents()
                page._qr_input.setPlainText(
                    "\n".join(str(index) for index in range(1, 11)))
                page._generate()
                APP.processEvents()
                ten_first_cell = page._grid.itemAtPosition(0, 0).widget()
                ten_geometry = ten_first_cell.geometry()
                self.assertFalse(
                    page._qr_scroll.verticalScrollBar().isEnabled())
                self.assertEqual(page._grid.count(), 10)
                self.assertEqual(
                    page._grid.itemAtPosition(0, 0).widget().height(),
                    fixed_row_height,
                )
                self.assertEqual(
                    page._grid.itemAtPosition(1, 0).widget().height(),
                    fixed_row_height,
                )

                page._qr_input.setPlainText(
                    "\n".join(str(index) for index in range(1, 12)))
                page._generate()
                APP.processEvents()
                eleven_first_cell = page._grid.itemAtPosition(0, 0).widget()
                self.assertEqual(
                    page._qr_scroll.verticalScrollBarPolicy(),
                    Qt.ScrollBarPolicy.ScrollBarAlwaysOn,
                )
                self.assertTrue(
                    page._qr_scroll.verticalScrollBar().isEnabled())
                self.assertEqual(
                    eleven_first_cell.geometry(), ten_geometry)

                page._qr_input.setPlainText(
                    "\n".join(str(index) for index in range(1, 19)))
                page._generate()
                APP.processEvents()
                self.assertEqual(page._grid.rowCount(), 4)
                self.assertEqual(page._grid.count(), 20)
                first_cell = page._grid.itemAtPosition(0, 0).widget()
                second_cell = page._grid.itemAtPosition(1, 0).widget()
                self.assertEqual(first_cell.height(), fixed_row_height)
                self.assertEqual(second_cell.height(), fixed_row_height)
                self.assertGreater(
                    page._qr_scroll.verticalScrollBar().maximum(), 0)
                self.assertEqual(
                    page._qr_scroll.horizontalScrollBar().maximum(), 0)
            finally:
                close_window(window)

    def test_double_click_qr_opens_and_closes_enlarged_preview(self):
        with tempfile.TemporaryDirectory() as temp:
            window = MainWindow(temp)
            try:
                window._extra_tabs_timer.stop()
                window._build_extra_tabs()
                window.resize(1500, 1080)
                window.show()
                window._tab_widget.setCurrentWidget(window._library_stack)
                page = window._library_pages["qr"]
                window._on_library_item("qr")
                page._qr_input.setPlainText("001\n002")
                page._generate()
                APP.processEvents()

                cell = page._grid.itemAtPosition(0, 0).widget()
                QTest.mouseDClick(
                    cell, Qt.MouseButton.LeftButton,
                    pos=cell.rect().center())
                APP.processEvents()
                self.assertTrue(page._qr_preview_overlay.isVisible())
                self.assertEqual(page._qr_preview_content.text(), "001")
                self.assertEqual(
                    page._qr_preview_content.objectName(), "qrPreviewText")
                self.assertGreaterEqual(
                    page._qr_preview_content.font().pixelSize(), 16)
                self.assertTrue(
                    page._qr_preview_content.alignment()
                    & Qt.AlignmentFlag.AlignHCenter)
                self.assertFalse(any(
                    label.text() == "二维码放大预览"
                    for label in page.findChildren(QLabel)
                ))
                self.assertFalse(
                    page._qr_preview_image.pixmap().isNull())
                self.assertEqual(
                    page._btn_close_qr_preview.focusPolicy(),
                    Qt.FocusPolicy.NoFocus,
                )

                QTest.keyClick(window, Qt.Key.Key_Escape)
                APP.processEvents()
                self.assertFalse(page._qr_preview_overlay.isVisible())
                self.assertEqual(page._grid.itemAtPosition(0, 0).widget().findChild(
                    QLabel, "qrText").text(), "001")
            finally:
                close_window(window)

    def test_refactored_library_pages_keep_their_interactions(self):
        json_tool = JsonTool()
        json_tool._json_input.setPlainText('{"b":2,"a":1}')
        json_tool._format()
        self.assertIn('"a": 1', json_tool._json_output.toPlainText())
        self.assertEqual(json_tool._json_status.text(), "格式化成功")
        self.assertTrue(json_tool._json_output.isReadOnly())
        self.assertTrue(json_tool._btn_copy_output.isEnabled())
        QApplication.clipboard().clear()
        json_tool._btn_copy_output.click()
        self.assertEqual(
            QApplication.clipboard().text(),
            json_tool._json_output.toPlainText(),
        )
        self.assertEqual(json_tool._json_status.text(), "已复制结果")

        regex_tool = RegexTool()
        regex_tool._re_input.setText(r"item-(\d+)")
        regex_tool._text_input.setPlainText("item-1 item-2")
        self.assertEqual(regex_tool._regex_count.text(), "2 个匹配")
        self.assertTrue(regex_tool._result_output.isReadOnly())

        sort_tool = SortTool()
        sort_tool._sort_input.setPlainText("2\n10\n1")
        sort_tool._sort_mode.setCurrentText("数值")
        sort_tool._btn_desc.click()
        self.assertEqual(
            sort_tool._sort_output.toPlainText().splitlines(),
            ["10", "2", "1"],
        )
        self.assertTrue(sort_tool._btn_desc.isChecked())
        self.assertFalse(sort_tool._btn_asc.isChecked())

        encode_tool = EncodeTool()
        encode_tool._enc_input.setPlainText("Anhu")
        self.assertEqual(
            encode_tool._enc_results["Base64 编码"].text(),
            "QW5odQ==",
        )

        checksum_tool = ChecksumTool()
        checksum_tool._cs_mode.setCurrentText("文本")
        checksum_tool._cs_input.setPlainText("abc")
        self.assertEqual(
            checksum_tool._cs_results["MD5"].text(),
            "900150983CD24FB0D6963F7D28E17F72",
        )


class HexTests(unittest.TestCase):
    def test_strict_hex_parser(self):
        self.assertEqual(parse_hex_bytes("12 34"), b"\x12\x34")
        self.assertEqual(parse_hex_bytes("0x12,0x34"), b"\x12\x34")
        with self.assertRaises(ValueError):
            parse_hex_bytes("GG12")
        with self.assertRaises(ValueError):
            parse_hex_bytes("123")
        with self.assertRaises(ValueError):
            parse_hex_bytes("100x22")
        self.assertEqual(parse_hex_bytes("0x01 0x02"), b"\x01\x02")

    def test_chinese_amount_accepts_zero_placeholders(self):
        from decimal import Decimal
        self.assertEqual(chinese_to_amount("壹元零角伍分"), Decimal("1.05"))
        self.assertEqual(chinese_to_amount("零元零角伍分"), Decimal("0.05"))
        self.assertEqual(chinese_to_amount("壹元零角整"), Decimal("1"))
        self.assertEqual(chinese_to_amount("壹元零分"), Decimal("1"))
        self.assertEqual(chinese_to_amount("壹元伍角零分"), Decimal("1.5"))
        with self.assertRaises(ValueError):
            chinese_to_amount("壹元角伍分")

    def test_send_bar_rejects_invalid_hex(self):
        bar = SendBar()
        bar.chk_hex.setChecked(True)
        bar.text.setPlainText("GG12")
        self.assertIsNone(bar._build_data(silent=True))
        bar.text.setPlainText("01 02 03")
        self.assertEqual(
            bar._build_data(silent=True),
            b"\x01\x02\x03\x61\x61")

    def test_repeat_send_includes_checksum(self):
        bar = SendBar()
        bar.chk_hex.setChecked(True)
        bar.text.setPlainText("01 02 03")
        bar.cb_checksum.setCurrentText("ModbusCRC16")
        self.assertEqual(
            bar._build_data(silent=True),
            b"\x01\x02\x03\x61\x61")

    def test_send_controls_scroll_without_covering_rows(self):
        with tempfile.TemporaryDirectory() as temp:
            window = MainWindow(temp)
            try:
                window.resize(1100, 720)
                window.show()
                APP.processEvents()
                text_height = window.send_bar.text.height()
                text_y = window.send_bar.sp_start.mapTo(
                    window.send_bar,
                    window.send_bar.sp_start.rect().topLeft(),
                ).y()
                switches_y = window.send_bar.chk_hex.mapTo(
                    window.send_bar,
                    window.send_bar.chk_hex.rect().topLeft(),
                ).y()

                # 展开预设后中间通信区变窄，底部在校验值等控件之外
                # 应出现独立横向滚动条，不能压住两行控制控件。
                window._btn_toggle_preset.setChecked(True)
                APP.processEvents()

                bar = window.send_bar
                scroll = bar._controls_scroll
                scrollbar = scroll.horizontalScrollBar()
                controls_layout = bar._controls_content.layout()
                self.assertTrue(scrollbar.isVisible())
                self.assertGreater(scrollbar.maximum(), 0)
                self.assertEqual(scrollbar.height(), 8)
                self.assertGreaterEqual(
                    scroll.viewport().height(),
                    controls_layout.minimumSize().height(),
                )
                self.assertLessEqual(
                    controls_layout.itemAt(1).geometry().bottom() + 1,
                    scroll.viewport().height(),
                )
                self.assertEqual(bar.text.height(), text_height)
                self.assertEqual(
                    bar.sp_start.mapTo(
                        bar, bar.sp_start.rect().topLeft()).y(),
                    text_y,
                )
                self.assertEqual(
                    bar.chk_hex.mapTo(
                        bar, bar.chk_hex.rect().topLeft()).y(),
                    switches_y,
                )
            finally:
                close_window(window)


class CommunicationTests(unittest.TestCase):
    def test_serial_gap_wait_can_be_stopped_without_waiting_for_full_hold(self):
        worker = SerialReadWorker()
        worker._running = True
        fake = SimpleNamespace(in_waiting=0)
        result = []

        def wait_gap():
            result.append(worker._wait_serial_gap(fake, 10.0))

        thread = threading.Thread(target=wait_gap)
        started = time.perf_counter()
        thread.start()
        time.sleep(0.05)
        worker._stop_event.set()
        worker._running = False
        thread.join(0.5)
        elapsed = time.perf_counter() - started
        self.assertFalse(thread.is_alive())
        self.assertLess(elapsed, 0.5)
        self.assertEqual(result, [False])

    def test_serial_framing_scales_with_baud(self):
        slow = SimpleNamespace(
            baudrate=9600, bytesize=8, stopbits=1, parity="N")
        fast = SimpleNamespace(
            baudrate=921600, bytesize=8, stopbits=1, parity="N")
        slow_gap, slow_hold = SerialReadWorker._framing_times(slow)
        fast_gap, fast_hold = SerialReadWorker._framing_times(fast)
        self.assertGreater(slow_gap, 0.001)
        self.assertLess(fast_gap, slow_gap)
        self.assertGreater(slow_hold, 0.05)

    def test_tcp_server_bind_failure_resets_worker(self):
        blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        worker = TCPServerWorker()
        try:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                blocker.setsockopt(
                    socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            blocker.bind(("0.0.0.0", 0))
            blocker.listen(1)
            port = blocker.getsockname()[1]
            worker.configure(port)
            failures = []
            worker.start_failed.connect(failures.append)
            worker.start()
            self.assertTrue(worker.wait(3000))
            APP.processEvents()
            self.assertFalse(worker._running)
            self.assertEqual(len(failures), 1)
        finally:
            if worker.isRunning():
                worker.stop()
            blocker.close()

    def test_tcp_client_local_bind_failure_resets_worker(self):
        blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        worker = TCPClientWorker()
        try:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                blocker.setsockopt(
                    socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            blocker.bind(("0.0.0.0", 0))
            blocker.listen(1)
            port = blocker.getsockname()[1]
            worker.configure("127.0.0.1", 1, port)
            failures = []
            worker.connect_failed.connect(failures.append)
            worker.start()
            self.assertTrue(worker.wait(3000))
            APP.processEvents()
            self.assertFalse(worker._running)
            self.assertFalse(worker.is_connected)
            self.assertEqual(len(failures), 1)
        finally:
            if worker.isRunning():
                worker.stop()
            blocker.close()

    def test_tcp_client_send_failure_disconnects(self):
        sock = mock.Mock()
        sock.send.side_effect = OSError("send failed")
        worker = TCPClientWorker()
        worker._connected = True
        worker._sock = sock
        disconnected = []
        worker.disconnected.connect(lambda: disconnected.append(True))
        self.assertFalse(worker.send(b"x"))
        self.assertFalse(worker.is_connected)
        self.assertEqual(disconnected, [True])

    def test_tcp_server_disconnect_uses_stored_address(self):
        client = mock.Mock()
        client.getpeername.side_effect = OSError("peer gone")
        worker = TCPServerWorker()
        worker._clients = [client]
        worker._client_addrs[id(client)] = ("192.0.2.1", 12345)
        events = []
        worker.client_disconnected.connect(
            lambda host, port: events.append((host, port)))
        worker._remove_client(client)
        self.assertEqual(events, [("192.0.2.1", 12345)])

    def test_tcp_server_stop_releases_listening_port(self):
        probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        probe.bind(("0.0.0.0", 0))
        port = probe.getsockname()[1]
        probe.close()
        worker = TCPServerWorker()
        worker.configure(port)
        started = []
        worker.started.connect(started.append)
        try:
            worker.start()
            deadline = time.monotonic() + 3
            while not started and time.monotonic() < deadline:
                APP.processEvents()
                time.sleep(0.01)
            self.assertTrue(started)
            self.assertTrue(worker.stop())
            self.assertFalse(worker.isRunning())
            replacement = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                    replacement.setsockopt(
                        socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                replacement.bind(("0.0.0.0", port))
                replacement.listen(1)
            finally:
                replacement.close()
        finally:
            if worker.isRunning():
                worker.stop()

    def test_failed_send_is_not_recorded_as_tx(self):
        sock = mock.Mock()
        sock.send.side_effect = OSError("send failed")
        sock.getsockname.return_value = ("127.0.0.1", 1234)
        with tempfile.TemporaryDirectory() as temp:
            window = MainWindow(temp)
            try:
                window._tcp_client._connected = True
                window._tcp_client._sock = sock
                window._active_worker = window._tcp_client
                window._on_send_data(b"XYZ")
                APP.processEvents()
                self.assertEqual(window.log_panel._tx_total, 0)
                self.assertEqual(window.send_bar._tx_total, 0)
                self.assertIsNone(window._active_worker)
            finally:
                window._active_worker = None
                close_window(window)

    def test_serial_error_resets_main_window_state(self):
        fake_serial = type("FakeSerial", (), {
            "is_open": True,
            "read": lambda self, n: (_ for _ in ()).throw(
                serial.SerialException("device unplugged")),
            "close": lambda self: None,
        })()
        with tempfile.TemporaryDirectory() as temp:
            window = MainWindow(temp)
            try:
                window._serial_worker._serial = fake_serial
                window._active_worker = window._serial_worker
                window.sidebar.set_connected(True)
                window._serial_worker.start()
                self.assertTrue(window._serial_worker.wait(2000))
                APP.processEvents()
                self.assertFalse(window.sidebar.is_connected)
                self.assertIsNone(window._active_worker)
                self.assertEqual(window._lbl_status_text.text(), "串口已断开")
            finally:
                window._active_worker = None
                close_window(window)

    def test_serial_connection_has_finite_write_timeout(self):
        fake_serial = mock.Mock()
        fake_serial.dtr = False
        fake_serial.rts = False
        with tempfile.TemporaryDirectory() as temp:
            window = MainWindow(temp)
            try:
                window.sidebar.cb_port.addItem("COM4")
                window.sidebar.cb_port.setCurrentText("COM4")
                with mock.patch(
                        "anhutoolbox.app.main_window.serial.Serial",
                        return_value=fake_serial) as serial_class, \
                        mock.patch.object(
                            window._serial_worker, "start"), \
                        mock.patch.object(
                            window._serial_worker, "set_serial"):
                    window._connect_serial()
                kwargs = serial_class.call_args.kwargs
                self.assertEqual(kwargs["timeout"], 0.1)
                self.assertEqual(kwargs["write_timeout"], 0.5)
            finally:
                window._active_worker = None
                close_window(window)


class StreamWorkspaceTests(unittest.TestCase):
    def test_serial_tcp_server_and_client_keep_independent_content(self):
        with tempfile.TemporaryDirectory() as temp:
            window = MainWindow(temp)
            try:
                # 窗口布局/当前窗口两行加入参数区后，720 高度会触发参数区滚动；
                # 用 820 高度验证正常窗口下不需要滚动。
                window.resize(1360, 820)
                window.show()
                APP.processEvents()
                self.assertEqual(
                    window.sidebar._settings_scroll.verticalScrollBar().maximum(),
                    0)
                pages = window._stream_pages
                pages["serial"].send_bar.text.setPlainText("serial draft")
                pages["tcpserver"].send_bar.text.setPlainText("server draft")
                pages["tcpclient"].send_bar.text.setPlainText("client draft")
                pages["serial"].log_panel.append_data("rx", b"SERIAL")
                pages["tcpserver"].log_panel.append_data("rx", b"SERVER")
                pages["tcpclient"].log_panel.append_data("rx", b"CLIENT")

                window.sidebar._mode_group.button(0).click()
                APP.processEvents()
                self.assertEqual(window.send_bar.text.toPlainText(),
                                 "serial draft")
                self.assertEqual(window.log_panel._rx_total, 6)

                window.sidebar._mode_group.button(1).click()
                APP.processEvents()
                self.assertEqual(window.send_bar.text.toPlainText(),
                                 "server draft")
                self.assertEqual(window.log_panel._rx_total, 6)

                window.sidebar._mode_group.button(2).click()
                APP.processEvents()
                self.assertEqual(window.send_bar.text.toPlainText(),
                                 "client draft")
                self.assertEqual(window.log_panel._rx_total, 6)
                self.assertEqual(
                    pages["serial"].send_bar.text.toPlainText(),
                    "serial draft")

                snapshot = window._snapshot_ui()
                self.assertEqual(
                    snapshot["streams"]["serial"]["send"]["draft"],
                    "serial draft")
                self.assertEqual(
                    snapshot["streams"]["tcpserver"]["send"]["draft"],
                    "server draft")
                self.assertEqual(
                    snapshot["streams"]["tcpclient"]["send"]["draft"],
                    "client draft")

                window._apply_profile({
                    "mode": "serial",
                    "streams": {
                        "serial": {"send": {"draft": "new serial"}},
                        "tcpserver": {"send": {"draft": "new server"}},
                        "tcpclient": {"send": {"draft": "new client"}},
                    },
                })
                self.assertEqual(
                    pages["serial"].send_bar.text.toPlainText(), "new serial")
                self.assertEqual(
                    pages["tcpserver"].send_bar.text.toPlainText(), "new server")
                self.assertEqual(
                    pages["tcpclient"].send_bar.text.toPlainText(), "new client")
            finally:
                close_window(window)


class OptionalToolboxTests(unittest.TestCase):
    @staticmethod
    def _prepare_tools(temp, state=None):
        tools_dir = Path(temp) / "tools"
        tools_dir.mkdir()
        (tools_dir / "tools.json").write_text(
            json.dumps({
                "version": 1,
                "categories": ["测试工具"],
                "tools": [],
            }, ensure_ascii=False),
            encoding="utf-8",
        )
        if state is not None:
            (tools_dir / "toolbox.install-state").write_text(
                state, encoding="ascii")
        return tools_dir

    def test_install_state_prefers_explicit_installer_choice(self):
        with tempfile.TemporaryDirectory() as temp:
            tools_dir = self._prepare_tools(temp)
            self.assertIsNone(toolbox.install_state(str(tools_dir)))
            self.assertTrue(toolbox.is_toolbox_available(str(tools_dir)))

            state_file = tools_dir / "toolbox.install-state"
            state_file.write_text("1\n", encoding="ascii")
            self.assertTrue(toolbox.install_state(str(tools_dir)))

            state_file.write_text("0\n", encoding="ascii")
            self.assertFalse(toolbox.install_state(str(tools_dir)))
            # 即使升级后残留了 tools.json，也必须遵从安装器的“未安装”记录。
            self.assertFalse(toolbox.is_toolbox_available(str(tools_dir)))

    def test_ensure_tools_does_not_restore_uninstalled_toolbox(self):
        with tempfile.TemporaryDirectory() as temp:
            base_dir = Path(temp) / "app"
            resource_dir = Path(temp) / "bundle"
            tools_dir = base_dir / "tools"
            bundled_tools = resource_dir / "tools"
            tools_dir.mkdir(parents=True)
            bundled_tools.mkdir(parents=True)
            (tools_dir / "toolbox.install-state").write_text(
                "0", encoding="ascii")
            (bundled_tools / "tools.json").write_text(
                '{"version": 2, "tools": []}', encoding="utf-8")

            toolbox.ensure_tools(str(base_dir), str(resource_dir))

            self.assertFalse((tools_dir / "tools.json").exists())

    def test_uninstalled_toolbox_tab_is_hidden_and_hardware_cleanup_runs(self):
        with tempfile.TemporaryDirectory() as temp:
            self._prepare_tools(temp, "0")
            window = MainWindow(temp)
            try:
                window._extra_tabs_timer.stop()
                window._build_extra_tabs()
                tab_texts = [
                    window._tab_widget.tabText(index)
                    for index in range(window._tab_widget.count())
                ]
                self.assertEqual(
                    tab_texts,
                    ["通信调试", "远程运维", "工具库", "自定义库", "安小护"])
                self.assertIsNone(window._toolbox_stack)
                self.assertEqual(window._toolbox_pages, {})
                self.assertEqual(window._toolbox_categories, [])
                self.assertNotIn("工具箱", window.sidebar._toolbox_buttons)

                sidebar = window.sidebar
                hardware = sidebar._library_standalone_buttons["hardware"]
                first_group = next(
                    iter(sidebar._library_group_labels.values()))
                layout = sidebar._library_list_lo
                self.assertEqual(hardware.text(), "硬件信息")
                self.assertLess(
                    layout.indexOf(hardware),
                    layout.indexOf(first_group),
                )
                self.assertIs(
                    window._library_stack.currentWidget(),
                    window._library_pages["hardware"],
                )

                with mock.patch.object(
                        window._library_pages["hardware"],
                        "cleanup") as cleanup:
                    window.close()
                cleanup.assert_called_once_with()
                APP.processEvents()
            finally:
                window.deleteLater()
                APP.processEvents()

    def test_installed_toolbox_tab_is_available(self):
        with tempfile.TemporaryDirectory() as temp:
            self._prepare_tools(temp, "1")
            window = MainWindow(temp)
            try:
                window._extra_tabs_timer.stop()
                window._build_extra_tabs()
                tab_texts = [
                    window._tab_widget.tabText(index)
                    for index in range(window._tab_widget.count())
                ]
                self.assertEqual(
                    tab_texts,
                    ["通信调试", "远程运维", "工具库", "工具箱",
                     "自定义库", "安小护"],
                )
                self.assertIsNotNone(window._toolbox_stack)
                self.assertEqual(
                    window._toolbox_categories, ["测试工具"])
                self.assertIn(
                    "测试工具", window.sidebar._toolbox_buttons)
            finally:
                close_window(window)

    def test_remote_host_navigation_is_moved_into_the_sidebar(self):
        with tempfile.TemporaryDirectory() as temp:
            self._prepare_tools(temp)
            window = MainWindow(temp)
            try:
                window._extra_tabs_timer.stop()
                window._build_extra_tabs()
                remote_page = window._remote_page
                splitter = remote_page.findChild(QSplitter, "remoteSplitter")

                self.assertIsNotNone(splitter)
                self.assertIs(remote_page.host_panel.parentWidget(), window.sidebar)
                self.assertIs(window.sidebar._remote_nav, remote_page.host_panel)
                self.assertEqual(splitter.count(), 1)
                self.assertTrue(remote_page.host_panel.isHidden())

                window._tab_widget.setCurrentWidget(remote_page)
                APP.processEvents()

                self.assertFalse(remote_page.host_panel.isHidden())
                self.assertTrue(window.sidebar._controls_widget.isHidden())

                window._tab_widget.setCurrentWidget(window._comm_stack)
                APP.processEvents()

                self.assertTrue(remote_page.host_panel.isHidden())
                self.assertFalse(window.sidebar._controls_widget.isHidden())
            finally:
                close_window(window)

    def test_main_window_defers_close_while_remote_workers_are_stopping(self):
        with tempfile.TemporaryDirectory() as temp:
            self._prepare_tools(temp)
            window = MainWindow(temp)

            class _PendingRemotePage:
                def __init__(self):
                    self.enabled = True

                def setEnabled(self, enabled):
                    self.enabled = bool(enabled)

                def cleanup(self):
                    return False

            pending_page = _PendingRemotePage()
            window._remote_page = pending_page
            event = mock.Mock()
            try:
                self.assertTrue(window._remote_shutdown_pending(event))
                event.ignore.assert_called_once_with()
                self.assertFalse(pending_page.enabled)
                timer = window._remote_close_retry_timer
                self.assertTrue(timer.isActive())
                timer.stop()
            finally:
                del window._remote_page
                close_window(window)

    def test_build_scripts_keep_toolbox_optional(self):
        installer = (ROOT / "installer.iss").read_text(
            encoding="utf-8")
        spec = (ROOT / "AnhuToolbox.spec").read_text(encoding="utf-8")
        self.assertIn(
            'Name: "installtoolbox"; '
            'Description: "安装安护工具箱"',
            installer,
        )
        self.assertGreaterEqual(
            installer.count("Tasks: installtoolbox"), 2)
        self.assertIn("UsePreviousTasks=yes", installer)
        task_line = next(
            line for line in installer.splitlines()
            if line.startswith('Name: "installtoolbox"'))
        self.assertNotIn("checkedonce", task_line)
        self.assertIn("RemoveOfficialToolboxFiles", installer)
        self.assertIn("{app}\\lib\\tools", installer)
        self.assertIn("toolbox.install-state", installer)
        self.assertIn("tools.user.json", installer)
        self.assertIn("_verify_external_tools()", spec)
        self.assertNotIn("(TOOLS_ROOT, 'tools')", spec)

    def test_remote_runtime_dependencies_are_pinned_and_bundled(self):
        requirements = (ROOT / "requirements.txt").read_text(
            encoding="utf-8")
        spec = (ROOT / "AnhuToolbox.spec").read_text(encoding="utf-8")
        self.assertIn("asyncssh==2.24.2", requirements)
        self.assertIn("pyte==0.8.2", requirements)
        self.assertIn("'asyncssh'", spec)
        self.assertIn("'pyte'", spec)

    def test_installer_keeps_npcap_optional(self):
        installer = (ROOT / "installer.iss").read_text(
            encoding="utf-8")
        self.assertIn(
            "CreateCustomPage(\n"
            "    wpSelectTasks,\n"
            "    '可选运行组件',",
            installer,
        )
        self.assertIn(
            "'安装抓包工具 Npcap'",
            installer,
        )
        self.assertIn(
            "Caption := '安装抓包工具 Npcap';\n"
            "    Checked := True;",
            installer,
        )
        self.assertNotIn("抓包分析需要", installer)
        self.assertIn(
            "NpcapDependencyCheckBox := TNewCheckBox.Create(", installer)
        self.assertIn("NpcapDependencyCheckBox.Checked", installer)
        self.assertNotIn("OptionalDependenciesList", installer)
        self.assertIn("function NpcapInstallSelected(): Boolean;", installer)
        self.assertIn("if not NpcapInstallSelected() then", installer)
        self.assertIn(
            "function InstallNpcapIfNeeded(): Boolean;", installer)
        self.assertIn("Result := IsNpcapInstalled();", installer)
        self.assertIn("NpcapReady := InstallNpcapIfNeeded();", installer)
        self.assertIn(
            "if NpcapInstallSelected() and NpcapReady then", installer)
        self.assertIn("已取消 Npcap 安装", installer)
        self.assertIn("'Software\\AnhuToolbox\\InstallOptions'", installer)
        self.assertNotIn(
            "NpcapDependencyCheckBox.Checked := "
            "PreviousSelection <> 0",
            installer,
        )
        self.assertNotIn('Name: "installnpcap"', installer)
        self.assertNotIn("是否现在安装 Npcap", installer)

    def test_mqtt_broker_runtime_is_optional(self):
        installer = (ROOT / "installer.iss").read_text(
            encoding="utf-8")
        spec = (ROOT / "AnhuToolbox.spec").read_text(
            encoding="utf-8")
        self.assertIn("Caption := '安装 MQTT 服务端'", installer)
        self.assertIn(
            "Caption := '安装 MQTT 服务端';\n"
            "    Checked := True;",
            installer,
        )
        self.assertIn("function MqttBrokerSelected(): Boolean;", installer)
        self.assertIn(
            'Source: "mqtt\\broker\\*"; '
            'DestDir: "{app}\\lib\\mqtt\\broker"',
            installer,
        )
        self.assertIn(
            'Source: "mqtt\\broker.zip"; '
            'DestDir: "{app}\\lib\\mqtt"',
            installer,
        )
        self.assertIn("Check: MqttBrokerSelected", installer)
        self.assertIn("InstallMqttBroker", installer)
        self.assertNotIn(
            "MqttDependencyCheckBox.Checked := "
            "PreviousSelection <> 0",
            installer,
        )
        self.assertIn(
            "{app}\\lib\\mqtt\\broker", installer)
        self.assertIn("_verify_mqtt_runtime()", spec)


class PersistenceTests(unittest.TestCase):
    def test_preset_visibility_is_saved_from_toggle_intent(self):
        with tempfile.TemporaryDirectory() as temp:
            window = MainWindow(temp)
            try:
                window._extra_tabs_timer.stop()
                window._build_extra_tabs()
                window.show()
                APP.processEvents()
                window._btn_toggle_preset.setChecked(True)
                window._tab_widget.setCurrentWidget(window._library_stack)
                APP.processEvents()
                window.close()
                saved = json.loads(
                    (Path(temp) / "data" / "settings.json").read_text(
                        encoding="utf-8"))
                self.assertTrue(saved["preset_visible"])
            finally:
                window.deleteLater()
                APP.processEvents()

    def test_project_create_reports_write_failure(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = ProjectManager(temp)
            with mock.patch.object(
                    manager, "save", return_value=False):
                self.assertIsNone(
                    manager.create("无法保存", {"format": 1}))

    def test_project_rename_write_failure_preserves_original(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = ProjectManager(temp)
            self.assertEqual(
                manager.create("原项目", {"value": 42}),
                "原项目",
            )
            old_path = manager.path_of("原项目")

            def fail_after_partial_write(data, stream, *args, **kwargs):
                stream.write("{")
                raise OSError("disk full")

            with mock.patch(
                    "anhutoolbox.app.projects.json.dump",
                    side_effect=fail_after_partial_write):
                renamed = manager.rename("原项目", "新项目")

            self.assertEqual(renamed, "原项目")
            self.assertEqual(manager.path_of("原项目"), old_path)
            self.assertEqual(manager.load("原项目")["value"], 42)
            self.assertFalse(manager.exists("新项目"))

    def test_project_rename_failure_is_reported_in_window(self):
        with tempfile.TemporaryDirectory() as temp:
            window = MainWindow(temp)
            try:
                old = window._current_project
                self.assertTrue(old)
                with mock.patch(
                        "anhutoolbox.app.main_window.get_text",
                        return_value=("新项目", True)), \
                        mock.patch.object(
                            window._pm,
                            "rename",
                            return_value=old,
                        ), mock.patch(
                            "anhutoolbox.app.main_window.show_error"
                        ) as show_error:
                    window._project_rename()
                self.assertEqual(window._current_project, old)
                show_error.assert_called_once()
            finally:
                close_window(window)

    def test_autosave_retries_after_write_failure(self):
        with tempfile.TemporaryDirectory() as temp:
            window = MainWindow(temp)
            try:
                window.sidebar.cb_baud.setCurrentText("57600")
                with mock.patch.object(
                        window._pm, "save", return_value=False) as save:
                    window._autosave_project()
                    first_retry = window._last_snapshot
                    window._autosave_project()
                self.assertEqual(save.call_count, 2)
                self.assertNotEqual(
                    first_retry, window._snapshot_ui())
            finally:
                close_window(window)

    def test_sensitive_export_detection(self):
        self.assertTrue(contains_sensitive_values(
            {"mqtt": {"password": "secret"}}))
        self.assertTrue(contains_sensitive_values({
            "variables": [{"name": "token", "value": "abc"}],
        }))
        self.assertFalse(contains_sensitive_values({
            "mqtt": {"password": ""},
            "variables": [{"name": "host", "value": "example.test"}],
        }))

    def test_project_export_stops_when_secret_warning_is_cancelled(self):
        with tempfile.TemporaryDirectory() as temp:
            window = MainWindow(temp)
            try:
                window.sidebar.le_mqtt_password.setText("secret")
                window._save_current_project()
                with mock.patch(
                        "anhutoolbox.app.main_window.ask_yes_no",
                        return_value=False) as confirm, \
                        mock.patch(
                            "anhutoolbox.app.main_window.QFileDialog."
                            "getSaveFileName") as save_dialog:
                    window._project_export()
                confirm.assert_called_once()
                save_dialog.assert_not_called()
            finally:
                close_window(window)

    def test_project_export_supports_relative_destination(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = ProjectManager(temp)
            manager.create("相对路径", {"name": "相对路径"})
            previous = os.getcwd()
            try:
                os.chdir(temp)
                self.assertTrue(
                    manager.export_to("相对路径", "relative.json"))
                self.assertTrue(
                    (Path(temp) / "relative.json").is_file())
            finally:
                os.chdir(previous)

    def test_welcome_text_lines_share_the_same_indent(self):
        with tempfile.TemporaryDirectory() as temp:
            window = MainWindow(temp)
            try:
                window._show_welcome()
                text_lines = window.log_panel.text.toPlainText().splitlines()
                welcome_lines = [
                    line for line in text_lines
                    if any(keyword in line for keyword in (
                        "欢迎使用", "作者：", "版本号："))
                ]
                self.assertEqual(len(welcome_lines), 3)
                self.assertTrue(all(
                    line.startswith("     ")
                    and not line.startswith("      ")
                    for line in welcome_lines
                ))
            finally:
                close_window(window)

    def test_global_resource_bar_stays_visible_on_all_tabs(self):
        with tempfile.TemporaryDirectory() as temp:
            window = MainWindow(temp)
            try:
                window.resize(1100, 720)
                window.show()
                APP.processEvents()
                window._build_extra_tabs()
                with mock.patch.object(
                        window._process_metrics,
                        "sample",
                        return_value=ProcessUsage(
                            512 * 1024 * 1024, 12.34)):
                    window._update_resource_usage()
                self.assertEqual(
                    window._lbl_resource_usage.text(),
                    "内存 512.0 MB  |  CPU 12.3%",
                )
                self.assertTrue(window._info_bar.isVisible())
                self.assertTrue(
                    window._lbl_resource_usage.isVisible())
                self.assertTrue(window._lbl_conn_type.isVisible())

                window._tab_widget.setCurrentWidget(
                    window._library_stack)
                APP.processEvents()
                self.assertTrue(window._info_bar.isVisible())
                self.assertTrue(
                    window._lbl_resource_usage.isVisible())
                self.assertFalse(window._lbl_conn_type.isVisible())
            finally:
                close_window(window)

    def test_qt_svg_icons_load_after_application_creation(self):
        script = """
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication
import anhutoolbox

app = QApplication([])
icon = QIcon("anhutoolbox/assets/http_add.svg")
raise SystemExit(0 if not icon.isNull() else 1)
"""
        environment = dict(os.environ)
        environment["QT_QPA_PLATFORM"] = "offscreen"
        result = subprocess.run(
            [sys.executable, "-c", script],
            cwd=ROOT,
            env=environment,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_project_menu_button_uses_centered_svg_icon(self):
        sidebar = Sidebar()
        try:
            button = sidebar._btn_project_menu
            self.assertEqual(button.text(), "")
            self.assertFalse(button.icon().isNull())
            self.assertEqual(button.iconSize(), QSize(16, 16))
            self.assertEqual(button.size(), QSize(26, 24))
            stylesheet = button.styleSheet().replace(" ", "")
            self.assertIn("padding:0;", stylesheet)
            self.assertNotIn("font-size", stylesheet)
            triggered = []
            sidebar.project_menu_requested.connect(
                lambda: triggered.append(True))
            button.click()
            self.assertEqual(triggered, [True])
        finally:
            sidebar.deleteLater()
            APP.processEvents()
        spec = (ROOT / "AnhuToolbox.spec").read_text(encoding="utf-8")
        self.assertIn("anhutoolbox/assets/settings.svg", spec)

    def test_exit_confirmation_lists_running_modules(self):
        with tempfile.TemporaryDirectory() as temp:
            window = MainWindow(temp)
            try:
                with mock.patch.object(
                        window._tcp_server,
                        "isRunning",
                        return_value=True,
                ), mock.patch.object(
                    type(window._mqtt_broker),
                    "has_active_process",
                    new_callable=mock.PropertyMock,
                    return_value=True,
                ), mock.patch(
                    "anhutoolbox.app.main_window.ask_yes_no",
                    return_value=False,
                ) as ask:
                    self.assertEqual(
                        window._running_modules(),
                        ["TCP 服务端 · 窗口1", "MQTT 服务端"],
                    )
                    self.assertFalse(window._confirm_exit())
                message = ask.call_args.args[2]
                self.assertIn("TCP 服务端", message)
                self.assertIn("MQTT 服务端", message)
                self.assertIn("退出程序将停止", message)
            finally:
                close_window(window)

    def test_profile_fields_are_tolerant(self):
        self.assertEqual(_profile_int("bad", 30, 0, 3600), 30)
        self.assertEqual(_profile_int("99999", 30, 0, 3600), 3600)
        self.assertFalse(_profile_bool("false", True))
        self.assertTrue(_profile_bool("true", False))

    def test_main_window_loads_malformed_profile(self):
        with tempfile.TemporaryDirectory() as temp:
            window = MainWindow(temp)
            try:
                window._applying = True
                window._apply_profile({
                    "mode": ["bad"],
                    "tcpserver": {"port": "bad", "client_timeout": "bad"},
                    "tcpclient": {"host": None, "port": "bad", "local_port": "bad"},
                    "send": {"interval": "bad", "start_byte": "bad", "hex_send": "false"},
                    "log": {"timeout": "bad"},
                    "presets": "bad",
                })
                self.assertEqual(window.sidebar.current_mode, "serial")
                self.assertEqual(window.sidebar.sp_server_port.value(), 8888)
                self.assertEqual(window.sidebar.sp_client_timeout.value(), 30)
                self.assertEqual(window.send_bar.sp_interval.value(), 1000)
                self.assertFalse(window.send_bar.chk_hex.isChecked())
                self.assertEqual(window.log_panel.sp_timeout.value(), 0)
            finally:
                window._applying = False
                close_window(window)

    def test_sanitized_project_names_do_not_overwrite(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = ProjectManager(temp)
            manager.create("a/b", {"value": 1})
            manager.create("a?b", {"value": 2})
            self.assertEqual(manager.load("a/b")["value"], 1)
            self.assertEqual(manager.load("a?b")["value"], 2)
            self.assertEqual(len(manager.names()), 2)

    def test_read_only_install_uses_local_appdata(self):
        with tempfile.TemporaryDirectory() as temp:
            app_dir = os.path.join(temp, "app")
            old_data = os.path.join(app_dir, "data")
            os.makedirs(os.path.join(old_data, "projects"))
            Path(old_data, "settings.json").write_text("{}", encoding="utf-8")
            Path(old_data, "projects", "old.json").write_text(
                '{"name": "old"}', encoding="utf-8")
            local = os.path.join(temp, "local")
            preferred = os.path.normcase(os.path.abspath(old_data))

            def writable(path):
                return os.path.normcase(os.path.abspath(path)) != preferred

            with mock.patch.dict(os.environ, {"LOCALAPPDATA": local}), \
                    mock.patch(
                        "anhutoolbox.core.app_paths._is_writable_dir",
                        side_effect=writable):
                root = choose_data_root(app_dir)
            self.assertEqual(
                root, os.path.join(local, "AnhuToolbox"))
            self.assertTrue(Path(
                root, "data", "settings.json").is_file())
            self.assertTrue(Path(
                root, "data", "projects", "old.json").is_file())

    def test_default_agent_workspace_is_created_under_data(self):
        with tempfile.TemporaryDirectory() as temp:
            workspace = ensure_default_agent_workspace(temp)
            self.assertEqual(
                os.path.normcase(workspace),
                os.path.normcase(os.path.join(temp, "workspace")),
            )
            self.assertTrue(Path(workspace).is_dir())
            Path(workspace, "probe.txt").write_text(
                "writable", encoding="utf-8")
            self.assertEqual(
                Path(workspace, "probe.txt").read_text(encoding="utf-8"),
                "writable",
            )

    def test_malformed_global_settings_fall_back_to_defaults(self):
        with tempfile.TemporaryDirectory() as temp:
            data_dir = Path(temp, "data")
            data_dir.mkdir()
            Path(data_dir, "settings.json").write_text(
                '{"preset_visible": true, "preset_splitter": {"x": 1},'
                ' "serial": "broken"}',
                encoding="utf-8")
            window = MainWindow(temp)
            try:
                self.assertTrue(window.preset_panel.isVisible()
                                or window._btn_toggle_preset.isChecked())
                self.assertEqual(len(window._preset_splitter.sizes()), 2)
                self.assertEqual(window.sidebar.cb_baud.currentText(), "115200")
            finally:
                close_window(window)

    def test_preset_import_is_transactional_and_export_strips_runtime(self):
        panel = PresetPanel()
        with tempfile.TemporaryDirectory() as temp:
            bad_path = os.path.join(temp, "bad.json")
            Path(bad_path).write_text(
                '[{"name": "ok", "data": "31"}, "bad"]',
                encoding="utf-8")
            errors = []
            with mock.patch(
                    "anhutoolbox.ui.panels.QFileDialog.getOpenFileName",
                    return_value=(bad_path, "")), \
                    mock.patch(
                        "anhutoolbox.ui.panels.show_error",
                        side_effect=lambda *args: errors.append(args[-1])):
                panel._import()
            self.assertTrue(errors)
            self.assertEqual(panel._presets, [])

            good_path = os.path.join(temp, "good.json")
            Path(good_path).write_text(
                '[{"name": "loop", "data": "31", "enabled": true}]',
                encoding="utf-8")
            with mock.patch(
                    "anhutoolbox.ui.panels.QFileDialog.getOpenFileName",
                    return_value=(good_path, "")), \
                    mock.patch("anhutoolbox.ui.panels.show_success"):
                panel._import()
            self.assertFalse(panel._presets[0]["enabled"])

            out_path = os.path.join(temp, "out.json")
            panel._presets[0]["enabled"] = True
            with mock.patch(
                    "anhutoolbox.ui.panels.QFileDialog.getSaveFileName",
                    return_value=(out_path, "")), \
                    mock.patch("anhutoolbox.ui.panels.show_success"):
                panel._export()
            exported = __import__("json").loads(
                Path(out_path).read_text(encoding="utf-8"))
            self.assertNotIn("enabled", exported[0])
            panel.stop_timer()

    def test_paused_log_clear_discards_pending_data(self):
        panel = LogPanel()
        panel.chk_pause.setChecked(True)
        panel.append_data("rx", b"ABC")
        panel.clear()
        panel.chk_pause.setChecked(False)
        APP.processEvents()
        self.assertEqual(panel._rx_total, 0)
        self.assertEqual(panel.text.toPlainText(), "")

    def test_log_toolbar_uses_horizontal_scroll_without_shrinking_log(self):
        panel = LogPanel()
        panel.resize(900, 500)
        panel.show()
        APP.processEvents()
        wide_text_height = panel.text.height()
        wide_scroll_height = panel._toolbar_scroll.height()
        wide_timeout_y = panel.sp_timeout.mapTo(
            panel, panel.sp_timeout.rect().topLeft()).y()
        wide_clear_y = panel.btn_clear.mapTo(
            panel, panel.btn_clear.rect().topLeft()).y()
        panel.resize(320, 500)
        APP.processEvents()
        self.assertGreater(
            panel._toolbar_scroll.horizontalScrollBar().maximum(), 0)
        self.assertTrue(
            panel._toolbar_scroll.horizontalScrollBar().isVisible())
        self.assertEqual(panel.text.height(), wide_text_height)
        self.assertEqual(panel._toolbar_scroll.height(), wide_scroll_height)
        self.assertEqual(
            panel.sp_timeout.mapTo(
                panel, panel.sp_timeout.rect().topLeft()).y(),
            wide_timeout_y,
        )
        self.assertEqual(
            panel.btn_clear.mapTo(
                panel, panel.btn_clear.rect().topLeft()).y(),
            wide_clear_y,
        )
        toolbar_viewport = panel._toolbar_scroll.viewport()
        self.assertLessEqual(
            panel.sp_timeout.geometry().bottom() + 1,
            toolbar_viewport.height(),
        )
        self.assertLessEqual(
            panel.btn_clear.geometry().bottom() + 1,
            toolbar_viewport.height(),
        )
        panel.close()
        panel.deleteLater()

    def test_log_file_error_disables_saving(self):
        panel = LogPanel()
        bad_writer = mock.Mock()
        bad_writer.write_text.return_value = False
        panel._save_writer = bad_writer
        panel.chk_save_file.blockSignals(True)
        panel.chk_save_file.setChecked(True)
        panel.chk_save_file.blockSignals(False)
        errors = []
        panel.file_error.connect(errors.append)
        panel.append_data("rx", b"ABC")
        self.assertTrue(errors)
        self.assertFalse(panel.chk_save_file.isChecked())
        bad_writer.close.assert_called()

    def test_stream_save_keeps_writing_while_page_is_paused(self):
        with tempfile.TemporaryDirectory() as temp:
            path = os.path.join(temp, "serial.log")
            panel = LogPanel()
            try:
                panel.set_log_directory(temp, "serial")
                default_paths = []

                def choose_path(parent, title, default, filters):
                    default_paths.append(default)
                    return path, ""

                with mock.patch(
                        "anhutoolbox.ui.panels.QFileDialog.getSaveFileName",
                        side_effect=choose_path):
                    panel.chk_save_file.setChecked(True)
                self.assertEqual(
                    Path(default_paths[0]).parent, Path(temp))
                self.assertTrue(
                    Path(default_paths[0]).name.startswith("serial_"))
                panel.chk_pause.setChecked(True)
                panel.append_data("rx", b"ABC")
                self.assertTrue(panel._save_writer.flush())
                saved = Path(path).read_text(encoding="utf-8")
                self.assertIn("41 42 43", saved)
                self.assertTrue(saved.endswith("\n"))
                self.assertEqual(panel.text.toPlainText(), "")
            finally:
                panel.cleanup()

    def test_stream_page_keeps_all_rows_when_save_is_off(self):
        panel = LogPanel()
        for index in range(40):
            panel.append_data("rx", str(index).encode("ascii"))
        panel._flush_display()
        self.assertEqual(panel.text.maximumBlockCount(), 0)
        self.assertEqual(panel._display_records, 40)
        self.assertIn("0", panel.text.toPlainText())
        self.assertIn("39", panel.text.toPlainText())
        self.assertLess(
            panel.chk_pause.x(), panel.chk_save_file.x())
        self.assertIn("未开启保存不清屏", panel.lbl_save_rule.text())
        self.assertIn("300MB清屏", panel.lbl_save_rule.text())
        self.assertNotIn("\n", panel.lbl_save_rule.text())
        panel.cleanup()

    def test_stream_save_clears_page_after_writer_flushes(self):
        with tempfile.TemporaryDirectory() as temp:
            path = os.path.join(temp, "serial.log")
            panel = LogPanel()
            try:
                panel.set_log_directory(temp, "serial")
                with mock.patch(
                        "anhutoolbox.ui.panels.AUTO_CLEAR_RECORDS", 2), \
                        mock.patch(
                            "anhutoolbox.ui.panels.AUTO_CLEAR_BYTES",
                            1024 * 1024), \
                        mock.patch(
                            "anhutoolbox.ui.panels.QFileDialog."
                            "getSaveFileName",
                            return_value=(path, "")):
                    panel.chk_save_file.setChecked(True)
                    for char in (b"A", b"B", b"C"):
                        panel.append_data("rx", char)
                        panel._flush_display()
                    self.assertTrue(
                        panel.text.toPlainText().strip().endswith("43"))
                    self.assertEqual(panel._display_records, 1)
                    self.assertTrue(panel.chk_save_file.isChecked())
                    self.assertTrue(panel._save_writer.flush())
                lines = Path(path).read_text(
                    encoding="utf-8").splitlines()
                self.assertEqual(len(lines), 3)
                self.assertTrue(all("41" in line or "42" in line
                                    or "43" in line for line in lines))
            finally:
                panel.cleanup()

    def test_main_window_creates_empty_log_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            window = MainWindow(temp)
            try:
                log_dir = Path(temp, "log")
                self.assertTrue(log_dir.is_dir())
                self.assertEqual(list(log_dir.iterdir()), [])
                self.assertEqual(
                    window._stream_pages["serial"]
                    .log_panel._save_directory,
                    str(log_dir),
                )
            finally:
                close_window(window)

    def test_corrupt_project_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as temp:
            window = MainWindow(temp)
            try:
                name = window._current_project
                path = window._pm.path_of(name)
                Path(path).write_text("{broken", encoding="utf-8")
                window._load_project(name)
                window.send_bar.text.setPlainText("changed")
                window._autosave_project()
                self.assertEqual(Path(path).read_text(encoding="utf-8"),
                                 "{broken")
                self.assertTrue(window._project_load_failed)
            finally:
                close_window(window)


if __name__ == "__main__":
    unittest.main()

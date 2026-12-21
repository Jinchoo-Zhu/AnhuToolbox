# -*- coding: utf-8 -*-
"""Regression tests for waveform integration with stream workers/UI."""

import os
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from anhutoolbox.app.main_window import MainWindow
from anhutoolbox.communication.workers import (
    SerialReadWorker,
    TCPClientWorker,
    TCPServerWorker,
    _dispatch_rx,
)
from anhutoolbox.ui.stream_views import StreamModeWorkspace

APP = QApplication.instance() or QApplication([])


class WorkerTapDispatchTests(unittest.TestCase):
    def test_tap_runs_and_log_signal_is_gated(self):
        workers = [SerialReadWorker(), TCPServerWorker(), TCPClientWorker()]
        try:
            for worker in workers:
                calls = []
                logs = []
                worker.set_rx_tap(
                    lambda data, source="", c=calls: c.append((data, source)))
                worker.data_received.connect(logs.append)

                _dispatch_rx(worker, b"abc", "10.0.0.1:1234")
                self.assertEqual(calls, [(b"abc", "10.0.0.1:1234")])
                self.assertEqual(logs, [b"abc"])

                worker.set_log_enabled(False)
                _dispatch_rx(worker, b"def", "")
                self.assertEqual(calls[-1], (b"def", ""))
                self.assertEqual(logs, [b"abc"])

                def failing_tap(_data, _source):
                    raise RuntimeError("tap failure")

                worker.set_rx_tap(failing_tap)
                worker.set_log_enabled(True)
                _dispatch_rx(worker, b"ghi", "")
                self.assertEqual(logs, [b"abc", b"ghi"])

                worker.set_rx_tap(None)
                worker.set_log_enabled(True)
                _dispatch_rx(worker, b"jkl", "")
                self.assertEqual(logs, [b"abc", b"ghi", b"jkl"])
        finally:
            for worker in workers:
                worker.deleteLater()
            APP.processEvents()

    def test_tcp_server_client_sources_property(self):
        worker = TCPServerWorker()
        try:
            client_a = object()
            client_b = object()
            worker._client_addrs[id(client_a)] = ("192.0.2.1", 1000)
            worker._client_addrs[id(client_b)] = ("192.0.2.2", 2000)
            self.assertEqual(
                worker.client_sources,
                ["192.0.2.1:1000", "192.0.2.2:2000"],
            )
        finally:
            worker.deleteLater()
            APP.processEvents()


class StreamWorkspaceViewModeTests(unittest.TestCase):
    def test_view_switch_widgets_and_shared_toolbar(self):
        with tempfile.TemporaryDirectory() as temp:
            workspace = StreamModeWorkspace("test", temp, "test")
            try:
                workspace.resize(960, 640)
                workspace.show()
                APP.processEvents()
                page = workspace.active_page
                self.assertEqual(page.view_mode(), "log")
                self.assertTrue(page.log_panel.isVisible())
                self.assertTrue(page.waveform_page.isHidden())
                self.assertTrue(workspace._shared_toolbar.isVisible())
                self.assertTrue(workspace._shared_send_bar.isVisible())
                self.assertTrue(workspace.send_toggle_host.isHidden())
                view_bar_y = page._view_bar.mapTo(
                    workspace, QPoint(0, 0)).y()

                changes = []
                page.view_mode_changed.connect(changes.append)
                page.set_view_mode("waveform")
                APP.processEvents()
                self.assertEqual(changes, ["waveform"])
                self.assertTrue(page.log_panel.isHidden())
                self.assertTrue(page.waveform_page.isVisible())
                self.assertTrue(workspace._shared_toolbar.isHidden())
                self.assertTrue(workspace._shared_send_bar.isHidden())
                self.assertFalse(workspace.send_toggle_host.isHidden())
                self.assertIn("发送栏", workspace.btn_send_toggle.text())
                self.assertEqual(
                    page._view_bar.mapTo(workspace, QPoint(0, 0)).y(),
                    view_bar_y,
                )
                workspace.btn_send_toggle.click()
                APP.processEvents()
                self.assertTrue(workspace._shared_send_bar.isVisible())
                self.assertIn("收起", workspace.btn_send_toggle.text())
                workspace.btn_send_toggle.click()
                APP.processEvents()
                self.assertTrue(workspace._shared_send_bar.isHidden())

                page.set_view_mode("log")
                APP.processEvents()
                self.assertTrue(page.log_panel.isVisible())
                self.assertTrue(page.waveform_page.isHidden())
                self.assertTrue(workspace._shared_toolbar.isVisible())
                self.assertTrue(workspace._shared_send_bar.isVisible())
                self.assertTrue(workspace.send_toggle_host.isHidden())
                self.assertEqual(
                    page._view_bar.mapTo(workspace, QPoint(0, 0)).y(),
                    view_bar_y,
                )
                self.assertNotIn("split", page._view_buttons)

                # Applying config updates visibility and workspace toolbar.
                page.apply_waveform_config({
                    "view_mode": "waveform",
                    "protocol": "justfloat",
                })
                APP.processEvents()
                self.assertEqual(page.view_mode(), "waveform")
                self.assertEqual(
                    page.waveform_page.session.stats()["protocol"],
                    "justfloat",
                )
                self.assertTrue(workspace._shared_toolbar.isHidden())
                self.assertTrue(workspace._shared_send_bar.isHidden())
                self.assertFalse(workspace.send_toggle_host.isHidden())
            finally:
                workspace.cleanup()
                workspace.close()
                workspace.deleteLater()
                APP.processEvents()

    def test_multi_window_switching_waveform_focuses_single_and_restores(self):
        with tempfile.TemporaryDirectory() as temp:
            workspace = StreamModeWorkspace("test", temp, "test")
            try:
                workspace.resize(1100, 760)
                workspace.show()
                APP.processEvents()
                workspace.set_layout("dual", active=0, emit=False)
                APP.processEvents()
                page0 = workspace.page(0)
                page1 = workspace.page(1)
                self.assertTrue(workspace.view_bar_host.isVisible())
                self.assertIs(workspace._shared_view_bar, page0._view_bar)
                self.assertTrue(page0._view_bar.isVisible())
                self.assertFalse(page1._view_bar.isVisible())
                for page in (page0, page1):
                    self.assertTrue(
                        page._view_buttons["waveform"].isEnabled())
                    self.assertEqual(
                        page._view_buttons["waveform"].toolTip(), "")
                self.assertTrue(workspace._shared_toolbar.isVisible())
                self.assertTrue(workspace._shared_send_bar.isVisible())

                before_y = workspace._shared_view_bar.mapTo(
                    workspace, QPoint(0, 0)).y()
                workspace.set_active(1)
                APP.processEvents()
                self.assertIs(workspace._shared_view_bar, page1._view_bar)
                self.assertTrue(page1._view_bar.isVisible())
                self.assertFalse(page0._view_bar.isVisible())
                self.assertTrue(workspace._shared_toolbar.isVisible())
                self.assertTrue(workspace._shared_send_bar.isVisible())
                self.assertEqual(
                    workspace._shared_view_bar.mapTo(
                        workspace, QPoint(0, 0)).y(),
                    before_y)

                # Switching a pane to waveform focuses it in a single-window
                # monitor; other panes keep their log view and state.
                page1.set_view_mode("waveform")
                APP.processEvents()
                self.assertEqual(workspace.layout_mode, "single")
                self.assertEqual(workspace.active_index, 1)
                self.assertEqual(page1.view_mode(), "waveform")
                self.assertEqual(page0.view_mode(), "log")
                self.assertTrue(workspace.frame(1).isVisible())
                self.assertTrue(workspace.frame(0).isHidden())
                self.assertTrue(page1.waveform_page.isVisible())
                self.assertTrue(workspace.view_bar_host.isVisible())
                self.assertIs(workspace._shared_view_bar, page1._view_bar)
                self.assertTrue(page1._view_bar.isVisible())
                self.assertTrue(
                    workspace.view_bar_host.isAncestorOf(page1._view_bar))
                self.assertIs(workspace._shared_send_bar, page1.send_bar)
                self.assertTrue(workspace._shared_toolbar.isHidden())
                self.assertTrue(workspace._shared_send_bar.isHidden())
                self.assertFalse(workspace.send_toggle_host.isHidden())

                # Returning to log restores the previous multi-window layout
                # with the same pane focused.
                page1.set_view_mode("log")
                APP.processEvents()
                self.assertEqual(workspace.layout_mode, "dual")
                self.assertEqual(workspace.active_index, 1)
                self.assertTrue(workspace.frame(0).isVisible())
                self.assertTrue(workspace.frame(1).isVisible())
                self.assertEqual(page0.view_mode(), "log")
                self.assertEqual(page1.view_mode(), "log")
                self.assertTrue(workspace.view_bar_host.isVisible())
                self.assertIs(workspace._shared_view_bar, page1._view_bar)
                self.assertTrue(page1._view_bar.isVisible())
                self.assertFalse(page0._view_bar.isVisible())
                self.assertTrue(workspace._shared_toolbar.isVisible())
                self.assertTrue(workspace._shared_send_bar.isVisible())
                self.assertTrue(workspace.send_toggle_host.isHidden())

                # Four-window layout also allows waveform and restores quad.
                workspace.set_layout("quad", active=0, emit=False)
                APP.processEvents()
                self.assertIs(workspace._shared_view_bar, page0._view_bar)
                for index in range(4):
                    page = workspace.page(index)
                    self.assertEqual(page.view_mode(), "log")
                    self.assertTrue(
                        page._view_buttons["waveform"].isEnabled())
                page2 = workspace.page(2)
                page2.set_view_mode("waveform")
                APP.processEvents()
                self.assertEqual(workspace.layout_mode, "single")
                self.assertEqual(workspace.active_index, 2)
                self.assertTrue(workspace.frame(2).isVisible())
                self.assertTrue(workspace.frame(1).isHidden())
                self.assertIs(workspace._shared_view_bar, page2._view_bar)
                self.assertIs(workspace._shared_send_bar, page2.send_bar)

                page2.set_view_mode("log")
                APP.processEvents()
                self.assertEqual(workspace.layout_mode, "quad")
                self.assertEqual(workspace.active_index, 2)
                self.assertIs(workspace._shared_view_bar, page2._view_bar)
                self.assertTrue(all(
                    workspace.frame(index).isVisible()
                    for index in range(4)))

                # Explicit multi-window layout stays log-only.
                page2.set_view_mode("waveform")
                APP.processEvents()
                self.assertEqual(workspace.layout_mode, "single")
                workspace.set_layout("quad", active=0, emit=False)
                APP.processEvents()
                self.assertEqual(workspace.layout_mode, "quad")
                self.assertEqual(page2.view_mode(), "log")
            finally:
                workspace.cleanup()
                workspace.close()
                workspace.deleteLater()
                APP.processEvents()

    def test_stats_line_shares_row_with_send_toggle(self):
        with tempfile.TemporaryDirectory() as temp:
            workspace = StreamModeWorkspace("test", temp, "test")
            try:
                workspace.resize(1000, 700)
                workspace.show()
                APP.processEvents()
                page = workspace.active_page
                page.set_view_mode("waveform")
                APP.processEvents()
                waveform = page.waveform_page
                self.assertTrue(
                    workspace.send_toggle_host.isAncestorOf(
                        waveform.lbl_stats))
                self.assertTrue(waveform.lbl_stats.isVisible())
                self.assertFalse(
                    waveform.splitter.isAncestorOf(waveform.lbl_stats))
                plot_bottom = waveform.plot.mapTo(
                    workspace,
                    QPoint(0, waveform.plot.height()),
                ).y()
                table_bottom = waveform.table.mapTo(
                    workspace,
                    QPoint(0, waveform.table.height()),
                ).y()
                self.assertAlmostEqual(
                    plot_bottom, table_bottom, delta=2.0)
                label_center = waveform.lbl_stats.mapTo(
                    workspace, waveform.lbl_stats.rect().center()).y()
                button_center = workspace.btn_send_toggle.mapTo(
                    workspace,
                    workspace.btn_send_toggle.rect().center(),
                ).y()
                self.assertAlmostEqual(
                    label_center, button_center, delta=2.0)

                page.set_view_mode("log")
                APP.processEvents()
                self.assertIsNone(workspace._shared_stats_label)
                self.assertFalse(waveform.lbl_stats.isVisible())
            finally:
                workspace.cleanup()
                workspace.close()
                workspace.deleteLater()
                APP.processEvents()

    def test_send_bar_toggle_state_is_saved_in_waveform_config(self):
        with tempfile.TemporaryDirectory() as temp:
            workspace = StreamModeWorkspace("test", temp, "test")
            try:
                workspace.resize(960, 640)
                workspace.show()
                APP.processEvents()
                page = workspace.active_page
                page.set_view_mode("waveform")
                APP.processEvents()
                self.assertFalse(page.waveform_send_expanded())
                self.assertFalse(
                    page.waveform_config()["send_bar_expanded"])
                self.assertTrue(workspace._shared_send_bar.isHidden())
                self.assertIn("发送栏", workspace.btn_send_toggle.text())

                workspace.btn_send_toggle.click()
                APP.processEvents()
                self.assertTrue(page.waveform_send_expanded())
                self.assertTrue(
                    page.waveform_config()["send_bar_expanded"])
                self.assertFalse(workspace._shared_send_bar.isHidden())
                self.assertIn("收起", workspace.btn_send_toggle.text())

                # Log/waveform switching must not force it back to collapsed.
                page.set_view_mode("log")
                APP.processEvents()
                page.set_view_mode("waveform")
                APP.processEvents()
                self.assertTrue(page.waveform_send_expanded())
                self.assertFalse(workspace._shared_send_bar.isHidden())
                self.assertIn("收起", workspace.btn_send_toggle.text())

                # Saving and applying the config restores the same state.
                saved = page.waveform_config()
                workspace.btn_send_toggle.click()
                APP.processEvents()
                self.assertTrue(workspace._shared_send_bar.isHidden())
                page.apply_waveform_config(saved)
                APP.processEvents()
                self.assertTrue(page.waveform_send_expanded())
                self.assertFalse(workspace._shared_send_bar.isHidden())
            finally:
                workspace.cleanup()
                workspace.close()
                workspace.deleteLater()
                APP.processEvents()


class MainWindowWaveformTests(unittest.TestCase):
    def _window(self, temp):
        window = MainWindow(temp)
        window.resize(1400, 820)
        window.show()
        APP.processEvents()
        return window

    def _close(self, window):
        window._stop_all_stream_workers()
        window.close()
        window.deleteLater()
        APP.processEvents()

    def test_worker_tap_stream_visibility_and_project_roundtrip(self):
        with tempfile.TemporaryDirectory() as temp:
            window = self._window(temp)
            try:
                page = window._stream_pages["serial"]
                waveform = page.waveform_page
                worker = window._stream_workers["serial"][0]
                self.assertIsNotNone(worker._rx_tap)
                self.assertTrue(worker._log_enabled)

                log_before = page.log_panel._rx_total
                _dispatch_rx(worker, b"1,2\n", "")
                APP.processEvents()
                self.assertEqual(
                    waveform.session.stats()["frames"], 1)
                self.assertGreater(page.log_panel._rx_total, log_before)

                # Waveform-only view suppresses log emission but still taps.
                page.set_view_mode("waveform")
                APP.processEvents()
                self.assertFalse(worker._log_enabled)
                self.assertTrue(page.waveform_page.isVisible())
                self.assertTrue(
                    window._stream_workspaces["serial"]._shared_toolbar
                    .isHidden())
                layout_combo = window.sidebar._stream_layout_combos["serial"]
                self.assertTrue(layout_combo.isEnabled())
                self.assertEqual(layout_combo.currentData(), "single")
                self.assertEqual(
                    [layout_combo.itemText(i)
                     for i in range(layout_combo.count())],
                    ["单图", "双图", "四图"])
                window_combo = window.sidebar._stream_window_combos["serial"]
                self.assertTrue(window_combo.isHidden())
                log_after = page.log_panel._rx_total
                _dispatch_rx(worker, b"3,4\n", "")
                APP.processEvents()
                self.assertEqual(
                    waveform.session.stats()["frames"], 2)
                self.assertEqual(page.log_panel._rx_total, log_after)

                page.set_view_mode("log")
                APP.processEvents()
                self.assertTrue(worker._log_enabled)
                self.assertTrue(
                    window._stream_workspaces["serial"]._shared_toolbar
                    .isVisible())
                self.assertTrue(
                    window._stream_workspaces["serial"]._shared_send_bar
                    .isVisible())
                self.assertTrue(layout_combo.isEnabled())
                self.assertEqual(
                    [layout_combo.itemText(i)
                     for i in range(layout_combo.count())],
                    ["单窗口", "双窗口", "四窗口"])
                _dispatch_rx(worker, b"5,6\n", "")
                APP.processEvents()
                self.assertGreater(page.log_panel._rx_total, log_after)
                self.assertEqual(
                    waveform.session.stats()["frames"], 3)

                # User edits become part of project snapshot.
                waveform.table.item(0, 2).setText("Voltage")
                waveform.table.item(0, 4).setText("2")
                waveform.cb_x_axis.setCurrentIndex(
                    waveform.cb_x_axis.findData("time"))
                waveform.sp_dt.setValue(2.5)
                page.set_view_mode("waveform")
                APP.processEvents()
                self.assertFalse(worker._log_enabled)
                self.assertTrue(
                    window._stream_workspaces["serial"]._shared_send_bar
                    .isHidden())
                snap = window._snapshot_ui()
                saved = snap["stream_workspaces"]["serial"]["windows"][0][
                    "stream"]["waveform"]
                self.assertEqual(saved["view_mode"], "waveform")
                self.assertEqual(saved["x_axis"], "time")
                self.assertAlmostEqual(saved["dt_ms"], 2.5)
                self.assertEqual(
                    saved["channel_groups"][""][0]["name"], "Voltage")
                self.assertAlmostEqual(
                    saved["channel_groups"][""][0]["scale"], 2.0)

                # Mutate then restore through profile application.
                page.set_view_mode("log")
                waveform.cb_x_axis.setCurrentIndex(
                    waveform.cb_x_axis.findData("index"))
                window._applying = True
                try:
                    window._apply_profile(snap)
                finally:
                    window._applying = False
                APP.processEvents()
                self.assertEqual(page.view_mode(), "waveform")
                self.assertTrue(layout_combo.isEnabled())
                self.assertEqual(layout_combo.currentData(), "single")
                self.assertEqual(
                    [layout_combo.itemText(i)
                     for i in range(layout_combo.count())],
                    ["单图", "双图", "四图"])
                restored = waveform.config()
                self.assertEqual(restored["x_axis"], "time")
                self.assertAlmostEqual(restored["dt_ms"], 2.5)
                self.assertEqual(
                    restored["channel_groups"][""][0]["name"], "Voltage")
                self.assertAlmostEqual(
                    restored["channel_groups"][""][0]["scale"], 2.0)
                self.assertFalse(worker._log_enabled)
                # tap stays wired after applying a project
                _dispatch_rx(worker, b"7,8\n", "")
                APP.processEvents()
                self.assertEqual(
                    waveform.session.stats()["frames"], 1)

                # Quad layout forces log-only and re-enables log emission.
                window._stream_workspaces["serial"].set_layout(
                    "quad", active=0, emit=False)
                APP.processEvents()
                self.assertEqual(page.view_mode(), "log")
                self.assertTrue(worker._log_enabled)
                self.assertTrue(layout_combo.isEnabled())
            finally:
                self._close(window)

    def test_multi_window_waveform_focuses_single_and_restores_layout(self):
        with tempfile.TemporaryDirectory() as temp:
            window = self._window(temp)
            try:
                workspace = window._stream_workspaces["serial"]
                layout_combo = window.sidebar._stream_layout_combos["serial"]
                window_combo = window.sidebar._stream_window_combos["serial"]
                layout_combo.setCurrentIndex(layout_combo.findData("dual"))
                APP.processEvents()
                self.assertEqual(workspace.layout_mode, "dual")
                self.assertEqual(workspace.active_index, 0)
                page0 = workspace.page(0)
                page1 = workspace.page(1)
                worker0 = window._stream_workers["serial"][0]
                worker1 = window._stream_workers["serial"][1]
                page0.send_bar.text.setPlainText("first")
                window_combo.setCurrentIndex(1)
                APP.processEvents()
                page1.send_bar.text.setPlainText("second")
                window_combo.setCurrentIndex(0)
                APP.processEvents()
                self.assertEqual(workspace.active_index, 0)
                _dispatch_rx(worker0, b"0,0\n", "")
                _dispatch_rx(worker1, b"1,2\n", "")
                APP.processEvents()
                self.assertEqual(
                    page1.waveform_session.stats()["frames"], 1)
                log0_before = page0.log_panel._rx_total
                log1_before = page1.log_panel._rx_total
                for page in (page0, page1):
                    self.assertTrue(
                        page._view_buttons["waveform"].isEnabled())
                    self.assertEqual(
                        page._view_buttons["waveform"].toolTip(), "")

                # The view switch stays in the shared top bar and follows
                # the active pane; selecting pane 2 then clicking waveform
                # focuses it as a single window.
                window_combo.setCurrentIndex(1)
                APP.processEvents()
                self.assertEqual(workspace.active_index, 1)
                self.assertIs(workspace._shared_view_bar, page1._view_bar)
                self.assertTrue(page1._view_bar.isVisible())
                self.assertFalse(page0._view_bar.isVisible())
                QTest.mouseClick(
                    page1._view_buttons["waveform"],
                    Qt.MouseButton.LeftButton)
                APP.processEvents()
                self.assertEqual(workspace.layout_mode, "single")
                self.assertEqual(workspace.active_index, 1)
                self.assertEqual(page1.view_mode(), "waveform")
                self.assertEqual(page0.view_mode(), "log")
                self.assertTrue(workspace.frame(1).isVisible())
                self.assertTrue(workspace.frame(0).isHidden())
                self.assertIs(workspace._shared_view_bar, page1._view_bar)
                self.assertTrue(
                    workspace.view_bar_host.isAncestorOf(page1._view_bar))
                self.assertEqual(layout_combo.currentData(), "single")
                self.assertTrue(layout_combo.isEnabled())
                self.assertEqual(
                    [layout_combo.itemText(i)
                     for i in range(layout_combo.count())],
                    ["单图", "双图", "四图"])
                self.assertTrue(window_combo.isHidden())
                self.assertIn("独立波形图", layout_combo.toolTip())
                self.assertFalse(worker1._log_enabled)
                self.assertTrue(worker0._log_enabled)
                _dispatch_rx(worker1, b"3,4\n", "")
                _dispatch_rx(worker0, b"9,9\n", "")
                APP.processEvents()
                self.assertEqual(
                    page1.waveform_session.stats()["frames"], 2)
                self.assertEqual(page1.log_panel._rx_total, log1_before)
                self.assertGreater(page0.log_panel._rx_total, log0_before)

                # The sidebar layout controls waveform plots while in
                # waveform view and never alters the remembered log layout.
                layout_combo.setCurrentIndex(layout_combo.findData("quad"))
                APP.processEvents()
                self.assertEqual(
                    page1.waveform_page.plot_layout(), "quad")
                self.assertEqual(workspace.layout_mode, "single")
                self.assertEqual(page0.view_mode(), "log")
                self.assertEqual(page1.view_mode(), "waveform")
                self.assertTrue(page1.waveform_page.isVisible())
                self.assertEqual(layout_combo.currentData(), "quad")
                self.assertFalse(worker1._log_enabled)
                self.assertTrue(worker0._log_enabled)

                # Returning to log restores the dual layout and active pane.
                QTest.mouseClick(
                    page1._view_buttons["log"],
                    Qt.MouseButton.LeftButton)
                APP.processEvents()
                self.assertEqual(workspace.layout_mode, "dual")
                self.assertEqual(workspace.active_index, 1)
                self.assertEqual(layout_combo.currentData(), "dual")
                self.assertTrue(layout_combo.isEnabled())
                self.assertEqual(
                    [layout_combo.itemText(i)
                     for i in range(layout_combo.count())],
                    ["单窗口", "双窗口", "四窗口"])
                self.assertFalse(window_combo.isHidden())
                self.assertEqual(window_combo.currentIndex(), 1)
                self.assertEqual(
                    page1.waveform_page.plot_layout(), "quad")
                self.assertTrue(workspace.frame(0).isVisible())
                self.assertTrue(workspace.frame(1).isVisible())
                self.assertIs(workspace._shared_view_bar, page1._view_bar)
                self.assertTrue(page1._view_bar.isVisible())
                self.assertFalse(page0._view_bar.isVisible())
                self.assertTrue(worker1._log_enabled)
                self.assertEqual(
                    page1.send_bar.text.toPlainText(), "second")
                self.assertEqual(
                    page0.send_bar.text.toPlainText(), "first")
                self.assertEqual(
                    page1.waveform_session.stats()["frames"], 2)
                # Switching active panes keeps background waveform buffers.
                window_combo.setCurrentIndex(0)
                APP.processEvents()
                window_combo.setCurrentIndex(1)
                APP.processEvents()
                self.assertEqual(workspace.active_index, 1)
                self.assertEqual(
                    page1.waveform_session.stats()["frames"], 2)
                QTest.mouseClick(
                    page1._view_buttons["waveform"],
                    Qt.MouseButton.LeftButton)
                APP.processEvents()
                self.assertEqual(workspace.layout_mode, "single")
                self.assertEqual(layout_combo.currentData(), "quad")
                self.assertEqual(
                    page1.waveform_page.plot_layout(), "quad")
                QTest.mouseClick(
                    page1._view_buttons["log"],
                    Qt.MouseButton.LeftButton)
                APP.processEvents()
                self.assertEqual(workspace.layout_mode, "dual")
                self.assertEqual(layout_combo.currentData(), "dual")

                # Quad layout behaves the same and restores quad.
                layout_combo.setCurrentIndex(layout_combo.findData("quad"))
                APP.processEvents()
                self.assertEqual(workspace.layout_mode, "quad")
                window_combo.setCurrentIndex(2)
                APP.processEvents()
                page2 = workspace.page(2)
                self.assertIs(workspace._shared_view_bar, page2._view_bar)
                self.assertTrue(page2._view_bar.isVisible())
                self.assertTrue(
                    page2._view_buttons["waveform"].isEnabled())
                QTest.mouseClick(
                    page2._view_buttons["waveform"],
                    Qt.MouseButton.LeftButton)
                APP.processEvents()
                self.assertEqual(workspace.layout_mode, "single")
                self.assertEqual(workspace.active_index, 2)
                self.assertEqual(page2.view_mode(), "waveform")
                self.assertEqual(layout_combo.currentData(), "single")
                self.assertTrue(layout_combo.isEnabled())
                self.assertEqual(
                    [layout_combo.itemText(i)
                     for i in range(layout_combo.count())],
                    ["单图", "双图", "四图"])
                layout_combo.setCurrentIndex(layout_combo.findData("dual"))
                APP.processEvents()
                self.assertEqual(
                    page2.waveform_page.plot_layout(), "dual")
                self.assertEqual(workspace.layout_mode, "single")
                self.assertEqual(page2.view_mode(), "waveform")
                QTest.mouseClick(
                    page2._view_buttons["log"],
                    Qt.MouseButton.LeftButton)
                APP.processEvents()
                self.assertEqual(workspace.layout_mode, "quad")
                self.assertEqual(workspace.active_index, 2)
                self.assertEqual(layout_combo.currentData(), "quad")
                self.assertTrue(layout_combo.isEnabled())
                self.assertEqual(
                    [layout_combo.itemText(i)
                     for i in range(layout_combo.count())],
                    ["单窗口", "双窗口", "四窗口"])
                self.assertTrue(window_combo.isVisible())
                self.assertTrue(all(
                    workspace.frame(index).isVisible()
                    for index in range(4)))
                self.assertEqual(
                    page2.waveform_page.plot_layout(), "dual")
            finally:
                self._close(window)

    def test_sidebar_layout_controls_log_and_waveform_independently(self):
        with tempfile.TemporaryDirectory() as temp:
            window = self._window(temp)
            try:
                workspace = window._stream_workspaces["serial"]
                layout_combo = window.sidebar._stream_layout_combos["serial"]
                window_combo = window.sidebar._stream_window_combos["serial"]
                page = workspace.page(0)
                waveform = page.waveform_page

                layout_combo.setCurrentIndex(layout_combo.findData("dual"))
                APP.processEvents()
                self.assertEqual(workspace.layout_mode, "dual")

                page.set_view_mode("waveform")
                APP.processEvents()
                self.assertEqual(page.view_mode(), "waveform")
                self.assertEqual(workspace.layout_mode, "single")
                self.assertTrue(layout_combo.isEnabled())
                self.assertEqual(
                    [layout_combo.itemText(i)
                     for i in range(layout_combo.count())],
                    ["单图", "双图", "四图"])
                self.assertEqual(layout_combo.currentData(), "single")
                self.assertTrue(window_combo.isHidden())

                layout_combo.setCurrentIndex(layout_combo.findData("quad"))
                APP.processEvents()
                self.assertEqual(waveform.plot_layout(), "quad")
                self.assertTrue(all(
                    waveform._plots[index].isVisible()
                    for index in range(4)))
                self.assertEqual(workspace.layout_mode, "single")
                self.assertEqual(workspace.page(1).view_mode(), "log")
                self.assertEqual(layout_combo.currentData(), "quad")

                page.set_view_mode("log")
                APP.processEvents()
                self.assertEqual(workspace.layout_mode, "dual")
                self.assertEqual(layout_combo.currentData(), "dual")
                self.assertTrue(layout_combo.isEnabled())
                self.assertEqual(
                    [layout_combo.itemText(i)
                     for i in range(layout_combo.count())],
                    ["单窗口", "双窗口", "四窗口"])
                self.assertTrue(window_combo.isVisible())
                self.assertEqual(waveform.plot_layout(), "quad")

                layout_combo.setCurrentIndex(layout_combo.findData("quad"))
                APP.processEvents()
                self.assertEqual(workspace.layout_mode, "quad")
                self.assertEqual(waveform.plot_layout(), "quad")

                page.set_view_mode("waveform")
                APP.processEvents()
                self.assertEqual(workspace.layout_mode, "single")
                self.assertEqual(layout_combo.currentData(), "quad")
                self.assertEqual(
                    [layout_combo.itemText(i)
                     for i in range(layout_combo.count())],
                    ["单图", "双图", "四图"])
                layout_combo.setCurrentIndex(layout_combo.findData("dual"))
                APP.processEvents()
                self.assertEqual(waveform.plot_layout(), "dual")
                self.assertEqual(workspace.layout_mode, "single")

                page.set_view_mode("log")
                APP.processEvents()
                self.assertEqual(workspace.layout_mode, "quad")
                self.assertEqual(layout_combo.currentData(), "quad")
                self.assertEqual(waveform.plot_layout(), "dual")

                layout_combo.setCurrentIndex(layout_combo.findData("single"))
                APP.processEvents()
                self.assertEqual(workspace.layout_mode, "single")
                page.set_view_mode("waveform")
                APP.processEvents()
                self.assertEqual(layout_combo.currentData(), "dual")
                self.assertEqual(workspace.layout_mode, "single")
                page.set_view_mode("log")
                APP.processEvents()
                self.assertEqual(layout_combo.currentData(), "single")
                self.assertEqual(
                    [layout_combo.itemText(i)
                     for i in range(layout_combo.count())],
                    ["单窗口", "双窗口", "四窗口"])
                self.assertTrue(window_combo.isHidden())
            finally:
                self._close(window)

    def test_waveform_view_preset_button_toggles_shared_panel(self):
        with tempfile.TemporaryDirectory() as temp:
            window = self._window(temp)
            try:
                workspace = window._stream_workspaces["serial"]
                page = workspace.page(0)
                button = page.btn_toggle_preset
                page.set_view_mode("waveform")
                APP.processEvents()
                self.assertTrue(button.isVisible())
                self.assertTrue(page._view_bar.isAncestorOf(button))
                self.assertFalse(window.preset_panel.isVisible())
                QTest.mouseClick(button, Qt.MouseButton.LeftButton)
                APP.processEvents()
                self.assertTrue(button.isChecked())
                self.assertTrue(window.preset_panel.isVisible())
                self.assertEqual(page.view_mode(), "waveform")
                QTest.mouseClick(button, Qt.MouseButton.LeftButton)
                APP.processEvents()
                self.assertFalse(button.isChecked())
                self.assertFalse(window.preset_panel.isVisible())
                self.assertEqual(page.view_mode(), "waveform")
            finally:
                self._close(window)

    def test_waveform_send_bar_state_round_trips_through_project(self):
        with tempfile.TemporaryDirectory() as temp:
            window = self._window(temp)
            try:
                workspace = window._stream_workspaces["serial"]
                page = workspace.page(0)
                page.set_view_mode("waveform")
                APP.processEvents()
                self.assertTrue(workspace._shared_send_bar.isHidden())
                workspace.btn_send_toggle.click()
                APP.processEvents()
                self.assertFalse(workspace._shared_send_bar.isHidden())
                saved = window._snapshot_ui()
                waveform_cfg = (
                    saved["stream_workspaces"]["serial"]["windows"][0]
                    ["stream"]["waveform"])
                self.assertTrue(waveform_cfg["send_bar_expanded"])

                workspace.btn_send_toggle.click()
                APP.processEvents()
                self.assertTrue(workspace._shared_send_bar.isHidden())
                window._applying = True
                try:
                    window._apply_profile(saved)
                finally:
                    window._applying = False
                APP.processEvents()
                self.assertEqual(page.view_mode(), "waveform")
                self.assertTrue(page.waveform_send_expanded())
                self.assertFalse(workspace._shared_send_bar.isHidden())
                self.assertIn("收起", workspace.btn_send_toggle.text())
            finally:
                self._close(window)

    def test_tcp_server_sources_combo_and_filter(self):
        with tempfile.TemporaryDirectory() as temp:
            window = self._window(temp)
            try:
                page = window._stream_workspaces["tcpserver"].page(0)
                waveform = page.waveform_page
                worker = window._stream_workers["tcpserver"][0]
                fake_client = object()
                worker._client_addrs[id(fake_client)] = (
                    "10.0.0.5", 5555)
                with mock.patch.object(
                        worker, "isRunning", return_value=True):
                    window._on_stream_tcp_server_client_connected(
                        0, "10.0.0.5", 5555)
                    APP.processEvents()
                    self.assertEqual(
                        waveform.sources(), ["10.0.0.5:5555"])
                    index = waveform.cb_source.findData("10.0.0.5:5555")
                    self.assertGreaterEqual(index, 0)
                    waveform.cb_source.setCurrentIndex(index)
                    self.assertEqual(
                        waveform.config()["source"], "10.0.0.5:5555")
                    _dispatch_rx(worker, b"1,2\n", "10.0.0.5:5555")
                    _dispatch_rx(worker, b"9,9\n", "10.0.0.6:6666")
                    APP.processEvents()
                    self.assertEqual(
                        waveform.session.stats()["frames"], 1)
                    self.assertEqual(
                        waveform.session.latest_values(), [1.0, 2.0])

                    worker._client_addrs.clear()
                    window._on_stream_tcp_server_client_disconnected(
                        0, "10.0.0.5", 5555)
                    APP.processEvents()
                self.assertEqual(waveform.sources(), [])
                self.assertEqual(waveform.config()["source"], "")
                self.assertEqual(
                    waveform.cb_source.findData("10.0.0.5:5555"), -1)
                self.assertEqual(waveform.cb_source.count(), 1)
            finally:
                self._close(window)


if __name__ == "__main__":
    unittest.main()

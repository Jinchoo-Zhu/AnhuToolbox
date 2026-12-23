# -*- coding: utf-8 -*-
"""Regression tests for native VOFA+-compatible waveform workspace."""

import csv
import math
import os
import struct
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QToolButton

from anhutoolbox.waveform.buffers import WaveformBuffer
from anhutoolbox.waveform.export import export_snapshot_csv
from anhutoolbox.waveform.page import WaveformPage
from anhutoolbox.waveform.plot_view import WaveformPlot
from anhutoolbox.waveform.presets import (
    normalize_waveform_config,
    parser_signature,
)
from anhutoolbox.waveform.protocols import (
    JUSTFLOAT_TAIL,
    create_parser,
)
from anhutoolbox.waveform.session import WaveformSession

APP = QApplication.instance() or QApplication([])


def _justfloat(*values: float) -> bytes:
    return struct.pack("<" + "f" * len(values), *values) + JUSTFLOAT_TAIL


class WaveformConfigTests(unittest.TestCase):
    def test_normalize_defaults_and_clamps(self):
        cfg = normalize_waveform_config({})
        self.assertEqual(cfg["protocol"], "firewater")
        self.assertEqual(cfg["view_mode"], "log")
        self.assertEqual(cfg["x_axis"], "index")
        self.assertAlmostEqual(cfg["dt_ms"], 10.0)
        self.assertEqual(cfg["max_points"], 200000)
        self.assertEqual(cfg["visible_points"], 2000)
        self.assertTrue(cfg["auto_y"])
        self.assertTrue(cfg["follow_latest"])
        self.assertEqual(cfg["y_decimals"], 3)
        self.assertTrue(cfg["y_axis_visible"])
        self.assertFalse(cfg["send_bar_expanded"])

        bad = normalize_waveform_config({
            "protocol": "unknown",
            "view_mode": "nope",
            "x_axis": "bad",
            "dt_ms": "nan",
            "max_points": 10,
            "visible_points": 999999999,
            "y_decimals": 99,
            "y_axis_visible": "off",
            "firewater": {
                "delimiter": "",
                "max_line_bytes": 1,
                "invalid_policy": "oops",
            },
            "justfloat": {"channels": 9999, "max_frame_bytes": 1},
            "fixed": {"channels": -3},
        })
        self.assertEqual(bad["protocol"], "firewater")
        self.assertEqual(bad["view_mode"], "log")
        self.assertEqual(bad["x_axis"], "index")
        self.assertAlmostEqual(bad["dt_ms"], 10.0)
        self.assertEqual(bad["max_points"], 1000)
        self.assertEqual(bad["visible_points"], 1000)
        self.assertEqual(bad["y_decimals"], 8)
        self.assertFalse(bad["y_axis_visible"])
        self.assertEqual(
            normalize_waveform_config(
                {"x_axis": "time_ms"})["x_axis"],
            "time_ms",
        )
        self.assertEqual(bad["firewater"]["delimiter"], ",")
        self.assertEqual(bad["firewater"]["max_line_bytes"], 64)
        self.assertEqual(bad["firewater"]["invalid_policy"], "drop")
        self.assertEqual(bad["justfloat"]["channels"], 256)
        self.assertEqual(bad["justfloat"]["max_frame_bytes"], 16)
        self.assertEqual(bad["fixed"]["channels"], 0)

    def test_legacy_channels_config_migrates_to_default_group(self):
        cfg = normalize_waveform_config({
            "channels": [
                {"name": "Voltage", "color": "#123ABC", "scale": 0.5},
                {"name": "", "visible": False},
            ],
        })
        channels = cfg["channel_groups"][""]
        self.assertEqual(len(channels), 2)
        self.assertEqual(channels[0]["name"], "Voltage")
        self.assertEqual(channels[0]["color"], "#123abc")
        self.assertAlmostEqual(channels[0]["scale"], 0.5)
        self.assertEqual(channels[1]["name"], "CH2")
        self.assertFalse(channels[1]["visible"])

    def test_legacy_split_view_mode_migrates_to_log(self):
        cfg = normalize_waveform_config({"view_mode": "split"})
        self.assertEqual(cfg["view_mode"], "log")

    def test_multi_plot_layout_defaults_to_independent_empty_channels(self):
        cfg = normalize_waveform_config({
            "plot_layout": "quad",
            "plots": [{"channels": None} for _index in range(4)],
        })
        self.assertEqual(
            [plot["channels"] for plot in cfg["plots"]],
            [[], [], [], []],
        )
        single = normalize_waveform_config({})
        self.assertIsNone(single["plots"][0]["channels"])
        self.assertEqual(
            [plot["channels"] for plot in single["plots"][1:]],
            [[], [], []],
        )

    def test_parser_signature_changes_only_for_parser_options(self):
        base = normalize_waveform_config({"protocol": "firewater"})
        changed_ui = normalize_waveform_config({
            "protocol": "firewater", "dt_ms": 99, "visible_points": 500,
        })
        self.assertEqual(parser_signature(base), parser_signature(changed_ui))
        changed_delimiter = normalize_waveform_config({
            "protocol": "firewater", "firewater": {"delimiter": ";"},
        })
        self.assertNotEqual(
            parser_signature(base), parser_signature(changed_delimiter))


class FireWaterParserTests(unittest.TestCase):
    def test_incremental_lines_groups_and_ignored_images(self):
        parser = create_parser(
            normalize_waveform_config({"protocol": "firewater"}))
        self.assertEqual(parser.feed(b"1.5, -2"), [])
        self.assertEqual(parser.stats.partial_bytes, 7)
        frames = parser.feed(
            b"\r\nsamples:3,4\nimage:abcd\n5,6,\nbad,1\n")
        self.assertEqual(
            [(frame.group, frame.values) for frame in frames],
            [
                ("", (1.5, -2.0)),
                ("samples", (3.0, 4.0)),
                ("", (5.0, 6.0)),
            ],
        )
        self.assertEqual(parser.stats.frames, 3)
        self.assertEqual(parser.stats.bad_frames, 1)
        self.assertEqual(parser.stats.ignored_frames, 1)
        self.assertEqual(parser.stats.partial_bytes, 0)
        self.assertIn("bad", parser.stats.last_error.replace("无效数值：", ""))

    def test_invalid_policy_nan_and_custom_delimiter(self):
        cfg = normalize_waveform_config({
            "protocol": "firewater",
            "firewater": {"delimiter": ";", "invalid_policy": "nan"},
        })
        parser = create_parser(cfg)
        frames = parser.feed(b"1;oops;3\n4;5;6\n")
        self.assertEqual(len(frames), 2)
        self.assertEqual(frames[0].values[0], 1.0)
        self.assertTrue(math.isnan(frames[0].values[1]))
        self.assertEqual(frames[0].values[2], 3.0)
        self.assertEqual(frames[1].values, (4.0, 5.0, 6.0))

    def test_oversized_partial_line_discards_until_newline_then_resumes(self):
        cfg = normalize_waveform_config({
            "protocol": "firewater",
            "firewater": {"max_line_bytes": 64},
        })
        parser = create_parser(cfg)
        self.assertEqual(parser.feed(b"x" * 100), [])
        self.assertEqual(parser.stats.resyncs, 1)
        frames = parser.feed(b"tail\n1,2\n")
        self.assertEqual(
            [frame.values for frame in frames], [(1.0, 2.0)])
        self.assertEqual(parser.stats.resyncs, 1)

    def test_fixed_text_is_no_prefix_and_enforces_channel_count(self):
        cfg = normalize_waveform_config({
            "protocol": "fixed",
            "fixed": {"delimiter": ";", "channels": 2},
        })
        parser = create_parser(cfg)
        self.assertEqual(parser.protocol_name, "fixed")
        frames = parser.feed(b"1;2\n3\nname:4;5\n6;7\n")
        self.assertEqual(
            [frame.values for frame in frames],
            [(1.0, 2.0), (6.0, 7.0)],
        )
        self.assertEqual(parser.stats.bad_frames, 2)

    def test_raw_parser_only_counts_bytes(self):
        parser = create_parser(normalize_waveform_config({"protocol": "raw"}))
        self.assertEqual(parser.protocol_name, "raw")
        self.assertEqual(parser.feed(b"abc\x00\x01"), [])
        self.assertEqual(parser.stats.bytes_in, 5)
        self.assertEqual(parser.stats.frames, 0)


class JustFloatParserTests(unittest.TestCase):
    def test_incremental_auto_channel_frame(self):
        parser = create_parser(
            normalize_waveform_config({"protocol": "justfloat"}))
        payload = _justfloat(1.5, -2.0, 3.25)
        self.assertEqual(parser.feed(payload[:5]), [])
        self.assertEqual(parser.stats.partial_bytes, 5)
        frames = parser.feed(payload[5:] + payload)
        self.assertEqual(len(frames), 2)
        self.assertEqual(frames[0].values, (1.5, -2.0, 3.25))
        self.assertEqual(frames[1].values, (1.5, -2.0, 3.25))
        self.assertEqual(frames[0].group, "")

    def test_auto_resync_misaligned_noise(self):
        parser = create_parser(
            normalize_waveform_config({"protocol": "justfloat"}))
        frames = parser.feed(b"\x99" + _justfloat(2.0, 4.0))
        self.assertEqual(len(frames), 1)
        self.assertEqual(frames[0].values, (2.0, 4.0))
        self.assertGreaterEqual(parser.stats.resyncs, 1)
        self.assertGreaterEqual(parser.stats.invalid_bytes, 1)

    def test_fixed_channels_resync_noise_prefix(self):
        cfg = normalize_waveform_config({
            "protocol": "justfloat",
            "justfloat": {"channels": 2},
        })
        parser = create_parser(cfg)
        frames = parser.feed(b"\xde\xad" + _justfloat(7.0, 8.0))
        self.assertEqual(len(frames), 1)
        self.assertEqual(frames[0].values, (7.0, 8.0))
        self.assertEqual(parser.stats.resyncs, 1)
        self.assertEqual(parser.stats.invalid_bytes, 2)

    def test_fixed_channels_allows_inf_payload_bytes_identical_to_tail(self):
        cfg = normalize_waveform_config({
            "protocol": "justfloat",
            "justfloat": {"channels": 2},
        })
        parser = create_parser(cfg)
        payload = struct.pack("<ff", float("inf"), 2.0) + JUSTFLOAT_TAIL
        frames = parser.feed(payload)
        self.assertEqual(len(frames), 1)
        self.assertTrue(math.isinf(frames[0].values[0]))
        self.assertEqual(frames[0].values[1], 2.0)

    def test_auto_rejects_empty_frame_and_recovers(self):
        parser = create_parser(
            normalize_waveform_config({"protocol": "justfloat"}))
        frames = parser.feed(JUSTFLOAT_TAIL + _justfloat(1.0, 2.0))
        self.assertEqual(len(frames), 1)
        self.assertEqual(frames[0].values, (1.0, 2.0))
        self.assertGreaterEqual(parser.stats.resyncs, 1)


class WaveformBufferTests(unittest.TestCase):
    def test_append_trim_absolute_indices_and_last_values(self):
        buf = WaveformBuffer(capacity=16)
        buf.append_frame([1.0, 2.0], 0.1)
        rows = [[float(3 + i), float(i + 10)] for i in range(16)]
        rows[0][1] = float("nan")
        buf.append_batch(
            rows,
            [0.2 + i * 0.1 for i in range(16)],
        )
        self.assertEqual(buf.total, 17)
        self.assertEqual(buf.length, 16)
        self.assertEqual(buf.base_index, 1)
        self.assertEqual(buf.channel_count, 2)
        snapshot = buf.snapshot()
        indices, _times, values = snapshot
        self.assertEqual(indices[0], 1)
        self.assertEqual(indices[-1], 16)
        self.assertEqual(values[0].tolist(), [float(3 + i) for i in range(16)])
        self.assertTrue(math.isnan(values[1, 0]))
        self.assertEqual(buf.latest_values(), [18.0, 25.0])
        # snapshot must be a copy
        values[0, 0] = 99.0
        self.assertEqual(buf.snapshot()[2][0, 0], 3.0)

        # a batch larger than capacity keeps its tail but counts all rows
        big = WaveformBuffer(capacity=16)
        big.append_frame([1.0], 0.0)
        big.append_batch(
            [[float(i)] for i in range(20)],
            [float(i) for i in range(20)],
        )
        self.assertEqual(big.total, 21)
        self.assertEqual(big.length, 16)
        self.assertEqual(big.base_index, 5)
        self.assertEqual(big.snapshot()[0][0], 5)
        self.assertEqual(big.snapshot()[2][0, 0], 4.0)
        self.assertEqual(big.latest_values(), [19.0])

        buf.clear()
        self.assertEqual(buf.total, 0)
        self.assertEqual(buf.length, 0)
        self.assertEqual(buf.base_index, 0)
        self.assertEqual(buf.channel_count, 2)
        self.assertTrue(all(math.isnan(v) for v in buf.latest_values()))
        self.assertIsNone(buf.sample_at(0))

    def test_sample_at_returns_exact_frame_values(self):
        buf = WaveformBuffer(capacity=16)
        for index in range(10):
            buf.append_frame(
                [float(index), float(index * 2)], index * 0.1)
        sample = buf.sample_at(7)
        self.assertIsNotNone(sample)
        self.assertAlmostEqual(sample[0], 0.7)
        self.assertEqual(sample[1], [7.0, 14.0])
        self.assertIsNone(buf.sample_at(-1))
        self.assertIsNone(buf.sample_at(10))

    def test_channel_growth_pads_old_rows_with_nan(self):
        buf = WaveformBuffer(capacity=10)
        buf.append_frame([1.0], 0.0)
        buf.append_batch([[2.0, 3.0, 4.0]], [0.1])
        self.assertEqual(buf.channel_count, 3)
        values = buf.snapshot()[2]
        self.assertEqual(values.shape, (3, 2))
        self.assertEqual(values[0].tolist(), [1.0, 2.0])
        self.assertTrue(math.isnan(values[1, 0]))
        self.assertEqual(values[1, 1], 3.0)
        self.assertEqual(buf.latest_values(), [2.0, 3.0, 4.0])

    def test_view_data_clips_and_returns_detached_copy(self):
        buf = WaveformBuffer(capacity=100)
        for index in range(10):
            buf.append_frame([float(index), float(index * 2)], index * 0.1)
        view = buf.view_data(2, 7, max_points=50)
        self.assertIsNotNone(view)
        self.assertEqual(view.indices.tolist(), [2, 3, 4, 5, 6])
        self.assertEqual(view.start_index, 2)
        self.assertEqual(view.end_index, 7)
        self.assertEqual(view.total, 10)
        self.assertEqual(view.values[0].tolist(), [2.0, 3.0, 4.0, 5.0, 6.0])
        view.values[0, 0] = -5.0
        self.assertEqual(buf.view_data(2, 3, 50).values[0, 0], 2.0)
        self.assertIsNone(buf.view_data(20, 30))
        self.assertIsNone(buf.view_data(5, 5))

    def test_decimation_keeps_min_max_envelope_and_point_budget(self):
        buf = WaveformBuffer(capacity=100)
        values = [float(index) for index in range(10)]
        values[8] = 100.0
        values[1] = -50.0
        for index, value in enumerate(values):
            buf.append_frame([value, float("nan")], float(index))
        view = buf.view_data(0, 10, max_points=4)
        self.assertIsNotNone(view)
        self.assertLessEqual(view.indices.size, 4)
        self.assertEqual(view.values.shape, (2, 4))
        self.assertEqual(view.values[0].tolist(), [-50.0, 4.0, 5.0, 100.0])
        # all-NaN channel stays NaN without raising warnings
        self.assertTrue(all(math.isnan(v) for v in view.values[1]))
        # all-NaN channel is fine even when bucket has NaN gaps
        buf2 = WaveformBuffer(capacity=100)
        for index in range(9):
            buf2.append_frame(
                [float("nan") if index % 2 else float(index)], float(index))
        view2 = buf2.view_data(0, 9, max_points=4)
        self.assertLessEqual(view2.indices.size, 4)
        self.assertEqual(view2.values.shape, (1, 4))


class WaveformSessionTests(unittest.TestCase):
    def test_session_stats_groups_source_filter_and_trim(self):
        cfg = normalize_waveform_config({
            "protocol": "firewater",
            "max_points": 1000,
            "visible_points": 200,
        })
        session = WaveformSession(cfg)
        try:
            self.assertEqual(session.feed(b"1,2\n3,4\n", "src-a"), 2)
            stats = session.stats()
            self.assertEqual(stats["frames"], 2)
            self.assertEqual(stats["channels"], 2)
            self.assertEqual(stats["buffer_points"], 2)
            self.assertEqual(stats["last_values"], [3.0, 4.0])
            self.assertEqual(stats["groups"], [""])

            session.set_source("src-a")
            self.assertEqual(session.feed(b"5,6\n", "src-b"), 0)
            self.assertEqual(session.stats()["frames"], 2)
            self.assertEqual(session.feed(b"5,6\n", "src-a"), 1)
            self.assertEqual(session.stats()["frames"], 3)

            # group prefix auto-selects first seen group
            session.set_source("")
            self.assertEqual(session.feed(b"samples:7,8\n"), 1)
            self.assertEqual(session.current_group(), "samples")
            self.assertEqual(session.latest_values(), [7.0, 8.0])
            self.assertIn("", session.groups())
            self.assertIn("samples", session.groups())
            self.assertTrue(session.set_current_group(""))
            self.assertEqual(session.current_group(), "")
            self.assertEqual(session.latest_values(), [5.0, 6.0])
            self.assertFalse(session.set_current_group("missing"))

            # buffer trimming preserves absolute frame index
            lines = "".join(f"{i},0\n" for i in range(1005))
            self.assertEqual(session.feed(lines.encode()), 1005)
            stats = session.stats()
            self.assertEqual(stats["frames"], 1009)
            self.assertEqual(stats["buffer_points"], 1000)
            snapshot = session.snapshot_group()
            self.assertEqual(int(snapshot["indices"][0]), 8)
            self.assertEqual(len(snapshot["indices"]), 1000)
            base, total = session.stored_bounds()
            self.assertEqual(total - base, 1000)

            session.clear()
            stats = session.stats()
            self.assertEqual(stats["frames"], 0)
            self.assertEqual(stats["buffer_points"], 0)
            # channel metadata survives clear
            self.assertEqual(len(session.channel_meta()), 2)
        finally:
            session.cleanup()

    def test_saved_channel_metadata_does_not_add_extra_channels(self):
        cfg = normalize_waveform_config({
            "protocol": "firewater",
            "channel_groups": {
                "": [
                    {"name": f"CH{index + 1}", "color": "#0078D4"}
                    for index in range(11)
                ],
            },
        })
        session = WaveformSession(cfg)
        try:
            self.assertEqual(session.stats()["channels"], 0)
            session.feed(b"1,2,3,4\n")
            self.assertEqual(session.stats()["channels"], 4)
            self.assertEqual(
                [meta["name"] for meta in session.channel_meta()],
                ["CH1", "CH2", "CH3", "CH4"],
            )
            self.assertEqual(
                session.latest_values(), [1.0, 2.0, 3.0, 4.0])
            session.feed(b"1,2,3,4,5,6,7,8,9,10,11\n")
            self.assertEqual(session.stats()["channels"], 11)
            session.clear()
            session.feed(b"1,2,3,4\n")
            self.assertEqual(session.stats()["channels"], 4)
            self.assertEqual(
                len(session.channel_meta()), 4)
        finally:
            session.cleanup()

    def test_channel_meta_update_validation_and_persistence(self):
        session = WaveformSession(
            normalize_waveform_config({"protocol": "firewater"}))
        try:
            session.feed(b"1,2\n")
            meta = session.channel_meta()
            self.assertEqual([m["name"] for m in meta], ["CH1", "CH2"])
            updated = session.update_channel_meta("", 0, "name", "Voltage")
            self.assertEqual(updated["name"], "Voltage")
            updated = session.update_channel_meta("", 0, "scale", 2.5)
            self.assertEqual(updated["scale"], 2.5)
            updated = session.update_channel_meta("", 1, "visible", False)
            self.assertFalse(updated["visible"])
            updated = session.update_channel_meta("", 1, "color", "not-color")
            self.assertTrue(updated["color"].startswith("#"))
            self.assertIsNone(session.update_channel_meta("", 9, "name", "x"))
            self.assertIsNone(session.update_channel_meta("", 0, "bad", "x"))

            cfg = normalize_waveform_config({
                "protocol": "firewater",
                "channel_groups": session.channel_groups_snapshot(),
            })
            session2 = WaveformSession(cfg)
            try:
                session2.feed(b"1,2\n")
                meta2 = session2.channel_meta()
                self.assertEqual(meta2[0]["name"], "Voltage")
                self.assertEqual(meta2[0]["scale"], 2.5)
                self.assertFalse(meta2[1]["visible"])
            finally:
                session2.cleanup()
        finally:
            session.cleanup()

    def test_protocol_reconfigure_resets_data_and_parser(self):
        session = WaveformSession(
            normalize_waveform_config({"protocol": "firewater"}))
        try:
            session.feed(b"1,2\n")
            cfg = normalize_waveform_config({
                "protocol": "justfloat",
                "justfloat": {"channels": 2},
                "channel_groups": session.channel_groups_snapshot(),
            })
            session.configure(cfg, reset=True)
            self.assertEqual(session.stats()["frames"], 0)
            self.assertEqual(session.stats()["protocol"], "justfloat")
            self.assertEqual(session.feed(_justfloat(3.0, 4.0)), 1)
            self.assertEqual(session.latest_values(), [3.0, 4.0])
        finally:
            session.cleanup()

    def test_raw_recording_and_replay_bypass_source_filter(self):
        with tempfile.TemporaryDirectory() as temp:
            path = os.path.join(temp, "raw.bin")
            session = WaveformSession(
                normalize_waveform_config({"protocol": "firewater"}))
            try:
                session.set_source("only")
                session.start_raw_record(path)
                self.assertEqual(session.feed(b"ignored\n", "other"), 0)
                self.assertEqual(session.feed(b"1,2\n", "only"), 1)
                stopped_path = session.stop_raw_record()
                self.assertEqual(stopped_path, path)
                with open(path, "rb") as handle:
                    self.assertEqual(handle.read(), b"1,2\n")

                session.clear()
                session.set_source("only")
                total = session.replay_file(path)
                self.assertEqual(total, len(b"1,2\n"))
                self.assertEqual(session.stats()["frames"], 1)
                self.assertEqual(session.latest_values(), [1.0, 2.0])
            finally:
                session.cleanup()

    def test_export_csv_applies_scale_offset_and_nan_blank(self):
        with tempfile.TemporaryDirectory() as temp:
            path = os.path.join(temp, "out.csv")
            session = WaveformSession(
                normalize_waveform_config({"protocol": "firewater"}))
            try:
                session.feed(b"1,oops\n3,4\n")
                # invalid policy defaults to drop; configure nan via parser
            finally:
                session.cleanup()
            cfg = normalize_waveform_config({
                "protocol": "firewater",
                "firewater": {"invalid_policy": "nan"},
            })
            session = WaveformSession(cfg)
            try:
                session.feed(b"1,oops\n3,4\n")
                session.update_channel_meta("", 0, "scale", 2.0)
                session.update_channel_meta("", 0, "offset", 1.0)
                session.update_channel_meta("", 0, "name", "Voltage")
                snapshot = session.snapshot_group()
                rows = export_snapshot_csv(
                    path, snapshot, dt_ms=10.0, x_axis="index")
                self.assertEqual(rows, 2)
                with open(path, encoding="utf-8", newline="") as handle:
                    data = list(csv.reader(handle))
                self.assertEqual(
                    data[0], ["index", "time_s", "Voltage", "CH2"])
                self.assertEqual(data[1][0], "0")
                self.assertEqual(data[1][1], "0")
                self.assertEqual(data[1][2], "3")
                self.assertEqual(data[1][3], "")
                self.assertEqual(data[2][2], "7")
                self.assertEqual(data[2][3], "4")
            finally:
                session.cleanup()

    def test_view_data_none_for_empty_session(self):
        session = WaveformSession(
            normalize_waveform_config({"protocol": "firewater"}))
        try:
            self.assertIsNone(session.view_data("", 0, 10))
            self.assertEqual(session.total_frames(), 0)
            self.assertEqual(session.latest_values(), [])
        finally:
            session.cleanup()


class WaveformPageTests(unittest.TestCase):
    def _page(self):
        page = WaveformPage()
        page.resize(1000, 560)
        page.show()
        APP.processEvents()
        return page

    def _dispose(self, page):
        page.cleanup()
        page.close()
        page.deleteLater()
        APP.processEvents()

    def test_feed_refresh_table_edits_and_plot_render(self):
        page = self._page()
        try:
            page.session.feed(b"1,2\n3,4\n")
            page.refresh()
            self.assertEqual(page.table.rowCount(), 2)
            self.assertEqual(page.table.item(0, 3).text(), "3")
            self.assertEqual(page.table.item(1, 3).text(), "4")
            self.assertEqual(page.lbl_channel_hint.text(), "双击编辑")
            self.assertIn("比例", page.lbl_channel_hint.toolTip())
            header = page.table.horizontalHeader()
            self.assertEqual(
                header.sectionResizeMode(3), header.ResizeMode.Stretch)
            self.assertLessEqual(
                sum(page.table.columnWidth(i) for i in range(6)),
                page.table.viewport().width() + 2,
            )
            self.assertIn("firewater", page.lbl_stats.text())
            self.assertIn("帧 2", page.lbl_stats.text())
            page.plot.grab()
            info = page.plot.last_render_info
            self.assertEqual(info["visible_channels"], [0, 1])
            self.assertEqual(info["start"], 0.0)
            self.assertEqual(info["end"], 2.0)
            self.assertGreater(info["y_max"], info["y_min"])

            # edit name / scale / offset through table items
            page.table.item(0, 2).setText("Voltage")
            page.table.item(0, 4).setText("2")
            page.table.item(0, 5).setText("1")
            page.table.item(1, 0).setCheckState(Qt.CheckState.Unchecked)
            page.refresh()
            meta = page.session.channel_meta()
            self.assertEqual(meta[0]["name"], "Voltage")
            self.assertAlmostEqual(meta[0]["scale"], 2.0)
            self.assertAlmostEqual(meta[0]["offset"], 1.0)
            self.assertFalse(meta[1]["visible"])
            self.assertEqual(page.table.item(0, 3).text(), "7")
            self.assertEqual(page.table.item(1, 3).text(), "4")
            page.plot.grab()
            self.assertEqual(
                page.plot.last_render_info["visible_channels"], [0])

            # invalid numeric input restores previous value
            page.table.item(0, 4).setText("abc")
            self.assertEqual(page.table.item(0, 4).text(), "2")
            config = page.config()
            self.assertEqual(
                config["channel_groups"][""][0]["name"], "Voltage")
        finally:
            self._dispose(page)

    def test_group_switch_protocol_switch_and_config_roundtrip(self):
        page = self._page()
        page2 = None
        try:
            page.session.feed(b"1,2\nsamples:5,6\n")
            page.refresh()
            self.assertEqual(page.session.current_group(), "samples")
            self.assertEqual(page.cb_group.currentData(), "samples")
            self.assertEqual(page.table.item(0, 3).text(), "5")
            index = page.cb_group.findData("")
            page.cb_group.setCurrentIndex(index)
            page.refresh()
            self.assertEqual(page.session.current_group(), "")
            self.assertEqual(page.table.item(0, 3).text(), "1")

            page.sp_visible.setValue(500)
            page.cb_x_axis.setCurrentIndex(
                page.cb_x_axis.findData("time"))
            page.sp_dt.setValue(2.5)
            page.chk_auto_y.setChecked(False)
            page.sp_visible.setValue(500)
            cfg = page.config()
            self.assertEqual(cfg["protocol"], "firewater")
            self.assertEqual(cfg["x_axis"], "time")
            self.assertAlmostEqual(cfg["dt_ms"], 2.5)
            self.assertEqual(cfg["visible_points"], 500)
            self.assertFalse(cfg["auto_y"])

            # switch to JustFloat resets old FireWater data
            page.cb_protocol.setCurrentIndex(
                page.cb_protocol.findData("justfloat"))
            APP.processEvents()
            self.assertEqual(page.session.stats()["frames"], 0)
            self.assertEqual(page.config()["protocol"], "justfloat")
            page.session.feed(_justfloat(1.0, 2.0))
            page.refresh()
            self.assertEqual(page.table.item(0, 3).text(), "1")
            self.assertIn("justfloat", page.lbl_stats.text())

            # apply config into a fresh page preserves options and metadata
            cfg = page.config()
            cfg["protocol"] = "fixed"
            cfg["fixed"] = {
                "delimiter": ";", "channels": 2, "invalid_policy": "nan"}
            cfg["selected_group"] = ""
            cfg["channel_groups"] = {"": [
                {"name": "A", "color": "#112233", "visible": True,
                 "scale": 2.0, "offset": 1.0},
                {"name": "B", "color": "#445566", "visible": False,
                 "scale": 1.0, "offset": 0.0},
            ]}
            page2 = self._page()
            page2.apply_config(cfg)
            self.assertEqual(page2.cb_protocol.currentData(), "fixed")
            self.assertEqual(page2.session.stats()["protocol"], "fixed")
            page2.session.feed(b"1;2\n3;4\n")
            page2.refresh()
            meta = page2.session.channel_meta()
            self.assertEqual(meta[0]["name"], "A")
            self.assertFalse(meta[1]["visible"])
            self.assertEqual(page2.table.item(0, 3).text(), "7")
            self.assertEqual(page2.table.item(1, 3).text(), "4")
        finally:
            if page2 is not None:
                self._dispose(page2)
            self._dispose(page)

    def test_freeze_clear_export_and_record_replay(self):
        with tempfile.TemporaryDirectory() as temp:
            page = self._page()
            try:
                page.session.feed(b"1,2\n3,4\n")
                page.refresh()
                page.btn_freeze.setChecked(True)
                self.assertTrue(page.plot.is_frozen())
                self.assertEqual(page.btn_freeze.text(), "继续显示")
                page.session.feed(b"5,6\n" * 10)
                page.refresh()
                page.plot.grab()
                self.assertEqual(page.plot.last_render_info["end"], 2.0)
                page.btn_freeze.setChecked(False)
                page.refresh()
                page.plot.grab()
                self.assertEqual(page.plot.last_render_info["end"], 12.0)

                # export csv
                csv_path = os.path.join(temp, "wave.csv")
                page.table.item(0, 4).setText("2")
                page.refresh()
                rows = page.export_csv_to(csv_path)
                self.assertEqual(rows, 12)
                with open(csv_path, encoding="utf-8") as handle:
                    self.assertIn("CH1", handle.readline())

                # raw record captures incoming bytes, replay restores data
                raw_path = os.path.join(temp, "raw.bin")
                page.start_record_to(raw_path)
                page.session.feed(b"samples:7,8\n")
                self.assertEqual(page.stop_record(), raw_path)
                with open(raw_path, "rb") as handle:
                    self.assertEqual(handle.read(), b"samples:7,8\n")
                page.clear_data()
                self.assertEqual(page.session.stats()["buffer_points"], 0)
                # metadata survives clear
                self.assertEqual(
                    [m["name"] for m in page.session.channel_meta()],
                    ["CH1", "CH2"])
                self.assertEqual(page.table.item(0, 3).text(), "--")
                total = page.replay_recording(raw_path)
                self.assertEqual(total, len(b"samples:7,8\n"))
                page.refresh()
                self.assertEqual(page.session.current_group(), "samples")
                self.assertEqual(page.table.item(0, 3).text(), "7")
                self.assertTrue(page.plot.is_following())
            finally:
                self._dispose(page)

    def test_sources_combo_and_time_axis_render(self):
        page = self._page()
        try:
            changed = []
            page.config_changed.connect(lambda: changed.append(True))
            page.set_sources(["127.0.0.1:5000", "10.0.0.2:6000"])
            self.assertFalse(page.cb_source.isHidden())
            self.assertEqual(page.cb_source.count(), 3)
            page.cb_source.setCurrentIndex(
                page.cb_source.findData("127.0.0.1:5000"))
            self.assertEqual(page.session._source, "127.0.0.1:5000")
            self.assertEqual(page.config()["source"], "127.0.0.1:5000")
            page.session.feed(b"1,2\n", "other")
            page.session.feed(b"3,4\n", "127.0.0.1:5000")
            page.refresh()
            self.assertEqual(page.session.stats()["frames"], 1)

            # selected client disappears -> filter resets to all
            page.set_sources(["10.0.0.2:6000"])
            self.assertEqual(page.config()["source"], "")
            self.assertEqual(page.cb_source.count(), 2)
            self.assertTrue(changed)

            page.cb_x_axis.setCurrentIndex(
                page.cb_x_axis.findData("time"))
            page.sp_dt.setValue(5.0)
            page.plot.grab()
            self.assertEqual(page.plot.last_render_info["points"], 1)
        finally:
            self._dispose(page)

    def test_y_axis_menu_time_ms_and_hover_readout(self):
        page = self._page()
        try:
            page.session.feed(
                "".join(
                    f"{index},{1.5 if index < 100 else 2.5}\n"
                    for index in range(200)
                ).encode())
            page.refresh()
            page.cb_x_axis.setCurrentIndex(
                page.cb_x_axis.findData("time_ms"))
            page.refresh()
            page.plot.grab()
            self.assertEqual(page.plot._x_mode, "time_ms")
            self.assertEqual(page.cb_x_axis.currentText(), "X: 时间(ms)")
            self.assertEqual(page.config()["x_axis"], "time_ms")
            self.assertEqual(page.plot.y_decimals(), 3)
            self.assertTrue(page.plot.y_axis_visible())

            rect = page.plot._content_rect()
            info = page.plot.last_render_info
            target_index = 100
            x_frac = (target_index - info["start"]) / max(
                1e-9, info["end"] - info["start"])
            point_x = rect.left() + x_frac * rect.width()
            target_y = 2.5
            y_frac = (target_y - info["y_min"]) / max(
                1e-9, info["y_max"] - info["y_min"])
            point_y = rect.bottom() - y_frac * rect.height()
            QTest.mouseMove(page.plot, QPoint(
                int(round(point_x)), int(round(point_y))))
            APP.processEvents()
            page.plot.grab()
            readout = page.plot.hover_readout()
            self.assertIsNotNone(readout)
            self.assertEqual(readout["index"], target_index)
            self.assertEqual(readout["channel"], 1)
            self.assertAlmostEqual(readout["value"], 2.5)
            self.assertEqual(readout["x_text"], "X: 1000 ms")
            QTest.mouseMove(page.plot, QPoint(1, 1))
            APP.processEvents()
            page.plot.grab()
            self.assertIsNone(page.plot.hover_readout())

            menu = page.plot._create_context_menu()
            y_menu = next(
                action.menu() for action in menu.actions()
                if action.text() == "Y轴")
            decimal_action = next(
                action for action in y_menu.actions()
                if action.defaultWidget() is not None)
            buttons = decimal_action.defaultWidget().findChildren(
                QToolButton)
            plus = next(
                button for button in buttons if button.text() == "+")
            minus = next(
                button for button in buttons if button.text() == "−")
            plus.click()
            APP.processEvents()
            self.assertEqual(page.plot.y_decimals(), 4)
            self.assertEqual(page.config()["y_decimals"], 4)
            minus.click()
            page.plot.grab()
            self.assertEqual(page.plot.y_decimals(), 3)
            self.assertEqual(page.config()["y_decimals"], 3)

            hide_action = next(
                action for action in y_menu.actions()
                if action.text() == "隐藏 Y 轴")
            hide_action.trigger()
            page.plot.grab()
            self.assertFalse(page.plot.y_axis_visible())
            self.assertFalse(page.config()["y_axis_visible"])
            self.assertAlmostEqual(
                page.plot.last_render_info["left"],
                page.plot.last_render_info["right"],
                delta=0.01,
            )
            hide_action.trigger()
            page.plot.grab()
            self.assertTrue(page.plot.y_axis_visible())
            self.assertTrue(page.config()["y_axis_visible"])

            channel_action = next(
                action for action in y_menu.actions()
                if action.data() == 1)
            channel_action.trigger()
            APP.processEvents()
            self.assertEqual(page.plot.channel_indices(), [0])
            self.assertTrue(all(
                meta["visible"]
                for meta in page.session.channel_meta()))
            self.assertEqual(
                page.table.item(1, 0).checkState(),
                Qt.CheckState.Checked,
            )
            page.plot.grab()
            self.assertEqual(
                page.plot.last_render_info["visible_channels"], [0])
            menu2 = page.plot._create_context_menu()
            y_menu2 = next(
                action.menu() for action in menu2.actions()
                if action.text() == "Y轴")
            all_action = next(
                action for action in y_menu2.actions()
                if action.text() == "All")
            self.assertFalse(all_action.isChecked())
            all_action.trigger()
            APP.processEvents()
            self.assertIsNone(page.plot.channel_indices())
            page.plot.grab()
            self.assertEqual(
                page.plot.last_render_info["visible_channels"], [0, 1])
            auto_action = next(
                action for action in menu.actions()
                if action.text() == "自动 Y")
            auto_action.trigger()
            APP.processEvents()
            self.assertFalse(page.chk_auto_y.isChecked())
            self.assertFalse(page.config()["auto_y"])
        finally:
            self._dispose(page)

    def test_multiple_waveform_plots_use_independent_channels(self):
        page = self._page()
        page2 = None
        try:
            page.session.feed(
                "".join(
                    "1,10,100,1000\n" for _index in range(40)
                ).encode())
            page.refresh()
            page.set_plot_layout("dual")
            APP.processEvents()
            self.assertEqual(page._plot_layout, "dual")
            self.assertTrue(page._plots[0].isVisible())
            self.assertTrue(page._plots[1].isVisible())
            self.assertTrue(page._plots[2].isHidden())
            self.assertTrue(page._plots[3].isHidden())

            plot0 = page._plots[0]
            plot1 = page._plots[1]
            plot0.set_channel_indices([0, 1])
            plot1.set_channel_indices([2, 3])
            APP.processEvents()
            plot0.grab()
            plot1.grab()
            self.assertEqual(
                plot0.last_render_info["visible_channels"], [0, 1])
            self.assertEqual(
                plot1.last_render_info["visible_channels"], [2, 3])
            self.assertLess(
                plot0.last_render_info["y_max"], 1000.0)
            self.assertGreater(
                plot1.last_render_info["y_max"], 1000.0)

            # Context menu channel toggles only affect the active plot.
            menu0 = plot0._create_context_menu()
            y_menu0 = next(
                action.menu() for action in menu0.actions()
                if action.text() == "Y轴")
            ch2_action = next(
                action for action in y_menu0.actions()
                if action.data() == 1)
            ch2_action.trigger()
            APP.processEvents()
            self.assertEqual(plot0.channel_indices(), [0])
            self.assertEqual(plot1.channel_indices(), [2, 3])

            page._set_active_plot(1)
            self.assertIs(page.plot, plot1)
            page.chk_auto_y.setChecked(False)
            APP.processEvents()
            self.assertFalse(plot1.auto_y_enabled())
            self.assertTrue(plot0.auto_y_enabled())
            page._set_active_plot(0)
            self.assertIs(page.plot, plot0)
            self.assertTrue(page.chk_auto_y.isChecked())

            cfg = page.config()
            self.assertEqual(cfg["plot_layout"], "dual")
            self.assertEqual(cfg["plots"][0]["channels"], [0])
            self.assertEqual(cfg["plots"][1]["channels"], [2, 3])
            self.assertFalse(cfg["plots"][1]["auto_y"])
            self.assertTrue(cfg["plots"][0]["auto_y"])

            page2 = self._page()
            page2.apply_config(cfg)
            page2.session.feed(
                "".join(
                    "1,10,100,1000\n" for _index in range(40)
                ).encode())
            page2.refresh()
            APP.processEvents()
            self.assertEqual(page2._plot_layout, "dual")
            self.assertEqual(page2.plot_layout(), "dual")
            self.assertTrue(page2._plots[0].isVisible())
            self.assertTrue(page2._plots[1].isVisible())
            self.assertEqual(
                page2._plots[0].channel_indices(), [0])
            self.assertEqual(
                page2._plots[1].channel_indices(), [2, 3])
            self.assertFalse(page2._plots[1].auto_y_enabled())
            page2._plots[0].grab()
            page2._plots[1].grab()
            self.assertEqual(
                page2._plots[0].last_render_info["visible_channels"], [0])
            self.assertEqual(
                page2._plots[1].last_render_info["visible_channels"],
                [2, 3])

            # Quad layout shows four plots and switching back restores.
            page2.set_plot_layout("quad")
            APP.processEvents()
            self.assertEqual(page2._plot_layout, "quad")
            self.assertTrue(all(
                page2._plots[index].isVisible()
                for index in range(4)))
            page2.set_plot_layout("single")
            APP.processEvents()
            self.assertTrue(page2._plots[0].isVisible())
            self.assertTrue(page2._plots[1].isHidden())
        finally:
            if page2 is not None:
                self._dispose(page2)
            self._dispose(page)

    def test_multi_plot_defaults_empty_and_menu_marks_selected_channels(self):
        page = self._page()
        try:
            page.session.feed(
                "".join("1,2,3,4\n" for _index in range(40)).encode())
            page.refresh()
            self.assertIsNone(page.plot.channel_indices())

            page.set_plot_layout("quad")
            APP.processEvents()
            for index in range(4):
                plot = page._plots[index]
                self.assertEqual(plot.channel_indices(), [])
                plot.grab()
                self.assertEqual(
                    plot.last_render_info["visible_channels"], [])

            plot1 = page._plots[1]
            menu = plot1._create_context_menu()
            y_menu = next(
                action.menu() for action in menu.actions()
                if action.text() == "Y轴")
            summary = next(
                action for action in y_menu.actions()
                if not action.isEnabled())
            self.assertIn("未选择 Y 轴", summary.text())
            ch1_action = next(
                action for action in y_menu.actions()
                if action.data() == 0)
            self.assertFalse(ch1_action.isChecked())
            ch1_action.trigger()
            APP.processEvents()
            self.assertTrue(ch1_action.isChecked())
            self.assertEqual(plot1.channel_indices(), [0])
            self.assertIn("CH1", summary.text())
            self.assertEqual(page._plots[0].channel_indices(), [])

            menu2 = plot1._create_context_menu()
            y_menu2 = next(
                action.menu() for action in menu2.actions()
                if action.text() == "Y轴")
            all_action = next(
                action for action in y_menu2.actions()
                if action.text() == "All")
            all_action.trigger()
            APP.processEvents()
            self.assertEqual(plot1.channel_indices(), [0, 1, 2, 3])
            normalized = normalize_waveform_config(page.config())
            self.assertEqual(
                normalized["plots"][1]["channels"], [0, 1, 2, 3])

            page.set_plot_layout("single")
            APP.processEvents()
            self.assertIsNone(page._plots[0].channel_indices())
        finally:
            self._dispose(page)

    def test_toolbar_scrolls_horizontally_when_narrow(self):
        page = self._page()
        try:
            page.resize(680, 480)
            page.show()
            APP.processEvents()
            scroll = page._toolbar_scroll
            bar = scroll.horizontalScrollBar()
            self.assertTrue(bar.isVisible())
            self.assertGreater(bar.maximum(), 0)
            self.assertGreaterEqual(
                page.btn_freeze.width(),
                page.btn_freeze.sizeHint().width())
            self.assertGreaterEqual(
                page.btn_record.width(),
                page.btn_record.sizeHint().width())
            self.assertGreaterEqual(
                page.btn_open_record.width(),
                page.btn_open_record.sizeHint().width())

            page.resize(1400, 480)
            APP.processEvents()
            self.assertFalse(bar.isVisible())
            self.assertEqual(bar.maximum(), 0)
        finally:
            self._dispose(page)

    def test_active_plot_border_changes_and_click_activates(self):
        page = self._page()
        try:
            page.session.feed(
                "".join("1,2,3,4\n" for _index in range(40)).encode())
            page.refresh()
            APP.processEvents()

            def border_pixels(plot):
                image = plot.grab().toImage()
                y = image.height() // 2
                return [image.pixelColor(x, y).name()
                        for x in range(0, 2)]

            # 单图模式与普通模块一致，不显示活动图高亮边框。
            self.assertNotEqual(border_pixels(page.plot)[0], "#0078d4")

            page.set_plot_layout("dual")
            APP.processEvents()
            plot0 = page._plots[0]
            plot1 = page._plots[1]
            self.assertIs(page.plot, plot0)
            self.assertTrue(plot0.is_active())
            self.assertFalse(plot1.is_active())

            active0 = border_pixels(plot0)
            inactive1 = border_pixels(plot1)
            self.assertEqual(active0[0], "#0078d4")
            self.assertNotEqual(active0[0], inactive1[0])

            QTest.mouseClick(
                plot1,
                Qt.MouseButton.LeftButton,
                pos=QPoint(plot1.width() // 2, plot1.height() // 2),
            )
            APP.processEvents()
            self.assertIs(page.plot, plot1)
            self.assertTrue(plot1.is_active())
            self.assertFalse(plot0.is_active())
            self.assertEqual(border_pixels(plot1)[0], "#0078d4")
            self.assertNotEqual(border_pixels(plot0)[0], "#0078d4")

            page.set_plot_layout("single")
            APP.processEvents()
            self.assertNotEqual(border_pixels(page.plot)[0], "#0078d4")
        finally:
            self._dispose(page)

    def test_hover_readout_uses_exact_sample_under_decimation(self):
        plot = WaveformPlot()
        session = WaveformSession(
            normalize_waveform_config({
                "protocol": "firewater",
                "max_points": 5000,
            }))
        try:
            plot.set_session(session)
            plot.resize(700, 360)
            plot.show()
            lines = "".join(
                "{},{}\n".format(index, (index * 7) % 100)
                for index in range(3000)
            )
            session.feed(lines.encode())
            plot.set_visible_points(3000)
            plot.grab()
            info = plot.last_render_info
            self.assertLess(info["points"], 3000)
            rect = plot._content_rect()
            target = 1234
            x = rect.left() + (
                (target - info["start"])
                / max(1e-9, info["end"] - info["start"])
                * rect.width()
            )
            value = float((target * 7) % 100)
            y = rect.bottom() - (
                (value - info["y_min"])
                / max(1e-9, info["y_max"] - info["y_min"])
                * rect.height()
            )
            QTest.mouseMove(plot, QPoint(int(round(x)), int(round(y))))
            APP.processEvents()
            plot.grab()
            readout = plot.hover_readout()
            self.assertIsNotNone(readout)
            self.assertLessEqual(abs(readout["index"] - target), 2)
            expected = float((readout["index"] * 7) % 100)
            self.assertAlmostEqual(readout["value"], expected)
        finally:
            session.cleanup()
            plot.close()
            plot.deleteLater()
            APP.processEvents()

    def test_plot_zoom_pan_and_reset_helpers(self):
        plot = WaveformPlot()
        session = WaveformSession(
            normalize_waveform_config({"protocol": "firewater"}))
        try:
            plot.set_session(session)
            plot.resize(700, 360)
            plot.grab()
            empty_info = plot.last_render_info
            self.assertAlmostEqual(
                empty_info["left"], empty_info["right"], delta=0.01)
            self.assertLessEqual(empty_info["bottom"], 1.01)
            session.feed(
                "".join(f"{i},0\n" for i in range(500)).encode())
            plot.set_visible_points(100)
            plot.grab()
            info = plot.last_render_info
            self.assertAlmostEqual(info["right"], 14.0, delta=0.01)
            self.assertAlmostEqual(info["bottom"], 28.0, delta=0.01)
            self.assertLess(info["left"], 64.0)
            self.assertEqual(info["end"], 500.0)
            self.assertEqual(info["start"], 400.0)
            self.assertTrue(plot.is_following())

            plot.set_auto_y(False)
            plot.set_auto_y(True)
            plot.set_frozen(True)
            session.feed(b"1,2\n")
            plot.grab()
            self.assertEqual(plot.last_render_info["end"], 500.0)
            plot.reset_view()
            plot.grab()
            self.assertEqual(plot.last_render_info["end"], 501.0)
            plot.set_frozen(False)
            plot.grab()
            self.assertEqual(plot.last_render_info["end"], 501.0)
            plot.reset_view()
            self.assertTrue(plot.is_following())
            plot.grab()
            self.assertEqual(plot.last_render_info["end"], 501.0)

            follow_changes = []
            plot.follow_changed.connect(follow_changes.append)
            wheel = QWheelEvent(
                QPointF(350, 180), QPointF(350, 180),
                QPoint(0, 0), QPoint(0, 120),
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
                Qt.ScrollPhase.NoScrollPhase, False)
            plot.wheelEvent(wheel)
            plot.grab()
            self.assertEqual(follow_changes, [False])
            self.assertFalse(plot.is_following())
            self.assertLess(plot._span, 100.0)
            self.assertLess(
                plot.last_render_info["end"], 501.0)
            plot.reset_view()
            self.assertTrue(plot.is_following())
        finally:
            session.cleanup()
            plot.close()
            plot.deleteLater()


if __name__ == "__main__":
    unittest.main()

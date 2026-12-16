# -*- coding: utf-8 -*-
"""Screenshot recording regressions."""

import os
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import (
    QEventLoop,
    QObject,
    QPoint,
    QRect,
    QSize,
    Qt,
    QThread,
    QTimer,
    Signal,
)
from PySide6.QtGui import QColor, QImage, QPainter, QPixmap
from PySide6.QtMultimedia import QMediaRecorder
from PySide6.QtWidgets import QApplication

from anhutoolbox.app import settings
from anhutoolbox.screenshot import recording as recording_module
from anhutoolbox.screenshot import system_audio as system_audio_module
from anhutoolbox.screenshot.recording import (
    _ASF_AUDIO_MEDIA_GUID,
    _ClickRipple,
    _ClickRippleTracker,
    _click_ripple_color,
    _click_ripple_radius,
    _cursor_anchor,
    _paint_click_ripples,
    _recording_has_audio_track,
    _validate_microphone_device,
    RegionRecorder,
    RecordingSettings,
    RecordingUnavailable,
    _WindowsCursorRenderer,
    _even_sized,
    recording_format_description,
    unique_recording_path,
)
from anhutoolbox.screenshot.recording_hud import RecordingHud
from anhutoolbox.screenshot.system_audio import AudioFormat, SystemAudioError


APP = QApplication.instance() or QApplication([])


class RecordingHudTests(unittest.TestCase):
    def test_border_tracks_recording_region_and_is_click_through(self) -> None:
        region = QRect(100, 100, 320, 200)
        hud = RecordingHud(region)
        border = hud._border

        self.assertIsNotNone(border)
        self.assertEqual(
            border.geometry(),
            QRect(96, 96, 328, 208),
        )
        self.assertTrue(
            border.windowFlags()
            & Qt.WindowType.WindowTransparentForInput
        )

        hud.close()

    def test_border_can_be_disabled(self) -> None:
        hud = RecordingHud(
            QRect(0, 0, 200, 120),
            show_border=False,
        )

        self.assertIsNone(hud._border)

        hud.close()


class _FrameSource:
    def __init__(self) -> None:
        self.index = 0

    def capture(self) -> QImage:
        image = QImage(160, 90, QImage.Format.Format_ARGB32)
        image.fill(QColor(
            (self.index * 17) % 255,
            (self.index * 31) % 255,
            96,
        ))
        self.index += 1
        return image


class _FailingFrameSource:
    def capture(self) -> QImage:
        raise OSError("帧源不可用")


class _TimedFrameSource(_FrameSource):
    def __init__(self) -> None:
        super().__init__()
        self.elapsed_values: list[int] = []

    def set_active_elapsed_ns(self, elapsed_ns: int) -> None:
        self.elapsed_values.append(int(elapsed_ns))


class _FakePointerInput:
    def __init__(
        self,
        *,
        buttons: tuple[bool, bool] = (False, False),
        position: QPoint | None = None,
    ) -> None:
        self.button_state = buttons
        self.position_value = position or QPoint(500, 600)

    def buttons(self) -> tuple[bool, bool]:
        return self.button_state

    def position(self) -> QPoint | None:
        return self.position_value


class _FakeRecordScreen:
    def __init__(self, geometry: QRect, image: QImage) -> None:
        self._geometry = QRect(geometry)
        self._image = image

    def geometry(self) -> QRect:
        return QRect(self._geometry)

    def grabWindow(self, _window_id: int = 0) -> QPixmap:
        return QPixmap.fromImage(self._image)


class _FakeMediaRecorder(QObject):
    recorderStateChanged = Signal(object)
    errorOccurred = Signal(object, str)

    def __init__(
        self,
        state=QMediaRecorder.RecorderState.StoppedState,
        *,
        auto_start: bool = False,
    ) -> None:
        super().__init__()
        self.state = state
        self.auto_start = auto_start
        self.record_calls = 0
        self.stop_calls = 0

    def record(self) -> None:
        self.record_calls += 1
        if self.auto_start:
            self.state = QMediaRecorder.RecorderState.RecordingState
            self.recorderStateChanged.emit(self.state)

    def stop(self) -> None:
        self.stop_calls += 1
        self.state = QMediaRecorder.RecorderState.StoppedState
        self.recorderStateChanged.emit(self.state)

    def duration(self) -> int:
        return 1

    def recorderState(self):
        return self.state


class _FakeVideoInput:
    def __init__(self) -> None:
        self.frames = []

    def sendVideoFrame(self, frame) -> bool:
        self.frames.append(frame)
        return True


class _FakeAudioFormat:
    def __init__(self, valid: bool = True) -> None:
        self.valid = valid

    def isValid(self) -> bool:
        return self.valid


class _FakeAudioDevice:
    def __init__(
        self,
        *,
        null: bool = False,
        channels: int = 1,
        sample_rate: int = 48000,
        format_supported: bool = True,
    ) -> None:
        self.null = null
        self.channels = channels
        self.sample_rate = sample_rate
        self.format_supported = format_supported

    def isNull(self) -> bool:
        return self.null

    def description(self) -> str:
        return "测试麦克风"

    def maximumChannelCount(self) -> int:
        return self.channels

    def maximumSampleRate(self) -> int:
        return self.sample_rate

    def preferredFormat(self) -> _FakeAudioFormat:
        return _FakeAudioFormat()

    def isFormatSupported(self, _format) -> bool:
        return self.format_supported


class _FakeSystemAudioCapture:
    instances: list["_FakeSystemAudioCapture"] = []

    def __init__(
        self,
        raw_path: Path,
        *,
        runtime_error_callback=None,
        endpoint: str = "system",
    ) -> None:
        self.raw_path = Path(raw_path)
        self.runtime_error_callback = runtime_error_callback
        self.endpoint = endpoint
        self.audio_format = AudioFormat(
            sample_rate=48000,
            channels=2,
            block_align=8,
            bits_per_sample=32,
            channel_mask=3,
            sample_kind="float32",
            format_tag=3,
        )
        self.paused: list[bool] = []
        self.stop_calls = 0
        self.discard_calls = 0
        self.stop_error: BaseException | None = None
        self.is_running = False
        self.started_monotonic_ns = 0
        self.instances.append(self)

    def start(
        self,
        *,
        timeout: float = 5.0,
        cancel_event=None,
    ) -> AudioFormat:
        del timeout
        if cancel_event is not None and cancel_event.is_set():
            raise SystemAudioError("系统声音采集启动已取消")
        self.raw_path.write_bytes(
            b"\0" * (self.audio_format.block_align * 48000))
        self.is_running = True
        self.started_monotonic_ns = (
            time.monotonic_ns()
            + (20_000_000 if self.endpoint == "microphone" else 0)
        )
        return self.audio_format

    def set_paused(self, paused: bool) -> None:
        self.paused.append(paused)

    def request_stop(self) -> None:
        self.is_running = False

    def stop(self, timeout: float = 5.0) -> int:
        del timeout
        self.is_running = False
        self.stop_calls += 1
        if self.stop_error is not None:
            raise self.stop_error
        return 48000

    def discard(self, timeout: float = 1.0) -> bool:
        del timeout
        self.discard_calls += 1
        self.is_running = False
        self.raw_path.unlink(missing_ok=True)
        return True


class _StuckEncodingWorker(QThread):
    def __init__(self, release: threading.Event) -> None:
        super().__init__()
        self.release = release
        self.entered = threading.Event()
        self.cancel_requested = False

    def run(self) -> None:
        self.entered.set()
        self.release.wait(3)


class _RecordingCase(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self._temporary.cleanup)
        self.directory = Path(self._temporary.name)

    def _record(
        self,
        output_format: str,
        duration_ms: int,
        *,
        fps: int = 20,
        audio: str = "none",
        warnings: list[str] | None = None,
    ):
        recorder = RegionRecorder(
            QRect(0, 0, 8, 8),
            RecordingSettings(
                self.directory,
                output_format,
                fps,
                "balanced",
                audio,
                0,
                True,
            ),
            frame_source=_FrameSource(),
        )
        finished = []
        failed = []
        loop = QEventLoop()
        recorder.finished.connect(
            lambda path, length: finished.append((path, length)))
        recorder.failed.connect(failed.append)
        if warnings is not None:
            recorder.warning.connect(warnings.append)
        recorder.finished.connect(loop.quit)
        recorder.failed.connect(loop.quit)
        recorder.start()
        QTimer.singleShot(duration_ms, recorder.stop)
        QTimer.singleShot(10000, loop.quit)
        loop.exec()
        APP.processEvents()
        return recorder, finished, failed

    def _prepared_system_audio_recorder(
        self,
        audio: str = "system",
    ) -> RegionRecorder:
        recorder = RegionRecorder(
            QRect(0, 0, 8, 8),
            RecordingSettings(
                self.directory, "MP4", 20, "balanced",
                audio, 0, True),
            frame_source=_FrameSource(),
        )
        recorder._prepare_output()
        temporary = recorder._temporary_path
        self.assertIsNotNone(temporary)
        temporary = Path(temporary)
        recorder._system_audio_video_path = temporary.with_name(
            f"{temporary.stem}.video{temporary.suffix}")
        recorder._system_audio_raw_path = temporary.with_name(
            f"{temporary.stem}.pcm")
        if audio == "system+microphone":
            recorder._microphone_audio_raw_path = temporary.with_name(
                f"{temporary.stem}.microphone.pcm")
        recorder._media_recorder = _FakeMediaRecorder()
        recorder._recording_active = True
        recorder._started_emitted = True
        recorder._clock = time.monotonic_ns() - 200_000_000
        return recorder


class RecordingSettingsTests(unittest.TestCase):
    def test_user_settings_map_to_recording_options(self):
        with tempfile.TemporaryDirectory() as temp:
            settings.init(str(Path(temp, "settings.json")))
            settings.set("screenshot.save_dir", "")
            settings.set("screenshot.record_format", "WMV")
            settings.set("screenshot.record_fps", 25)
            settings.set("screenshot.record_quality", "balanced")
            settings.set("screenshot.record_countdown", 2)
            options = RecordingSettings.from_user_settings(temp)
            self.assertEqual(options.output_dir, Path(temp, "screenshots").resolve())
            self.assertEqual(options.output_format, "WMV")
            self.assertEqual(options.fps, 25)
            self.assertEqual(options.quality, "balanced")
            self.assertEqual(options.countdown, 2)

    def test_user_settings_preserve_system_and_microphone_audio_mode(self):
        with tempfile.TemporaryDirectory() as temp:
            settings.init(str(Path(temp, "settings.json")))
            settings.set(
                "screenshot.record_audio", "system+microphone")
            options = RecordingSettings.from_user_settings(temp)
            self.assertEqual(options.audio, "system+microphone")

    def test_custom_recording_directory_and_bitrate_are_applied(self):
        with tempfile.TemporaryDirectory() as temp:
            settings.init(str(Path(temp, "settings.json")))
            recording_dir = Path(temp) / "recordings"
            settings.set("screenshot.record_follow_save_dir", False)
            settings.set("screenshot.record_dir", str(recording_dir))
            settings.set("screenshot.record_quality", "custom")
            settings.set("screenshot.record_bitrate_kbps", 12_500)
            options = RecordingSettings.from_user_settings(temp)
            self.assertEqual(options.output_dir, recording_dir.resolve())
            self.assertEqual(options.quality, "custom")
            self.assertEqual(options.video_bit_rate, 12_500_000)

            settings.set("screenshot.record_bitrate_kbps", 1)
            self.assertEqual(
                RecordingSettings.from_user_settings(temp).video_bit_rate,
                100_000,
            )
            settings.set("screenshot.record_bitrate_kbps", 999_999)
            self.assertEqual(
                RecordingSettings.from_user_settings(temp).video_bit_rate,
                200_000_000,
            )

    def test_custom_quality_sets_video_bitrate_on_media_recorder(self):
        with tempfile.TemporaryDirectory() as temp:
            recorder = RegionRecorder(
                QRect(0, 0, 80, 60),
                RecordingSettings(
                    Path(temp),
                    "MP4",
                    30,
                    "custom",
                    "none",
                    0,
                    True,
                    video_bit_rate=12_500_000,
                ),
                frame_source=_FrameSource(),
            )
            recorder._prepare_output()
            media_recorder = mock.MagicMock()
            session = mock.MagicMock()
            video_input = mock.MagicMock()
            media_recorder_class = mock.MagicMock(
                return_value=media_recorder,
            )
            media_recorder_class.Quality = QMediaRecorder.Quality
            with mock.patch.object(
                recording_module,
                "QMediaRecorder",
                media_recorder_class,
            ), mock.patch.object(
                recording_module,
                "QMediaCaptureSession",
                return_value=session,
            ), mock.patch.object(
                recording_module,
                "QVideoFrameInput",
                return_value=video_input,
            ):
                recorder._prepare_media_recorder()
            media_recorder.setQuality.assert_called_once_with(
                QMediaRecorder.Quality.NormalQuality,
            )
            media_recorder.setVideoBitRate.assert_called_once_with(
                12_500_000,
            )

    def test_unique_recording_path_uses_timestamp_and_counter(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            stamp = datetime(2026, 12, 14, 10, 20, 30)
            first = unique_recording_path(directory, "MP4", stamp)
            self.assertEqual(first.name, "录屏_20261214_102030.mp4")
            first.touch()
            second = unique_recording_path(directory, "MP4", stamp)
            self.assertEqual(second.name, "录屏_20261214_102030_2.mp4")

    def test_even_sized_frame_trims_one_pixel(self):
        image = QImage(161, 91, QImage.Format.Format_ARGB32)
        trimmed = _even_sized(image)
        self.assertEqual((trimmed.width(), trimmed.height()), (160, 90))

    def test_cursor_anchor_uses_nonzero_hotspot(self):
        self.assertEqual(_cursor_anchor(32, 24, 5, 7), QPoint(37, 31))
        self.assertEqual(
            _cursor_anchor(32, 24, 999, -4), QPoint(63, 24))

    def test_microphone_device_capabilities_are_checked(self):
        self.assertEqual(
            _validate_microphone_device(_FakeAudioDevice()),
            "测试麦克风",
        )
        with self.assertRaisesRegex(
            RecordingUnavailable, "未找到可用的麦克风"
        ):
            _validate_microphone_device(_FakeAudioDevice(null=True))
        with self.assertRaisesRegex(
            RecordingUnavailable, "没有可用的输入通道"
        ):
            _validate_microphone_device(_FakeAudioDevice(channels=0))
        with self.assertRaisesRegex(
            RecordingUnavailable, "不支持录制所需的音频格式"
        ):
            _validate_microphone_device(
                _FakeAudioDevice(format_supported=False))

    def test_container_audio_stream_probe(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            silent_mp4 = directory / "silent.mp4"
            silent_mp4.write_bytes(b"\x00\x00\x00\x18ftypisom")
            audio_mp4 = directory / "audio.mp4"
            audio_mp4.write_bytes(
                b"\x00\x00\x00\x18ftypisom" + b"mp4a")
            silent_wmv = directory / "silent.wmv"
            silent_wmv.write_bytes(b"\x30\x26\xb2\x75")
            audio_wmv = directory / "audio.wmv"
            audio_wmv.write_bytes(
                b"\x30\x26\xb2\x75" + _ASF_AUDIO_MEDIA_GUID)
            self.assertFalse(
                _recording_has_audio_track(silent_mp4, "MP4"))
            self.assertTrue(
                _recording_has_audio_track(audio_mp4, "MP4"))
            self.assertFalse(
                _recording_has_audio_track(silent_wmv, "WMV"))
            self.assertTrue(
                _recording_has_audio_track(audio_wmv, "WMV"))

    def test_wmv_description_names_the_actual_backend_risk(self):
        description = recording_format_description("WMV")
        self.assertIn("ASF", description)
        self.assertIn("H.264", description)
        self.assertIn("WMV9", description)

    def test_click_ripple_setting_defaults_on_and_can_be_disabled(self):
        with tempfile.TemporaryDirectory() as temp:
            settings.init(str(Path(temp, "settings.json")))
            self.assertTrue(
                RecordingSettings.from_user_settings(temp).click_ripple)
            settings.set("screenshot.record_click_ripple", False)
            self.assertFalse(
                RecordingSettings.from_user_settings(temp).click_ripple)

    def test_click_ripple_tracker_detects_rising_edges_only(self):
        pointer = _FakePointerInput(position=QPoint(500, 600))
        tracker = _ClickRippleTracker(
            pointer_input=pointer,
            duration_ns=500_000_000,
        )
        self.assertEqual(tracker.sample(0), ())
        pointer.button_state = (True, False)
        ripples = tracker.sample(100_000_000)
        self.assertEqual(len(ripples), 1)
        self.assertEqual(ripples[0].button, "left")
        self.assertEqual(ripples[0].position, QPoint(500, 600))
        self.assertEqual(ripples[0].started_ns, 100_000_000)
        # A held button must not create a ripple on every captured frame.
        self.assertEqual(tracker.sample(120_000_000), ripples)
        pointer.button_state = (True, True)
        ripples = tracker.sample(150_000_000)
        self.assertEqual(
            [ripple.button for ripple in ripples],
            ["left", "right"],
        )
        left = _click_ripple_color("left")
        right = _click_ripple_color("right")
        self.assertGreater(left.blue(), left.red())
        self.assertGreater(right.red(), right.blue())
        self.assertGreaterEqual(
            _click_ripple_radius(0.5, 34.0, scale=2.0),
            2.0 * _click_ripple_radius(0.5, 34.0),
        )

    def test_click_ripple_ignores_buttons_held_before_first_frame(self):
        pointer = _FakePointerInput(
            buttons=(True, True),
            position=QPoint(10, 20),
        )
        tracker = _ClickRippleTracker(pointer_input=pointer)
        self.assertEqual(tracker.sample(0), ())
        self.assertEqual(tracker.sample(100_000_000), ())

    def test_click_ripple_uses_active_time_and_expires(self):
        pointer = _FakePointerInput(position=QPoint(50, 60))
        tracker = _ClickRippleTracker(
            pointer_input=pointer,
            duration_ns=400_000_000,
        )
        tracker.sample(0)
        pointer.button_state = (True, False)
        initial = tracker.sample(100_000_000)
        self.assertEqual(len(initial), 1)
        # The recorder supplies active elapsed time. While paused no frame
        # samples this value, and after resume only post-pause time counts.
        resumed = tracker.sample(150_000_000)
        self.assertGreater(
            _click_ripple_radius(
                50_000_000 / initial[0].duration_ns,
                initial[0].max_radius,
            ),
            _click_ripple_radius(0.0, initial[0].max_radius),
        )
        self.assertEqual(len(resumed), 1)
        self.assertEqual(tracker.sample(500_000_000), ())

    def test_click_ripple_render_expands_and_distinguishes_buttons(self):
        duration_ns = 500_000_000

        def render(button: str, elapsed_ns: int) -> QImage:
            image = QImage(160, 160, QImage.Format.Format_ARGB32)
            image.fill(QColor(0, 0, 0, 0))
            painter = QPainter(image)
            ripple = _ClickRipple(
                button=button,
                position=QPoint(90, 100),
                started_ns=0,
                duration_ns=duration_ns,
                max_radius=34.0,
            )
            _paint_click_ripples(
                painter,
                [ripple],
                QPoint(10, 20),
                elapsed_ns,
                scale=2.0,
            )
            painter.end()
            return image

        def colored_bounds(image: QImage) -> tuple[int, int, int, int]:
            points = [
                (x, y)
                for y in range(image.height())
                for x in range(image.width())
                if image.pixelColor(x, y).alpha() > 8
            ]
            self.assertTrue(points)
            xs = [point[0] for point in points]
            ys = [point[1] for point in points]
            return min(xs), min(ys), max(xs), max(ys)

        early = render("left", 40_000_000)
        later = render("left", 250_000_000)
        early_box = colored_bounds(early)
        later_box = colored_bounds(later)
        self.assertGreater(
            later_box[2] - later_box[0],
            early_box[2] - early_box[0],
        )
        left_pixel = early.pixelColor(80, 80)
        right_pixel = render("right", 40_000_000).pixelColor(80, 80)
        self.assertGreater(left_pixel.blue(), left_pixel.red())
        self.assertGreater(right_pixel.red(), right_pixel.blue())

    def test_frame_source_draws_ripples_in_captured_pixels(self):
        screen_image = QImage(200, 160, QImage.Format.Format_ARGB32)
        screen_image.fill(QColor(12, 18, 24))
        pointer = _FakePointerInput(position=QPoint(150, 140))
        tracker = _ClickRippleTracker(pointer_input=pointer)
        source = recording_module.QScreenFrameSource(
            QRect(120, 120, 80, 60),
            record_cursor=False,
            click_ripple=False,
            screen=_FakeRecordScreen(QRect(100, 100, 200, 160), screen_image),
        )
        source._physical_origin = QPoint(100, 100)
        source._ripple_tracker = tracker
        source.set_active_elapsed_ns(0)
        source.capture()
        pointer.button_state = (True, False)
        source.set_active_elapsed_ns(100_000_000)
        image = source.capture()
        highlight = image.pixelColor(30, 20)
        self.assertGreater(highlight.blue(), highlight.red())
        self.assertGreater(highlight.alpha(), 0)

    def test_recorder_passes_pause_aware_elapsed_to_frame_source(self):
        source = _TimedFrameSource()
        with tempfile.TemporaryDirectory() as temp:
            recorder = RegionRecorder(
                QRect(0, 0, 8, 8),
                RecordingSettings(
                    Path(temp), "GIF", 10, "high",
                    "none", 0, True, click_ripple=True),
                frame_source=source,
            )
        recorder._clock = 1_000_000
        recorder._paused = True
        recorder._pause_started_ns = 3_000_000
        captured = recorder._capture_image()
        self.assertEqual(captured.size(), QSize(160, 90))
        self.assertEqual(source.elapsed_values[-1], 2_000_000)

    def test_video_and_gif_paths_stamp_pause_aware_ripple_clock(self):
        with tempfile.TemporaryDirectory() as temp:
            source = _TimedFrameSource()
            recorder = RegionRecorder(
                QRect(0, 0, 8, 8),
                RecordingSettings(
                    Path(temp), "MP4", 20, "balanced",
                    "none", 0, True, click_ripple=True),
                frame_source=source,
            )
            recorder._clock = 10_000_000
            recorder._paused = True
            recorder._pause_started_ns = 10_050_000
            video_input = _FakeVideoInput()
            recorder._video_input = video_input
            recorder._send_video_frame()
            self.assertEqual(source.elapsed_values[-1], 50_000)
            self.assertEqual(len(video_input.frames), 1)

            recorder._gif_frames.clear()
            recorder._gif_stamps.clear()
            recorder._capture_gif_frame()
            self.assertEqual(source.elapsed_values[-1], 50_000)
            self.assertEqual(len(recorder._gif_frames), 1)


class RecordingBackendTests(_RecordingCase):
    @unittest.skipUnless(sys.platform == "win32", "Windows cursor test")
    def test_cursor_renderer_extracts_alpha_icon(self):
        import ctypes
        from ctypes import wintypes

        renderer = _WindowsCursorRenderer()
        user32 = ctypes.windll.user32
        user32.LoadCursorW.argtypes = [
            wintypes.HINSTANCE,
            ctypes.c_void_p,
        ]
        user32.LoadCursorW.restype = wintypes.HANDLE
        arrow = user32.LoadCursorW(None, ctypes.c_void_p(32512))
        self.assertTrue(arrow)
        rendered = renderer._render_handle(arrow)
        self.assertIsNotNone(rendered)
        image, anchor = rendered
        self.assertEqual(anchor.x(), image.width() // 2)
        self.assertEqual(anchor.y(), image.height() // 2)
        self.assertTrue(
            any(
                image.pixelColor(x, y).alpha()
                for y in range(image.height())
                for x in range(image.width())
            )
        )

    def test_gif_recording_writes_animated_file(self):
        recorder, finished, failed = self._record(
            "GIF", 360, fps=10)
        self.assertEqual(failed, [])
        self.assertEqual(len(finished), 1)
        path, duration = finished[0]
        self.assertTrue(Path(path).is_file())
        self.assertGreater(duration, 150)
        self.assertGreater(recorder._gif_bytes, 0)
        from PIL import Image

        with Image.open(path) as image:
            self.assertGreaterEqual(image.n_frames, 2)

    def test_gif_pause_excludes_paused_interval(self):
        recorder = RegionRecorder(
            QRect(0, 0, 8, 8),
            RecordingSettings(
                self.directory, "GIF", 10, "high", "none", 0, True),
            frame_source=_FrameSource(),
        )
        paused = []
        finished = []
        recorder.paused_changed.connect(paused.append)
        recorder.finished.connect(
            lambda path, duration: finished.append((path, duration)))
        recorder.start()
        self.assertTrue(recorder.pause())
        recorder._pause_started_ns -= 5_000_000_000
        old_clock = recorder._clock
        self.assertTrue(recorder.resume())
        self.assertGreaterEqual(recorder._clock - old_clock, 4_900_000_000)
        self.assertEqual(paused, [True, False])
        self.assertTrue(recorder.is_recording)
        failed = []
        loop = QEventLoop()
        recorder.failed.connect(failed.append)
        recorder.finished.connect(loop.quit)
        recorder.failed.connect(loop.quit)
        recorder.stop()
        QTimer.singleShot(5000, loop.quit)
        loop.exec()
        APP.processEvents()
        self.assertEqual(failed, [])
        self.assertEqual(len(finished), 1)
        self.assertGreaterEqual(finished[0][1], 1)

    def test_cancel_discards_output_without_result_signals(self):
        recorder = RegionRecorder(
            QRect(0, 0, 8, 8),
            RecordingSettings(
                self.directory, "GIF", 10, "high", "none", 0, True),
            frame_source=_FrameSource(),
        )
        results = []
        recorder.finished.connect(
            lambda path, duration: results.append((path, duration)))
        recorder.failed.connect(results.append)
        recorder.start()
        recorder.cancel()
        self.assertEqual(results, [])
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_countdown_waits_before_capture(self):
        recorder = RegionRecorder(
            QRect(0, 0, 8, 8),
            RecordingSettings(
                self.directory, "GIF", 10, "high", "none", 2, True),
            frame_source=_FrameSource(),
        )
        signals = []
        recorder.countdown.connect(
            lambda value: signals.append(("countdown", value)))
        recorder.started.connect(
            lambda: signals.append(("started", 0)))
        recorder.start()
        self.assertEqual(signals, [("countdown", 2)])
        self.assertFalse(recorder.output_path.exists())
        recorder._on_countdown_tick()
        recorder._on_countdown_tick()
        self.assertEqual(signals[-1], ("started", 0))
        recorder.cancel()

    def test_countdown_stop_reports_single_terminal_failure(self):
        recorder = RegionRecorder(
            QRect(0, 0, 8, 8),
            RecordingSettings(
                self.directory, "GIF", 10, "high", "none", 2, True),
            frame_source=_FrameSource(),
        )
        finished = []
        failed = []
        recorder.finished.connect(
            lambda path, duration: finished.append((path, duration)))
        recorder.failed.connect(failed.append)
        recorder.start()
        recorder.stop()
        APP.processEvents()
        self.assertEqual(finished, [])
        self.assertEqual(failed, ["已取消录屏"])
        self.assertFalse(recorder._countdown_timer.isActive())
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_frame_source_error_fails_video_without_output(self):
        recorder = RegionRecorder(
            QRect(0, 0, 8, 8),
            RecordingSettings(
                self.directory, "MP4", 20, "high", "none", 0, True),
            frame_source=_FailingFrameSource(),
        )
        fake = _FakeMediaRecorder(
            QMediaRecorder.RecorderState.RecordingState)
        recorder._media_recorder = fake
        recorder._recording_active = True
        recorder._video_ready = True
        failed = []
        finished = []
        recorder.failed.connect(failed.append)
        recorder.finished.connect(
            lambda path, duration: finished.append((path, duration)))
        recorder._on_frame_tick()
        APP.processEvents()
        self.assertEqual(failed, ["帧源不可用"])
        self.assertEqual(finished, [])
        self.assertEqual(fake.stop_calls, 1)
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_frame_source_error_fails_gif_without_output(self):
        recorder = RegionRecorder(
            QRect(0, 0, 8, 8),
            RecordingSettings(
                self.directory, "GIF", 10, "high", "none", 0, True),
            frame_source=_FailingFrameSource(),
        )
        failed = []
        recorder.failed.connect(failed.append)
        recorder.start()
        self.assertEqual(failed, ["帧源不可用"])
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_encoder_startup_timeout_fails_and_stops_backend(self):
        recorder = RegionRecorder(
            QRect(0, 0, 8, 8),
            RecordingSettings(
                self.directory, "MP4", 20, "high", "none", 0, True),
            frame_source=_FrameSource(),
        )
        fake = _FakeMediaRecorder(
            QMediaRecorder.RecorderState.RecordingState)
        recorder._media_recorder = fake
        recorder._startup_timer.setInterval(20)
        failed = []
        timer_active_on_failure = []
        loop = QEventLoop()
        recorder.failed.connect(failed.append)
        recorder.failed.connect(
            lambda _message: timer_active_on_failure.append(
                recorder._startup_timer.isActive()))
        recorder.failed.connect(loop.quit)
        recorder._begin_capture()
        self.assertTrue(recorder._startup_timer.isActive())
        QTimer.singleShot(1000, loop.quit)
        loop.exec()
        APP.processEvents()
        self.assertEqual(failed, ["录屏编码器启动超时"])
        self.assertEqual(fake.stop_calls, 1)
        self.assertEqual(timer_active_on_failure, [False])

    def test_stop_before_encoder_started_never_publishes(self):
        recorder = RegionRecorder(
            QRect(0, 0, 8, 8),
            RecordingSettings(
                self.directory, "MP4", 20, "high", "none", 0, True),
            frame_source=_FrameSource(),
        )
        recorder._prepare_output()
        recorder._media_recorder = _FakeMediaRecorder(
            QMediaRecorder.RecorderState.RecordingState)
        failed = []
        finished = []
        recorder.failed.connect(failed.append)
        recorder.finished.connect(
            lambda path, duration: finished.append((path, duration)))
        recorder._begin_capture()
        recorder.stop()
        APP.processEvents()
        self.assertEqual(failed, ["录屏编码器尚未开始，已停止"])
        self.assertEqual(finished, [])
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_gif_encoding_runs_off_ui_thread(self):
        entered = threading.Event()
        release = threading.Event()
        original_encode = recording_module._encode_gif_frames

        def slow_encode(frames, durations, path):
            entered.set()
            if not release.wait(2):
                raise RuntimeError("测试编码未释放")
            original_encode(frames, durations, path)

        recorder = RegionRecorder(
            QRect(0, 0, 8, 8),
            RecordingSettings(
                self.directory, "GIF", 10, "high", "none", 0, True),
            frame_source=_FrameSource(),
        )
        finished = []
        failed = []
        loop = QEventLoop()
        recorder.finished.connect(
            lambda path, duration: finished.append((path, duration)))
        recorder.failed.connect(failed.append)
        recorder.finished.connect(loop.quit)
        recorder.failed.connect(loop.quit)
        with mock.patch.object(
            recording_module,
            "_encode_gif_frames",
            side_effect=slow_encode,
        ):
            recorder.start()
            started = time.monotonic()
            recorder.stop()
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, 0.15)
            self.assertTrue(entered.wait(1))
            release.set()
            QTimer.singleShot(5000, loop.quit)
            loop.exec()
            APP.processEvents()
        self.assertEqual(failed, [])
        self.assertEqual(len(finished), 1)
        self.assertTrue(Path(finished[0][0]).is_file())

    def test_gif_memory_cap_accounts_for_encoder_copy(self):
        recorder = RegionRecorder(
            QRect(0, 0, 8, 8),
            RecordingSettings(
                self.directory, "GIF", 10, "high", "none", 0, True),
            frame_source=_FrameSource(),
        )
        warnings = []
        finished = []
        failed = []
        loop = QEventLoop()
        recorder.warning.connect(warnings.append)
        recorder.finished.connect(
            lambda path, duration: finished.append((path, duration)))
        recorder.failed.connect(failed.append)
        recorder.finished.connect(loop.quit)
        recorder.failed.connect(loop.quit)
        recorder.start()
        recorder._frame_timer.stop()
        recorder._gif_frames.clear()
        recorder._gif_stamps.clear()
        recorder._gif_bytes = 0
        with mock.patch.object(
            recording_module, "_MAX_GIF_MEMORY_BYTES", 150_000):
            recorder._capture_gif_frame()
            recorder._capture_gif_frame()
        QTimer.singleShot(5000, loop.quit)
        loop.exec()
        APP.processEvents()
        self.assertEqual(failed, [])
        self.assertEqual(len(finished), 1)
        self.assertEqual(len(warnings), 1)
        self.assertIn("内存上限", warnings[0])

    def test_gif_resume_hitting_memory_cap_does_not_restart_frame_timer(self):
        recorder = RegionRecorder(
            QRect(0, 0, 8, 8),
            RecordingSettings(
                self.directory, "GIF", 10, "high", "none", 0, True),
            frame_source=_FrameSource(),
        )
        paused = []
        warnings = []
        finished = []
        failed = []
        recorder.paused_changed.connect(paused.append)
        recorder.warning.connect(warnings.append)
        recorder.finished.connect(
            lambda path, duration: finished.append((path, duration)))
        recorder.failed.connect(failed.append)
        recorder.start()
        self.assertTrue(recorder.pause())
        recorder._gif_bytes = recording_module._MAX_GIF_MEMORY_BYTES
        self.assertFalse(recorder.resume())
        self.assertTrue(recorder._gif_encoding)
        self.assertFalse(recorder._frame_timer.isActive())
        self.assertEqual(paused, [True])

        deadline = time.monotonic() + 5
        while not finished and not failed and time.monotonic() < deadline:
            APP.processEvents()
            time.sleep(0.01)
        APP.processEvents()
        self.assertEqual(failed, [])
        self.assertEqual(len(finished), 1)
        self.assertTrue(Path(finished[0][0]).is_file())
        self.assertEqual(len(warnings), 1)
        self.assertIn("内存上限", warnings[0])

    def test_cancel_waits_for_background_gif_worker_and_removes_file(self):
        entered = threading.Event()
        release = threading.Event()
        original_encode = recording_module._encode_gif_frames

        def slow_encode(frames, durations, path):
            entered.set()
            if not release.wait(2):
                raise RuntimeError("测试编码未释放")
            original_encode(frames, durations, path)

        recorder = RegionRecorder(
            QRect(0, 0, 8, 8),
            RecordingSettings(
                self.directory, "GIF", 10, "high", "none", 0, True),
            frame_source=_FrameSource(),
        )
        results = []
        recorder.finished.connect(results.append)
        recorder.failed.connect(results.append)
        with mock.patch.object(
            recording_module,
            "_encode_gif_frames",
            side_effect=slow_encode,
        ):
            recorder.start()
            recorder.stop()
            self.assertTrue(entered.wait(1))
            timer = threading.Timer(0.08, release.set)
            timer.start()
            recorder.cancel()
            timer.join()
            APP.processEvents()
        self.assertEqual(results, [])
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_missing_microphone_stream_emits_warning(self):
        recorder = RegionRecorder(
            QRect(0, 0, 8, 8),
            RecordingSettings(
                self.directory, "MP4", 20, "high", "microphone", 0, True),
            frame_source=_FrameSource(),
        )
        warnings = []
        recorder.warning.connect(warnings.append)
        temporary = self.directory / "silent.mp4"
        temporary.write_bytes(b"\x00\x00\x00\x18ftypisom")
        recorder._temporary_path = temporary
        recorder._warn_if_microphone_audio_missing()
        self.assertEqual(len(warnings), 1)
        self.assertIn("未检测到麦克风音频流", warnings[0])
        temporary.write_bytes(
            b"\x00\x00\x00\x18ftypisom" + b"mp4a")
        recorder._warn_if_microphone_audio_missing()
        self.assertEqual(len(warnings), 1)

    def test_video_publish_surfaces_missing_microphone_stream(self):
        recorder = RegionRecorder(
            QRect(0, 0, 8, 8),
            RecordingSettings(
                self.directory, "MP4", 20, "high", "microphone", 0, True),
            frame_source=_FrameSource(),
        )
        recorder._prepare_output()
        recorder._temporary_path.write_bytes(
            b"\x00\x00\x00\x18ftypisom")
        recorder._media_recorder = _FakeMediaRecorder(
            QMediaRecorder.RecorderState.RecordingState)
        recorder._recording_active = True
        recorder._started_emitted = True
        warnings = []
        finished = []
        recorder.warning.connect(warnings.append)
        recorder.finished.connect(
            lambda path, duration: finished.append((path, duration)))
        recorder._finish_video()
        self.assertEqual(len(warnings), 1)
        self.assertIn("未检测到麦克风音频流", warnings[0])
        self.assertEqual(len(finished), 1)
        self.assertTrue(Path(finished[0][0]).is_file())

    def test_system_audio_unavailable_fails_explicitly(self):
        recorder = RegionRecorder(
            QRect(0, 0, 8, 8),
            RecordingSettings(
                self.directory, "MP4", 20, "high", "system", 0, True),
            frame_source=_FrameSource(),
        )
        with mock.patch(
            "anhutoolbox.screenshot.system_audio.system_audio_available",
            return_value=False,
        ):
            with self.assertRaisesRegex(
                RecordingUnavailable, "未找到可用的系统音频输出设备"
            ):
                recorder.start()
        recorder.cancel()

    def test_system_audio_runtime_failure_preserves_video_before_finished(self):
        recorder = self._prepared_system_audio_recorder()
        video = b"\x00\x00\x00\x18ftypisom-runtime-fallback"
        recorder._system_audio_video_path.write_bytes(video)
        recorder._system_audio_raw_path.write_bytes(b"partial-audio")
        events = []
        recorder.warning.connect(
            lambda message: events.append(("warning", message)))
        recorder.finished.connect(
            lambda path, _duration: events.append(("finished", path)))

        recorder._on_system_audio_runtime_error("设备已断开")
        recorder._finish_video()
        APP.processEvents()

        self.assertEqual(
            [event[0] for event in events],
            ["warning", "finished"],
        )
        self.assertIn("设备已断开", events[0][1])
        self.assertIn("无声录屏", events[0][1])
        final_path = Path(events[1][1])
        self.assertEqual(final_path.read_bytes(), video)
        self.assertFalse(recorder._system_audio_raw_path.exists())
        self.assertFalse(recorder._system_audio_video_path.exists())
        self.assertEqual(
            [path.name for path in self.directory.iterdir()],
            [final_path.name],
        )

    def test_system_audio_stop_timeout_publishes_video_only(self):
        recorder = self._prepared_system_audio_recorder()
        video = b"\x00\x00\x00\x18ftypisom-stop-timeout"
        recorder._system_audio_video_path.write_bytes(video)
        capture = _FakeSystemAudioCapture(
            recorder._system_audio_raw_path)
        capture.start()
        capture.request_stop = lambda: None
        recorder._system_audio_capture = capture
        recorder._system_audio_format = capture.audio_format
        events = []
        recorder.warning.connect(
            lambda message: events.append(("warning", message)))
        recorder.finished.connect(
            lambda path, _duration: events.append(("finished", path)))

        recorder._finish_video()
        self.assertTrue(recorder._system_audio_stopping)
        recorder._system_audio_stop_deadline_ns = 0
        recorder._poll_system_audio_stop()
        APP.processEvents()

        self.assertEqual(
            [event[0] for event in events],
            ["warning", "finished"],
        )
        self.assertIn("停止系统声音采集超时", events[0][1])
        final_path = Path(events[1][1])
        self.assertEqual(final_path.read_bytes(), video)
        self.assertEqual(
            [path.name for path in self.directory.iterdir()],
            [final_path.name],
        )

    def test_system_audio_start_uses_capture_clock(self):
        recorder = RegionRecorder(
            QRect(0, 0, 8, 8),
            RecordingSettings(
                self.directory, "MP4", 20, "balanced",
                "system", 0, True),
            frame_source=_FrameSource(),
        )
        capture = _FakeSystemAudioCapture(self.directory / "clock.pcm")
        started_ns = 1_234_567_890
        capture.is_running = True
        capture.started_monotonic_ns = started_ns
        recorder._system_audio_starting_capture = capture
        recorder._system_audio_start_result = {
            "done": True,
            "format": capture.audio_format,
        }
        recorder._poll_system_audio_start()
        self.assertEqual(recorder._clock, started_ns)
        self.assertIs(recorder._system_audio_capture, capture)
        self.assertTrue(recorder._started_emitted)
        recorder.cancel()
        APP.processEvents()

    def test_cancel_retires_stuck_system_audio_worker(self):
        release = threading.Event()
        worker = _StuckEncodingWorker(release)
        worker.start()
        self.assertTrue(worker.entered.wait(1))
        recorder = RegionRecorder(
            QRect(0, 0, 8, 8),
            RecordingSettings(
                self.directory, "MP4", 20, "balanced",
                "none", 0, True),
            frame_source=_FrameSource(),
        )
        recorder._system_audio_worker = worker
        recorder._system_audio_encoding = True
        try:
            started = time.monotonic()
            recorder.cancel()
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, 0.8)
            self.assertTrue(worker.isRunning())
            self.assertIn(
                id(worker),
                recording_module._RETIRED_RECORDING_WORKERS,
            )
        finally:
            release.set()
            worker.wait(1000)
        recording_module._sweep_retired_recording_workers()
        APP.processEvents()
        self.assertNotIn(
            id(worker),
            recording_module._RETIRED_RECORDING_WORKERS,
        )

    def test_failure_retires_stuck_system_audio_worker(self):
        release = threading.Event()
        worker = _StuckEncodingWorker(release)
        worker.start()
        self.assertTrue(worker.entered.wait(1))
        recorder = RegionRecorder(
            QRect(0, 0, 8, 8),
            RecordingSettings(
                self.directory, "MP4", 20, "balanced",
                "none", 0, True),
            frame_source=_FrameSource(),
        )
        failed = []
        recorder.failed.connect(failed.append)
        recorder._system_audio_worker = worker
        recorder._system_audio_encoding = True
        try:
            started = time.monotonic()
            recorder._finish_failure("模拟编码失败")
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, 0.8)
            self.assertTrue(worker.isRunning())
            self.assertIn(
                id(worker),
                recording_module._RETIRED_RECORDING_WORKERS,
            )
            self.assertEqual(failed, ["模拟编码失败"])
        finally:
            release.set()
            worker.wait(1000)
        recording_module._sweep_retired_recording_workers()
        APP.processEvents()
        self.assertNotIn(
            id(worker),
            recording_module._RETIRED_RECORDING_WORKERS,
        )

    @unittest.skipUnless(sys.platform == "win32", "Windows audio test")
    def test_system_audio_recording_writes_video_and_audio(self):
        from anhutoolbox.screenshot.system_audio import (
            media_streams,
            system_audio_available,
        )

        if not system_audio_available():
            self.skipTest("当前没有可用的默认播放设备")
        _recorder, finished, failed = self._record(
            "MP4", 650, audio="system")
        self.assertEqual(failed, [])
        self.assertEqual(len(finished), 1)
        path, duration = finished[0]
        output_path = Path(path)
        self.assertTrue(output_path.is_file())
        self.assertGreater(output_path.stat().st_size, 300)
        self.assertGreater(duration, 100)
        codec_types = {
            stream.codec_type for stream in media_streams(output_path)
        }
        self.assertEqual(codec_types, {0, 1})
        self.assertEqual(
            [candidate.name for candidate in self.directory.iterdir()],
            [output_path.name],
        )

    @unittest.skipUnless(sys.platform == "win32", "Windows audio test")
    def test_system_audio_wmv_recording_writes_video_and_audio(self):
        from anhutoolbox.screenshot.system_audio import (
            media_streams,
            system_audio_available,
        )

        if not system_audio_available():
            self.skipTest("当前没有可用的默认播放设备")
        _recorder, finished, failed = self._record(
            "WMV", 650, audio="system")
        self.assertEqual(failed, [])
        self.assertEqual(len(finished), 1)
        output_path = Path(finished[0][0])
        self.assertTrue(output_path.is_file())
        self.assertGreater(output_path.stat().st_size, 300)
        codec_types = {
            stream.codec_type for stream in media_streams(output_path)
        }
        self.assertEqual(codec_types, {0, 1})
        self.assertEqual(
            [candidate.name for candidate in self.directory.iterdir()],
            [output_path.name],
        )

    @unittest.skipUnless(sys.platform == "win32", "Windows audio test")
    def test_system_audio_pause_resume_controls_capture(self):
        from anhutoolbox.screenshot.system_audio import media_streams

        _FakeSystemAudioCapture.instances.clear()
        with mock.patch.object(
            system_audio_module,
            "system_audio_available",
            return_value=True,
        ), mock.patch.object(
            system_audio_module,
            "SystemAudioCapture",
            _FakeSystemAudioCapture,
        ):
            recorder = RegionRecorder(
                QRect(0, 0, 8, 8),
                RecordingSettings(
                    self.directory, "MP4", 20, "balanced",
                    "system", 0, True),
                frame_source=_FrameSource(),
            )
            started = []
            finished = []
            failed = []
            start_loop = QEventLoop()
            stop_loop = QEventLoop()
            recorder.started.connect(lambda: started.append(True))
            recorder.started.connect(start_loop.quit)
            recorder.finished.connect(
                lambda path, duration: finished.append((path, duration)))
            recorder.failed.connect(failed.append)
            recorder.finished.connect(stop_loop.quit)
            recorder.failed.connect(stop_loop.quit)
            recorder.start()
            QTimer.singleShot(5000, start_loop.quit)
            start_loop.exec()
            self.assertEqual(started, [True])
            self.assertTrue(recorder.pause())
            time.sleep(0.05)
            self.assertTrue(recorder.resume())
            QTimer.singleShot(250, recorder.stop)
            QTimer.singleShot(10000, stop_loop.quit)
            stop_loop.exec()
            APP.processEvents()

        self.assertEqual(failed, [])
        self.assertEqual(len(finished), 1)
        capture = _FakeSystemAudioCapture.instances[-1]
        self.assertEqual(capture.paused, [True, False])
        self.assertEqual(capture.stop_calls, 1)
        output_path = Path(finished[0][0])
        self.assertEqual(
            {stream.codec_type for stream in media_streams(output_path)},
            {0, 1},
        )
        self.assertEqual(
            [candidate.name for candidate in self.directory.iterdir()],
            [output_path.name],
        )

    @unittest.skipUnless(sys.platform == "win32", "Windows audio test")
    def test_system_audio_capture_start_failure_cleans_up(self):
        _FakeSystemAudioCapture.instances.clear()

        def fail_start(_capture, **_kwargs):
            raise SystemAudioError("模拟设备不可用")

        with mock.patch.object(
            system_audio_module,
            "system_audio_available",
            return_value=True,
        ), mock.patch.object(
            system_audio_module,
            "SystemAudioCapture",
            _FakeSystemAudioCapture,
        ), mock.patch.object(
            _FakeSystemAudioCapture,
            "start",
            fail_start,
        ):
            _recorder, finished, failed = self._record(
                "MP4", 300, audio="system")
        self.assertEqual(finished, [])
        self.assertEqual(
            failed, ["无法启动系统声音录制：模拟设备不可用"])
        self.assertEqual(list(self.directory.iterdir()), [])

    @unittest.skipUnless(sys.platform == "win32", "Windows audio test")
    def test_system_audio_mux_failure_does_not_publish_output(self):
        _FakeSystemAudioCapture.instances.clear()
        with mock.patch.object(
            system_audio_module,
            "system_audio_available",
            return_value=True,
        ), mock.patch.object(
            system_audio_module,
            "SystemAudioCapture",
            _FakeSystemAudioCapture,
        ), mock.patch.object(
            system_audio_module,
            "combine_system_audio",
            side_effect=SystemAudioError("模拟封装失败"),
        ):
            _recorder, finished, failed = self._record(
                "MP4", 300, audio="system")
        self.assertEqual(finished, [])
        self.assertEqual(
            failed, ["保存系统声音失败：模拟封装失败"])
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_cancel_system_audio_recording_removes_sidecar_files(self):
        _FakeSystemAudioCapture.instances.clear()
        with mock.patch.object(
            system_audio_module,
            "system_audio_available",
            return_value=True,
        ), mock.patch.object(
            system_audio_module,
            "SystemAudioCapture",
            _FakeSystemAudioCapture,
        ):
            recorder = RegionRecorder(
                QRect(0, 0, 8, 8),
                RecordingSettings(
                    self.directory, "MP4", 20, "balanced",
                    "system", 0, True),
                frame_source=_FrameSource(),
            )
            results = []
            start_loop = QEventLoop()
            recorder.finished.connect(
                lambda path, duration: results.append((path, duration)))
            recorder.failed.connect(results.append)
            recorder.started.connect(start_loop.quit)
            recorder.start()
            QTimer.singleShot(5000, start_loop.quit)
            start_loop.exec()
            raw_path = recorder._system_audio_raw_path
            self.assertIsNotNone(raw_path)
            self.assertTrue(raw_path.is_file())
            recorder.cancel()
            APP.processEvents()
        self.assertEqual(results, [])
        self.assertEqual(
            _FakeSystemAudioCapture.instances[-1].discard_calls, 1)
        self.assertEqual(list(self.directory.iterdir()), [])

    @unittest.skipUnless(sys.platform == "win32", "Windows audio test")
    def test_dual_audio_pause_resume_controls_both_captures_and_mixes_tracks(
        self,
    ):
        _FakeSystemAudioCapture.instances.clear()
        combined_tracks = []

        def fake_combine(
            video_path,
            _raw_path,
            _audio_format,
            _duration_ms,
            output_path,
            _output_format,
            *,
            audio_tracks=None,
            scratch_prefix=None,
        ):
            del scratch_prefix
            tracks = tuple(audio_tracks or ())
            combined_tracks.append(tracks)
            Path(output_path).write_bytes(
                Path(video_path).read_bytes() + b"mp4a")

        with mock.patch.object(
            system_audio_module,
            "system_audio_available",
            return_value=True,
        ), mock.patch.object(
            system_audio_module,
            "SystemAudioCapture",
            _FakeSystemAudioCapture,
        ), mock.patch.object(
            system_audio_module,
            "combine_system_audio",
            side_effect=fake_combine,
        ):
            recorder = RegionRecorder(
                QRect(0, 0, 8, 8),
                RecordingSettings(
                    self.directory, "MP4", 20, "balanced",
                    "system+microphone", 0, True),
                frame_source=_FrameSource(),
            )
            started = []
            finished = []
            failed = []
            warnings = []
            start_loop = QEventLoop()
            stop_loop = QEventLoop()
            recorder.started.connect(lambda: started.append(True))
            recorder.started.connect(start_loop.quit)
            recorder.finished.connect(
                lambda path, duration: finished.append((path, duration)))
            recorder.failed.connect(failed.append)
            recorder.warning.connect(warnings.append)
            recorder.finished.connect(stop_loop.quit)
            recorder.failed.connect(stop_loop.quit)
            recorder.start()
            QTimer.singleShot(5000, start_loop.quit)
            start_loop.exec()
            self.assertEqual(started, [True])
            self.assertTrue(recorder.pause())
            time.sleep(0.05)
            self.assertTrue(recorder.resume())
            QTimer.singleShot(250, recorder.stop)
            QTimer.singleShot(10000, stop_loop.quit)
            stop_loop.exec()
            APP.processEvents()

        self.assertEqual(failed, [])
        self.assertEqual(len(finished), 1)
        self.assertEqual(
            [capture.endpoint for capture in _FakeSystemAudioCapture.instances],
            ["system", "microphone"],
        )
        self.assertEqual(
            [capture.paused for capture in _FakeSystemAudioCapture.instances],
            [[True, False], [True, False]],
        )
        self.assertEqual(
            [capture.stop_calls for capture in
             _FakeSystemAudioCapture.instances],
            [1, 1],
        )
        self.assertEqual(len(combined_tracks), 1)
        self.assertEqual(
            [track.source for track in combined_tracks[0]],
            ["system", "microphone"],
        )
        self.assertEqual(warnings, [])
        output_path = Path(finished[0][0])
        self.assertEqual(
            [candidate.name for candidate in self.directory.iterdir()],
            [output_path.name],
        )

    @unittest.skipUnless(sys.platform == "win32", "Windows audio test")
    def test_dual_audio_stop_failure_preserves_remaining_track(self):
        _FakeSystemAudioCapture.instances.clear()
        combined_tracks = []

        def fake_combine(
            video_path,
            _raw_path,
            _audio_format,
            _duration_ms,
            output_path,
            _output_format,
            *,
            audio_tracks=None,
            scratch_prefix=None,
        ):
            del scratch_prefix
            combined_tracks.append(tuple(audio_tracks or ()))
            Path(output_path).write_bytes(
                Path(video_path).read_bytes() + b"mp4a")

        with mock.patch.object(
            system_audio_module,
            "system_audio_available",
            return_value=True,
        ), mock.patch.object(
            system_audio_module,
            "SystemAudioCapture",
            _FakeSystemAudioCapture,
        ), mock.patch.object(
            system_audio_module,
            "combine_system_audio",
            side_effect=fake_combine,
        ):
            recorder = RegionRecorder(
                QRect(0, 0, 8, 8),
                RecordingSettings(
                    self.directory, "MP4", 20, "balanced",
                    "system+microphone", 0, True),
                frame_source=_FrameSource(),
            )
            finished = []
            failed = []
            warnings = []
            start_loop = QEventLoop()
            stop_loop = QEventLoop()
            recorder.started.connect(start_loop.quit)
            recorder.finished.connect(
                lambda path, duration: finished.append((path, duration)))
            recorder.failed.connect(failed.append)
            recorder.warning.connect(warnings.append)
            recorder.finished.connect(stop_loop.quit)
            recorder.failed.connect(stop_loop.quit)
            recorder.start()
            QTimer.singleShot(5000, start_loop.quit)
            start_loop.exec()
            microphone = next(
                capture
                for capture in _FakeSystemAudioCapture.instances
                if capture.endpoint == "microphone"
            )
            microphone.stop_error = SystemAudioError("模拟麦克风断开")
            QTimer.singleShot(250, recorder.stop)
            QTimer.singleShot(10000, stop_loop.quit)
            stop_loop.exec()
            APP.processEvents()

        self.assertEqual(failed, [])
        self.assertEqual(len(finished), 1)
        self.assertEqual(len(combined_tracks), 1)
        self.assertEqual(
            [track.source for track in combined_tracks[0]],
            ["system"],
        )
        self.assertTrue(
            any("麦克风停止异常" in message for message in warnings))
        output_path = Path(finished[0][0])
        self.assertEqual(
            [candidate.name for candidate in self.directory.iterdir()],
            [output_path.name],
        )

    @unittest.skipUnless(sys.platform == "win32", "Windows audio test")
    def test_dual_audio_missing_track_warns_and_keeps_the_other(self):
        _FakeSystemAudioCapture.instances.clear()
        combined_tracks = []

        def fake_combine(
            video_path,
            _raw_path,
            _audio_format,
            _duration_ms,
            output_path,
            _output_format,
            *,
            audio_tracks=None,
            scratch_prefix=None,
        ):
            del scratch_prefix
            combined_tracks.append(tuple(audio_tracks or ()))
            Path(output_path).write_bytes(
                Path(video_path).read_bytes() + b"mp4a")

        with mock.patch.object(
            system_audio_module,
            "system_audio_available",
            return_value=True,
        ), mock.patch.object(
            system_audio_module,
            "SystemAudioCapture",
            _FakeSystemAudioCapture,
        ), mock.patch.object(
            system_audio_module,
            "combine_system_audio",
            side_effect=fake_combine,
        ):
            recorder = RegionRecorder(
                QRect(0, 0, 8, 8),
                RecordingSettings(
                    self.directory, "MP4", 20, "balanced",
                    "system+microphone", 0, True),
                frame_source=_FrameSource(),
            )
            finished = []
            failed = []
            warnings = []
            start_loop = QEventLoop()
            stop_loop = QEventLoop()
            recorder.started.connect(start_loop.quit)
            recorder.finished.connect(
                lambda path, duration: finished.append((path, duration)))
            recorder.failed.connect(failed.append)
            recorder.warning.connect(warnings.append)
            recorder.finished.connect(stop_loop.quit)
            recorder.failed.connect(stop_loop.quit)
            recorder.start()
            QTimer.singleShot(5000, start_loop.quit)
            start_loop.exec()
            microphone = next(
                capture
                for capture in _FakeSystemAudioCapture.instances
                if capture.endpoint == "microphone"
            )
            microphone.raw_path.unlink()
            QTimer.singleShot(250, recorder.stop)
            QTimer.singleShot(10000, stop_loop.quit)
            stop_loop.exec()
            APP.processEvents()

        self.assertEqual(failed, [])
        self.assertEqual(len(finished), 1)
        self.assertEqual(len(combined_tracks), 1)
        self.assertEqual(
            [track.source for track in combined_tracks[0]],
            ["system"],
        )
        self.assertTrue(
            any("麦克风未采集到音频数据" in message for message in warnings))
        output_path = Path(finished[0][0])
        self.assertEqual(
            [candidate.name for candidate in self.directory.iterdir()],
            [output_path.name],
        )

    @unittest.skipUnless(sys.platform == "win32", "Windows audio test")
    def test_dual_audio_start_failure_cleans_both_captures(self):
        _FakeSystemAudioCapture.instances.clear()
        original_start = _FakeSystemAudioCapture.start

        def fail_microphone(capture, **kwargs):
            if capture.endpoint == "microphone":
                raise SystemAudioError("模拟麦克风不可用")
            return original_start(capture, **kwargs)

        with mock.patch.object(
            system_audio_module,
            "system_audio_available",
            return_value=True,
        ), mock.patch.object(
            system_audio_module,
            "SystemAudioCapture",
            _FakeSystemAudioCapture,
        ), mock.patch.object(
            _FakeSystemAudioCapture,
            "start",
            fail_microphone,
        ):
            _recorder, finished, failed = self._record(
                "MP4", 300, audio="system+microphone")
        self.assertEqual(finished, [])
        self.assertEqual(
            failed,
            ["无法启动系统声音与麦克风录制：模拟麦克风不可用"],
        )
        for capture in _FakeSystemAudioCapture.instances:
            self.assertGreaterEqual(capture.discard_calls, 1)
            self.assertFalse(capture.is_running)
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_cancel_dual_audio_recording_removes_both_track_files(self):
        _FakeSystemAudioCapture.instances.clear()
        with mock.patch.object(
            system_audio_module,
            "system_audio_available",
            return_value=True,
        ), mock.patch.object(
            system_audio_module,
            "SystemAudioCapture",
            _FakeSystemAudioCapture,
        ):
            recorder = RegionRecorder(
                QRect(0, 0, 8, 8),
                RecordingSettings(
                    self.directory, "MP4", 20, "balanced",
                    "system+microphone", 0, True),
                frame_source=_FrameSource(),
            )
            results = []
            start_loop = QEventLoop()
            recorder.finished.connect(
                lambda path, duration: results.append((path, duration)))
            recorder.failed.connect(results.append)
            recorder.started.connect(start_loop.quit)
            recorder.start()
            QTimer.singleShot(5000, start_loop.quit)
            start_loop.exec()
            recorder.cancel()
            APP.processEvents()
        self.assertEqual(results, [])
        self.assertEqual(
            [capture.discard_calls for capture in
             _FakeSystemAudioCapture.instances],
            [1, 1],
        )
        self.assertEqual(list(self.directory.iterdir()), [])

    @unittest.skipUnless(sys.platform == "win32", "Windows audio test")
    def test_dual_audio_recording_writes_video_and_audio(self):
        from anhutoolbox.screenshot.system_audio import (
            media_streams,
            system_audio_available,
        )

        if not (
            system_audio_available()
            and system_audio_available("microphone")
        ):
            self.skipTest("当前没有可用的系统声音和麦克风设备")
        warnings = []
        _recorder, finished, failed = self._record(
            "MP4", 900, audio="system+microphone", warnings=warnings)
        if failed and "0x80070005" in failed[0]:
            self.skipTest(
                "当前 Windows 隐私权限拒绝访问默认麦克风，"
                "已由确定性失败测试覆盖清理路径")
        self.assertEqual(failed, [])
        self.assertEqual(len(finished), 1)
        output_path = Path(finished[0][0])
        self.assertTrue(output_path.is_file())
        self.assertGreater(output_path.stat().st_size, 300)
        self.assertEqual(
            {stream.codec_type for stream in media_streams(output_path)},
            {0, 1},
        )
        self.assertEqual(
            [candidate.name for candidate in self.directory.iterdir()],
            [output_path.name],
        )

    @unittest.skipUnless(sys.platform == "win32", "Windows encoder test")
    def test_mp4_recording_writes_encoded_file(self):
        _recorder, finished, failed = self._record("MP4", 650)
        self.assertEqual(failed, [])
        self.assertEqual(len(finished), 1)
        path, duration = finished[0]
        self.assertTrue(Path(path).is_file())
        self.assertGreater(Path(path).stat().st_size, 300)
        self.assertGreater(duration, 100)

    @unittest.skipUnless(sys.platform == "win32", "Windows encoder test")
    def test_mp4_pause_and_resume_writes_encoded_file(self):
        recorder = RegionRecorder(
            QRect(0, 0, 8, 8),
            RecordingSettings(
                self.directory, "MP4", 20, "balanced", "none", 0, True),
            frame_source=_FrameSource(),
        )
        finished = []
        failed = []
        paused = []
        loop = QEventLoop()
        recorder.finished.connect(
            lambda path, length: finished.append((path, length)))
        recorder.failed.connect(failed.append)
        recorder.paused_changed.connect(paused.append)
        recorder.finished.connect(loop.quit)
        recorder.failed.connect(loop.quit)
        recorder.start()
        QTimer.singleShot(220, recorder.pause)
        QTimer.singleShot(420, recorder.resume)
        QTimer.singleShot(760, recorder.stop)
        QTimer.singleShot(10000, loop.quit)
        loop.exec()
        APP.processEvents()
        self.assertEqual(failed, [])
        self.assertEqual(paused, [True, False])
        self.assertEqual(len(finished), 1)
        self.assertTrue(Path(finished[0][0]).is_file())

    @unittest.skipUnless(sys.platform == "win32", "Windows encoder test")
    def test_wmv_recording_writes_encoded_file(self):
        warnings = []
        _recorder, finished, failed = self._record(
            "WMV", 650, warnings=warnings)
        self.assertEqual(failed, [])
        self.assertTrue(
            any("ASF/H.264" in warning for warning in warnings))
        self.assertEqual(len(finished), 1)
        path, duration = finished[0]
        self.assertTrue(Path(path).is_file())
        self.assertGreater(Path(path).stat().st_size, 300)
        self.assertGreater(duration, 100)


if __name__ == "__main__":
    unittest.main()

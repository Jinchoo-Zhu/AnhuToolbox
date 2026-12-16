import array
import ctypes
import io
import math
import struct
import tempfile
import threading
import time
import types
import unittest
from unittest import mock
from pathlib import Path

from anhutoolbox.screenshot import system_audio as system_audio_module
from anhutoolbox.screenshot.system_audio import (
    AudioFormat,
    CapturedAudioTrack,
    DualAudioCapture,
    SystemAudioCapture,
    SystemAudioError,
    _TimelineWriter,
    _WaveFormatEx,
    _WaveFormatExtensible,
    _convert_to_pcm16,
    _downmix_weights,
    _encoder_audio_format,
    _guid,
    _parse_wave_format,
    _paused_qpc_before,
    _query_performance_frequency,
    mix_captured_audio,
)


class _AudioFormatTests(unittest.TestCase):
    def test_parse_wave_format_extensible_float(self):
        raw = _WaveFormatExtensible()
        raw.Format.wFormatTag = 0xFFFE
        raw.Format.nChannels = 2
        raw.Format.nSamplesPerSec = 48000
        raw.Format.nAvgBytesPerSec = 384000
        raw.Format.nBlockAlign = 8
        raw.Format.wBitsPerSample = 32
        raw.Format.cbSize = 22
        raw.wValidBitsPerSample = 32
        raw.dwChannelMask = 3
        raw.SubFormat = _guid(
            "00000003-0000-0010-8000-00aa00389b71")
        parsed = _parse_wave_format(
            ctypes.cast(ctypes.pointer(raw), ctypes.c_void_p))
        self.assertEqual(
            parsed,
            AudioFormat(
                sample_rate=48000,
                channels=2,
                block_align=8,
                bits_per_sample=32,
                channel_mask=3,
                sample_kind="float32",
                format_tag=3,
            ),
        )

    def test_parse_wave_format_pcm_and_invalid_values(self):
        raw = _WaveFormatEx(
            1, 1, 44100, 88200, 2, 16, 0)
        parsed = _parse_wave_format(
            ctypes.cast(ctypes.pointer(raw), ctypes.c_void_p))
        self.assertEqual(parsed.sample_kind, "pcm16")
        self.assertEqual(parsed.bytes_per_second, 88200)
        with self.assertRaisesRegex(SystemAudioError, "参数无效"):
            invalid = _WaveFormatEx(
                1, 0, 44100, 88200, 2, 16, 0)
            _parse_wave_format(
                ctypes.cast(ctypes.pointer(invalid), ctypes.c_void_p))
        with self.assertRaisesRegex(SystemAudioError, "不受支持"):
            unsupported = _WaveFormatEx(
                7, 2, 48000, 192000, 4, 16, 0)
            _parse_wave_format(
                ctypes.cast(ctypes.pointer(unsupported), ctypes.c_void_p))

    def test_parse_wave_format_keeps_container_width_for_packed_pcm(self):
        raw = _WaveFormatExtensible()
        raw.Format.wFormatTag = 0xFFFE
        raw.Format.nChannels = 2
        raw.Format.nSamplesPerSec = 48000
        raw.Format.nAvgBytesPerSec = 384000
        raw.Format.nBlockAlign = 8
        raw.Format.wBitsPerSample = 32
        raw.Format.cbSize = 22
        raw.wValidBitsPerSample = 16
        raw.dwChannelMask = 3
        raw.SubFormat = _guid(
            "00000001-0000-0010-8000-00aa00389b71")
        parsed = _parse_wave_format(
            ctypes.cast(ctypes.pointer(raw), ctypes.c_void_p))
        self.assertEqual(parsed.sample_kind, "pcm32")
        self.assertEqual(parsed.bits_per_sample, 32)
        self.assertEqual(parsed.block_align, 8)
        converted = _convert_to_pcm16(
            b"\0\0\0\x40" * 4,
            parsed,
            target_channels=2,
        )
        # Two frames, each with two left-aligned 16-in-32 samples.
        self.assertEqual(len(converted), 8)
        self.assertEqual(
            struct.unpack("<4h", converted),
            (16384, 16384, 16384, 16384),
        )

    def test_encoder_format_normalizes_wide_pcm_only(self):
        float_format = AudioFormat(48000, 2, 8, 32, 3, "float32", 3)
        self.assertEqual(_encoder_audio_format(float_format), float_format)
        for bits in (24, 32):
            source = AudioFormat(
                48000, 2, 6 if bits == 24 else 8,
                bits, 3, f"pcm{bits}", 1)
            encoded = _encoder_audio_format(source)
            self.assertEqual(encoded.sample_kind, "pcm16")
            self.assertEqual(encoded.bits_per_sample, 16)
            self.assertEqual(encoded.block_align, 4)

    def test_encoder_downmixes_surround_pcm_to_stereo(self):
        surround = AudioFormat(
            48000, 6, 12, 16, 0x3F, "pcm16", 1)
        encoded = _encoder_audio_format(surround)
        self.assertEqual(encoded.channels, 2)
        self.assertEqual(encoded.block_align, 4)
        self.assertEqual(encoded.channel_mask, 3)
        samples = (8192, 8192, 0, 0, 8192, 8192)
        payload = struct.pack("<6h", *samples)
        converted = _convert_to_pcm16(
            payload,
            surround,
            target_channels=encoded.channels,
        )
        left, right = struct.unpack("<2h", converted)
        expected = round((8192 + 8192 * math.sqrt(0.5)) / 32768 * 32767)
        self.assertAlmostEqual(left, expected, delta=2)
        self.assertAlmostEqual(right, expected, delta=2)

    def test_center_surround_channels_do_not_bias_one_side(self):
        for role in (11, 13, 16):
            with self.subTest(role=role):
                weights = _downmix_weights(1, 1 << role)
                self.assertEqual(len(weights), 1)
                self.assertAlmostEqual(weights[0][0], weights[0][1])
                self.assertGreater(weights[0][0], 0.0)
        left = _downmix_weights(1, 1 << 12)[0]
        right = _downmix_weights(1, 1 << 14)[0]
        self.assertGreater(left[0], 0.0)
        self.assertEqual(left[1], 0.0)
        self.assertEqual(right[0], 0.0)
        self.assertGreater(right[1], 0.0)

    def test_qpc_frequency_and_pause_interval_overlap(self):
        class _Kernel32:
            @staticmethod
            def QueryPerformanceFrequency(pointer):
                pointer._obj.value = 3_579_545
                return 1

        self.assertEqual(
            _query_performance_frequency(_Kernel32()),
            3_579_545,
        )
        intervals = [(100, 200), (300, 350)]
        self.assertEqual(_paused_qpc_before(intervals, 0, False, 150), 50)
        self.assertEqual(_paused_qpc_before(intervals, 0, False, 320), 120)
        self.assertEqual(_paused_qpc_before(intervals, 400, True, 450), 200)
        self.assertEqual(_paused_qpc_before(intervals, 0, False, 50), 0)

    def test_packaging_spec_collects_ffmpeg_libraries(self):
        spec = (
            Path(__file__).resolve().parents[1] / "AnhuToolbox.spec"
        ).read_text(encoding="utf-8")
        for name in (
            "avcodec-61.dll",
            "avformat-61.dll",
            "avutil-59.dll",
            "swresample-5.dll",
            "swscale-8.dll",
        ):
            self.assertIn(name, spec)

    def test_convert_to_pcm16_signed_scaling(self):
        float_values = array.array(
            "f", [-1.0, 0.0, 0.5, 1.0, math.nan, math.inf])
        float_format = AudioFormat(
            48000, 1, 4, 32, 4, "float32", 3)
        converted = _convert_to_pcm16(
            float_values.tobytes(), float_format)
        self.assertEqual(
            struct.unpack("<6h", converted),
            (-32768, 0, 16384, 32767, 0, 0),
        )

        pcm24 = b"".join(
            value.to_bytes(3, "little", signed=True)
            for value in (-8388608, 0, 4194304, 8388607)
        )
        pcm24_format = AudioFormat(
            48000, 1, 3, 24, 4, "pcm24", 1)
        self.assertEqual(
            struct.unpack(
                "<4h",
                _convert_to_pcm16(pcm24, pcm24_format),
            ),
            (-32768, 0, 16384, 32767),
        )

        pcm32 = b"".join(
            value.to_bytes(4, "little", signed=True)
            for value in (
                -2147483648,
                0,
                1073741824,
                2147483647,
            )
        )
        pcm32_format = AudioFormat(
            48000, 1, 4, 32, 4, "pcm32", 1)
        self.assertEqual(
            struct.unpack(
                "<4h",
                _convert_to_pcm16(pcm32, pcm32_format),
            ),
            (-32768, 0, 16384, 32767),
        )

    def test_convert_to_pcm16_rejects_mismatched_block_alignment(self):
        bad_format = AudioFormat(
            48000, 2, 3, 16, 3, "pcm24", 1)
        with self.assertRaisesRegex(SystemAudioError, "无法转换"):
            _convert_to_pcm16(b"\0" * 6, bad_format)
        bad_pcm16 = AudioFormat(
            48000, 2, 6, 16, 3, "pcm16", 1)
        with self.assertRaisesRegex(SystemAudioError, "无法转换"):
            _convert_to_pcm16(b"\0" * 12, bad_pcm16)


class _DualAudioTests(unittest.TestCase):
    @staticmethod
    def _const_track(
        path: Path,
        sample_rate: int,
        samples: tuple[int, ...],
    ) -> AudioFormat:
        path.write_bytes(struct.pack(f"<{len(samples)}h", *samples))
        return AudioFormat(
            sample_rate=sample_rate,
            channels=1,
            block_align=2,
            bits_per_sample=16,
            channel_mask=4,
            sample_kind="pcm16",
            format_tag=1,
        )

    def test_mix_captured_audio_aligns_resamples_and_duplicates_mono(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            system_path = directory / "system.pcm"
            microphone_path = directory / "microphone.pcm"
            system_format = self._const_track(
                system_path, 48000, (1000, 1000, 1000, 1000))
            microphone_format = self._const_track(
                microphone_path, 24000, (2000, 2000))
            output_path = directory / "mixed.pcm"
            output_format = mix_captured_audio(
                (
                    CapturedAudioTrack(
                        system_path, system_format, source="system"),
                    CapturedAudioTrack(
                        microphone_path,
                        microphone_format,
                        start_offset_ms=1.0 / 48.0,
                        source="microphone",
                    ),
                ),
                output_path,
                target_sample_rate=48000,
            )
            self.assertEqual(
                output_format,
                AudioFormat(
                    sample_rate=48000,
                    channels=2,
                    block_align=4,
                    bits_per_sample=16,
                    channel_mask=3,
                    sample_kind="pcm16",
                    format_tag=1,
                ),
            )
            self.assertEqual(
                struct.unpack("<10h", output_path.read_bytes()),
                (
                    1000, 1000,
                    1500, 1500,
                    1500, 1500,
                    1500, 1500,
                    2000, 2000,
                ),
            )

    def test_mix_captured_audio_rejects_missing_or_empty_tracks(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            with self.assertRaisesRegex(
                SystemAudioError, "没有可混合的音频轨道"
            ):
                mix_captured_audio((), directory / "mixed.pcm")
            missing = CapturedAudioTrack(
                directory / "missing.pcm",
                AudioFormat(48000, 2, 4, 16, 3, "pcm16", 1),
            )
            with self.assertRaisesRegex(
                SystemAudioError, "音频轨道不存在"
            ):
                mix_captured_audio((missing,), directory / "mixed.pcm")

    def test_combine_system_audio_mixes_tracks_and_cleans_scratch_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            video_path = directory / "video.mp4"
            video_path.write_bytes(b"video")
            raw_system = directory / "system.pcm"
            raw_microphone = directory / "microphone.pcm"
            system_format = self._const_track(
                raw_system, 48000, (1000, 1000))
            microphone_format = self._const_track(
                raw_microphone, 48000, (3000, 3000))
            output_path = directory / "output.mp4"
            prefix = directory / ".scratch"
            encoded_path = prefix.with_suffix(".m4a")
            mixed_path = prefix.with_suffix(".mixed.pcm")
            observed: list[tuple[Path, AudioFormat, int]] = []

            def fake_encode(path, audio_format, output, _format, **kwargs):
                observed.append(
                    (Path(path), audio_format, kwargs["duration_ms"])
                )
                self.assertTrue(Path(path).is_file())
                Path(output).write_bytes(b"encoded-audio")

            def fake_mux(video, audio, output, _format):
                self.assertEqual(Path(video), video_path)
                self.assertEqual(Path(audio), encoded_path)
                self.assertTrue(Path(audio).is_file())
                Path(output).write_bytes(b"muxed-video")

            tracks = (
                CapturedAudioTrack(
                    raw_system, system_format, source="system"),
                CapturedAudioTrack(
                    raw_microphone,
                    microphone_format,
                    start_offset_ms=0.0,
                    source="microphone",
                ),
            )
            with mock.patch.object(
                system_audio_module, "media_streams", return_value=()
            ), mock.patch.object(
                system_audio_module, "encode_audio_file",
                side_effect=fake_encode,
            ), mock.patch.object(
                system_audio_module, "mux_video_audio",
                side_effect=fake_mux,
            ):
                system_audio_module.combine_system_audio(
                    video_path,
                    raw_system,
                    system_format,
                    250,
                    output_path,
                    "MP4",
                    scratch_prefix=prefix,
                    audio_tracks=tracks,
                )
            self.assertEqual(len(observed), 1)
            self.assertEqual(observed[0][0], mixed_path)
            self.assertEqual(observed[0][1].sample_rate, 48000)
            self.assertEqual(observed[0][1].channels, 2)
            self.assertEqual(observed[0][1].sample_kind, "pcm16")
            self.assertEqual(observed[0][2], 250)
            self.assertEqual(output_path.read_bytes(), b"muxed-video")
            self.assertFalse(encoded_path.exists())
            self.assertFalse(mixed_path.exists())

    def test_dual_audio_capture_records_offsets_pause_and_stop(self):
        class FakeCapture:
            instances: list["FakeCapture"] = []

            def __init__(
                self,
                raw_path: Path,
                *,
                runtime_error_callback=None,
                endpoint: str = "system",
            ) -> None:
                self.raw_path = Path(raw_path)
                self.endpoint = endpoint
                self.runtime_error_callback = runtime_error_callback
                self.audio_format = AudioFormat(
                    48000, 2, 8, 32, 3, "float32", 3)
                self.paused: list[bool] = []
                self.stop_calls = 0
                self.discard_calls = 0
                self.is_running = False
                self.started_monotonic_ns = 0
                self._started = False
                self.instances.append(self)

            def start(self, **_kwargs):
                if self.endpoint == "microphone" and self._started:
                    raise SystemAudioError("模拟麦克风启动失败")
                self.raw_path.write_bytes(b"\0" * 64)
                self.started_monotonic_ns = (
                    1_000
                    if self.endpoint == "system"
                    else 100_001_000
                )
                self.is_running = True
                self._started = True
                return self.audio_format

            def set_paused(self, paused):
                self.paused.append(bool(paused))

            def request_stop(self):
                self.is_running = False

            def stop(self, timeout=5.0):
                del timeout
                self.is_running = False
                self.stop_calls += 1
                return 48000

            def discard(self, timeout=1.0):
                del timeout
                self.discard_calls += 1
                self.is_running = False
                self.raw_path.unlink(missing_ok=True)
                return True

        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            with mock.patch.object(
                system_audio_module,
                "SystemAudioCapture",
                FakeCapture,
            ):
                capture = DualAudioCapture(
                    directory / "system.pcm",
                    directory / "microphone.pcm",
                )
                tracks = capture.start(timeout=0.1)
                self.assertEqual(
                    [track.source for track in tracks],
                    ["system", "microphone"],
                )
                self.assertEqual(tracks[0].start_offset_ms, 0.0)
                self.assertAlmostEqual(
                    tracks[1].start_offset_ms, 100.0, places=3)
                self.assertIs(capture.audio_format, tracks)
                self.assertEqual(
                    [item.endpoint for item in FakeCapture.instances],
                    ["system", "microphone"],
                )
                capture.set_paused(True)
                capture.set_paused(False)
                self.assertEqual(
                    [item.paused for item in FakeCapture.instances],
                    [[True, False], [True, False]],
                )
                capture.request_stop()
                self.assertEqual(capture.stop(timeout=0.2), 96000)
                self.assertEqual(
                    [item.stop_calls for item in FakeCapture.instances],
                    [1, 1],
                )

    def test_dual_audio_capture_discards_both_tracks_when_start_fails(self):
        class FakeCapture:
            instances: list["FakeCapture"] = []

            def __init__(
                self,
                raw_path: Path,
                *,
                runtime_error_callback=None,
                endpoint: str = "system",
            ) -> None:
                del runtime_error_callback
                self.raw_path = Path(raw_path)
                self.endpoint = endpoint
                self.discard_calls = 0
                self.instances.append(self)

            def start(self, **_kwargs):
                if self.endpoint == "microphone":
                    raise SystemAudioError("模拟麦克风不可用")
                self.raw_path.write_bytes(b"\0" * 64)
                return AudioFormat(48000, 2, 8, 32, 3, "float32", 3)

            def discard(self, timeout=1.0):
                del timeout
                self.discard_calls += 1
                self.raw_path.unlink(missing_ok=True)
                return True

        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            with mock.patch.object(
                system_audio_module,
                "SystemAudioCapture",
                FakeCapture,
            ):
                capture = DualAudioCapture(
                    directory / "system.pcm",
                    directory / "microphone.pcm",
                )
                with self.assertRaisesRegex(
                    SystemAudioError, "模拟麦克风不可用"
                ):
                    capture.start(timeout=0.1)
            self.assertEqual(capture.tracks, ())
            self.assertEqual(
                [item.discard_calls for item in FakeCapture.instances],
                [1, 1],
            )
            self.assertEqual(list(directory.iterdir()), [])

    def test_capture_allows_distinct_endpoints_but_rejects_same_endpoint(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            audio_format = AudioFormat(
                48000, 2, 8, 32, 3, "float32", 3)

            def install_fake_run(capture: SystemAudioCapture) -> None:
                def fake_run(capture_self: SystemAudioCapture) -> None:
                    capture_self._format = audio_format
                    capture_self._started_monotonic_ns = (
                        time.monotonic_ns())
                    capture_self._ready.set()
                    try:
                        capture_self._stop.wait(2.0)
                    finally:
                        with system_audio_module._LIVE_AUDIO_CAPTURES_LOCK:
                            system_audio_module._LIVE_AUDIO_CAPTURES.discard(
                                capture_self)

                capture._run = types.MethodType(
                    fake_run, capture)

            system_capture = SystemAudioCapture(
                directory / "system.pcm", endpoint="system")
            second_system = SystemAudioCapture(
                directory / "second-system.pcm", endpoint="system")
            microphone_capture = SystemAudioCapture(
                directory / "microphone.pcm", endpoint="microphone")
            captures = (
                system_capture, second_system, microphone_capture)
            try:
                for capture in captures:
                    install_fake_run(capture)
                self.assertEqual(
                    system_capture.start(timeout=1.0), audio_format)
                with self.assertRaisesRegex(
                    SystemAudioError, "上一轮系统声音采集仍在收尾"
                ):
                    second_system.start(timeout=1.0)
                self.assertEqual(
                    microphone_capture.start(timeout=1.0), audio_format)
                self.assertEqual(
                    microphone_capture.endpoint, "microphone")
            finally:
                for capture in captures:
                    capture._stop.set()
                    thread = capture._thread
                    if thread is not None:
                        thread.join(1.0)
                    with system_audio_module._LIVE_AUDIO_CAPTURES_LOCK:
                        system_audio_module._LIVE_AUDIO_CAPTURES.discard(
                            capture)
            with self.assertRaisesRegex(
                ValueError, "system 或 microphone"
            ):
                SystemAudioCapture(
                    directory / "invalid.pcm", endpoint="invalid")


class _TimelineWriterTests(unittest.TestCase):
    def test_inserts_silence_and_appends_at_timeline_positions(self):
        stream = io.BytesIO()
        writer = _TimelineWriter(stream, block_align=2)
        first = b"\x01\x00" * 4
        second = b"\x02\x00" * 3
        writer.write(first, start_frame=0, frames=4)
        writer.write(second, start_frame=6, frames=3)
        self.assertEqual(writer.frames, 9)
        self.assertEqual(
            stream.getvalue(),
            first + b"\0\0\0\0" + second,
        )

    def test_trims_overlap_and_pads_short_packet(self):
        stream = io.BytesIO()
        writer = _TimelineWriter(stream, block_align=2)
        writer.write(
            b"\x01\x00" * 5, start_frame=0, frames=5)
        writer.write(
            b"\x02\x00" * 6, start_frame=3, frames=6)
        self.assertEqual(writer.frames, 9)
        self.assertEqual(
            stream.getvalue(),
            b"\x01\x00" * 5 + b"\x02\x00" * 4,
        )

        writer.write(
            b"\x03\x00\x00\x00", start_frame=9, frames=3)
        self.assertEqual(writer.frames, 12)
        self.assertEqual(
            stream.getvalue()[18:],
            b"\x03\x00\x00\x00\x00\x00",
        )

    def test_silent_packet_fills_gap_and_payload(self):
        stream = io.BytesIO()
        writer = _TimelineWriter(stream, block_align=4)
        writer.write(b"\xff" * 8, start_frame=0, frames=2)
        writer.write(b"\xff" * 4, start_frame=4, frames=2, silent=True)
        self.assertEqual(writer.frames, 6)
        self.assertEqual(
            stream.getvalue(),
            b"\xff" * 8 + b"\0" * 16,
        )


class _SystemAudioLifecycleTests(unittest.TestCase):
    def test_start_timeout_keeps_stalled_worker_referenced_and_releasable(self):
        with tempfile.TemporaryDirectory() as temporary:
            raw_path = Path(temporary, "loopback.pcm")
            capture = SystemAudioCapture(raw_path)
            entered = threading.Event()
            release = threading.Event()

            def stalled_run():
                entered.set()
                try:
                    release.wait(3)
                finally:
                    with system_audio_module._LIVE_AUDIO_CAPTURES_LOCK:
                        system_audio_module._LIVE_AUDIO_CAPTURES.discard(
                            capture)

            capture._run = stalled_run
            try:
                with self.assertRaisesRegex(
                    SystemAudioError, "启动系统声音采集超时"
                ):
                    capture.start(timeout=0.05)
                self.assertTrue(entered.wait(0.5))
                worker = capture._thread
                self.assertIsNotNone(worker)
                self.assertTrue(worker.is_alive())
                with system_audio_module._LIVE_AUDIO_CAPTURES_LOCK:
                    self.assertIn(
                        capture,
                        system_audio_module._LIVE_AUDIO_CAPTURES,
                    )

                raw_path.write_bytes(b"still-in-use")
                self.assertFalse(capture.discard(timeout=0.01))
                self.assertTrue(raw_path.exists())
                with self.assertRaisesRegex(
                    SystemAudioError, "停止系统声音采集超时"
                ):
                    capture.stop(timeout=0.01)
                self.assertIs(capture._thread, worker)
                self.assertTrue(worker.is_alive())
                release.set()
                worker.join(1)
                self.assertFalse(worker.is_alive())
                self.assertTrue(capture.discard(timeout=1))
                self.assertFalse(raw_path.exists())
                with system_audio_module._LIVE_AUDIO_CAPTURES_LOCK:
                    self.assertNotIn(
                        capture,
                        system_audio_module._LIVE_AUDIO_CAPTURES,
                    )
            finally:
                release.set()
                worker = capture._thread
                if worker is not None:
                    worker.join(1)
                with system_audio_module._LIVE_AUDIO_CAPTURES_LOCK:
                    system_audio_module._LIVE_AUDIO_CAPTURES.discard(
                        capture)

    def test_cancelled_start_keeps_worker_until_it_exits(self):
        with tempfile.TemporaryDirectory() as temporary:
            capture = SystemAudioCapture(
                Path(temporary, "cancelled.pcm"))
            entered = threading.Event()
            release = threading.Event()

            def stalled_run():
                entered.set()
                try:
                    release.wait(3)
                finally:
                    with system_audio_module._LIVE_AUDIO_CAPTURES_LOCK:
                        system_audio_module._LIVE_AUDIO_CAPTURES.discard(
                            capture)

            capture._run = stalled_run
            cancel = threading.Event()
            cancel.set()
            try:
                with self.assertRaisesRegex(
                    SystemAudioError, "启动系统音频采集已取消|系统声音采集启动已取消"
                ):
                    capture.start(timeout=1, cancel_event=cancel)
                self.assertTrue(entered.wait(0.5))
                self.assertIsNotNone(capture._thread)
                self.assertTrue(capture._thread.is_alive())
                release.set()
                self.assertTrue(capture.discard(timeout=1))
            finally:
                release.set()
                worker = capture._thread
                if worker is not None:
                    worker.join(1)
                with system_audio_module._LIVE_AUDIO_CAPTURES_LOCK:
                    system_audio_module._LIVE_AUDIO_CAPTURES.discard(
                        capture)


if __name__ == "__main__":
    unittest.main()

"""Capture and combine Windows system audio for region recordings.

Qt Multimedia can record microphone input, but its Windows backend does not
expose WASAPI loopback devices.  This module captures the default render
endpoint through WASAPI, encodes PCM with Media Foundation, and stream-copies
the encoded audio into the video produced by :class:`QMediaRecorder`.

The implementation deliberately uses only Windows APIs already present on
supported systems and FFmpeg libraries already shipped inside PySide6.
"""

from __future__ import annotations

import array
import ctypes
import math
import os
import struct
import sys
import threading
import time
import uuid
from collections.abc import Callable, Sequence
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path


class SystemAudioError(RuntimeError):
    """Raised when system audio cannot be captured or combined."""


@dataclass(frozen=True)
class AudioFormat:
    """PCM format reported by the Windows audio engine."""

    sample_rate: int
    channels: int
    block_align: int
    bits_per_sample: int
    channel_mask: int
    sample_kind: str
    format_tag: int

    @property
    def bytes_per_sample(self) -> int:
        return self.block_align // max(1, self.channels)

    @property
    def bytes_per_second(self) -> int:
        return self.sample_rate * self.block_align


@dataclass(frozen=True)
class CapturedAudioTrack:
    """One captured PCM sidecar and its offset from the first audio track."""

    raw_path: Path
    audio_format: AudioFormat
    start_offset_ms: float = 0.0
    source: str = "system"


@dataclass(frozen=True)
class MediaStreamInfo:
    """Minimal stream metadata returned by the bundled libavformat."""

    codec_type: int
    codec_id: int
    time_base_num: int
    time_base_den: int
    duration: int


_AUDCLNT_STREAMFLAGS_LOOPBACK = 0x00020000
_AUDCLNT_BUFFERFLAGS_SILENT = 0x00000002
_AUDCLNT_BUFFERFLAGS_TIMESTAMP_ERROR = 0x00000004
_CLSCTX_ALL = 0x17
_COINIT_MULTITHREADED = 0x0
_RPC_E_CHANGED_MODE = 0x80010106
_S_OK = 0
_S_FALSE = 1
_MF_VERSION = 0x00020070
_MFSTARTUP_FULL = 0
_MFT_ENUM_FLAG_ALL = 0x3F
_MFT_CATEGORY_AUDIO_ENCODER = uuid.UUID(
    "91c64bd0-f91e-4d8c-9276-db248279d975")
_MF_E_NO_MORE_TYPES = 0xC00D36B9


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


def _guid(value: str | uuid.UUID) -> _GUID:
    parsed = value if isinstance(value, uuid.UUID) else uuid.UUID(value)
    raw = parsed.bytes_le
    return _GUID(
        int.from_bytes(raw[0:4], "little"),
        int.from_bytes(raw[4:6], "little"),
        int.from_bytes(raw[6:8], "little"),
        (ctypes.c_ubyte * 8)(*raw[8:16]),
    )


_CLSID_MMDEVICE_ENUMERATOR = _guid(
    "bcde0395-e52f-467c-8e3d-c4579291692e")
_IID_IMMDEVICE_ENUMERATOR = _guid(
    "a95664d2-9614-4f35-a746-de8db63617e6")
_IID_IAUDIO_CLIENT = _guid(
    "1cb9ad4c-dbfa-4c32-b178-c2f568a703b2")
_IID_IAUDIO_CAPTURE_CLIENT = _guid(
    "c8adbd64-e71e-48a0-a4de-185c395cd317")

_MF_MEDIA_TYPE_AUDIO = _guid(
    "73647561-0000-0010-8000-00aa00389b71")
_MF_AUDIO_FORMAT_PCM = _guid(
    "00000001-0000-0010-8000-00aa00389b71")
_MF_AUDIO_FORMAT_IEEE_FLOAT = _guid(
    "00000003-0000-0010-8000-00aa00389b71")
_MF_AUDIO_FORMAT_AAC = _guid(
    "00001610-0000-0010-8000-00aa00389b71")
_MF_AUDIO_FORMAT_WMA_V2 = _guid(
    "00000161-0000-0010-8000-00aa00389b71")

_MF_MT_MAJOR_TYPE = _guid("48eba18e-f8c9-4687-bf11-0a74c9f96a8f")
_MF_MT_SUBTYPE = _guid("f7e34c9a-42e8-4714-b74b-cb29d72c35e5")
_MF_MT_AUDIO_NUM_CHANNELS = _guid(
    "37e48bf5-645e-4c5b-89de-ada9e29b696a")
_MF_MT_AUDIO_SAMPLES_PER_SECOND = _guid(
    "5faeeae7-0290-4c31-9e8a-c534f68d9dba")
_MF_MT_AUDIO_AVG_BYTES_PER_SECOND = _guid(
    "1aab75c8-cfef-451c-ab95-ac034b8e1731")
_MF_MT_AUDIO_BLOCK_ALIGNMENT = _guid(
    "322de230-9eeb-43bd-ab7a-ff412251541d")
_MF_MT_AUDIO_BITS_PER_SAMPLE = _guid(
    "f2deb57f-40fa-4764-aa33-ed4f2d1ff669")
_MF_MT_AAC_PROFILE = _guid(
    "7632f0e6-9538-4d61-acda-ea29c8c14456")

_IID_IMFTRANSFORM = _guid("bf94c121-5b05-4e6f-8000-ba598961414d")


class _WaveFormatEx(ctypes.Structure):
    _pack_ = 1
    _fields_ = [
        ("wFormatTag", wintypes.WORD),
        ("nChannels", wintypes.WORD),
        ("nSamplesPerSec", wintypes.DWORD),
        ("nAvgBytesPerSec", wintypes.DWORD),
        ("nBlockAlign", wintypes.WORD),
        ("wBitsPerSample", wintypes.WORD),
        ("cbSize", wintypes.WORD),
    ]


class _WaveFormatExtensible(ctypes.Structure):
    _pack_ = 1
    _fields_ = [
        ("Format", _WaveFormatEx),
        ("wValidBitsPerSample", wintypes.WORD),
        ("dwChannelMask", wintypes.DWORD),
        ("SubFormat", _GUID),
    ]


class _MFRegisterTypeInfo(ctypes.Structure):
    _fields_ = [
        ("guidMajorType", _GUID),
        ("guidSubtype", _GUID),
    ]


def _com_call(
    pointer: ctypes.c_void_p | int,
    index: int,
    result_type,
    argument_types: tuple,
    *arguments,
):
    table = ctypes.cast(
        pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))
    ).contents
    prototype = ctypes.WINFUNCTYPE(
        result_type, ctypes.c_void_p, *argument_types)
    return prototype(table[index])(pointer, *arguments)


def _com_release(pointer: ctypes.c_void_p | None) -> None:
    if pointer is not None and pointer.value:
        try:
            _com_call(
                pointer,
                2,
                wintypes.ULONG,
                (),
            )
        except OSError:
            pass
        pointer.value = None


def _check_hresult(result: int, operation: str) -> None:
    if int(result) < 0:
        raise SystemAudioError(
            f"{operation}失败 (0x{int(result) & 0xFFFFFFFF:08X})")


def _windows_libraries():
    if sys.platform != "win32":
        raise SystemAudioError("系统声音录制仅支持 Windows")
    ole32 = ctypes.WinDLL("ole32")
    kernel32 = ctypes.WinDLL("kernel32")
    return ole32, kernel32


def _query_performance_counter(kernel32) -> int:
    value = ctypes.c_int64()
    if not kernel32.QueryPerformanceCounter(ctypes.byref(value)):
        raise SystemAudioError("无法读取系统高精度时钟")
    return int(value.value)


def _query_performance_frequency(kernel32) -> int:
    value = ctypes.c_int64()
    if not kernel32.QueryPerformanceFrequency(ctypes.byref(value)):
        raise SystemAudioError("无法读取系统高精度时钟频率")
    frequency = int(value.value)
    if frequency <= 0:
        raise SystemAudioError("系统返回了无效的高精度时钟频率")
    return frequency


def _paused_qpc_before(
    intervals: list[tuple[int, int]],
    pause_started_qpc: int,
    paused: bool,
    at_qpc: int,
) -> int:
    """Return how much paused QPC time precedes *at_qpc*."""
    total = 0
    for start, end in intervals:
        if at_qpc > start:
            total += max(0, min(end, at_qpc) - start)
    if paused and pause_started_qpc and at_qpc > pause_started_qpc:
        total += at_qpc - pause_started_qpc
    return total


def _parse_wave_format(pointer: ctypes.c_void_p) -> AudioFormat:
    if not pointer or not pointer.value:
        raise SystemAudioError("系统未返回有效的音频格式")
    base = ctypes.cast(
        pointer, ctypes.POINTER(_WaveFormatEx)).contents
    format_tag = int(base.wFormatTag)
    channels = int(base.nChannels)
    sample_rate = int(base.nSamplesPerSec)
    block_align = int(base.nBlockAlign)
    bits = int(base.wBitsPerSample)
    channel_mask = 0
    effective_tag = format_tag
    if format_tag == 0xFFFE and int(base.cbSize) >= 22:
        extended = ctypes.cast(
            pointer, ctypes.POINTER(_WaveFormatExtensible)).contents
        valid_bits = int(extended.wValidBitsPerSample)
        if valid_bits > bits:
            raise SystemAudioError("系统返回的音频有效位深无效")
        channel_mask = int(extended.dwChannelMask)
        effective_tag = int(extended.SubFormat.Data1)
    if (
        channels <= 0
        or sample_rate <= 0
        or block_align <= 0
        or bits <= 0
    ):
        raise SystemAudioError("系统返回的音频格式参数无效")

    if effective_tag == 1 and bits == 16:
        sample_kind = "pcm16"
    elif effective_tag == 1 and bits in {24, 32}:
        sample_kind = f"pcm{bits}"
    elif effective_tag == 3 and bits == 32:
        sample_kind = "float32"
    else:
        raise SystemAudioError(
            "当前系统音频格式不受支持"
            f"（格式 {effective_tag}，{bits} 位）")
    return AudioFormat(
        sample_rate=sample_rate,
        channels=channels,
        block_align=block_align,
        bits_per_sample=bits,
        channel_mask=channel_mask,
        sample_kind=sample_kind,
        format_tag=effective_tag,
    )


class _TimelineWriter:
    """Write capture packets at their reported active timeline positions."""

    def __init__(self, stream, block_align: int) -> None:
        self._stream = stream
        self._block_align = max(1, block_align)
        self._frames = 0

    @property
    def frames(self) -> int:
        return self._frames

    def write(
        self,
        data: bytes,
        *,
        start_frame: int,
        frames: int,
        silent: bool = False,
    ) -> None:
        if frames <= 0:
            return
        start_frame = max(0, int(start_frame))
        if start_frame > self._frames:
            self._write_silence(start_frame - self._frames)
        skip_frames = max(0, self._frames - start_frame)
        remaining = max(0, frames - skip_frames)
        if remaining <= 0:
            return
        byte_offset = skip_frames * self._block_align
        byte_count = remaining * self._block_align
        if silent:
            self._write_silence(remaining)
            return
        payload = data[byte_offset:byte_offset + byte_count]
        self._stream.write(payload)
        written_frames = len(payload) // self._block_align
        self._frames += written_frames
        if written_frames < remaining:
            self._write_silence(remaining - written_frames)

    def _write_silence(self, frames: int) -> None:
        if frames <= 0:
            return
        remaining = frames
        zero_chunk = b"\0" * (64 * 1024)
        while remaining > 0:
            frames_now = min(
                remaining,
                len(zero_chunk) // self._block_align,
            )
            if frames_now <= 0:
                zero_chunk = b"\0" * self._block_align
                frames_now = 1
            byte_count = frames_now * self._block_align
            self._stream.write(zero_chunk[:byte_count])
            remaining -= frames_now
        self._frames += frames


_LIVE_AUDIO_CAPTURES: set["SystemAudioCapture"] = set()
_LIVE_AUDIO_CAPTURES_LOCK = threading.Lock()


class SystemAudioCapture:
    """Record a default Windows audio endpoint through WASAPI.

    ``endpoint="system"`` records the default render endpoint in loopback
    mode. ``endpoint="microphone"`` records the default capture endpoint.
    The two endpoints may run together, while a second capture of the same
    endpoint is rejected until the previous worker exits.
    """

    def __init__(
        self,
        raw_path: Path,
        *,
        runtime_error_callback: Callable[[BaseException], None] | None = None,
        endpoint: str = "system",
    ) -> None:
        endpoint = str(endpoint)
        if endpoint not in {"system", "microphone"}:
            raise ValueError("音频采集端点必须是 system 或 microphone")
        self._raw_path = Path(raw_path)
        self._endpoint = endpoint
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._stop = threading.Event()
        self._state_lock = threading.Lock()
        self._paused = False
        self._pause_started_qpc = 0
        self._pause_intervals: list[tuple[int, int]] = []
        self._origin_qpc = 0
        self._qpc_frequency = 0
        self._startup_error: BaseException | None = None
        self._runtime_error: BaseException | None = None
        self._format: AudioFormat | None = None
        self._frames = 0
        self._discard_on_exit = False
        self._started_monotonic_ns = 0
        self._runtime_error_callback = runtime_error_callback

    @property
    def endpoint(self) -> str:
        return self._endpoint

    @property
    def raw_path(self) -> Path:
        return self._raw_path

    @property
    def _label(self) -> str:
        return "系统声音" if self._endpoint == "system" else "麦克风"

    @property
    def audio_format(self) -> AudioFormat | None:
        return self._format

    @property
    def frames(self) -> int:
        return self._frames

    @property
    def started_monotonic_ns(self) -> int:
        return self._started_monotonic_ns

    @property
    def is_running(self) -> bool:
        thread = self._thread
        return thread is not None and thread.is_alive()

    def start(
        self,
        *,
        timeout: float = 5.0,
        cancel_event: threading.Event | None = None,
    ) -> AudioFormat:
        if self._thread is not None:
            if self._thread.is_alive():
                raise SystemAudioError(f"{self._label}采集已经启动")
            self._thread = None
        with _LIVE_AUDIO_CAPTURES_LOCK:
            if any(
                candidate.is_running
                for candidate in _LIVE_AUDIO_CAPTURES
                if candidate is not self
                and getattr(candidate, "endpoint", "system")
                == self.endpoint
            ):
                raise SystemAudioError(
                    f"上一轮{self._label}采集仍在收尾，请稍后重试")
        self._raw_path.parent.mkdir(parents=True, exist_ok=True)
        self._ready.clear()
        self._stop.clear()
        self._discard_on_exit = False
        self._startup_error = None
        self._runtime_error = None
        self._format = None
        self._started_monotonic_ns = 0
        self._origin_qpc = 0
        with self._state_lock:
            self._paused = False
            self._pause_started_qpc = 0
            self._pause_intervals.clear()
        thread = threading.Thread(
            target=self._run,
            name=(
                "anhu-system-audio"
                if self._endpoint == "system"
                else "anhu-microphone-audio"
            ),
            daemon=True,
        )
        self._thread = thread
        with _LIVE_AUDIO_CAPTURES_LOCK:
            _LIVE_AUDIO_CAPTURES.add(self)
        thread.start()
        deadline = time.monotonic() + max(0.1, float(timeout))
        while not self._ready.wait(0.05):
            if (
                (cancel_event is not None and cancel_event.is_set())
                or time.monotonic() >= deadline
            ):
                self._abort_startup(thread, True)
                if cancel_event is not None and cancel_event.is_set():
                    raise SystemAudioError(f"{self._label}采集启动已取消")
                raise SystemAudioError(f"启动{self._label}采集超时")
        if cancel_event is not None and cancel_event.is_set():
            self._abort_startup(thread, True)
            raise SystemAudioError(f"{self._label}采集启动已取消")
        if self._startup_error is not None:
            self._abort_startup(thread, True)
            if isinstance(self._startup_error, SystemAudioError):
                raise self._startup_error
            raise SystemAudioError(
                f"无法启动{self._label}采集：{self._startup_error}"
            ) from self._startup_error
        if self._format is None:
            self._abort_startup(thread, True)
            raise SystemAudioError(f"{self._label}采集未返回音频格式")
        return self._format

    def _abort_startup(
        self,
        thread: threading.Thread,
        discard: bool,
    ) -> None:
        self._stop.set()
        if discard:
            self._discard_on_exit = True
        thread.join(timeout=0.25)
        if not thread.is_alive():
            self._thread = None
            if discard:
                self._remove_raw()

    def set_paused(self, paused: bool) -> None:
        with self._state_lock:
            paused = bool(paused)
            if paused == self._paused:
                return
            now = _query_performance_counter(
                ctypes.WinDLL("kernel32")
            )
            if paused:
                self._pause_started_qpc = now
            else:
                if self._pause_started_qpc:
                    self._pause_intervals.append(
                        (
                            self._pause_started_qpc,
                            max(self._pause_started_qpc, now),
                        )
                    )
                self._pause_started_qpc = 0
            self._paused = paused

    def request_stop(self) -> None:
        """Ask the capture loop to finish without waiting for its thread."""
        self._stop.set()

    def stop(self, timeout: float = 5.0) -> int:
        thread = self._thread
        if thread is None:
            return self._frames
        self._stop.set()
        thread.join(timeout=max(0.0, float(timeout)))
        if thread.is_alive():
            raise SystemAudioError(f"停止{self._label}采集超时")
        self._thread = None
        if self._runtime_error is not None:
            error = self._runtime_error
            self._runtime_error = None
            if isinstance(error, SystemAudioError):
                raise error
            raise SystemAudioError(
                f"{self._label}采集中断：{error}") from error
        return self._frames

    def discard(self, timeout: float = 1.0) -> bool:
        """Request discard without blocking forever on a wedged COM call."""
        self._discard_on_exit = True
        self._stop.set()
        thread = self._thread
        if thread is None:
            self._remove_raw()
            return True
        thread.join(timeout=max(0.0, float(timeout)))
        if thread.is_alive():
            return False
        self._thread = None
        self._remove_raw()
        return True

    def _remove_raw(self) -> None:
        try:
            self._raw_path.unlink(missing_ok=True)
        except OSError:
            pass

    def _active_origin_qpc(self, now_qpc: int) -> int:
        with self._state_lock:
            paused = self._paused
            pause_started = self._pause_started_qpc
            intervals = tuple(self._pause_intervals)
            origin = self._origin_qpc
        if origin and now_qpc <= origin:
            return 0
        paused_total = _paused_qpc_before(
            intervals,
            pause_started,
            paused,
            now_qpc,
        )
        if origin:
            return min(paused_total, now_qpc - origin)
        return paused_total

    def _run(self) -> None:
        ole32 = kernel32 = None
        com_initialized = False
        enumerator = device = audio_client = capture_client = None
        mix_format = ctypes.c_void_p()
        stream = None
        writer: _TimelineWriter | None = None
        origin_qpc = 0
        qpc_frequency = 0
        audio_format: AudioFormat | None = None
        try:
            ole32, kernel32 = _windows_libraries()
            qpc_frequency = _query_performance_frequency(kernel32)
            self._qpc_frequency = qpc_frequency
            hr = ole32.CoInitializeEx(None, _COINIT_MULTITHREADED)
            hr_code = int(hr) & 0xFFFFFFFF
            if hr_code in {_S_OK, _S_FALSE}:
                com_initialized = True
            elif hr_code != _RPC_E_CHANGED_MODE:
                _check_hresult(hr, "初始化音频线程")

            enumerator = ctypes.c_void_p()
            hr = ole32.CoCreateInstance(
                ctypes.byref(_CLSID_MMDEVICE_ENUMERATOR),
                None,
                _CLSCTX_ALL,
                ctypes.byref(_IID_IMMDEVICE_ENUMERATOR),
                ctypes.byref(enumerator),
            )
            _check_hresult(hr, "访问系统音频设备")

            last_error = 0
            data_flow = (
                0 if self._endpoint == "system" else 1
            )
            roles = (
                (1, 0)
                if self._endpoint == "system"
                else (2, 1, 0)
            )
            for role in roles:
                candidate_device = ctypes.c_void_p()
                hr = _com_call(
                    enumerator,
                    4,
                    wintypes.LONG,
                    (
                        ctypes.c_int,
                        ctypes.c_int,
                        ctypes.POINTER(ctypes.c_void_p),
                    ),
                    data_flow,
                    role,
                    ctypes.byref(candidate_device),
                )
                if int(hr) >= 0 and candidate_device.value:
                    device = candidate_device
                    break
                _com_release(candidate_device)
                last_error = int(hr)
            if not device.value:
                _check_hresult(
                    last_error,
                    "获取默认扬声器"
                    if self._endpoint == "system"
                    else "获取默认麦克风",
                )

            audio_client = ctypes.c_void_p()
            hr = _com_call(
                device,
                3,
                wintypes.LONG,
                (
                    ctypes.POINTER(_GUID),
                    wintypes.DWORD,
                    ctypes.c_void_p,
                    ctypes.POINTER(ctypes.c_void_p),
                ),
                ctypes.byref(_IID_IAUDIO_CLIENT),
                _CLSCTX_ALL,
                None,
                ctypes.byref(audio_client),
            )
            _check_hresult(hr, f"创建{self._label}采集客户端")

            hr = _com_call(
                audio_client,
                8,
                wintypes.LONG,
                (ctypes.POINTER(ctypes.c_void_p),),
                ctypes.byref(mix_format),
            )
            _check_hresult(hr, f"读取{self._label}音频格式")
            audio_format = _parse_wave_format(mix_format)

            hr = _com_call(
                audio_client,
                3,
                wintypes.LONG,
                (
                    ctypes.c_int,
                    wintypes.DWORD,
                    ctypes.c_int64,
                    ctypes.c_int64,
                    ctypes.c_void_p,
                    ctypes.c_void_p,
                ),
                0,
                (
                    _AUDCLNT_STREAMFLAGS_LOOPBACK
                    if self._endpoint == "system"
                    else 0
                ),
                10_000_000,
                0,
                mix_format,
                None,
            )
            _check_hresult(hr, f"初始化{self._label}采集")

            capture_client = ctypes.c_void_p()
            hr = _com_call(
                audio_client,
                14,
                wintypes.LONG,
                (
                    ctypes.POINTER(_GUID),
                    ctypes.POINTER(ctypes.c_void_p),
                ),
                ctypes.byref(_IID_IAUDIO_CAPTURE_CLIENT),
                ctypes.byref(capture_client),
            )
            _check_hresult(hr, f"创建{self._label}采集客户端")

            if self._stop.is_set():
                return
            stream = self._raw_path.open("wb")
            hr = _com_call(
                audio_client, 10, wintypes.LONG, ())
            _check_hresult(hr, f"开始{self._label}采集")
            origin_qpc = _query_performance_counter(kernel32)
            self._origin_qpc = origin_qpc
            self._started_monotonic_ns = time.monotonic_ns()
            self._format = audio_format
            writer = _TimelineWriter(stream, audio_format.block_align)
            self._ready.set()

            while True:
                read_anything = self._drain_packets(
                    capture_client,
                    writer,
                    audio_format,
                    origin_qpc,
                    qpc_frequency,
                    kernel32,
                    stop_after_empty=self._stop.is_set(),
                )
                if self._stop.is_set():
                    if not read_anything:
                        break
                    continue
                if not read_anything:
                    time.sleep(0.005)
        except BaseException as exc:
            if not self._ready.is_set():
                self._startup_error = exc
                self._ready.set()
            else:
                self._runtime_error = exc
                callback = self._runtime_error_callback
                if callback is not None:
                    try:
                        callback(exc)
                    except Exception:
                        pass
        finally:
            if audio_client is not None and audio_client.value:
                try:
                    _com_call(audio_client, 11, wintypes.LONG, ())
                except OSError:
                    pass
            if stream is not None:
                if (
                    writer is not None
                    and audio_format is not None
                    and kernel32 is not None
                    and origin_qpc
                            and qpc_frequency > 0
                ):
                    try:
                        now_qpc = _query_performance_counter(kernel32)
                        active_qpc = max(
                            0,
                            now_qpc
                            - origin_qpc
                            - self._active_origin_qpc(now_qpc),
                        )
                        target_frames = round(
                            active_qpc
                            * audio_format.sample_rate
                            / qpc_frequency
                        )
                        if target_frames > writer.frames:
                            writer.write(
                                b"",
                                start_frame=writer.frames,
                                frames=target_frames - writer.frames,
                                silent=True,
                            )
                        self._frames = writer.frames
                    except (OSError, ValueError, TypeError):
                        pass
                try:
                    stream.flush()
                except OSError:
                    pass
                stream.close()
            if ole32 is not None and mix_format.value:
                ole32.CoTaskMemFree(mix_format)
                mix_format.value = None
            _com_release(capture_client)
            _com_release(audio_client)
            _com_release(device)
            _com_release(enumerator)
            if com_initialized:
                ole32.CoUninitialize()
            if not self._ready.is_set():
                self._ready.set()
            if self._discard_on_exit:
                self._remove_raw()
            with _LIVE_AUDIO_CAPTURES_LOCK:
                _LIVE_AUDIO_CAPTURES.discard(self)

    def _drain_packets(
        self,
        capture_client,
        writer: _TimelineWriter,
        audio_format: AudioFormat,
        origin_qpc: int,
        qpc_frequency: int,
        kernel32,
        *,
        stop_after_empty: bool,
    ) -> bool:
        read_anything = False
        while True:
            packet_frames = wintypes.UINT()
            hr = _com_call(
                capture_client,
                5,
                wintypes.LONG,
                (ctypes.POINTER(wintypes.UINT),),
                ctypes.byref(packet_frames),
            )
            _check_hresult(hr, f"查询{self._label}音频数据包")
            frames = int(packet_frames.value)
            if frames <= 0:
                return read_anything

            data_pointer = ctypes.POINTER(ctypes.c_ubyte)()
            frames_to_read = wintypes.UINT()
            flags = wintypes.DWORD()
            device_position = ctypes.c_uint64()
            qpc_position = ctypes.c_uint64()
            hr = _com_call(
                capture_client,
                3,
                wintypes.LONG,
                (
                    ctypes.POINTER(
                        ctypes.POINTER(ctypes.c_ubyte)),
                    ctypes.POINTER(wintypes.UINT),
                    ctypes.POINTER(wintypes.DWORD),
                    ctypes.POINTER(ctypes.c_uint64),
                    ctypes.POINTER(ctypes.c_uint64),
                ),
                ctypes.byref(data_pointer),
                ctypes.byref(frames_to_read),
                ctypes.byref(flags),
                ctypes.byref(device_position),
                ctypes.byref(qpc_position),
            )
            _check_hresult(hr, f"读取{self._label}音频数据包")
            count = int(frames_to_read.value)
            try:
                read_anything = read_anything or count > 0
                if count <= 0:
                    continue
                packet_qpc = int(qpc_position.value) or int(
                    _query_performance_counter(kernel32)
                )
                paused_qpc = self._active_origin_qpc(packet_qpc)
                with self._state_lock:
                    currently_paused = self._paused
                elapsed_qpc = max(
                    0, packet_qpc - origin_qpc - paused_qpc)
                start_frame = round(
                    elapsed_qpc
                    * audio_format.sample_rate
                    / qpc_frequency
                )
                flags_value = int(flags.value)
                silent = bool(
                    flags_value & _AUDCLNT_BUFFERFLAGS_SILENT)
                timestamp_error = bool(
                    flags_value
                    & _AUDCLNT_BUFFERFLAGS_TIMESTAMP_ERROR
                )
                if currently_paused:
                    pass
                elif silent or not data_pointer:
                    writer.write(
                        b"",
                        start_frame=start_frame,
                        frames=count,
                        silent=True,
                    )
                else:
                    byte_count = count * audio_format.block_align
                    payload = ctypes.string_at(
                        data_pointer, byte_count)
                    if timestamp_error:
                        start_frame = writer.frames
                    writer.write(
                        payload,
                        start_frame=start_frame,
                        frames=count,
                    )
            finally:
                _com_call(
                    capture_client,
                    4,
                    wintypes.LONG,
                    (wintypes.UINT,),
                    count,
                )
                self._frames = writer.frames
            if stop_after_empty:
                return True


class DualAudioCapture:
    """Capture system loopback and microphone PCM tracks together."""

    def __init__(
        self,
        system_raw_path: Path,
        microphone_raw_path: Path,
        *,
        runtime_error_callback: Callable[[str, BaseException], None] | None = None,
    ) -> None:
        def report(
            endpoint: str,
            error: BaseException,
        ) -> None:
            if runtime_error_callback is not None:
                runtime_error_callback(endpoint, error)

        self._captures: dict[str, SystemAudioCapture] = {
            "system": SystemAudioCapture(
                Path(system_raw_path),
                endpoint="system",
                runtime_error_callback=lambda error: report(
                    "system", error),
            ),
            "microphone": SystemAudioCapture(
                Path(microphone_raw_path),
                endpoint="microphone",
                runtime_error_callback=lambda error: report(
                    "microphone", error),
            ),
        }
        self._tracks: tuple[CapturedAudioTrack, ...] = ()
        self._last_stop_errors: dict[str, str] = {}

    @property
    def captures(self) -> tuple[SystemAudioCapture, ...]:
        return tuple(self._captures.values())

    @property
    def tracks(self) -> tuple[CapturedAudioTrack, ...]:
        return self._tracks

    @property
    def audio_format(self) -> tuple[CapturedAudioTrack, ...]:
        return self._tracks

    @property
    def last_stop_errors(self) -> dict[str, str]:
        return dict(self._last_stop_errors)

    @property
    def started_monotonic_ns(self) -> int:
        starts = [
            int(capture.started_monotonic_ns)
            for capture in self._captures.values()
            if int(capture.started_monotonic_ns) > 0
        ]
        return min(starts) if starts else 0

    @property
    def is_running(self) -> bool:
        return any(
            bool(capture.is_running)
            for capture in self._captures.values()
        )

    def start(
        self,
        *,
        timeout: float = 5.0,
        cancel_event: threading.Event | None = None,
    ) -> tuple[CapturedAudioTrack, ...]:
        self._tracks = ()
        self._last_stop_errors.clear()
        system_capture = self._captures["system"]
        microphone_capture = self._captures["microphone"]
        try:
            system_format = system_capture.start(
                timeout=timeout,
                cancel_event=cancel_event,
            )
            if cancel_event is not None and cancel_event.is_set():
                raise SystemAudioError("系统声音与麦克风采集启动已取消")
            microphone_format = microphone_capture.start(
                timeout=timeout,
                cancel_event=cancel_event,
            )
        except BaseException:
            system_capture.discard(timeout=0.25)
            microphone_capture.discard(timeout=0.25)
            self._tracks = ()
            raise

        system_started = int(system_capture.started_monotonic_ns or 0)
        microphone_started = int(
            microphone_capture.started_monotonic_ns or 0)
        starts = [
            value
            for value in (system_started, microphone_started)
            if value > 0
        ]
        baseline = min(starts) if starts else time.monotonic_ns()
        self._tracks = (
            CapturedAudioTrack(
                raw_path=system_capture.raw_path,
                audio_format=system_format,
                start_offset_ms=max(
                    0.0, (system_started - baseline) / 1_000_000)
                if system_started
                else 0.0,
                source="system",
            ),
            CapturedAudioTrack(
                raw_path=microphone_capture.raw_path,
                audio_format=microphone_format,
                start_offset_ms=max(
                    0.0, (microphone_started - baseline) / 1_000_000)
                if microphone_started
                else 0.0,
                source="microphone",
            ),
        )
        return self._tracks

    def set_paused(self, paused: bool) -> None:
        first_error: BaseException | None = None
        for capture in self._captures.values():
            try:
                capture.set_paused(paused)
            except (OSError, RuntimeError, ValueError) as exc:
                if first_error is None:
                    first_error = exc
        if first_error is not None:
            raise first_error

    def request_stop(self) -> None:
        for capture in self._captures.values():
            capture.request_stop()

    def stop(self, timeout: float = 5.0) -> int:
        self._last_stop_errors.clear()
        total_frames = 0
        each_timeout = max(
            0.0, float(timeout) / max(1, len(self._captures)))
        for endpoint, capture in self._captures.items():
            try:
                total_frames += int(capture.stop(timeout=each_timeout))
            except (OSError, RuntimeError, ValueError) as exc:
                self._last_stop_errors[endpoint] = (
                    str(exc) or type(exc).__name__)
        return total_frames

    def discard(self, timeout: float = 1.0) -> bool:
        discarded = True
        each_timeout = max(
            0.0, float(timeout) / max(1, len(self._captures)))
        for capture in self._captures.values():
            try:
                discarded = capture.discard(
                    timeout=each_timeout) and discarded
            except (OSError, RuntimeError, ValueError):
                discarded = False
        return discarded


class _AVRational(ctypes.Structure):
    _fields_ = [
        ("num", ctypes.c_int),
        ("den", ctypes.c_int),
    ]


class _AVFormatContextPrefix(ctypes.Structure):
    _fields_ = [
        ("av_class", ctypes.c_void_p),
        ("iformat", ctypes.c_void_p),
        ("oformat", ctypes.c_void_p),
        ("priv_data", ctypes.c_void_p),
        ("pb", ctypes.c_void_p),
        ("ctx_flags", ctypes.c_int),
        ("nb_streams", ctypes.c_uint),
        ("streams", ctypes.c_void_p),
    ]


class _AVStreamPrefix(ctypes.Structure):
    _fields_ = [
        ("av_class", ctypes.c_void_p),
        ("index", ctypes.c_int),
        ("id", ctypes.c_int),
        ("codecpar", ctypes.c_void_p),
        ("priv_data", ctypes.c_void_p),
        ("time_base", _AVRational),
        ("start_time", ctypes.c_int64),
        ("duration", ctypes.c_int64),
        ("nb_frames", ctypes.c_int64),
    ]


class _AVPacketPrefix(ctypes.Structure):
    _fields_ = [
        ("buf", ctypes.c_void_p),
        ("pts", ctypes.c_int64),
        ("dts", ctypes.c_int64),
        ("data", ctypes.c_void_p),
        ("size", ctypes.c_int),
        ("stream_index", ctypes.c_int),
        ("flags", ctypes.c_int),
        ("side_data", ctypes.c_void_p),
        ("side_data_elems", ctypes.c_int),
        ("duration", ctypes.c_int64),
        ("pos", ctypes.c_int64),
        ("opaque", ctypes.c_void_p),
        ("opaque_ref", ctypes.c_void_p),
        ("time_base", _AVRational),
    ]


_AV_NOPTS_VALUE = -(1 << 63)
_AVERROR_EOF = -541478725
_AVIO_FLAG_WRITE = 2
_AV_TIME_BASE_Q = _AVRational(1, 1_000_000)
_FFMPEG_LIBRARIES: dict[str, object] | None = None


def _load_ffmpeg_libraries():
    global _FFMPEG_LIBRARIES
    if _FFMPEG_LIBRARIES is not None:
        return _FFMPEG_LIBRARIES
    if sys.platform != "win32":
        raise SystemAudioError("系统声音封装仅支持 Windows")
    try:
        import PySide6
    except ImportError as exc:
        raise SystemAudioError("未找到 PySide6 附带的媒体库") from exc

    package_dir = Path(PySide6.__file__).resolve().parent
    search_dirs = [package_dir]
    frozen_root = getattr(sys, "_MEIPASS", None)
    if frozen_root:
        bundle_root = Path(frozen_root)
        search_dirs.extend((
            bundle_root,
            bundle_root / "PySide6",
            bundle_root / "lib",
            bundle_root / "lib" / "PySide6",
        ))

    directory = next(
        (path for path in search_dirs if (path / "avformat-61.dll").is_file()),
        package_dir,
    )
    add_dll_directory = getattr(os, "add_dll_directory", None)
    if add_dll_directory is not None:
        try:
            _FFMPEG_LIBRARIES_DIRECTORY = add_dll_directory(
                str(directory))
            globals()["_FFMPEG_LIBRARIES_DIRECTORY"] = (
                _FFMPEG_LIBRARIES_DIRECTORY)
        except OSError:
            pass

    names = (
        "avutil-59.dll",
        "swresample-5.dll",
        "swscale-8.dll",
        "avcodec-61.dll",
        "avformat-61.dll",
    )
    for name in names:
        if not (directory / name).is_file():
            raise SystemAudioError(f"缺少媒体封装组件：{name}")
    try:
        libraries = {
            name: ctypes.WinDLL(str(directory / name))
            for name in names
        }
    except OSError as exc:
        raise SystemAudioError(f"无法加载媒体封装组件：{exc}") from exc

    avformat = libraries["avformat-61.dll"]
    avcodec = libraries["avcodec-61.dll"]
    avutil = libraries["avutil-59.dll"]
    if avformat.avformat_version() >> 16 != 61:
        raise SystemAudioError("当前 PySide6 附带的 FFmpeg 版本不兼容")

    avformat.avformat_open_input.argtypes = [
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.c_char_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    avformat.avformat_open_input.restype = ctypes.c_int
    avformat.avformat_find_stream_info.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    avformat.avformat_find_stream_info.restype = ctypes.c_int
    avformat.avformat_alloc_output_context2.argtypes = [
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.c_void_p,
        ctypes.c_char_p,
        ctypes.c_char_p,
    ]
    avformat.avformat_alloc_output_context2.restype = ctypes.c_int
    avformat.avformat_new_stream.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    avformat.avformat_new_stream.restype = ctypes.c_void_p
    avcodec.avcodec_parameters_copy.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    avcodec.avcodec_parameters_copy.restype = ctypes.c_int
    avformat.avio_open.argtypes = [
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.c_char_p,
        ctypes.c_int,
    ]
    avformat.avio_open.restype = ctypes.c_int
    avformat.avio_close.argtypes = [ctypes.c_void_p]
    avformat.avio_close.restype = ctypes.c_int
    avformat.avformat_write_header.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    avformat.avformat_write_header.restype = ctypes.c_int
    avformat.av_read_frame.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    avformat.av_read_frame.restype = ctypes.c_int
    avformat.av_interleaved_write_frame.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    avformat.av_interleaved_write_frame.restype = ctypes.c_int
    avformat.av_write_trailer.argtypes = [ctypes.c_void_p]
    avformat.av_write_trailer.restype = ctypes.c_int
    avformat.avformat_close_input.argtypes = [
        ctypes.POINTER(ctypes.c_void_p),
    ]
    avformat.avformat_close_input.restype = None
    avformat.avformat_free_context.argtypes = [ctypes.c_void_p]
    avformat.avformat_free_context.restype = None
    avcodec.av_packet_alloc.argtypes = []
    avcodec.av_packet_alloc.restype = ctypes.c_void_p
    avcodec.av_packet_free.argtypes = [
        ctypes.POINTER(ctypes.c_void_p),
    ]
    avcodec.av_packet_free.restype = None
    avcodec.av_packet_unref.argtypes = [ctypes.c_void_p]
    avcodec.av_packet_unref.restype = None
    avcodec.av_packet_rescale_ts.argtypes = [
        ctypes.c_void_p,
        _AVRational,
        _AVRational,
    ]
    avcodec.av_packet_rescale_ts.restype = None
    avutil.av_rescale_q.argtypes = [
        ctypes.c_int64,
        _AVRational,
        _AVRational,
    ]
    avutil.av_rescale_q.restype = ctypes.c_int64
    avutil.av_strerror.argtypes = [
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_size_t,
    ]
    avutil.av_strerror.restype = ctypes.c_int
    avutil.avutil_version.restype = ctypes.c_uint
    _FFMPEG_LIBRARIES = libraries
    return libraries


def _ffmpeg_error(avutil, code: int, operation: str) -> SystemAudioError:
    buffer = ctypes.create_string_buffer(256)
    avutil.av_strerror(int(code), buffer, len(buffer))
    detail = buffer.value.decode("utf-8", "replace")
    return SystemAudioError(
        f"{operation}失败 ({code}): {detail or '未知媒体错误'}")


def _format_context(pointer: ctypes.c_void_p):
    return ctypes.cast(
        pointer, ctypes.POINTER(_AVFormatContextPrefix)).contents


def _stream_pointer(context: ctypes.c_void_p, index: int) -> int:
    context_prefix = _format_context(context)
    streams = ctypes.cast(
        context_prefix.streams,
        ctypes.POINTER(ctypes.c_void_p),
    )
    return int(streams[index] or 0)


def _stream_prefix(stream_pointer: int) -> _AVStreamPrefix:
    return ctypes.cast(
        ctypes.c_void_p(stream_pointer),
        ctypes.POINTER(_AVStreamPrefix),
    ).contents


def _stream_codec_type(context: ctypes.c_void_p, index: int) -> int:
    stream = _stream_prefix(_stream_pointer(context, index))
    codecpar = ctypes.cast(
        stream.codecpar, ctypes.POINTER(ctypes.c_int)
    )
    return int(codecpar.contents.value)


def _find_stream_index(
    context: ctypes.c_void_p,
    codec_type: int,
    label: str,
) -> int:
    count = int(_format_context(context).nb_streams)
    for index in range(count):
        if _stream_codec_type(context, index) == codec_type:
            return index
    raise SystemAudioError(f"媒体文件不包含可用的{label}流")


def _read_selected_packet(
    avformat,
    avcodec,
    avutil,
    context: ctypes.c_void_p,
    packet: ctypes.c_void_p,
    stream_index: int,
) -> bool:
    while True:
        result = avformat.av_read_frame(context, packet)
        if result == _AVERROR_EOF:
            return False
        if result < 0:
            raise _ffmpeg_error(avutil, result, "读取待封装媒体数据")
        if int(_packet_pointer(packet).stream_index) == stream_index:
            return True
        avcodec.av_packet_unref(packet)


def _open_input(avformat, avutil, path: Path) -> ctypes.c_void_p:
    context = ctypes.c_void_p()
    encoded = os.fsencode(path)
    result = avformat.avformat_open_input(
        ctypes.byref(context), encoded, None, None)
    if result < 0:
        raise _ffmpeg_error(avutil, result, "打开媒体文件")
    result = avformat.avformat_find_stream_info(context, None)
    if result < 0:
        avformat.avformat_close_input(ctypes.byref(context))
        raise _ffmpeg_error(avutil, result, "读取媒体流信息")
    return context


def media_streams(path: Path) -> list[MediaStreamInfo]:
    """Return stream metadata for *path* using PySide6's FFmpeg libraries."""
    libraries = _load_ffmpeg_libraries()
    avformat = libraries["avformat-61.dll"]
    avutil = libraries["avutil-59.dll"]
    context = _open_input(avformat, avutil, Path(path))
    try:
        prefix = _format_context(context)
        streams: list[MediaStreamInfo] = []
        for index in range(int(prefix.nb_streams)):
            stream_pointer = _stream_pointer(context, index)
            stream = _stream_prefix(stream_pointer)
            codecpar = ctypes.cast(
                stream.codecpar, ctypes.POINTER(ctypes.c_int * 2)
            )
            streams.append(
                MediaStreamInfo(
                    codec_type=int(codecpar.contents[0]),
                    codec_id=int(codecpar.contents[1]),
                    time_base_num=int(stream.time_base.num),
                    time_base_den=int(stream.time_base.den),
                    duration=int(stream.duration),
                )
            )
        return streams
    finally:
        avformat.avformat_close_input(ctypes.byref(context))


def _packet_pointer(packet: ctypes.c_void_p) -> _AVPacketPrefix:
    return ctypes.cast(
        packet, ctypes.POINTER(_AVPacketPrefix)).contents


def _packet_sort_time(
    avutil,
    packet: ctypes.c_void_p,
    stream: _AVStreamPrefix,
) -> int:
    prefix = _packet_pointer(packet)
    value = (
        prefix.dts
        if prefix.dts != _AV_NOPTS_VALUE
        else prefix.pts
    )
    if value == _AV_NOPTS_VALUE:
        return 0
    return int(avutil.av_rescale_q(
        int(value), stream.time_base, _AV_TIME_BASE_Q))


def mux_video_audio(
    video_path: Path,
    audio_path: Path,
    output_path: Path,
    output_format: str,
) -> None:
    """Stream-copy one video and one audio stream into a new container."""
    format_name = {
        "MP4": b"mp4",
        "WMV": b"asf",
    }.get(str(output_format).upper())
    if format_name is None:
        raise SystemAudioError(
            f"不支持的系统声音录制格式：{output_format}")
    video_path = Path(video_path)
    audio_path = Path(audio_path)
    output_path = Path(output_path)
    try:
        output_path.unlink(missing_ok=True)
    except OSError as exc:
        raise SystemAudioError(f"无法清理临时录屏文件：{exc}") from exc

    libraries = _load_ffmpeg_libraries()
    avformat = libraries["avformat-61.dll"]
    avcodec = libraries["avcodec-61.dll"]
    avutil = libraries["avutil-59.dll"]
    inputs: list[ctypes.c_void_p] = []
    output_context = ctypes.c_void_p()
    output_pb = ctypes.c_void_p()
    packet_holders: list[ctypes.c_void_p] = []
    cleanup_packets: list[ctypes.c_void_p] = []
    completed = False
    try:
        video_ctx = _open_input(avformat, avutil, video_path)
        inputs.append(video_ctx)
        audio_ctx = _open_input(avformat, avutil, audio_path)
        inputs.append(audio_ctx)

        input_stream_indices = [
            _find_stream_index(video_ctx, 0, "视频"),
            _find_stream_index(audio_ctx, 1, "音频"),
        ]

        result = avformat.avformat_alloc_output_context2(
            ctypes.byref(output_context),
            None,
            format_name,
            os.fsencode(output_path),
        )
        if result < 0 or not output_context.value:
            raise _ffmpeg_error(avutil, result, "创建输出容器")

        input_stream_pointers = [
            _stream_pointer(video_ctx, input_stream_indices[0]),
            _stream_pointer(audio_ctx, input_stream_indices[1]),
        ]
        output_stream_pointers: list[int] = []
        for input_stream_pointer in input_stream_pointers:
            input_stream = _stream_prefix(input_stream_pointer)
            output_stream_pointer = avformat.avformat_new_stream(
                output_context, None)
            if not output_stream_pointer:
                raise SystemAudioError("创建输出媒体流失败")
            output_stream_pointers.append(
                int(output_stream_pointer))
            result = avcodec.avcodec_parameters_copy(
                _stream_prefix(output_stream_pointer).codecpar,
                input_stream.codecpar,
            )
            if result < 0:
                raise _ffmpeg_error(
                    avutil, result, "复制媒体流参数")
            codecpar = _stream_prefix(
                output_stream_pointer).codecpar
            ctypes.c_uint32.from_address(codecpar + 8).value = 0
            output_stream = _stream_prefix(
                output_stream_pointer)
            output_stream.time_base = _AVRational(
                input_stream.time_base.num,
                input_stream.time_base.den,
            )
            output_stream.start_time = input_stream.start_time
            output_stream.duration = input_stream.duration
            output_stream.nb_frames = input_stream.nb_frames

        result = avformat.avio_open(
            ctypes.byref(output_pb),
            os.fsencode(output_path),
            _AVIO_FLAG_WRITE,
        )
        if result < 0 or not output_pb.value:
            raise _ffmpeg_error(avutil, result, "打开输出文件")
        _format_context(output_context).pb = output_pb.value
        result = avformat.avformat_write_header(
            output_context, None)
        if result < 0:
            raise _ffmpeg_error(avutil, result, "写入媒体头部")

        output_streams = [
            _stream_prefix(pointer)
            for pointer in output_stream_pointers
        ]
        input_streams = [
            _stream_prefix(pointer)
            for pointer in input_stream_pointers
        ]
        for _ in range(2):
            packet_holders.append(
                ctypes.c_void_p(avcodec.av_packet_alloc()))
            if not packet_holders[-1].value:
                raise SystemAudioError("分配媒体数据包失败")
            cleanup_packets.append(packet_holders[-1])

        active = [True, True]
        for index in range(2):
            active[index] = _read_selected_packet(
                avformat,
                avcodec,
                avutil,
                inputs[index],
                packet_holders[index],
                input_stream_indices[index],
            )

        while any(active):
            choices = [
                (
                    _packet_sort_time(
                        avutil,
                        packet_holders[index],
                        input_streams[index],
                    ),
                    index,
                )
                for index in range(2)
                if active[index]
            ]
            _, chosen = min(choices)
            packet = packet_holders[chosen]
            packet_prefix = _packet_pointer(packet)
            avcodec.av_packet_rescale_ts(
                packet,
                input_streams[chosen].time_base,
                output_streams[chosen].time_base,
            )
            packet_prefix = _packet_pointer(packet)
            if packet_prefix.pts == _AV_NOPTS_VALUE:
                packet_prefix.pts = packet_prefix.dts
            if packet_prefix.dts == _AV_NOPTS_VALUE:
                packet_prefix.dts = packet_prefix.pts
            packet_prefix.stream_index = chosen
            packet_prefix.pos = -1
            result = avformat.av_interleaved_write_frame(
                output_context, packet)
            if result < 0:
                raise _ffmpeg_error(
                    avutil, result, "写入封装媒体数据")
            avcodec.av_packet_unref(packet)
            active[chosen] = _read_selected_packet(
                avformat,
                avcodec,
                avutil,
                inputs[chosen],
                packet,
                input_stream_indices[chosen],
            )

        result = avformat.av_write_trailer(output_context)
        if result < 0:
            raise _ffmpeg_error(avutil, result, "写入媒体尾部")
        result = avformat.avio_close(output_pb)
        output_pb.value = None
        if result < 0:
            raise _ffmpeg_error(avutil, result, "关闭输出媒体文件")
        completed = True
    finally:
        for packet in cleanup_packets:
            if packet.value:
                avcodec.av_packet_free(ctypes.byref(packet))
        if output_pb.value:
            avformat.avio_close(output_pb)
            output_pb.value = None
        if output_context.value:
            avformat.avformat_free_context(output_context)
        for context in inputs:
            if context.value:
                avformat.avformat_close_input(ctypes.byref(context))
        if not completed:
            try:
                output_path.unlink(missing_ok=True)
            except OSError:
                pass


def _mf_call(
    pointer: ctypes.c_void_p | int,
    index: int,
    result_type,
    argument_types: tuple,
    *arguments,
):
    return _com_call(
        pointer, index, result_type, argument_types, *arguments)


def _mf_attr_uint32(
    media_type: ctypes.c_void_p,
    key: _GUID,
    default: int | None = None,
) -> int | None:
    value = wintypes.UINT()
    result = _mf_call(
        media_type,
        7,
        wintypes.LONG,
        (ctypes.POINTER(_GUID), ctypes.POINTER(wintypes.UINT)),
        ctypes.byref(key),
        ctypes.byref(value),
    )
    if int(result) < 0:
        return default
    return int(value.value)


def _mf_attr_guid(
    media_type: ctypes.c_void_p,
    key: _GUID,
) -> _GUID | None:
    value = _GUID()
    result = _mf_call(
        media_type,
        10,
        wintypes.LONG,
        (ctypes.POINTER(_GUID), ctypes.POINTER(_GUID)),
        ctypes.byref(key),
        ctypes.byref(value),
    )
    if int(result) < 0:
        return None
    return value


def _guid_matches(left: _GUID | None, right: _GUID) -> bool:
    if left is None:
        return False
    return bytes(left) == bytes(right)


@dataclass
class _EncoderSelection:
    transform: ctypes.c_void_p
    output_type: ctypes.c_void_p
    input_type: ctypes.c_void_p

    def release(self) -> None:
        _com_release(self.input_type)
        _com_release(self.output_type)
        _com_release(self.transform)


def _input_type_matches(
    media_type: ctypes.c_void_p,
    audio_format: AudioFormat,
) -> bool:
    major = _mf_attr_guid(media_type, _MF_MT_MAJOR_TYPE)
    subtype = _mf_attr_guid(media_type, _MF_MT_SUBTYPE)
    if not _guid_matches(major, _MF_MEDIA_TYPE_AUDIO):
        return False
    expected_subtype = (
        _MF_AUDIO_FORMAT_IEEE_FLOAT
        if audio_format.sample_kind == "float32"
        else _MF_AUDIO_FORMAT_PCM
    )
    if not _guid_matches(subtype, expected_subtype):
        return False
    if (
        _mf_attr_uint32(
            media_type, _MF_MT_AUDIO_NUM_CHANNELS
        )
        != audio_format.channels
    ):
        return False
    if (
        _mf_attr_uint32(
            media_type, _MF_MT_AUDIO_SAMPLES_PER_SECOND
        )
        != audio_format.sample_rate
    ):
        return False
    bits = _mf_attr_uint32(
        media_type, _MF_MT_AUDIO_BITS_PER_SAMPLE)
    block = _mf_attr_uint32(
        media_type, _MF_MT_AUDIO_BLOCK_ALIGNMENT)
    if audio_format.sample_kind == "float32":
        # The Windows AAC encoder advertises an IEEE_FLOAT input type while
        # leaving the bit-depth/alignment fields at their 16-bit defaults.
        reported_block = audio_format.channels * 2
        if bits not in {None, 16, 32}:
            return False
        if block not in {None, reported_block, audio_format.block_align}:
            return False
    else:
        if bits is not None and bits != audio_format.bits_per_sample:
            return False
        if block is not None and block != audio_format.block_align:
            return False
    return True


def _configure_input_type(
    media_type: ctypes.c_void_p,
    audio_format: AudioFormat,
) -> None:
    if audio_format.sample_kind != "float32":
        return
    properties = (
        (
            _MF_MT_AUDIO_BITS_PER_SAMPLE,
            audio_format.bits_per_sample,
        ),
        (
            _MF_MT_AUDIO_BLOCK_ALIGNMENT,
            audio_format.block_align,
        ),
        (
            _MF_MT_AUDIO_AVG_BYTES_PER_SECOND,
            audio_format.bytes_per_second,
        ),
    )
    for key, value in properties:
        result = _mf_call(
            media_type,
            21,
            wintypes.LONG,
            (ctypes.POINTER(_GUID), wintypes.UINT),
            ctypes.byref(key),
            value,
        )
        _check_hresult(result, "配置系统音频输入格式")


def _encoder_audio_format(audio_format: AudioFormat) -> AudioFormat:
    target_channels = 2 if audio_format.channels > 2 else audio_format.channels
    if audio_format.sample_kind == "float32" and target_channels == audio_format.channels:
        return audio_format
    return AudioFormat(
        sample_rate=audio_format.sample_rate,
        channels=target_channels,
        block_align=target_channels * 2,
        bits_per_sample=16,
        channel_mask=(
            audio_format.channel_mask
            if target_channels == audio_format.channels
            else 0x3
        ),
        sample_kind="pcm16",
        format_tag=1,
    )


def _select_encoder(
    libraries,
    audio_format: AudioFormat,
    output_format: str,
) -> _EncoderSelection:
    mfplat = libraries["mfplat"]
    ole32 = libraries["ole32"]
    target_subtype = (
        _MF_AUDIO_FORMAT_AAC
        if output_format.upper() == "MP4"
        else _MF_AUDIO_FORMAT_WMA_V2
    )
    activates = ctypes.POINTER(ctypes.c_void_p)()
    count = wintypes.UINT()
    category = _guid(_MFT_CATEGORY_AUDIO_ENCODER)
    result = mfplat.MFTEnumEx(
        ctypes.byref(category),
        _MFT_ENUM_FLAG_ALL,
        None,
        None,
        ctypes.byref(activates),
        ctypes.byref(count),
    )
    _check_hresult(result, "枚举系统音频编码器")
    if not activates or count.value == 0:
        raise SystemAudioError("系统中未找到可用的音频编码器")

    selection: _EncoderSelection | None = None
    try:
        for activate_index in range(int(count.value)):
            activate = ctypes.c_void_p(
                activates[activate_index])
            transform = ctypes.c_void_p()
            try:
                result = _mf_call(
                    activate,
                    33,
                    wintypes.LONG,
                    (
                        ctypes.POINTER(_GUID),
                        ctypes.POINTER(ctypes.c_void_p),
                    ),
                    ctypes.byref(_IID_IMFTRANSFORM),
                    ctypes.byref(transform),
                )
                if result < 0 or not transform.value:
                    continue
                selection = _try_transform(
                    transform,
                    target_subtype,
                    audio_format,
                    output_format,
                )
                if selection is not None:
                    break
            finally:
                if selection is None:
                    _com_release(transform)
    finally:
        for index in range(int(count.value)):
            activate = activates[index]
            if activate:
                pointer = ctypes.c_void_p(activate)
                _com_release(pointer)
        if activates:
            ole32.CoTaskMemFree(activates)
    if selection is None:
        codec = "AAC" if output_format.upper() == "MP4" else "WMA"
        raise SystemAudioError(
            f"系统未提供匹配当前音频格式的 {codec} 编码器")
    return selection


def _try_transform(
    transform: ctypes.c_void_p,
    target_subtype: _GUID,
    audio_format: AudioFormat,
    output_format: str,
) -> _EncoderSelection | None:
    candidates: list[
        tuple[int, int, ctypes.c_void_p]
    ] = []
    index = 0
    while True:
        output_type = ctypes.c_void_p()
        result = _mf_call(
            transform,
            14,
            wintypes.LONG,
            (
                wintypes.DWORD,
                wintypes.DWORD,
                ctypes.POINTER(ctypes.c_void_p),
            ),
            0,
            index,
            ctypes.byref(output_type),
        )
        if int(result) == _MF_E_NO_MORE_TYPES:
            break
        if result < 0:
            _com_release(output_type)
            break
        index += 1
        subtype = _mf_attr_guid(output_type, _MF_MT_SUBTYPE)
        if not _guid_matches(subtype, target_subtype):
            _com_release(output_type)
            continue
        channels = _mf_attr_uint32(
            output_type, _MF_MT_AUDIO_NUM_CHANNELS)
        sample_rate = _mf_attr_uint32(
            output_type, _MF_MT_AUDIO_SAMPLES_PER_SECOND)
        if (
            channels != audio_format.channels
            or sample_rate != audio_format.sample_rate
        ):
            _com_release(output_type)
            continue
        if output_format.upper() == "MP4":
            profile = _mf_attr_uint32(
                output_type, _MF_MT_AAC_PROFILE, 41)
            if profile not in {None, 41}:
                _com_release(output_type)
                continue
        average = _mf_attr_uint32(
            output_type,
            _MF_MT_AUDIO_AVG_BYTES_PER_SECOND,
            0,
        ) or 0
        score = abs(int(average) - 16_000)
        candidates.append((score, index, output_type))

    candidates.sort(key=lambda item: (item[0], item[1]))
    for _score, _index, output_type in candidates:
        result = _mf_call(
            transform,
            16,
            wintypes.LONG,
            (
                wintypes.DWORD,
                ctypes.c_void_p,
                wintypes.DWORD,
            ),
            0,
            output_type,
            0,
        )
        if result < 0:
            _com_release(output_type)
            continue
        input_type = _find_input_type(
            transform, audio_format)
        if input_type is None:
            _com_release(output_type)
            continue
        try:
            _configure_input_type(input_type, audio_format)
        except SystemAudioError:
            _com_release(input_type)
            _com_release(output_type)
            continue
        for _other_score, _other_index, other_type in candidates:
            if other_type.value != output_type.value:
                _com_release(other_type)
        return _EncoderSelection(
            transform=transform,
            output_type=output_type,
            input_type=input_type,
        )
    for _score, _index, output_type in candidates:
        _com_release(output_type)
    return None


def _find_input_type(
    transform: ctypes.c_void_p,
    audio_format: AudioFormat,
) -> ctypes.c_void_p | None:
    index = 0
    while True:
        input_type = ctypes.c_void_p()
        result = _mf_call(
            transform,
            13,
            wintypes.LONG,
            (
                wintypes.DWORD,
                wintypes.DWORD,
                ctypes.POINTER(ctypes.c_void_p),
            ),
            0,
            index,
            ctypes.byref(input_type),
        )
        if int(result) == _MF_E_NO_MORE_TYPES:
            return None
        if result < 0:
            _com_release(input_type)
            return None
        index += 1
        if _input_type_matches(input_type, audio_format):
            return input_type
        _com_release(input_type)


def _load_media_foundation():
    if sys.platform != "win32":
        raise SystemAudioError("系统声音编码仅支持 Windows")
    mfplat = ctypes.WinDLL("mfplat")
    mfreadwrite = ctypes.WinDLL("mfreadwrite")
    ole32 = ctypes.WinDLL("ole32")

    mfplat.MFStartup.argtypes = [wintypes.ULONG, wintypes.DWORD]
    mfplat.MFStartup.restype = wintypes.LONG
    mfplat.MFShutdown.argtypes = []
    mfplat.MFShutdown.restype = wintypes.LONG
    mfplat.MFTEnumEx.argtypes = [
        ctypes.POINTER(_GUID),
        wintypes.UINT,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)),
        ctypes.POINTER(wintypes.UINT),
    ]
    mfplat.MFTEnumEx.restype = wintypes.LONG
    ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    ole32.CoTaskMemFree.restype = None
    mfplat.MFCreateSample.argtypes = [
        ctypes.POINTER(ctypes.c_void_p)]
    mfplat.MFCreateSample.restype = wintypes.LONG
    mfplat.MFCreateMemoryBuffer.argtypes = [
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    mfplat.MFCreateMemoryBuffer.restype = wintypes.LONG
    mfreadwrite.MFCreateSinkWriterFromURL.argtypes = [
        wintypes.LPCWSTR,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    mfreadwrite.MFCreateSinkWriterFromURL.restype = wintypes.LONG
    return {
        "mfplat": mfplat,
        "mfreadwrite": mfreadwrite,
        "ole32": ole32,
    }


def encode_audio_file(
    raw_path: Path,
    audio_format: AudioFormat,
    output_path: Path,
    output_format: str,
    *,
    duration_ms: int | None = None,
) -> None:
    """Encode raw PCM samples to AAC-in-M4A or WMA-in-WMA."""
    raw_path = Path(raw_path)
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        output_path.unlink(missing_ok=True)
    except OSError as exc:
        raise SystemAudioError(f"无法清理临时音频文件：{exc}") from exc

    libraries = _load_media_foundation()
    mfplat = libraries["mfplat"]
    ole32 = libraries["ole32"]
    com_initialized = False
    mf_started = False
    selection: _EncoderSelection | None = None
    writer = ctypes.c_void_p()
    failed = False
    try:
        result = ole32.CoInitializeEx(None, _COINIT_MULTITHREADED)
        result_code = int(result) & 0xFFFFFFFF
        if result_code in {_S_OK, _S_FALSE}:
            com_initialized = True
        elif result_code != _RPC_E_CHANGED_MODE:
            _check_hresult(result, "初始化音频编码线程")
        result = mfplat.MFStartup(_MF_VERSION, _MFSTARTUP_FULL)
        _check_hresult(result, "启动系统媒体编码器")
        mf_started = True
        encoder_format = _encoder_audio_format(audio_format)
        selection = _select_encoder(
            libraries, encoder_format, output_format)

        result = libraries[
            "mfreadwrite"
        ].MFCreateSinkWriterFromURL(
            str(output_path),
            None,
            None,
            ctypes.byref(writer),
        )
        _check_hresult(result, "创建音频编码输出")
        stream_index = wintypes.DWORD()
        result = _mf_call(
            writer,
            3,
            wintypes.LONG,
            (
                ctypes.c_void_p,
                ctypes.POINTER(wintypes.DWORD),
            ),
            selection.output_type,
            ctypes.byref(stream_index),
        )
        _check_hresult(result, "添加音频编码流")
        result = _mf_call(
            writer,
            4,
            wintypes.LONG,
            (
                wintypes.DWORD,
                ctypes.c_void_p,
                ctypes.c_void_p,
            ),
            stream_index.value,
            selection.input_type,
            None,
        )
        _check_hresult(result, "设置音频编码输入格式")
        result = _mf_call(
            writer, 5, wintypes.LONG, ())
        _check_hresult(result, "开始音频编码")

        total_bytes = raw_path.stat().st_size
        total_frames = total_bytes // audio_format.block_align
        if duration_ms is not None and duration_ms > 0:
            target_frames = round(
                duration_ms * audio_format.sample_rate / 1000)
        else:
            target_frames = total_frames
        if target_frames <= 0:
            target_frames = 1

        frames_written = 0
        chunk_frames = max(1, audio_format.sample_rate // 10)
        with raw_path.open("rb") as stream:
            while frames_written < target_frames:
                wanted_frames = min(
                    chunk_frames, target_frames - frames_written)
                wanted_bytes = wanted_frames * audio_format.block_align
                payload = stream.read(wanted_bytes)
                actual_frames = len(payload) // audio_format.block_align
                if actual_frames < wanted_frames:
                    payload += b"\0" * (
                        (wanted_frames - actual_frames)
                        * audio_format.block_align
                    )
                if audio_format != encoder_format:
                    payload = _convert_to_pcm16(
                        payload,
                        audio_format,
                        target_channels=encoder_format.channels,
                    )
                start_ticks = round(
                    frames_written
                    * 10_000_000
                    / audio_format.sample_rate
                )
                end_ticks = round(
                    (frames_written + wanted_frames)
                    * 10_000_000
                    / audio_format.sample_rate
                )
                _write_mf_sample(
                    mfplat,
                    writer,
                    stream_index.value,
                    payload,
                    start_ticks,
                    max(1, end_ticks - start_ticks),
                )
                frames_written += wanted_frames
        result = _mf_call(
            writer, 11, wintypes.LONG, ())
        _check_hresult(result, "完成音频编码")
    except BaseException:
        failed = True
        raise
    finally:
        _com_release(writer)
        if selection is not None:
            selection.release()
        if mf_started:
            mfplat.MFShutdown()
        if com_initialized:
            ole32.CoUninitialize()
        if failed:
            try:
                output_path.unlink(missing_ok=True)
            except OSError:
                pass


def _sample_as_float(
    payload: bytes,
    offset: int,
    width: int,
    sample_kind: str,
) -> float:
    if sample_kind == "float32":
        value = struct.unpack_from("<f", payload, offset)[0]
        return value if math.isfinite(value) else 0.0
    integer = int.from_bytes(
        payload[offset:offset + width], "little", signed=True)
    if sample_kind == "pcm16":
        return integer / 32768.0
    if sample_kind == "pcm24":
        return integer / 8388608.0
    if sample_kind == "pcm32":
        return integer / 2147483648.0
    raise SystemAudioError(
        f"不支持转换的系统音频格式：{sample_kind}")


def _downmix_weights(
    channels: int,
    channel_mask: int,
) -> list[tuple[float, float]]:
    roles: list[int] = []
    if channel_mask:
        roles = [
            bit
            for bit in range(32)
            if channel_mask & (1 << bit)
        ]
    if len(roles) < channels:
        roles = [0, 1, 2, 3, 4, 5, 9, 10, 6, 7, 8, 11, 12, 13, 14, 15]
        roles = roles[:channels]
        while len(roles) < channels:
            roles.append(2)

    side = math.sqrt(0.5)
    weights: list[tuple[float, float]] = []
    for role in roles[:channels]:
        if role == 0:
            weights.append((1.0, 0.0))
        elif role == 1:
            weights.append((0.0, 1.0))
        elif role == 2:
            weights.append((side, side))
        elif role == 3:
            weights.append((0.5, 0.5))
        elif role in {4, 6, 9, 12, 15}:
            weights.append((side, 0.0))
        elif role in {5, 7, 10, 14, 17}:
            weights.append((0.0, side))
        elif role in {8, 11, 13, 16}:
            weights.append((side, side))
        else:
            weights.append((0.5, 0.5))
    return weights


def _convert_to_pcm16(
    payload: bytes,
    audio_format: AudioFormat,
    target_channels: int | None = None,
) -> bytes:
    """Convert interleaved samples to signed 16-bit PCM.

    Multichannel loopback endpoints are folded to stereo while preserving
    the frame count. The target block alignment always matches the PCM16
    encoder input instead of trusting a narrower valid-bits declaration.
    """
    target = (
        audio_format.channels
        if target_channels is None
        else int(target_channels)
    )
    if target <= 0:
        raise SystemAudioError("系统音频目标声道数无效")
    widths = {
        "pcm16": 2,
        "pcm24": 3,
        "pcm32": 4,
        "float32": 4,
    }
    width = widths.get(audio_format.sample_kind, 0)
    if (
        width <= 0
        or audio_format.block_align
        != audio_format.channels * width
    ):
        raise SystemAudioError("系统音频采样格式无法转换")
    if (
        audio_format.sample_kind == "pcm16"
        and target == audio_format.channels
    ):
        return payload
    frame_count = len(payload) // audio_format.block_align
    if target != audio_format.channels:
        if target != 2 or audio_format.channels <= 2:
            raise SystemAudioError("当前系统音频声道布局无法转换")
        weights = _downmix_weights(
            audio_format.channels, audio_format.channel_mask)
        output = bytearray(frame_count * 4)
        source_offset = 0
        target_offset = 0
        for _frame in range(frame_count):
            left = 0.0
            right = 0.0
            for channel in range(audio_format.channels):
                sample = _sample_as_float(
                    payload,
                    source_offset,
                    width,
                    audio_format.sample_kind,
                )
                source_offset += width
                left_weight, right_weight = weights[channel]
                left += sample * left_weight
                right += sample * right_weight
            for sample_value in (left, right):
                clamped = max(-1.0, min(1.0, sample_value))
                if clamped <= -1.0:
                    encoded = -32768
                elif clamped >= 1.0:
                    encoded = 32767
                else:
                    encoded = round(clamped * 32767.0)
                output[target_offset:target_offset + 2] = int(
                    encoded).to_bytes(2, "little", signed=True)
                target_offset += 2
        return bytes(output)

    sample_count = frame_count * audio_format.channels
    output = bytearray(sample_count * 2)
    if audio_format.sample_kind == "float32":
        samples = array.array("f")
        samples.frombytes(
            payload[:frame_count * audio_format.block_align])
        if sys.byteorder != "little":
            samples.byteswap()
        for index, sample in enumerate(samples):
            if not math.isfinite(sample):
                value = 0
            elif sample >= 1.0:
                value = 32767
            elif sample <= -1.0:
                value = -32768
            else:
                value = round(sample * 32767.0)
            output[index * 2:index * 2 + 2] = int(
                value).to_bytes(2, "little", signed=True)
        return bytes(output)
    if audio_format.sample_kind in {"pcm24", "pcm32"}:
        for index in range(sample_count):
            start = index * width
            sample = int.from_bytes(
                payload[start:start + width], "little", signed=True)
            if width == 3:
                value = sample >> 8
            else:
                value = sample >> 16
            value = max(-32768, min(32767, value))
            output[index * 2:index * 2 + 2] = value.to_bytes(
                2, "little", signed=True)
        return bytes(output)
    raise SystemAudioError(
        f"不支持转换的系统音频格式：{audio_format.sample_kind}")


class _ResamplingPcm16Track:
    """Stream one captured PCM track as aligned 16-bit stereo samples."""

    _READ_FRAMES = 8192
    _DROP_THRESHOLD_FRAMES = 16384

    def __init__(
        self,
        track: CapturedAudioTrack,
        target_sample_rate: int,
    ) -> None:
        self._path = Path(track.raw_path)
        self._format = track.audio_format
        self._target_sample_rate = max(1, int(target_sample_rate))
        self._source_sample_rate = max(
            1, int(self._format.sample_rate))
        self._step = (
            self._source_sample_rate / self._target_sample_rate)
        self._offset_frames = max(
            0,
            round(
                max(0.0, float(track.start_offset_ms))
                * self._target_sample_rate
                / 1000.0
            ),
        )
        file_size = self._path.stat().st_size
        self._source_frames = max(
            0, file_size // max(1, self._format.block_align))
        self._source_output_frames = (
            0
            if self._source_frames <= 0
            else math.ceil(
                self._source_frames
                * self._target_sample_rate
                / self._source_sample_rate
            )
        )
        self._output_frames = (
            self._offset_frames + self._source_output_frames)
        self._stream = self._path.open("rb")
        self._samples = array.array("h")
        self._buffer_start_frame = 0
        self._buffered_frames = 0
        self._eof = False

    @property
    def output_frames(self) -> int:
        return self._output_frames

    def close(self) -> None:
        try:
            self._stream.close()
        except OSError:
            pass

    def _read_chunk(self) -> None:
        if self._eof:
            return
        raw = self._stream.read(
            self._READ_FRAMES * self._format.block_align)
        actual_frames = len(raw) // max(
            1, self._format.block_align)
        if actual_frames <= 0:
            self._eof = True
            return
        raw = raw[:actual_frames * self._format.block_align]
        source_channels = int(self._format.channels)
        if source_channels > 2:
            converted = _convert_to_pcm16(
                raw,
                self._format,
                target_channels=2,
            )
            stereo = array.array("h")
            stereo.frombytes(converted)
            if sys.byteorder != "little":
                stereo.byteswap()
        else:
            converted = _convert_to_pcm16(raw, self._format)
            source = array.array("h")
            source.frombytes(converted)
            if sys.byteorder != "little":
                source.byteswap()
            if source_channels == 1:
                stereo = array.array("h")
                for sample in source:
                    stereo.append(sample)
                    stereo.append(sample)
            else:
                stereo = source
        self._samples.extend(stereo)
        self._buffered_frames += actual_frames

    def _frame(self, index: int) -> tuple[int, int] | None:
        if index < 0 or index >= self._source_frames:
            return None
        while (
            not self._eof
            and index
            >= self._buffer_start_frame + self._buffered_frames
        ):
            self._read_chunk()
        relative = index - self._buffer_start_frame
        if relative < 0 or relative >= self._buffered_frames:
            return None
        offset = relative * 2
        return self._samples[offset], self._samples[offset + 1]

    def _drop_old_samples(self, keep_from_frame: int) -> None:
        drop_frames = keep_from_frame - self._buffer_start_frame
        if drop_frames < self._DROP_THRESHOLD_FRAMES:
            return
        drop_frames = min(drop_frames, self._buffered_frames)
        if drop_frames <= 0:
            return
        del self._samples[:drop_frames * 2]
        self._buffer_start_frame += drop_frames
        self._buffered_frames -= drop_frames

    def frame_at_output(self, output_index: int) -> tuple[int, int] | None:
        if output_index < self._offset_frames:
            return None
        local_index = output_index - self._offset_frames
        if local_index >= self._source_output_frames:
            return None
        position = local_index * self._step
        lower = int(math.floor(position))
        fraction = position - lower
        lower_frame = self._frame(lower)
        if lower_frame is None:
            return None
        if fraction <= 0.0 or lower + 1 >= self._source_frames:
            mixed = lower_frame
        else:
            upper_frame = self._frame(lower + 1)
            if upper_frame is None:
                mixed = lower_frame
            else:
                inverse = 1.0 - fraction
                mixed = (
                    round(
                        lower_frame[0] * inverse
                        + upper_frame[0] * fraction
                    ),
                    round(
                        lower_frame[1] * inverse
                        + upper_frame[1] * fraction
                    ),
                )
        self._drop_old_samples(max(0, lower - 2))
        return mixed


def mix_captured_audio(
    tracks: Sequence[CapturedAudioTrack],
    output_path: Path,
    *,
    duration_ms: int | None = None,
    target_sample_rate: int = 48000,
) -> AudioFormat:
    """Mix captured PCM tracks into aligned signed 16-bit stereo PCM."""
    output_path = Path(output_path)
    track_list = tuple(tracks)
    if not track_list:
        raise SystemAudioError("没有可混合的音频轨道")
    readers: list[_ResamplingPcm16Track] = []
    target_rate = max(8000, min(96000, int(target_sample_rate)))
    try:
        for track in track_list:
            if not Path(track.raw_path).is_file():
                raise SystemAudioError(
                    f"音频轨道不存在：{Path(track.raw_path).name}")
            readers.append(
                _ResamplingPcm16Track(track, target_rate))
        maximum_frames = max(
            (reader.output_frames for reader in readers),
            default=0,
        )
        if duration_ms is not None and duration_ms > 0:
            maximum_frames = min(
                maximum_frames,
                round(int(duration_ms) * target_rate / 1000),
            )
        if maximum_frames <= 0:
            raise SystemAudioError("没有采集到可混合的音频")
        output_format = AudioFormat(
            sample_rate=target_rate,
            channels=2,
            block_align=4,
            bits_per_sample=16,
            channel_mask=0x3,
            sample_kind="pcm16",
            format_tag=1,
        )
        output_path.parent.mkdir(parents=True, exist_ok=True)
        failed = False
        try:
            with output_path.open("wb") as output:
                chunk = array.array("h")
                for output_index in range(maximum_frames):
                    left = 0
                    right = 0
                    active_tracks = 0
                    for reader in readers:
                        frame = reader.frame_at_output(output_index)
                        if frame is None:
                            continue
                        left += frame[0]
                        right += frame[1]
                        active_tracks += 1
                    if active_tracks:
                        left //= active_tracks
                        right //= active_tracks
                    chunk.append(max(-32768, min(32767, left)))
                    chunk.append(max(-32768, min(32767, right)))
                    if len(chunk) >= 8192:
                        if sys.byteorder != "little":
                            chunk.byteswap()
                            output.write(chunk.tobytes())
                            chunk.byteswap()
                        else:
                            output.write(chunk.tobytes())
                        chunk = array.array("h")
                if chunk:
                    if sys.byteorder != "little":
                        chunk.byteswap()
                    output.write(chunk.tobytes())
        except BaseException:
            failed = True
            raise
        finally:
            if failed:
                try:
                    output_path.unlink(missing_ok=True)
                except OSError:
                    pass
        return output_format
    finally:
        for reader in readers:
            reader.close()


def _write_mf_sample(
    mfplat,
    writer: ctypes.c_void_p,
    stream_index: int,
    payload: bytes,
    timestamp_ticks: int,
    duration_ticks: int,
) -> None:
    buffer = ctypes.c_void_p()
    sample = ctypes.c_void_p()
    try:
        result = mfplat.MFCreateMemoryBuffer(
            len(payload), ctypes.byref(buffer))
        _check_hresult(result, "创建音频数据缓冲区")
        data = ctypes.c_void_p()
        max_length = wintypes.DWORD()
        current_length = wintypes.DWORD()
        result = _mf_call(
            buffer,
            3,
            wintypes.LONG,
            (
                ctypes.POINTER(ctypes.c_void_p),
                ctypes.POINTER(wintypes.DWORD),
                ctypes.POINTER(wintypes.DWORD),
            ),
            ctypes.byref(data),
            ctypes.byref(max_length),
            ctypes.byref(current_length),
        )
        _check_hresult(result, "锁定音频数据缓冲区")
        try:
            ctypes.memmove(data, payload, len(payload))
        finally:
            result = _mf_call(
                buffer, 4, wintypes.LONG, ())
            _check_hresult(result, "解锁音频数据缓冲区")
        result = _mf_call(
            buffer,
            6,
            wintypes.LONG,
            (wintypes.DWORD,),
            len(payload),
        )
        _check_hresult(result, "设置音频数据长度")

        result = mfplat.MFCreateSample(ctypes.byref(sample))
        _check_hresult(result, "创建音频数据样本")
        result = _mf_call(
            sample, 36, wintypes.LONG, (ctypes.c_int64,),
            timestamp_ticks)
        _check_hresult(result, "设置音频样本时间")
        result = _mf_call(
            sample, 38, wintypes.LONG, (ctypes.c_int64,),
            duration_ticks)
        _check_hresult(result, "设置音频样本时长")
        result = _mf_call(
            sample,
            42,
            wintypes.LONG,
            (ctypes.c_void_p,),
            buffer,
        )
        _check_hresult(result, "添加音频数据缓冲区")
        result = _mf_call(
            writer,
            6,
            wintypes.LONG,
            (wintypes.DWORD, ctypes.c_void_p),
            stream_index,
            sample,
        )
        _check_hresult(result, "写入音频编码样本")
    finally:
        _com_release(sample)
        _com_release(buffer)


def system_audio_available(endpoint: str = "system") -> bool:
    """Return whether the selected default Windows audio endpoint exists."""
    endpoint = str(endpoint)
    if endpoint not in {"system", "microphone"}:
        raise ValueError("音频采集端点必须是 system 或 microphone")
    if sys.platform != "win32":
        return False
    try:
        _load_ffmpeg_libraries()
    except SystemAudioError:
        return False
    ole32, _kernel32 = _windows_libraries()
    enumerator = device = None
    com_initialized = False
    try:
        result = ole32.CoInitializeEx(
            None, _COINIT_MULTITHREADED)
        result_code = int(result) & 0xFFFFFFFF
        if result_code in {_S_OK, _S_FALSE}:
            com_initialized = True
        elif result_code != _RPC_E_CHANGED_MODE:
            return False
        enumerator = ctypes.c_void_p()
        result = ole32.CoCreateInstance(
            ctypes.byref(_CLSID_MMDEVICE_ENUMERATOR),
            None,
            _CLSCTX_ALL,
            ctypes.byref(_IID_IMMDEVICE_ENUMERATOR),
            ctypes.byref(enumerator),
        )
        if int(result) < 0 or not enumerator.value:
            return False
        roles = (1, 0) if endpoint == "system" else (2, 1, 0)
        for role in roles:
            device = ctypes.c_void_p()
            result = _com_call(
                enumerator,
                4,
                wintypes.LONG,
                (
                    ctypes.c_int,
                    ctypes.c_int,
                    ctypes.POINTER(ctypes.c_void_p),
                ),
                0 if endpoint == "system" else 1,
                role,
                ctypes.byref(device),
            )
            if int(result) >= 0 and device.value:
                return True
            _com_release(device)
        return False
    except (OSError, SystemAudioError):
        return False
    finally:
        _com_release(device)
        _com_release(enumerator)
        if com_initialized:
            ole32.CoUninitialize()


def combine_system_audio(
    video_path: Path,
    raw_path: Path,
    audio_format: AudioFormat,
    duration_ms: int,
    output_path: Path,
    output_format: str,
    *,
    scratch_prefix: Path | None = None,
    audio_tracks: Sequence[CapturedAudioTrack] | None = None,
) -> None:
    """Encode captured audio tracks and remux them with the Qt video stream."""
    video_path = Path(video_path)
    raw_path = Path(raw_path)
    output_path = Path(output_path)
    prefix = Path(scratch_prefix) if scratch_prefix else raw_path
    suffix = ".m4a" if str(output_format).upper() == "MP4" else ".wma"
    encoded_audio = prefix.with_suffix(suffix)
    mixed_audio = prefix.with_suffix(".mixed.pcm")
    tracks = tuple(
        audio_tracks
        if audio_tracks is not None
        else (CapturedAudioTrack(raw_path, audio_format),)
    )
    try:
        for stream in media_streams(video_path):
            if (
                stream.codec_type == 0
                and stream.duration > 0
                and stream.time_base_num > 0
                and stream.time_base_den > 0
            ):
                video_duration_ms = round(
                    stream.duration
                    * stream.time_base_num
                    * 1000
                    / stream.time_base_den
                )
                if video_duration_ms > 0:
                    duration_ms = video_duration_ms
                break
        if not tracks:
            raise SystemAudioError("没有可封装的音频轨道")
        selected_tracks = [
            track
            for track in tracks
            if Path(track.raw_path).is_file()
            and Path(track.raw_path).stat().st_size > 0
        ]
        if not selected_tracks:
            raise SystemAudioError("没有采集到有效音频")
        requires_alignment = (
            len(selected_tracks) > 1
            or any(track.start_offset_ms > 0 for track in selected_tracks)
        )
        if not requires_alignment:
            source_track = selected_tracks[0]
            encode_format = source_track.audio_format
            encode_path = Path(source_track.raw_path)
        else:
            encode_format = mix_captured_audio(
                selected_tracks,
                mixed_audio,
                duration_ms=duration_ms,
            )
            encode_path = mixed_audio
        encode_audio_file(
            encode_path,
            encode_format,
            encoded_audio,
            output_format,
            duration_ms=duration_ms,
        )
        mux_video_audio(
            video_path,
            encoded_audio,
            output_path,
            output_format,
        )
    finally:
        try:
            encoded_audio.unlink(missing_ok=True)
        except OSError:
            pass
        try:
            mixed_audio.unlink(missing_ok=True)
        except OSError:
            pass

"""Region screen recording for MP4/WMV and animated GIF output."""

from __future__ import annotations

import ctypes
import os
import secrets
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from ctypes import wintypes

from PySide6.QtCore import (
    QCoreApplication,
    QEventLoop,
    QObject,
    QPoint,
    QPointF,
    QRect,
    QSize,
    QThread,
    Qt,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter, QPen

from anhutoolbox.app import settings

from .image_io import screenshot_directory


class RecordingError(RuntimeError):
    """Raised when the selected region cannot be recorded."""


class RecordingUnavailable(RecordingError):
    """Raised when an optional recording backend is unavailable."""


def _register_pyside_dll_directory() -> None:
    """Let Qt's FFmpeg multimedia plugin find sibling DLLs on Windows."""
    cache = globals().setdefault("_PYSIDE_DLL_HANDLES", [])
    if sys.platform != "win32" or cache:
        return
    add_directory = getattr(os, "add_dll_directory", None)
    if add_directory is None:
        return
    try:
        import PySide6

        handle = add_directory(os.path.dirname(PySide6.__file__))
    except (ImportError, OSError):
        return
    cache.append(handle)


_register_pyside_dll_directory()

from PySide6.QtMultimedia import (  # noqa: E402
    QAudioInput,
    QMediaCaptureSession,
    QMediaDevices,
    QMediaFormat,
    QMediaRecorder,
    QVideoFrame,
    QVideoFrameInput,
)


_FORMAT_SUFFIXES = {
    "MP4": ".mp4",
    "WMV": ".wmv",
    "GIF": ".gif",
}
_QUALITY_VALUES = {
    "small": QMediaRecorder.Quality.LowQuality,
    "balanced": QMediaRecorder.Quality.NormalQuality,
    "high": QMediaRecorder.Quality.HighQuality,
}
_DEFAULT_RECORD_KBPS = 8000
_MIN_RECORD_KBPS = 100
_MAX_RECORD_KBPS = 200000
_MAX_GIF_WIDTH = 1280
_MAX_GIF_MEMORY_BYTES = 256 * 1024 * 1024
_STARTUP_TIMEOUT_MS = 5000
_SYSTEM_AUDIO_LIFECYCLE_TIMEOUT_S = 5.0
_REFERENCE_AUDIO_MODES = {"system", "system+microphone"}
_CLICK_RIPPLE_DURATION_NS = 520_000_000
_CLICK_RIPPLE_MAX_RADIUS = 34.0
_WMV_BACKEND_WARNING = (
    "WMV 选项依赖系统编码器；当前 Qt 后端可能写为 "
    "ASF/H.264（不是 WMV9），播放器兼容性可能不同。"
)
_ASF_AUDIO_MEDIA_GUID = bytes.fromhex(
    "409e69f84d5bcf11a8fd00805f5c442b"
)


def recording_format_description(output_format: str) -> str:
    """Return a user-facing description that does not overstate support."""
    fmt = str(output_format).upper()
    if fmt == "MP4":
        return "MP4（H.264/AAC）"
    if fmt == "WMV":
        return "WMV/ASF（编码器可能选择 H.264，而非 WMV9）"
    if fmt == "GIF":
        return "动态 GIF"
    return fmt


def _cursor_anchor(
    width: int,
    height: int,
    hotspot_x: int,
    hotspot_y: int,
) -> QPoint:
    """Map an icon hotspot into a cursor bitmap with a one-size margin."""
    safe_width = max(1, int(width))
    safe_height = max(1, int(height))
    offset_x = max(0, min(safe_width - 1, int(hotspot_x)))
    offset_y = max(0, min(safe_height - 1, int(hotspot_y)))
    return QPoint(safe_width + offset_x, safe_height + offset_y)


def _validate_microphone_device(device) -> str:
    """Reject missing or unusable microphone devices before recording."""
    if device is None or device.isNull():
        raise RecordingUnavailable("未找到可用的麦克风")
    try:
        description = str(device.description() or "默认麦克风")
        channels = int(device.maximumChannelCount())
        sample_rate = int(device.maximumSampleRate())
        preferred = device.preferredFormat()
        supported = bool(device.isFormatSupported(preferred))
        valid_format = bool(preferred is not None and preferred.isValid())
    except (AttributeError, TypeError, ValueError) as exc:
        raise RecordingUnavailable(
            f"无法读取麦克风能力：{exc}"
        ) from exc
    if channels <= 0 or sample_rate <= 0:
        raise RecordingUnavailable(
            f"麦克风“{description}”没有可用的输入通道")
    if not valid_format or not supported:
        raise RecordingUnavailable(
            f"麦克风“{description}”不支持录制所需的音频格式")
    return description


def _file_contains_any(
    path: Path,
    needles: tuple[bytes, ...],
    *,
    sample_bytes: int = 4 * 1024 * 1024,
) -> bool:
    """Check the head and tail of a media container without loading it all."""
    try:
        size = path.stat().st_size
        if size <= 0:
            return False
        with path.open("rb") as stream:
            head = stream.read(min(size, sample_bytes))
            if any(needle in head for needle in needles):
                return True
            if size <= sample_bytes:
                return False
            stream.seek(max(0, size - sample_bytes))
            tail = stream.read(sample_bytes)
    except OSError:
        return False
    return any(needle in tail for needle in needles)


def _recording_has_audio_track(path: Path, output_format: str) -> bool:
    """Best-effort container check for an encoded audio stream."""
    fmt = str(output_format).upper()
    if fmt == "MP4":
        return _file_contains_any(
            path,
            (b"mp4a", b"enca", b"soun"),
        )
    if fmt == "WMV":
        return _file_contains_any(path, (_ASF_AUDIO_MEDIA_GUID,))
    return False


def _encode_gif_frames(
    frames: list[QImage],
    durations: list[int],
    path: Path,
) -> None:
    """Encode captured frames to an animated GIF off the UI thread."""
    from PIL import Image

    pil_frames: list[Image.Image] = []
    for index, image in enumerate(frames):
        frames[index] = None
        pil_frames.append(
            Image.frombytes(
                "RGBA",
                (image.width(), image.height()),
                _rgba_bytes(image),
            )
        )
    if not pil_frames:
        raise RecordingError("没有可编码的 GIF 画面")
    pil_frames[0].save(
        path,
        format="GIF",
        save_all=True,
        append_images=pil_frames[1:],
        duration=durations,
        loop=0,
        disposal=2,
        optimize=False,
    )


class _GifEncodeWorker(QThread):
    """Encode a GIF without blocking the Qt event loop."""

    def __init__(
        self,
        frames: list[QImage],
        durations: list[int],
        path: Path,
        duration_ms: int,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.frames = frames
        self.durations = durations
        self.path = path
        self.duration_ms = duration_ms
        self.error_message = ""
        self.cancel_requested = False

    def run(self) -> None:
        if self.cancel_requested or self.isInterruptionRequested():
            return
        try:
            _encode_gif_frames(self.frames, self.durations, self.path)
        except Exception as exc:  # Worker boundary: report through Qt.
            self.error_message = str(exc)
        if self.cancel_requested:
            try:
                self.path.unlink(missing_ok=True)
            except OSError:
                pass


class _SystemAudioEncodeWorker(QThread):
    """Encode loopback audio and remux it off the Qt UI thread."""

    def __init__(
        self,
        video_path: Path,
        raw_path: Path,
        audio_format,
        duration_ms: int,
        output_path: Path,
        output_format: str,
        parent=None,
        *,
        audio_tracks=None,
    ) -> None:
        super().__init__(parent)
        self.video_path = video_path
        self.raw_path = raw_path
        self.audio_format = audio_format
        self.duration_ms = duration_ms
        self.output_path = output_path
        self.output_format = output_format
        self.audio_tracks = tuple(audio_tracks or ())
        self.error_message = ""
        self.cancel_requested = False

    def run(self) -> None:
        if self.cancel_requested or self.isInterruptionRequested():
            return
        try:
            from .system_audio import combine_system_audio

            combine_system_audio(
                self.video_path,
                self.raw_path,
                self.audio_format,
                self.duration_ms,
                self.output_path,
                self.output_format,
                scratch_prefix=self.raw_path,
                audio_tracks=self.audio_tracks or None,
            )
        except Exception as exc:  # Worker boundary: report through Qt.
            self.error_message = str(exc)
        if self.cancel_requested:
            paths = [
                self.output_path,
                self.video_path,
                self.raw_path,
                self.raw_path.with_suffix(".m4a"),
                self.raw_path.with_suffix(".wma"),
                self.raw_path.with_suffix(".mixed.pcm"),
            ]
            for track in self.audio_tracks:
                paths.extend((
                    Path(track.raw_path),
                    Path(track.raw_path).with_suffix(".m4a"),
                    Path(track.raw_path).with_suffix(".wma"),
                ))
            for path in paths:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass


_RETIRED_RECORDING_WORKERS: dict[int, QThread] = {}
_RETIRED_RECORDING_WORKERS_LOCK = threading.Lock()
_RECORDING_QUIT_HOOK: QCoreApplication | None = None


def _sweep_retired_recording_workers() -> None:
    with _RETIRED_RECORDING_WORKERS_LOCK:
        finished = [
            (key, worker)
            for key, worker in _RETIRED_RECORDING_WORKERS.items()
            if not worker.isRunning()
        ]
        for key, _worker in finished:
            _RETIRED_RECORDING_WORKERS.pop(key, None)
    for _key, worker in finished:
        try:
            worker.deleteLater()
        except RuntimeError:
            pass


def _retire_recording_worker(worker: QThread) -> None:
    global _RECORDING_QUIT_HOOK
    app = QCoreApplication.instance()
    if app is not None:
        try:
            worker.setParent(app)
        except RuntimeError:
            return
        if (
            _RECORDING_QUIT_HOOK is not app
            and hasattr(app, "aboutToQuit")
        ):
            app.aboutToQuit.connect(_shutdown_retired_recording_workers)
            _RECORDING_QUIT_HOOK = app
    with _RETIRED_RECORDING_WORKERS_LOCK:
        _RETIRED_RECORDING_WORKERS[id(worker)] = worker
    _sweep_retired_recording_workers()


def _dispose_recording_worker(
    worker: QThread | None,
    timeout_ms: int = 150,
) -> None:
    if worker is None:
        return
    try:
        if worker.isRunning():
            worker.requestInterruption()
            if not worker.wait(max(0, int(timeout_ms))):
                _retire_recording_worker(worker)
                return
        worker.deleteLater()
    except RuntimeError:
        pass


def _shutdown_retired_recording_workers() -> None:
    """Bound shutdown waits, retiring or terminating only as a last resort."""
    with _RETIRED_RECORDING_WORKERS_LOCK:
        workers = list(_RETIRED_RECORDING_WORKERS.values())
    for worker in workers:
        try:
            if worker.isRunning():
                worker.requestInterruption()
                if not worker.wait(2000):
                    worker.terminate()
                    worker.wait(1000)
            if not worker.isRunning():
                with _RETIRED_RECORDING_WORKERS_LOCK:
                    _RETIRED_RECORDING_WORKERS.pop(id(worker), None)
                worker.deleteLater()
        except RuntimeError:
            with _RETIRED_RECORDING_WORKERS_LOCK:
                _RETIRED_RECORDING_WORKERS.pop(id(worker), None)


def unique_recording_path(
    directory: Path,
    output_format: str,
    now: datetime | None = None,
) -> Path:
    """Return a non-existing recording path in *directory*."""
    fmt = str(output_format).upper()
    suffix = _FORMAT_SUFFIXES.get(fmt, ".mp4")
    stamp = (now or datetime.now()).strftime("%Y%m%d_%H%M%S")
    path = Path(directory) / f"录屏_{stamp}{suffix}"
    if not path.exists():
        return path
    stem = path.stem
    index = 2
    while True:
        candidate = Path(directory) / f"{stem}_{index}{suffix}"
        if not candidate.exists():
            return candidate
        index += 1


@dataclass(frozen=True)
class RecordingSettings:
    output_dir: Path
    output_format: str = "MP4"
    fps: int = 30
    quality: str = "high"
    audio: str = "microphone"
    countdown: int = 3
    record_cursor: bool = True
    click_ripple: bool = True
    video_bit_rate: int = _DEFAULT_RECORD_KBPS * 1000

    @classmethod
    def from_user_settings(cls, data_dir: str = "") -> "RecordingSettings":
        if not data_dir:
            settings_file = getattr(settings, "SETTINGS_FILE", None)
            data_dir = (
                str(Path(settings_file).resolve().parent)
                if settings_file
                else str(Path.home())
            )
        follow_save_dir = bool(
            settings.get("screenshot.record_follow_save_dir", True)
        )
        configured = str(settings.get("screenshot.save_dir", "") or "")
        if not follow_save_dir:
            configured = str(settings.get("screenshot.record_dir", "") or "")
        output_dir = screenshot_directory(str(data_dir), configured)
        output_format = str(
            settings.get("screenshot.record_format", "MP4") or "MP4"
        ).upper()
        if output_format not in _FORMAT_SUFFIXES:
            output_format = "MP4"
        quality = str(
            settings.get("screenshot.record_quality", "high") or "high"
        ).lower()
        if quality not in {*_QUALITY_VALUES, "custom"}:
            quality = "high"
        try:
            bitrate_kbps = int(
                settings.get(
                    "screenshot.record_bitrate_kbps",
                    _DEFAULT_RECORD_KBPS,
                )
            )
        except (TypeError, ValueError):
            bitrate_kbps = _DEFAULT_RECORD_KBPS
        bitrate_kbps = max(
            _MIN_RECORD_KBPS,
            min(_MAX_RECORD_KBPS, bitrate_kbps),
        )
        audio = str(
            settings.get("screenshot.record_audio", "microphone")
            or "microphone"
        ).lower()
        if audio not in {
            "microphone",
            "system",
            "system+microphone",
            "none",
        }:
            audio = "microphone"
        try:
            fps = int(settings.get("screenshot.record_fps", 30))
        except (TypeError, ValueError):
            fps = 30
        try:
            countdown = int(settings.get("screenshot.record_countdown", 3))
        except (TypeError, ValueError):
            countdown = 3
        return cls(
            output_dir=output_dir,
            output_format=output_format,
            fps=max(1, min(60, fps)),
            quality=quality,
            audio=audio,
            countdown=max(0, min(10, countdown)),
            record_cursor=bool(
                settings.get("screenshot.record_cursor", True)
            ),
            click_ripple=bool(
                settings.get("screenshot.record_click_ripple", True)
            ),
            video_bit_rate=bitrate_kbps * 1000,
        )


class QScreenFrameSource:
    """Capture one logical rectangle from a single Qt screen."""

    def __init__(
        self,
        region: QRect,
        *,
        record_cursor: bool = True,
        click_ripple: bool = True,
        ripple_tracker=None,
        screen=None,
    ) -> None:
        self.region = QRect(region)
        self._screen = None
        self._geometry = QRect()
        self._physical_region = QRect()
        self._physical_origin = QPoint()
        self._cursor_renderer = (
            _WindowsCursorRenderer()
            if sys.platform == "win32" and record_cursor
            else None
        )
        if not click_ripple:
            self._ripple_tracker = None
        elif ripple_tracker is not None:
            self._ripple_tracker = ripple_tracker
        elif sys.platform == "win32":
            self._ripple_tracker = _ClickRippleTracker()
        else:
            self._ripple_tracker = None
        self._active_elapsed_ns: int | None = None

        if not self.region.isValid() or self.region.width() < 1:
            raise RecordingError("录屏区域无效")
        screens = (
            [screen]
            if screen is not None
            else QGuiApplication.screens()
        )
        if not screens:
            raise RecordingError("没有可用的显示器")
        self._screen = next(
            (
                screen
                for screen in screens
                if screen.geometry().contains(self.region)
            ),
            None,
        )
        if self._screen is None:
            raise RecordingError(
                "录屏区域必须完整位于同一个显示器内")
        self._geometry = QRect(self._screen.geometry())
        if (
            sys.platform == "win32"
            and (
                self._cursor_renderer is not None
                or self._ripple_tracker is not None
            )
        ):
            try:
                from .monitors import logical_monitor_specs

                monitors = logical_monitor_specs([self._screen])
                if monitors:
                    self._physical_origin = (
                        monitors[0].physical_geometry.topLeft())
            except (
                AttributeError,
                OSError,
                RuntimeError,
                TypeError,
                ValueError,
            ):
                self._cursor_renderer = None
                self._ripple_tracker = None

    def set_active_elapsed_ns(self, elapsed_ns: int) -> None:
        """Use the recorder's pause-aware clock for animated click ripples."""
        self._active_elapsed_ns = max(0, int(elapsed_ns))

    def capture(self) -> QImage:
        if self._screen is None:
            raise RecordingError("录屏画面源已释放")
        pixmap = self._screen.grabWindow(0)
        if pixmap.isNull():
            raise RecordingError("系统没有返回录屏画面")
        image = pixmap.toImage()
        if image.isNull():
            raise RecordingError("无法读取录屏画面")

        scale_x = image.width() / max(1, self._geometry.width())
        scale_y = image.height() / max(1, self._geometry.height())
        local = self.region.translated(-self._geometry.topLeft())
        left = max(0, min(image.width() - 1, round(local.x() * scale_x)))
        top = max(0, min(image.height() - 1, round(local.y() * scale_y)))
        right = max(
            left + 1,
            min(image.width(), round((local.x() + local.width()) * scale_x)),
        )
        bottom = max(
            top + 1,
            min(
                image.height(),
                round((local.y() + local.height()) * scale_y),
            ),
        )
        self._physical_region = QRect(
            left, top, right - left, bottom - top)
        cropped = image.copy(self._physical_region)
        cropped.setDevicePixelRatio(1.0)
        result = cropped.convertToFormat(QImage.Format.Format_ARGB32)
        frame_origin = (
            self._physical_origin
            + self._physical_region.topLeft()
        )
        ripple_scale = max(1.0, min(scale_x, scale_y))
        if self._ripple_tracker is not None:
            ripple_clock = (
                self._active_elapsed_ns
                if self._active_elapsed_ns is not None
                else time.monotonic_ns()
            )
            ripples = self._ripple_tracker.sample(ripple_clock)
            if ripples:
                painter = QPainter(result)
                _paint_click_ripples(
                    painter,
                    ripples,
                    frame_origin,
                    ripple_clock,
                    scale=ripple_scale,
                )
                painter.end()
        if self._cursor_renderer is not None:
            rendered = self._cursor_renderer.capture()
            if rendered is not None:
                cursor_image, anchor, screen_pos = rendered
                target = QPoint(
                    screen_pos.x() - frame_origin.x() - anchor.x(),
                    screen_pos.y() - frame_origin.y() - anchor.y(),
                )
                if QRect(target, cursor_image.size()).intersects(
                    result.rect()
                ):
                    painter = QPainter(result)
                    painter.setCompositionMode(
                        QPainter.CompositionMode.CompositionMode_SourceOver)
                    painter.drawImage(target, cursor_image)
                    painter.end()
        return result


class _WinCursorPoint(ctypes.Structure):
    _fields_ = [
        ("x", wintypes.LONG),
        ("y", wintypes.LONG),
    ]


class _WinCursorInfo(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("hCursor", wintypes.HANDLE),
        ("ptScreenPos", _WinCursorPoint),
    ]


class _WindowsPointerInput:
    """Poll global mouse buttons and pointer coordinates while recording."""

    _VK_LBUTTON = 0x01
    _VK_RBUTTON = 0x02

    def __init__(self) -> None:
        self._available = sys.platform == "win32"
        if not self._available:
            return
        self._user32 = ctypes.windll.user32
        self._user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
        self._user32.GetAsyncKeyState.restype = ctypes.c_short
        self._user32.GetCursorPos.argtypes = [
            ctypes.POINTER(_WinCursorPoint),
        ]
        self._user32.GetCursorPos.restype = wintypes.BOOL

    def buttons(self) -> tuple[bool, bool]:
        if not self._available:
            return False, False
        try:
            left = bool(
                int(self._user32.GetAsyncKeyState(self._VK_LBUTTON))
                & 0x8000
            )
            right = bool(
                int(self._user32.GetAsyncKeyState(self._VK_RBUTTON))
                & 0x8000
            )
        except (AttributeError, OSError, ValueError):
            return False, False
        return left, right

    def position(self) -> QPoint | None:
        if not self._available:
            return None
        point = _WinCursorPoint()
        try:
            if not self._user32.GetCursorPos(ctypes.byref(point)):
                return None
        except (AttributeError, OSError, ValueError):
            return None
        return QPoint(int(point.x), int(point.y))


@dataclass(frozen=True)
class _ClickRipple:
    button: str
    position: QPoint
    started_ns: int
    duration_ns: int
    max_radius: float


class _ClickRippleTracker:
    """Turn global button edges into short-lived, pause-aware click ripples."""

    def __init__(
        self,
        *,
        pointer_input=None,
        duration_ns: int = _CLICK_RIPPLE_DURATION_NS,
        max_radius: float = _CLICK_RIPPLE_MAX_RADIUS,
    ) -> None:
        self._pointer_input = pointer_input or _WindowsPointerInput()
        self._duration_ns = max(1, int(duration_ns))
        self._max_radius = max(8.0, float(max_radius))
        self._previous_buttons: tuple[bool, bool] | None = None
        self._ripples: list[_ClickRipple] = []

    def reset(self) -> None:
        self._previous_buttons = None
        self._ripples.clear()

    def sample(self, elapsed_ns: int) -> tuple[_ClickRipple, ...]:
        now_ns = max(0, int(elapsed_ns))
        self._ripples = [
            ripple
            for ripple in self._ripples
            if 0 <= now_ns - ripple.started_ns < ripple.duration_ns
        ]
        raw_buttons = self._pointer_input.buttons()
        buttons = (
            bool(raw_buttons[0]) if len(raw_buttons) > 0 else False,
            bool(raw_buttons[1]) if len(raw_buttons) > 1 else False,
        )
        previous = self._previous_buttons
        self._previous_buttons = buttons
        if previous is None:
            return tuple(self._ripples)
        for index, button_name in ((0, "left"), (1, "right")):
            if not buttons[index] or previous[index]:
                continue
            position = self._pointer_input.position()
            if position is None:
                continue
            self._ripples.append(
                _ClickRipple(
                    button=button_name,
                    position=QPoint(position),
                    started_ns=now_ns,
                    duration_ns=self._duration_ns,
                    max_radius=self._max_radius,
                )
            )
        return tuple(self._ripples)


def _click_ripple_color(button: str) -> QColor:
    if button == "right":
        return QColor("#F97316")
    return QColor("#2B9AF3")


def _click_ripple_radius(
    progress: float,
    max_radius: float,
    *,
    scale: float = 1.0,
) -> float:
    clamped = max(0.0, min(1.0, float(progress)))
    eased = 1.0 - (1.0 - clamped) ** 2
    return (
        5.0 + (max(6.0, float(max_radius)) - 5.0) * eased
    ) * max(0.25, float(scale))


def _paint_click_ripples(
    painter: QPainter,
    ripples: tuple[_ClickRipple, ...] | list[_ClickRipple],
    frame_origin: QPoint,
    elapsed_ns: int,
    *,
    scale: float = 1.0,
) -> None:
    """Paint expanding left/right click rings in physical frame coordinates."""
    requested_scale = max(0.25, float(scale))
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    for ripple in ripples:
        age_ns = int(elapsed_ns) - ripple.started_ns
        if age_ns < 0 or age_ns >= ripple.duration_ns:
            continue
        progress = age_ns / max(1, ripple.duration_ns)
        radius = _click_ripple_radius(
            progress,
            ripple.max_radius,
            scale=requested_scale,
        )
        center = QPointF(
            ripple.position.x() - frame_origin.x(),
            ripple.position.y() - frame_origin.y(),
        )
        base = _click_ripple_color(ripple.button)
        fade = max(0.0, 1.0 - progress) ** 1.25
        outer = QColor(base)
        outer.setAlpha(max(0, min(255, round(238 * fade))))
        outer_pen = QPen(outer)
        outer_pen.setWidthF(max(1.4, 2.8 * requested_scale))
        outer_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(outer_pen)
        painter.drawEllipse(center, radius, radius)

        if radius > 8.0 * requested_scale:
            inner = QColor(base)
            inner.setAlpha(max(0, min(255, round(105 * fade))))
            inner_pen = QPen(inner)
            inner_pen.setWidthF(max(1.0, 1.6 * requested_scale))
            painter.setPen(inner_pen)
            halo_radius = radius * 0.58
            painter.drawEllipse(center, halo_radius, halo_radius)

        dot = QColor(base)
        dot.setAlpha(max(0, min(255, round(170 * fade))))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(dot)
        dot_radius = max(1.4, 2.8 * requested_scale)
        painter.drawEllipse(center, dot_radius, dot_radius)
    painter.restore()


class _WinIconInfo(ctypes.Structure):
    _fields_ = [
        ("fIcon", wintypes.BOOL),
        ("xHotspot", wintypes.DWORD),
        ("yHotspot", wintypes.DWORD),
        ("hbmMask", wintypes.HANDLE),
        ("hbmColor", wintypes.HANDLE),
    ]


class _WinBitmapInfoHeader(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class _WinBitmapInfo(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", _WinBitmapInfoHeader),
        ("bmiColors", wintypes.DWORD * 1),
    ]


class _WindowsCursorRenderer:
    """Render the current Windows cursor for a grabbed desktop frame."""

    _CURSOR_SHOWING = 0x00000001
    _DI_NORMAL = 0x0003
    _DIB_RGB_COLORS = 0
    _SM_CXCURSOR = 13
    _SM_CYCURSOR = 14

    def __init__(self) -> None:
        self._failed = sys.platform != "win32"
        if self._failed:
            return
        self.user32 = ctypes.windll.user32
        self.gdi32 = ctypes.windll.gdi32
        self.user32.GetCursorInfo.argtypes = [
            ctypes.POINTER(_WinCursorInfo)]
        self.user32.GetCursorInfo.restype = wintypes.BOOL
        self.user32.GetIconInfo.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(_WinIconInfo),
        ]
        self.user32.GetIconInfo.restype = wintypes.BOOL
        self.user32.GetDC.argtypes = [wintypes.HWND]
        self.user32.GetDC.restype = wintypes.HDC
        self.user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        self.user32.ReleaseDC.restype = ctypes.c_int
        self.user32.DrawIconEx.argtypes = [
            wintypes.HDC,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.UINT,
            wintypes.HANDLE,
            wintypes.UINT,
        ]
        self.user32.DrawIconEx.restype = wintypes.BOOL
        self.gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
        self.gdi32.CreateCompatibleDC.restype = wintypes.HDC
        self.gdi32.DeleteDC.argtypes = [wintypes.HDC]
        self.gdi32.DeleteDC.restype = wintypes.BOOL
        self.gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HANDLE]
        self.gdi32.SelectObject.restype = wintypes.HANDLE
        self.gdi32.DeleteObject.argtypes = [wintypes.HANDLE]
        self.gdi32.DeleteObject.restype = wintypes.BOOL
        self.gdi32.CreateDIBSection.argtypes = [
            wintypes.HDC,
            ctypes.POINTER(_WinBitmapInfo),
            wintypes.UINT,
            ctypes.POINTER(ctypes.c_void_p),
            wintypes.HANDLE,
            wintypes.DWORD,
        ]
        self.gdi32.CreateDIBSection.restype = wintypes.HANDLE

    def capture(self):
        if self._failed:
            return None
        info = _WinCursorInfo()
        info.cbSize = ctypes.sizeof(info)
        try:
            visible = self.user32.GetCursorInfo(ctypes.byref(info))
        except (OSError, ValueError):
            self._failed = True
            return None
        if not visible or not (info.flags & self._CURSOR_SHOWING):
            return None
        rendered = self._render_handle(info.hCursor)
        if rendered is None:
            return None
        image, anchor = rendered
        return image, anchor, QPoint(
            int(info.ptScreenPos.x), int(info.ptScreenPos.y))

    def _render_handle(self, hcursor):
        icon_info = _WinIconInfo()
        if not self.user32.GetIconInfo(hcursor, ctypes.byref(icon_info)):
            return None
        width = max(16, int(self.user32.GetSystemMetrics(
            self._SM_CXCURSOR)))
        height = max(16, int(self.user32.GetSystemMetrics(
            self._SM_CYCURSOR)))
        canvas_width = width * 2
        canvas_height = height * 2
        screen_dc = None
        memory_dc = None
        bitmap = None
        old_bitmap = None
        try:
            screen_dc = self.user32.GetDC(None)
            if not screen_dc:
                return None
            memory_dc = self.gdi32.CreateCompatibleDC(screen_dc)
            if not memory_dc:
                return None
            header = _WinBitmapInfo()
            header.bmiHeader.biSize = ctypes.sizeof(
                _WinBitmapInfoHeader)
            header.bmiHeader.biWidth = canvas_width
            header.bmiHeader.biHeight = -canvas_height
            header.bmiHeader.biPlanes = 1
            header.bmiHeader.biBitCount = 32
            header.bmiHeader.biCompression = 0
            bits = ctypes.c_void_p()
            bitmap = self.gdi32.CreateDIBSection(
                memory_dc,
                ctypes.byref(header),
                self._DIB_RGB_COLORS,
                ctypes.byref(bits),
                None,
                0,
            )
            if not bitmap or not bits.value:
                return None
            ctypes.memset(
                bits, 0, canvas_width * canvas_height * 4)
            old_bitmap = self.gdi32.SelectObject(memory_dc, bitmap)
            if not self.user32.DrawIconEx(
                memory_dc,
                width,
                height,
                hcursor,
                width,
                height,
                0,
                None,
                self._DI_NORMAL,
            ):
                return None
            raw = ctypes.string_at(
                bits, canvas_width * canvas_height * 4)
            image = QImage(
                raw,
                canvas_width,
                canvas_height,
                canvas_width * 4,
                QImage.Format.Format_ARGB32,
            ).copy()
            return image, _cursor_anchor(
                width,
                height,
                icon_info.xHotspot,
                icon_info.yHotspot,
            )
        except (OSError, ValueError, ctypes.ArgumentError):
            self._failed = True
            return None
        finally:
            if memory_dc and old_bitmap:
                self.gdi32.SelectObject(memory_dc, old_bitmap)
            if bitmap:
                self.gdi32.DeleteObject(bitmap)
            if memory_dc:
                self.gdi32.DeleteDC(memory_dc)
            if screen_dc:
                self.user32.ReleaseDC(None, screen_dc)
            if icon_info.hbmMask:
                self.gdi32.DeleteObject(icon_info.hbmMask)
            if icon_info.hbmColor:
                self.gdi32.DeleteObject(icon_info.hbmColor)


def _even_sized(image: QImage) -> QImage:
    """Trim one edge pixel when H.264 needs even frame dimensions."""
    width = image.width() - (image.width() % 2)
    height = image.height() - (image.height() % 2)
    if width < 2 or height < 2:
        raise RecordingError("录屏区域至少需要 2×2 像素")
    if width == image.width() and height == image.height():
        return image
    return image.copy(0, 0, width, height)


def _rgba_bytes(image: QImage) -> bytes:
    converted = image.convertToFormat(QImage.Format.Format_RGBA8888)
    row_bytes = converted.width() * 4
    raw = bytes(converted.constBits())
    if converted.bytesPerLine() == row_bytes:
        return raw
    return b"".join(
        raw[index * converted.bytesPerLine():
            index * converted.bytesPerLine() + row_bytes]
        for index in range(converted.height())
    )


class RegionRecorder(QObject):
    """Record a selected region using a Qt frame input or Pillow GIF writer."""

    finished = Signal(str, int)
    failed = Signal(str)
    countdown = Signal(int)
    started = Signal()
    warning = Signal(str)
    paused_changed = Signal(bool)
    _system_audio_runtime_error = Signal(str)
    _dual_audio_runtime_error = Signal(str, str)

    def __init__(
        self,
        region: QRect,
        recording_settings: RecordingSettings,
        parent=None,
        *,
        frame_source=None,
    ) -> None:
        super().__init__(parent)
        self._region = QRect(region)
        self._settings = recording_settings
        self._frame_source = frame_source or QScreenFrameSource(
            self._region,
            record_cursor=recording_settings.record_cursor,
            click_ripple=recording_settings.click_ripple,
        )
        self._format = str(recording_settings.output_format).upper()
        self._fps = max(1, min(60, int(recording_settings.fps)))
        self._frame_interval_us = max(1, round(1_000_000 / self._fps))

        self._final_path: Path | None = None
        self._temporary_path: Path | None = None
        self._media_recorder: QMediaRecorder | None = None
        self._session: QMediaCaptureSession | None = None
        self._video_input: QVideoFrameInput | None = None
        self._audio_input: QAudioInput | None = None
        self._media_signals_connected = False
        self._countdown_timer = QTimer(self)
        self._countdown_timer.setInterval(1000)
        self._countdown_timer.timeout.connect(self._on_countdown_tick)
        self._frame_timer = QTimer(self)
        self._frame_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._frame_timer.setInterval(max(1, round(1000 / self._fps)))
        self._frame_timer.timeout.connect(self._on_frame_tick)
        self._stop_timer = QTimer(self)
        self._stop_timer.setSingleShot(True)
        self._stop_timer.setInterval(8000)
        self._stop_timer.timeout.connect(self._on_stop_timeout)
        self._startup_timer = QTimer(self)
        self._startup_timer.setSingleShot(True)
        self._startup_timer.setInterval(_STARTUP_TIMEOUT_MS)
        self._startup_timer.timeout.connect(self._on_startup_timeout)
        self._system_audio_start_timer = QTimer(self)
        self._system_audio_start_timer.setInterval(20)
        self._system_audio_start_timer.timeout.connect(
            self._poll_system_audio_start)
        self._system_audio_stop_timer = QTimer(self)
        self._system_audio_stop_timer.setInterval(20)
        self._system_audio_stop_timer.timeout.connect(
            self._poll_system_audio_stop)
        self._system_audio_runtime_error.connect(
            self._on_system_audio_runtime_error)
        self._dual_audio_runtime_error.connect(
            self._on_dual_audio_runtime_error)

        self._countdown_left = 0
        self._clock = time.monotonic_ns()
        self._last_timestamp_us = 0
        self._video_ready = False
        self._sending_frame = False
        self._recording_active = False
        self._paused = False
        self._pause_started_ns = 0
        self._started_emitted = False
        self._stop_requested = False
        self._cancelled = False
        self._finished = False
        self._error = ""
        self._gif_frames: list[QImage] = []
        self._gif_stamps: list[int] = []
        self._gif_bytes = 0
        self._gif_scale = 1.0
        self._gif_encoding = False
        self._gif_worker: _GifEncodeWorker | None = None
        self._system_audio_capture = None
        self._system_audio_starting_capture = None
        self._system_audio_format = None
        self._system_audio_start_cancel = threading.Event()
        self._system_audio_start_result: dict[str, object] | None = None
        self._system_audio_start_thread: threading.Thread | None = None
        self._system_audio_raw_path: Path | None = None
        self._microphone_audio_raw_path: Path | None = None
        self._system_audio_video_path: Path | None = None
        self._system_audio_stopping = False
        self._system_audio_stop_deadline_ns = 0
        self._system_audio_stop_duration_ms = 0
        self._system_audio_encoding = False
        self._system_audio_worker: _SystemAudioEncodeWorker | None = None
        self._system_audio_runtime_failed = False
        self._system_audio_runtime_message = ""
        self._system_audio_runtime_warned = False
        self._audio_track_failures: dict[str, str] = {}
        self._wmv_warning_emitted = False

    @property
    def output_path(self) -> Path | None:
        return self._final_path

    @property
    def is_recording(self) -> bool:
        return (
            self._recording_active
            and not self._finished
            and not self._gif_encoding
            and not self._system_audio_encoding
        )

    @property
    def is_paused(self) -> bool:
        return self._paused and self.is_recording

    def _active_elapsed_ns(self) -> int:
        now = (
            self._pause_started_ns
            if self._paused
            else time.monotonic_ns()
        )
        return max(0, now - self._clock)

    def start(self) -> None:
        if self._recording_active or self._finished or self._cancelled:
            return
        self._audio_track_failures.clear()
        self._system_audio_runtime_failed = False
        self._system_audio_runtime_message = ""
        self._system_audio_runtime_warned = False
        self._prepare_output()
        if self._format == "GIF":
            try:
                import PIL  # noqa: F401
            except ImportError as exc:
                raise RecordingUnavailable(
                    "GIF 录屏需要 Pillow，当前环境未安装") from exc
        else:
            self._prepare_media_recorder()

        self._countdown_left = self._settings.countdown
        if self._countdown_left > 0:
            self.countdown.emit(self._countdown_left)
            self._countdown_timer.start()
            return
        self._begin_capture()

    def stop(self) -> None:
        if (
            self._finished
            or self._cancelled
            or self._gif_encoding
            or self._system_audio_encoding
        ):
            return
        if self._countdown_timer.isActive():
            self._countdown_timer.stop()
            self._finish_failure("已取消录屏")
            return
        if not self._recording_active:
            return
        if not self._started_emitted:
            self._finish_failure("录屏编码器尚未开始，已停止")
            return
        if self._format == "GIF":
            self._finish_gif()
            return
        self._stop_requested = True
        self._frame_timer.stop()
        self._stop_timer.start()
        if self._media_recorder is not None and (
            self._media_recorder.recorderState()
            != QMediaRecorder.RecorderState.StoppedState
        ):
            self._media_recorder.stop()
            return
        self._finish_video()

    def pause(self) -> bool:
        if (
            not self._recording_active
            or self._finished
            or self._cancelled
            or self._paused
            or self._stop_requested
            or self._gif_encoding
        ):
            return False
        self._paused = True
        self._pause_started_ns = time.monotonic_ns()
        self._frame_timer.stop()
        if self._format != "GIF":
            recorder = self._media_recorder
            if (
                recorder is None
                or recorder.recorderState()
                != QMediaRecorder.RecorderState.RecordingState
            ):
                self._paused = False
                self._pause_started_ns = 0
                self._finish_failure("编码器尚未开始，无法暂停")
                return False
            if self._settings.audio in _REFERENCE_AUDIO_MODES:
                capture = self._system_audio_capture
                if capture is None:
                    self._paused = False
                    self._pause_started_ns = 0
                    label = (
                        "系统声音与麦克风"
                        if self._settings.audio
                        == "system+microphone"
                        else "系统声音"
                    )
                    self._finish_failure(
                        f"{label}采集尚未开始，无法暂停")
                    return False
                try:
                    capture.set_paused(True)
                except (OSError, RuntimeError, ValueError) as exc:
                    self._paused = False
                    self._pause_started_ns = 0
                    self._finish_failure(f"暂停音频采集失败：{exc}")
                    return False
            recorder.pause()
        self.paused_changed.emit(True)
        return True

    def resume(self) -> bool:
        if (
            not self._paused
            or self._finished
            or self._cancelled
            or self._gif_encoding
        ):
            return False
        if self._stop_requested:
            return False
        now = time.monotonic_ns()
        paused_ns = max(0, now - self._pause_started_ns)
        self._clock += paused_ns
        self._pause_started_ns = 0
        self._paused = False
        if self._format == "GIF":
            self._capture_gif_frame()
            if (
                self._gif_encoding
                or not self._recording_active
                or self._finished
            ):
                return False
            if self._recording_active and not self._finished:
                self._frame_timer.start()
        else:
            recorder = self._media_recorder
            if recorder is None:
                self._finish_failure("录屏编码器已关闭")
                return False
            if self._settings.audio in _REFERENCE_AUDIO_MODES:
                capture = self._system_audio_capture
                if capture is None:
                    self._finish_failure("音频采集已关闭")
                    return False
                try:
                    capture.set_paused(False)
                except (OSError, RuntimeError, ValueError) as exc:
                    self._finish_failure(f"继续音频采集失败：{exc}")
                    return False
            recorder.record()
            if not self._finished:
                self._frame_timer.start()
        if not self._finished:
            self.paused_changed.emit(False)
        return not self._finished

    def toggle_pause(self) -> bool:
        if self._paused:
            return self.resume()
        return self.pause()

    def cancel(self) -> None:
        """Stop immediately and discard the partial output without signals."""
        if self._finished:
            return
        self._cancelled = True
        self._paused = False
        self._pause_started_ns = 0
        self._countdown_timer.stop()
        self._frame_timer.stop()
        self._stop_timer.stop()
        self._startup_timer.stop()
        self._system_audio_start_timer.stop()
        self._system_audio_stop_timer.stop()
        self._system_audio_start_cancel.set()
        self._system_audio_stopping = False
        worker = self._gif_worker
        self._gif_worker = None
        self._gif_encoding = False
        if worker is not None:
            worker.cancel_requested = True
            _dispose_recording_worker(worker)
        audio_worker = self._system_audio_worker
        self._system_audio_worker = None
        self._system_audio_encoding = False
        if audio_worker is not None:
            audio_worker.cancel_requested = True
            _dispose_recording_worker(audio_worker)
        self._discard_system_audio_capture()
        self._stop_media_blocking()
        self._gif_frames.clear()
        self._gif_stamps.clear()
        self._remove_temporary_output()
        self._release_media()
        self._finished = True
        _sweep_retired_recording_workers()
        self.deleteLater()

    def _on_countdown_tick(self) -> None:
        self._countdown_left -= 1
        if self._countdown_left > 0:
            self.countdown.emit(self._countdown_left)
            return
        self._countdown_timer.stop()
        try:
            self._begin_capture()
        except (RecordingError, OSError, RuntimeError) as exc:
            self._finish_failure(str(exc))

    def _prepare_output(self) -> None:
        if self._final_path is not None:
            return
        directory = Path(self._settings.output_dir)
        try:
            directory.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise RecordingError(f"无法创建录屏目录：{exc}") from exc
        self._final_path = unique_recording_path(
            directory, self._format)
        self._temporary_path = (
            directory
            / f".anhu-{self._final_path.stem}-{os.getpid()}-"
            f"{secrets.token_hex(4)}.partial"
            f"{self._final_path.suffix}"
        )

    def _begin_capture(self) -> None:
        if self._format == "GIF":
            self._begin_gif()
            return
        if self._media_recorder is None:
            self._prepare_media_recorder()
        self._recording_active = True
        self._media_recorder.record()
        if not self._started_emitted and not self._finished:
            self._startup_timer.start()

    def _prepare_media_recorder(self) -> None:
        if self._format not in {"MP4", "WMV"}:
            raise RecordingUnavailable(f"不支持的录屏格式：{self._format}")
        if self._settings.audio in _REFERENCE_AUDIO_MODES:
            if sys.platform != "win32":
                raise RecordingUnavailable(
                    "系统声音与麦克风采集当前仅支持 Windows")
            from .system_audio import system_audio_available

            if not system_audio_available():
                raise RecordingUnavailable(
                    "未找到可用的系统音频输出设备，"
                    "请检查默认播放设备后重试")
            if (
                self._settings.audio == "system+microphone"
                and not system_audio_available("microphone")
            ):
                raise RecordingUnavailable(
                    "未找到可用的默认麦克风，"
                    "请检查输入设备后重试")
        if self._temporary_path is None:
            raise RecordingUnavailable("录屏输出路径未初始化")
        recorder_output = self._temporary_path
        if self._settings.audio in _REFERENCE_AUDIO_MODES:
            self._system_audio_video_path = (
                self._temporary_path.with_name(
                    f"{self._temporary_path.stem}.video"
                    f"{self._temporary_path.suffix}"))
            self._system_audio_raw_path = (
                self._temporary_path.with_name(
                    f"{self._temporary_path.stem}.pcm"))
            if self._settings.audio == "system+microphone":
                self._microphone_audio_raw_path = (
                    self._temporary_path.with_name(
                        f"{self._temporary_path.stem}.microphone.pcm"))
            recorder_output = self._system_audio_video_path
        recorder = QMediaRecorder(self)
        file_format = (
            QMediaFormat.FileFormat.MPEG4
            if self._format == "MP4"
            else QMediaFormat.FileFormat.WMV
        )
        media_format = QMediaFormat(file_format)
        media_format.setVideoCodec(
            QMediaFormat.VideoCodec.H264
            if self._format == "MP4"
            else QMediaFormat.VideoCodec.WMV
        )
        if self._settings.audio == "microphone":
            media_format.setAudioCodec(
                QMediaFormat.AudioCodec.AAC
                if self._format == "MP4"
                else QMediaFormat.AudioCodec.WMA
            )
        else:
            media_format.setAudioCodec(
                QMediaFormat.AudioCodec.Unspecified)
        recorder.setMediaFormat(media_format)
        if self._settings.quality == "custom":
            recorder.setQuality(QMediaRecorder.Quality.NormalQuality)
            recorder.setVideoBitRate(self._settings.video_bit_rate)
        else:
            recorder.setQuality(
                _QUALITY_VALUES.get(
                    self._settings.quality,
                    QMediaRecorder.Quality.HighQuality,
                )
            )
        recorder.setVideoFrameRate(float(self._fps))
        recorder.setOutputLocation(
            QUrl.fromLocalFile(str(recorder_output))
        )

        session = QMediaCaptureSession(self)
        video_input = QVideoFrameInput(session)
        session.setVideoFrameInput(video_input)
        session.setRecorder(recorder)
        if self._settings.audio == "microphone":
            device = QMediaDevices.defaultAudioInput()
            _validate_microphone_device(device)
            audio_input = QAudioInput(device, self)
            audio_input.setVolume(1.0)
            session.setAudioInput(audio_input)
            recorder.setAudioBitRate(128000)
            recorder.setAudioSampleRate(48000)
            recorder.setAudioChannelCount(1)
            self._audio_input = audio_input

        video_input.readyToSendVideoFrame.connect(
            self._on_video_ready)
        recorder.recorderStateChanged.connect(
            self._on_recorder_state_changed)
        recorder.errorOccurred.connect(self._on_recorder_error)
        self._media_recorder = recorder
        self._session = session
        self._video_input = video_input
        self._media_signals_connected = True

    def _begin_gif(self) -> None:
        self._gif_frames = []
        self._gif_stamps = []
        self._gif_bytes = 0
        self._gif_scale = 1.0
        self._clock = time.monotonic_ns()
        self._recording_active = True
        self._started_emitted = True
        self.started.emit()
        self._capture_gif_frame()
        if self._recording_active and not self._finished:
            self._frame_timer.start()

    def _start_system_audio_capture(self) -> None:
        """Start WASAPI capture off the Qt thread and poll for completion."""
        raw_path = self._system_audio_raw_path
        if raw_path is None:
            raise RecordingError("系统声音临时路径未初始化")
        dual = self._settings.audio == "system+microphone"
        microphone_raw_path = self._microphone_audio_raw_path
        if dual and microphone_raw_path is None:
            raise RecordingError("麦克风临时路径未初始化")
        from .system_audio import (
            DualAudioCapture,
            SystemAudioCapture,
            SystemAudioError,
        )

        cancel = threading.Event()

        def report_runtime_error(
            endpoint: str,
            error: BaseException,
        ) -> None:
            try:
                self._dual_audio_runtime_error.emit(
                    endpoint,
                    str(error) or type(error).__name__)
            except RuntimeError:
                pass

        try:
            if dual:
                capture = DualAudioCapture(
                    raw_path,
                    microphone_raw_path,
                    runtime_error_callback=report_runtime_error,
                )
            else:
                def report_system_error(error: BaseException) -> None:
                    try:
                        self._system_audio_runtime_error.emit(
                            str(error) or type(error).__name__)
                    except RuntimeError:
                        pass

                capture = SystemAudioCapture(
                    raw_path,
                    runtime_error_callback=report_system_error,
                )
        except (OSError, SystemAudioError, TypeError, ValueError) as exc:
            label = (
                "系统声音与麦克风"
                if dual
                else "系统声音"
            )
            raise RecordingError(f"无法启动{label}录制：{exc}") from exc
        result: dict[str, object] = {"done": False}
        self._system_audio_starting_capture = capture
        self._system_audio_start_cancel = cancel
        self._system_audio_start_result = result

        def start_capture() -> None:
            try:
                audio_format = capture.start(
                    timeout=_SYSTEM_AUDIO_LIFECYCLE_TIMEOUT_S,
                    cancel_event=cancel,
                )
            except BaseException as exc:
                result["error"] = (
                    str(exc) or type(exc).__name__)
            else:
                result["format"] = audio_format
            finally:
                result["done"] = True

        thread = threading.Thread(
            target=start_capture,
            name=(
                "anhu-dual-audio-start"
                if dual
                else "anhu-system-audio-start"
            ),
            daemon=True,
        )
        self._system_audio_start_thread = thread
        thread.start()
        self._system_audio_start_timer.start()

    def _poll_system_audio_start(self) -> None:
        result = self._system_audio_start_result
        if result is None or not result.get("done"):
            return
        self._system_audio_start_timer.stop()
        self._system_audio_start_result = None
        self._system_audio_start_thread = None
        capture = self._system_audio_starting_capture
        self._system_audio_starting_capture = None
        if self._finished or self._cancelled or self._stop_requested:
            if capture is not None:
                capture.discard(timeout=0.05)
            return
        error = str(result.get("error", "") or "")
        dual = self._settings.audio == "system+microphone"
        label = (
            "系统声音与麦克风"
            if dual
            else "系统声音"
        )
        if error or capture is None:
            if capture is not None:
                capture.discard(timeout=0.05)
            self._finish_failure(
                f"无法启动{label}录制："
                f"{error or '系统声音采集未返回音频格式'}")
            return
        audio_format = result.get("format")
        if audio_format is None or (dual and not tuple(audio_format)):
            capture.discard(timeout=0.05)
            self._finish_failure(f"{label}采集未返回音频格式")
            return
        self._system_audio_capture = capture
        self._system_audio_format = audio_format
        started_ns = int(
            getattr(capture, "started_monotonic_ns", 0) or 0)
        self._clock = started_ns or time.monotonic_ns()
        self._last_timestamp_us = 0
        self._started_emitted = True
        self.started.emit()
        if self._format == "WMV" and not self._wmv_warning_emitted:
            self._wmv_warning_emitted = True
            self.warning.emit(_WMV_BACKEND_WARNING)
        self._frame_timer.start()

    def _on_system_audio_runtime_error(self, message: str) -> None:
        if self._finished or self._cancelled:
            return
        self._system_audio_runtime_failed = True
        self._system_audio_runtime_message = message
        self._system_audio_runtime_warned = True
        self.warning.emit(
            f"系统声音采集中断：{message}；将保留视频画面并保存无声录屏")

    def _on_dual_audio_runtime_error(
        self,
        endpoint: str,
        message: str,
    ) -> None:
        if self._finished or self._cancelled:
            return
        if endpoint in self._audio_track_failures:
            return
        self._audio_track_failures[endpoint] = message
        label = "麦克风" if endpoint == "microphone" else "系统声音"
        self.warning.emit(
            f"{label}采集中断：{message}；将尝试保留另一路声音和视频画面")

    def _discard_system_audio_capture(self) -> None:
        self._system_audio_start_cancel.set()
        self._system_audio_start_timer.stop()
        self._system_audio_stop_timer.stop()
        capture = self._system_audio_capture
        starting = self._system_audio_starting_capture
        self._system_audio_capture = None
        self._system_audio_starting_capture = None
        self._system_audio_format = None
        self._system_audio_start_result = None
        self._system_audio_start_thread = None
        for candidate in (capture, starting):
            if candidate is None:
                continue
            try:
                candidate.discard(timeout=0.05)
            except (
                AttributeError,
                OSError,
                RuntimeError,
                TypeError,
            ):
                pass

    def _remove_system_audio_files(self) -> None:
        raw_path = self._system_audio_raw_path
        microphone_path = self._microphone_audio_raw_path
        video_path = self._system_audio_video_path
        paths = [raw_path, microphone_path, video_path]
        if raw_path is not None:
            paths.extend((
                raw_path.with_suffix(".m4a"),
                raw_path.with_suffix(".wma"),
                raw_path.with_suffix(".mixed.pcm"),
            ))
        if microphone_path is not None:
            paths.extend((
                microphone_path.with_suffix(".m4a"),
                microphone_path.with_suffix(".wma"),
            ))
        for path in paths:
            if path is None:
                continue
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass

    def _finish_system_audio(self, audio_format, duration_ms: int) -> None:
        raw_path = self._system_audio_raw_path
        video_path = self._system_audio_video_path
        temporary_path = self._temporary_path
        if (
            raw_path is None
            or video_path is None
            or temporary_path is None
        ):
            raise RecordingError("系统声音输出路径无效")
        dual = self._settings.audio == "system+microphone"
        audio_tracks = tuple(audio_format) if dual else ()
        if dual and not audio_tracks:
            raise RecordingError("没有可用的系统声音与麦克风轨道")
        worker = _SystemAudioEncodeWorker(
            video_path,
            raw_path,
            audio_format,
            duration_ms,
            temporary_path,
            self._format,
            self,
            audio_tracks=audio_tracks,
        )
        self._system_audio_worker = worker
        self._system_audio_encoding = True
        worker.finished.connect(self._on_system_audio_worker_finished)
        worker.start()

    def _on_system_audio_worker_finished(self) -> None:
        worker = self.sender()
        if worker is not self._system_audio_worker:
            return
        self._system_audio_worker = None
        self._system_audio_encoding = False
        worker.deleteLater()
        if self._finished or self._cancelled:
            self._remove_temporary_output()
            return
        error_message = str(
            getattr(worker, "error_message", "") or "")
        self._remove_system_audio_files()
        if error_message:
            label = (
                "音频"
                if self._settings.audio == "system+microphone"
                else "系统声音"
            )
            self._finish_failure(
                f"保存{label}失败：{error_message}")
            return
        duration_ms = int(getattr(worker, "duration_ms", 0) or 0)
        if duration_ms <= 0:
            if self._media_recorder is not None:
                duration_ms = max(
                    0, int(self._media_recorder.duration()))
            if duration_ms <= 0:
                duration_ms = max(
                    1, self._active_elapsed_ns() // 1_000_000)
        warning = self._audio_missing_warning(
            self._settings.audio, self._temporary_path)
        try:
            self._publish_output(duration_ms, warning)
        except RecordingError as exc:
            self._finish_failure(str(exc))
            return

    def _on_video_ready(self) -> None:
        self._video_ready = True

    def _on_recorder_state_changed(self, state) -> None:
        if self._cancelled:
            return
        if state == QMediaRecorder.RecorderState.RecordingState:
            self._startup_timer.stop()
            if self._started_emitted or self._error:
                return
            self._clock = time.monotonic_ns()
            self._last_timestamp_us = 0
            if self._settings.audio in _REFERENCE_AUDIO_MODES:
                try:
                    self._start_system_audio_capture()
                except RecordingError as exc:
                    self._error = str(exc)
                    self._stop_requested = True
                    self._frame_timer.stop()
                    self._stop_timer.start()
                    recorder = self._media_recorder
                    if recorder is not None:
                        try:
                            recorder.stop()
                        except (OSError, RuntimeError):
                            self._finish_failure(self._error)
                    return
                return
            self._started_emitted = True
            self.started.emit()
            if self._format == "WMV" and not self._wmv_warning_emitted:
                self._wmv_warning_emitted = True
                self.warning.emit(_WMV_BACKEND_WARNING)
            self._frame_timer.start()
        elif state == QMediaRecorder.RecorderState.StoppedState:
            self._startup_timer.stop()
            if self._stop_requested or self._error:
                self._finish_video()
            elif self._started_emitted and not self._finished:
                self._finish_failure("录屏编码器意外停止")
            elif not self._finished and not self._cancelled:
                self._finish_failure("录屏编码器在开始前停止")

    def _on_recorder_error(self, error, message: str) -> None:
        if error == QMediaRecorder.Error.NoError or self._finished:
            return
        if self._cancelled:
            return
        self._startup_timer.stop()
        self._error = str(message or error.name)
        self._frame_timer.stop()
        self._stop_requested = True
        if (
            self._media_recorder is not None
            and self._media_recorder.recorderState()
            == QMediaRecorder.RecorderState.RecordingState
        ):
            self._stop_timer.start()
            self._media_recorder.stop()
        else:
            self._finish_failure(self._error)

    def _on_startup_timeout(self) -> None:
        if self._started_emitted or self._finished or self._cancelled:
            return
        self._finish_failure("录屏编码器启动超时")

    def _on_frame_tick(self) -> None:
        try:
            if self._format == "GIF":
                self._capture_gif_frame()
                return
            if (
                self._sending_frame
                or not self._video_ready
                or self._finished
                or self._media_recorder is None
                or self._media_recorder.recorderState()
                != QMediaRecorder.RecorderState.RecordingState
            ):
                return
            self._video_ready = False
            self._sending_frame = True
            self._send_video_frame()
        except Exception as exc:  # Qt slot boundary: fail instead of empty video.
            if not self._finished and not self._cancelled:
                self._error = str(exc) or "捕获录屏画面失败"
                self._finish_failure(self._error)
        finally:
            self._sending_frame = False

    def _capture_image(self) -> QImage:
        try:
            set_elapsed = getattr(
                self._frame_source, "set_active_elapsed_ns", None)
            if callable(set_elapsed):
                set_elapsed(self._active_elapsed_ns())
            image = self._frame_source.capture()
        except Exception as exc:
            raise RecordingError(
                str(exc) or "捕获录屏画面失败"
            ) from exc
        if image is None or not isinstance(image, QImage) or image.isNull():
            raise RecordingError("捕获到无效的录屏画面")
        return image

    def _send_video_frame(self) -> None:
        image = _even_sized(self._capture_image())
        frame = QVideoFrame(image)
        timestamp_us = (time.monotonic_ns() - self._clock) // 1000
        start_us = max(timestamp_us, self._last_timestamp_us)
        end_us = start_us + self._frame_interval_us
        frame.setStartTime(start_us)
        frame.setEndTime(end_us)
        if self._video_input is None:
            raise RecordingError("录屏输入已关闭")
        if self._video_input.sendVideoFrame(frame):
            self._last_timestamp_us = end_us

    def _capture_gif_frame(self) -> None:
        try:
            image = self._capture_image()
            if max(image.width(), image.height()) > _MAX_GIF_WIDTH:
                image = image.scaled(
                    QSize(_MAX_GIF_WIDTH, _MAX_GIF_WIDTH),
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.FastTransformation,
                )
            frame_bytes = image.sizeInBytes()
            estimated_bytes = (self._gif_bytes + frame_bytes) * 2
            if estimated_bytes > _MAX_GIF_MEMORY_BYTES:
                self._frame_timer.stop()
                self.warning.emit(
                    "GIF 录制达到内存上限，已自动结束并保存")
                self._finish_gif()
                return
            self._gif_frames.append(image.copy())
            self._gif_stamps.append(
                self._active_elapsed_ns() // 1_000_000)
            self._gif_bytes += frame_bytes
        except (RecordingError, OSError, RuntimeError) as exc:
            self._finish_failure(str(exc))

    def _on_stop_timeout(self) -> None:
        self._finish_failure("停止录屏超时，编码器没有响应")

    def _finish_gif(self) -> None:
        if self._finished or self._gif_encoding:
            return
        self._frame_timer.stop()
        self._stop_timer.stop()
        self._startup_timer.stop()
        if not self._gif_frames or self._temporary_path is None:
            self._finish_failure("没有录到有效画面")
            return
        duration_ms = max(
            1, self._active_elapsed_ns() // 1_000_000)
        interval_ms = max(10, round(1000 / self._fps))
        stamps = list(self._gif_stamps)
        end_ms = max(
            stamps[-1] + interval_ms,
            duration_ms,
        )
        boundaries = stamps + [end_ms]
        durations = [
            max(10, boundaries[index + 1] - boundaries[index])
            for index in range(len(stamps))
        ]
        frames = self._gif_frames
        self._gif_frames = []
        self._gif_stamps = []
        worker = _GifEncodeWorker(
            frames,
            durations,
            self._temporary_path,
            duration_ms,
            self,
        )
        self._gif_worker = worker
        self._gif_encoding = True
        worker.finished.connect(self._on_gif_worker_finished)
        worker.start()

    def _on_gif_worker_finished(self) -> None:
        worker = self.sender()
        if worker is not self._gif_worker:
            return
        self._gif_worker = None
        self._gif_encoding = False
        worker.deleteLater()
        if self._finished or self._cancelled:
            return
        error_message = str(
            getattr(worker, "error_message", "") or "")
        if error_message:
            self._finish_failure(f"保存 GIF 失败：{error_message}")
            return
        try:
            self._publish_output(int(worker.duration_ms))
        except RecordingError as exc:
            self._finish_failure(str(exc))

    def _finish_video(self) -> None:
        if self._finished or self._system_audio_encoding:
            return
        if self._system_audio_stopping:
            return
        self._frame_timer.stop()
        self._stop_timer.stop()
        self._startup_timer.stop()
        self._system_audio_start_timer.stop()
        self._system_audio_start_cancel.set()
        self._recording_active = False
        if self._cancelled:
            self._remove_temporary_output()
            self._release_media()
            self._finished = True
            return
        if self._error:
            self._finish_failure(self._error)
            return
        duration_ms = 0
        if self._media_recorder is not None:
            duration_ms = max(0, int(self._media_recorder.duration()))
        if duration_ms <= 0:
            duration_ms = max(
                1, self._active_elapsed_ns() // 1_000_000)
        if self._settings.audio == "system":
            if self._system_audio_runtime_failed:
                message = (
                    self._system_audio_runtime_message
                    or "系统声音设备异常")
                self._publish_system_audio_video_only(
                    duration_ms,
                    None
                    if self._system_audio_runtime_warned
                    else f"系统声音采集中断：{message}；将保存无声录屏",
                )
                return
            capture = self._system_audio_capture
            if capture is None:
                self._publish_system_audio_video_only(
                    duration_ms,
                    "系统声音采集未运行，已保存无声录屏",
                )
                return
            capture.request_stop()
            self._system_audio_stopping = True
            self._system_audio_stop_duration_ms = duration_ms
            self._system_audio_stop_deadline_ns = (
                time.monotonic_ns()
                + int(_SYSTEM_AUDIO_LIFECYCLE_TIMEOUT_S * 1_000_000_000)
            )
            self._system_audio_stop_timer.start()
            return
        if self._settings.audio == "system+microphone":
            capture = self._system_audio_capture
            if capture is None:
                self._publish_system_audio_video_only(
                    duration_ms,
                    "系统声音与麦克风采集未运行，已保存无声录屏",
                )
                return
            capture.request_stop()
            self._system_audio_stopping = True
            self._system_audio_stop_duration_ms = duration_ms
            self._system_audio_stop_deadline_ns = (
                time.monotonic_ns()
                + int(_SYSTEM_AUDIO_LIFECYCLE_TIMEOUT_S * 1_000_000_000)
            )
            self._system_audio_stop_timer.start()
            return
        warning = self._audio_missing_warning(
            "microphone", self._temporary_path)
        try:
            self._publish_output(duration_ms, warning)
        except RecordingError as exc:
            self._finish_failure(str(exc))

    def _poll_system_audio_stop(self) -> None:
        if not self._system_audio_stopping:
            self._system_audio_stop_timer.stop()
            return
        capture = self._system_audio_capture
        duration_ms = self._system_audio_stop_duration_ms
        dual = self._settings.audio == "system+microphone"
        label = "系统声音与麦克风" if dual else "系统声音"
        if capture is None:
            self._system_audio_stop_timer.stop()
            self._system_audio_stopping = False
            self._publish_system_audio_video_only(
                duration_ms,
                f"{label}采集未运行，已保存无声录屏",
            )
            return
        running = bool(getattr(capture, "is_running", False))
        if (
            running
            and time.monotonic_ns()
            < self._system_audio_stop_deadline_ns
        ):
            return
        self._system_audio_stop_timer.stop()
        self._system_audio_stopping = False
        if running:
            try:
                capture.discard(timeout=0.05)
            except (OSError, RuntimeError, TypeError):
                pass
            self._system_audio_capture = None
            self._system_audio_format = None
            self._publish_system_audio_video_only(
                duration_ms,
                f"停止{label}采集超时，已保存无声录屏",
            )
            return
        try:
            frames = int(capture.stop(timeout=0))
        except (OSError, RuntimeError, TypeError) as exc:
            self._system_audio_capture = None
            self._system_audio_format = None
            self._publish_system_audio_video_only(
                duration_ms,
                f"{label}采集异常结束：{exc}；已保存无声录屏",
            )
            return
        audio_format = self._system_audio_format
        self._system_audio_capture = None
        self._system_audio_format = None
        if dual:
            tracks = tuple(audio_format or ())
            stop_errors = dict(
                getattr(capture, "last_stop_errors", {}) or {})
            valid_tracks_list = []
            missing_endpoints: list[str] = []
            for track in tracks:
                if track.source in stop_errors:
                    continue
                path = Path(track.raw_path)
                try:
                    has_audio = (
                        path.is_file() and path.stat().st_size > 0)
                except OSError:
                    has_audio = False
                if has_audio:
                    valid_tracks_list.append(track)
                else:
                    missing_endpoints.append(track.source)
            valid_tracks = tuple(valid_tracks_list)
            if not valid_tracks:
                self._publish_system_audio_video_only(
                    duration_ms,
                    "未采集到系统声音或麦克风音频，已保存无声录屏",
                )
                return
            for endpoint, message in stop_errors.items():
                if endpoint in self._audio_track_failures:
                    continue
                self._audio_track_failures[endpoint] = message
                track_label = (
                    "麦克风" if endpoint == "microphone"
                    else "系统声音"
                )
                self.warning.emit(
                    f"{track_label}停止异常：{message}；"
                    "将尝试保留另一路声音和视频画面")
            for endpoint in missing_endpoints:
                if endpoint in self._audio_track_failures:
                    continue
                self._audio_track_failures[endpoint] = (
                    "未采集到音频数据")
                track_label = (
                    "麦克风" if endpoint == "microphone"
                    else "系统声音"
                )
                self.warning.emit(
                    f"{track_label}未采集到音频数据；"
                    "将仅保留另一路声音和视频画面")
            try:
                self._finish_system_audio(valid_tracks, duration_ms)
            except RecordingError as exc:
                self._finish_failure(str(exc))
            return
        if frames <= 0 or audio_format is None:
            self._publish_system_audio_video_only(
                duration_ms,
                "未采集到系统声音，已保存无声录屏",
            )
            return
        try:
            self._finish_system_audio(audio_format, duration_ms)
        except RecordingError as exc:
            self._finish_failure(str(exc))

    def _publish_system_audio_video_only(
        self,
        duration_ms: int,
        warning_message: str | None,
    ) -> None:
        if self._finished or self._cancelled:
            return
        capture = self._system_audio_capture
        starting = self._system_audio_starting_capture
        self._system_audio_capture = None
        self._system_audio_starting_capture = None
        self._system_audio_format = None
        self._system_audio_start_cancel.set()
        self._system_audio_start_result = None
        self._system_audio_start_thread = None
        for candidate in (capture, starting):
            if candidate is None:
                continue
            try:
                candidate.request_stop()
                candidate.discard(timeout=0.05)
            except (
                AttributeError,
                OSError,
                RuntimeError,
                TypeError,
            ):
                pass
        video_path = self._system_audio_video_path
        temporary_path = self._temporary_path
        if (
            video_path is None
            or temporary_path is None
            or not video_path.is_file()
        ):
            self._finish_failure("编码器没有生成有效视频文件")
            return
        try:
            os.replace(video_path, temporary_path)
        except OSError as exc:
            self._finish_failure(f"无法保存录屏文件：{exc}")
            return
        self._remove_system_audio_files()
        try:
            self._publish_output(duration_ms, warning_message)
        except RecordingError as exc:
            self._finish_failure(str(exc))

    def _warn_if_microphone_audio_missing(self) -> None:
        self._warn_if_audio_missing("microphone")

    def _audio_missing_warning(
        self,
        audio: str,
        path: Path | None,
    ) -> str | None:
        if (
            self._settings.audio != audio
            or audio not in {
                "microphone",
                "system",
                "system+microphone",
            }
            or path is None
            or not path.is_file()
        ):
            return None
        if not _recording_has_audio_track(path, self._format):
            if audio == "system":
                return "未检测到系统音频流，已保存无声录屏"
            if audio == "system+microphone":
                return "未检测到系统声音或麦克风音频流，已保存无声录屏"
            return "未检测到麦克风音频流，已保存无声录屏"
        return None

    def _warn_if_audio_missing(self, audio: str) -> None:
        path = (
            self._final_path
            if self._finished and self._final_path is not None
            else self._temporary_path
        )
        message = self._audio_missing_warning(audio, path)
        if message is not None:
            self.warning.emit(message)

    def _publish_output(
        self,
        duration_ms: int,
        warning_message: str | None = None,
    ) -> None:
        if self._temporary_path is None or self._final_path is None:
            raise RecordingError("录屏输出路径无效")
        if (
            not self._temporary_path.is_file()
            or self._temporary_path.stat().st_size <= 0
        ):
            raise RecordingError("编码器没有生成有效文件")
        try:
            os.replace(self._temporary_path, self._final_path)
        except OSError as exc:
            raise RecordingError(f"无法保存录屏文件：{exc}") from exc
        if warning_message:
            self.warning.emit(str(warning_message))
        output = str(self._final_path.resolve())
        self._finished = True
        self._release_media()
        self.finished.emit(output, max(0, int(duration_ms)))
        self.deleteLater()

    def _finish_failure(self, message: str) -> None:
        if self._finished:
            return
        self._error = str(message)
        worker = self._gif_worker
        self._gif_worker = None
        self._gif_encoding = False
        if worker is not None:
            worker.cancel_requested = True
            _dispose_recording_worker(worker)
        audio_worker = self._system_audio_worker
        self._system_audio_worker = None
        self._system_audio_encoding = False
        if audio_worker is not None:
            audio_worker.cancel_requested = True
            if audio_worker is not QThread.currentThread():
                _dispose_recording_worker(audio_worker)
            else:
                audio_worker.deleteLater()
        self._discard_system_audio_capture()
        self._paused = False
        self._pause_started_ns = 0
        self._recording_active = False
        self._finished = True
        self._frame_timer.stop()
        self._countdown_timer.stop()
        self._stop_timer.stop()
        self._startup_timer.stop()
        self._system_audio_start_timer.stop()
        self._system_audio_stop_timer.stop()
        self._system_audio_stopping = False
        self._stop_media_blocking()
        self._remove_temporary_output()
        self._remove_system_audio_files()
        self._release_media()
        _sweep_retired_recording_workers()
        self.failed.emit(str(message))
        self.deleteLater()

    def _stop_media_blocking(self, timeout_ms: int = 2500) -> None:
        recorder = self._media_recorder
        if recorder is None or recorder.recorderState() == (
            QMediaRecorder.RecorderState.StoppedState
        ):
            return
        loop = QEventLoop(self)
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.setInterval(timeout_ms)
        timer.timeout.connect(loop.quit)

        def wait_for_stop(state) -> None:
            if state == QMediaRecorder.RecorderState.StoppedState:
                loop.quit()

        recorder.recorderStateChanged.connect(wait_for_stop)
        try:
            recorder.stop()
            if recorder.recorderState() != (
                QMediaRecorder.RecorderState.StoppedState
            ):
                timer.start()
                loop.exec()
        except (OSError, RuntimeError):
            pass
        finally:
            timer.stop()
            timer.deleteLater()
            try:
                recorder.recorderStateChanged.disconnect(wait_for_stop)
            except (RuntimeError, TypeError):
                pass

    def _remove_temporary_output(self) -> None:
        path = self._temporary_path
        if path is not None:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        self._remove_system_audio_files()

    def _release_media(self) -> None:
        recorder = self._media_recorder
        video_input = self._video_input
        if recorder is not None and self._media_signals_connected:
            try:
                recorder.errorOccurred.disconnect(self._on_recorder_error)
            except (RuntimeError, TypeError):
                pass
            try:
                recorder.recorderStateChanged.disconnect(
                    self._on_recorder_state_changed)
            except (RuntimeError, TypeError):
                pass
        if video_input is not None and self._media_signals_connected:
            try:
                video_input.readyToSendVideoFrame.disconnect(
                    self._on_video_ready)
            except (RuntimeError, TypeError):
                pass
        self._media_signals_connected = False
        if self._session is not None:
            self._session.setRecorder(None)
            self._session.setVideoFrameInput(None)
            self._session.setAudioInput(None)
        self._audio_input = None
        self._video_input = None
        self._session = None
        self._media_recorder = None
        self._recording_active = False

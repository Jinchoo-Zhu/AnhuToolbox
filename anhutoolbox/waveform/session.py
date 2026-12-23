"""Thread-safe waveform session: decoder, ring buffers, metadata, stats."""

from __future__ import annotations

import copy
import threading
import time
from collections import deque

import numpy as np

from .buffers import WaveformBuffer, WaveformSlice
from .presets import (
    default_channel_meta,
    normalize_channel_meta,
    normalize_waveform_config,
    parser_signature,
)
from .protocols import create_parser


class WaveformSession:
    """One waveform pipeline per stream window.

    ``feed`` is called from the reader worker thread; the UI thread polls
    ``view_data`` / ``stats`` under a short lock.  All returned arrays are
    copies so plotting never races with a writer.
    """

    def __init__(self, config=None) -> None:
        self._lock = threading.RLock()
        cfg = normalize_waveform_config(config)
        self._config = cfg
        self._capacity = int(cfg["max_points"])
        self._source = str(cfg.get("source") or "")
        self._parser = create_parser(cfg)
        self._parser_sig = parser_signature(cfg)
        self._buffers: dict[str, WaveformBuffer] = {}
        self._group_order: list[str] = []
        self._channel_meta: dict[str, list[dict]] = copy.deepcopy(
            cfg.get("channel_groups") or {})
        self._active_group = str(cfg.get("selected_group") or "")
        self._user_selected_group = bool(cfg.get("selected_group"))
        self._rate_events: deque[tuple[float, int]] = deque(maxlen=4096)
        self._last_frame_at = 0.0
        self._raw_file = None
        self._raw_path = ""
        self._raw_error = ""
        self._raw_pending = 0

    # ---------------- configuration ----------------
    def configure(self, config, *, reset: bool = False) -> None:
        cfg = normalize_waveform_config(config)
        with self._lock:
            sig = parser_signature(cfg)
            capacity = int(cfg["max_points"])
            if reset or sig != self._parser_sig or capacity != self._capacity:
                self._capacity = capacity
                self._parser = create_parser(cfg)
                self._parser_sig = sig
                self._buffers.clear()
                self._group_order.clear()
                self._rate_events.clear()
                self._last_frame_at = 0.0
            self._config = cfg
            self._source = str(cfg.get("source") or "")
            self._channel_meta = copy.deepcopy(
                cfg.get("channel_groups") or self._channel_meta)
            selected = str(cfg.get("selected_group") or "")
            if selected:
                self._active_group = selected
                self._user_selected_group = True
            elif reset:
                self._active_group = ""
                self._user_selected_group = False

    def set_source(self, source: str) -> None:
        with self._lock:
            self._source = str(source or "").strip()[:128]
            self._config["source"] = self._source

    # ---------------- feeding ----------------
    def feed(self, data: bytes, source: str = "", *,
             bypass_filters: bool = False) -> int:
        if not data:
            return 0
        chunk = bytes(data)
        with self._lock:
            if not bypass_filters:
                if self._source and str(source or "") != self._source:
                    return 0
                if self._raw_file is not None:
                    try:
                        self._raw_file.write(chunk)
                        self._raw_pending += len(chunk)
                        if self._raw_pending >= 65536:
                            self._raw_file.flush()
                            self._raw_pending = 0
                    except OSError as exc:
                        self._raw_error = str(exc)
                        self._close_raw_file()
            frames = self._parser.feed(chunk)
            if not frames:
                return 0
            now = time.monotonic()
            self._last_frame_at = now
            grouped: dict[str, list[tuple[float, ...]]] = {}
            for frame in frames:
                grouped.setdefault(frame.group, []).append(frame.values)
            for group, rows in grouped.items():
                width = max(len(row) for row in rows)
                if width > 256:
                    width = 256
                matrix = np.full(
                    (len(rows), width), np.nan, dtype=np.float64)
                for row_index, row in enumerate(rows):
                    count = min(width, len(row))
                    if count:
                        matrix[row_index, :count] = row[:count]
                buffer = self._ensure_buffer(group)
                buffer.append_batch(
                    matrix,
                    np.full(len(rows), now, dtype=np.float64),
                )
                self._ensure_meta(group, buffer.channel_count)
                # 已保存的通道元数据可能来自更大列数的历史数据；当前
                # 数据稳定为较少通道时及时截掉多余通道，避免界面一直
                # 显示无数据的 CHx 行。
                self._trim_meta(group, buffer.channel_count)
                if group not in self._group_order:
                    self._group_order.append(group)
                if not self._user_selected_group and (
                    not self._active_group
                    or (
                        self._active_group in self._buffers
                        and self._buffers[self._active_group].total == 0
                    )
                ):
                    self._active_group = group
            self._rate_events.append((now, len(frames)))
            return len(frames)

    def _ensure_buffer(self, group: str) -> WaveformBuffer:
        key = str(group or "")
        buffer = self._buffers.get(key)
        if buffer is None:
            buffer = WaveformBuffer(self._capacity)
            self._buffers[key] = buffer
            if key not in self._group_order:
                self._group_order.append(key)
        return buffer

    def _ensure_meta(self, group: str, count: int) -> list[dict]:
        key = str(group or "")
        meta = self._channel_meta.setdefault(key, [])
        while len(meta) < count and len(meta) < 256:
            meta.append(default_channel_meta(len(meta)))
        return meta

    def _trim_meta(self, group: str, count: int) -> list[dict]:
        key = str(group or "")
        meta = self._channel_meta.setdefault(key, [])
        count = max(0, min(256, int(count or 0)))
        if count > 0 and len(meta) > count:
            del meta[count:]
        return meta

    # ---------------- groups / channels ----------------
    def groups(self) -> list[str]:
        with self._lock:
            result: list[str] = []
            for key in self._group_order:
                if key not in result:
                    result.append(key)
            for key in self._channel_meta:
                if key not in result:
                    result.append(key)
            if self._active_group and self._active_group not in result:
                result.insert(0, self._active_group)
            return result

    def current_group(self) -> str:
        with self._lock:
            return self._active_group

    def set_current_group(self, group: str) -> bool:
        key = str(group or "")
        with self._lock:
            if key not in self._buffers and key not in self._channel_meta:
                return False
            self._active_group = key
            self._user_selected_group = True
            self._config["selected_group"] = key
            return True

    def channel_meta(self, group: str | None = None) -> list[dict]:
        with self._lock:
            key = self._active_group if group is None else str(group or "")
            buffer = self._buffers.get(key)
            if buffer is not None:
                self._ensure_meta(key, buffer.channel_count)
            return copy.deepcopy(self._channel_meta.get(key, []))

    def channel_groups_snapshot(self) -> dict[str, list[dict]]:
        with self._lock:
            for key, buffer in self._buffers.items():
                self._ensure_meta(key, buffer.channel_count)
            return copy.deepcopy(self._channel_meta)

    def update_channel_meta(
        self,
        group: str,
        index: int,
        key: str,
        value,
    ) -> dict | None:
        with self._lock:
            group_key = str(group or "")
            meta = self._channel_meta.setdefault(group_key, [])
            index = int(index)
            if index < 0 or index >= len(meta):
                return None
            if key not in ("name", "color", "visible", "scale", "offset"):
                return None
            candidate = dict(meta[index])
            candidate[key] = value
            normalized = normalize_channel_meta(candidate, index)
            meta[index] = normalized
            return dict(normalized)

    # ---------------- reading ----------------
    def total_frames(self, group: str | None = None) -> int:
        with self._lock:
            key = self._active_group if group is None else str(group or "")
            buffer = self._buffers.get(key)
            return buffer.total if buffer is not None else 0

    def stored_bounds(self, group: str | None = None) -> tuple[int, int]:
        with self._lock:
            key = self._active_group if group is None else str(group or "")
            buffer = self._buffers.get(key)
            if buffer is None:
                return (0, 0)
            return (buffer.base_index, buffer.total)

    def latest_values(self, group: str | None = None) -> list[float]:
        with self._lock:
            key = self._active_group if group is None else str(group or "")
            buffer = self._buffers.get(key)
            return buffer.latest_values() if buffer is not None else []

    def sample_at(self, group: str | None, index: int):
        """Read exact raw sample values at an absolute frame index."""
        with self._lock:
            key = self._active_group if group is None else str(group or "")
            buffer = self._buffers.get(key)
            if buffer is None:
                return None
            result = buffer.sample_at(index)
            if result is not None:
                self._ensure_meta(key, buffer.channel_count)
            return result

    def view_data(
        self,
        group: str | None,
        start_index: float,
        end_index: float,
        max_points: int = 2000,
    ) -> WaveformSlice | None:
        with self._lock:
            key = self._active_group if group is None else str(group or "")
            buffer = self._buffers.get(key)
            if buffer is None:
                return None
            result = buffer.view_data(start_index, end_index, max_points)
            if result is not None:
                self._ensure_meta(key, result.channel_count)
            return result

    def snapshot_group(self, group: str | None = None):
        with self._lock:
            key = self._active_group if group is None else str(group or "")
            buffer = self._buffers.get(key)
            if buffer is None:
                return None
            snapshot = buffer.snapshot()
            if snapshot is None:
                return None
            self._ensure_meta(key, buffer.channel_count)
            return {
                "group": key,
                "indices": snapshot[0],
                "times": snapshot[1],
                "values": snapshot[2],
                "meta": copy.deepcopy(self._channel_meta.get(key, [])),
            }

    def stats(self) -> dict:
        with self._lock:
            parser_stats = self._parser.stats.copy()
            now = time.monotonic()
            while self._rate_events and now - self._rate_events[0][0] > 1.0:
                self._rate_events.popleft()
            if self._rate_events:
                frame_count = sum(count for _t, count in self._rate_events)
                span = now - self._rate_events[0][0]
                if len(self._rate_events) > 1:
                    span = max(span, 0.05)
                sample_rate = frame_count / max(0.05, min(span, 1.0))
                if len(self._rate_events) == 1:
                    sample_rate = float(frame_count)
            else:
                sample_rate = 0.0
            key = self._active_group
            buffer = self._buffers.get(key)
            memory = sum(item.memory_bytes() for item in self._buffers.values())
            return {
                "protocol": self._parser.protocol_name,
                "bytes_in": parser_stats.bytes_in,
                "frames": parser_stats.frames,
                "bad_frames": parser_stats.bad_frames,
                "invalid_bytes": parser_stats.invalid_bytes,
                "resyncs": parser_stats.resyncs,
                "ignored_frames": parser_stats.ignored_frames,
                "partial_bytes": parser_stats.partial_bytes,
                "last_error": parser_stats.last_error or self._raw_error,
                "sample_rate": sample_rate,
                "channels": buffer.channel_count if buffer is not None else 0,
                "buffer_points": buffer.length if buffer is not None else 0,
                "memory_bytes": memory,
                "groups": self.groups(),
                "current_group": key,
                "last_values": (
                    buffer.latest_values() if buffer is not None else []
                ),
                "recording": self._raw_file is not None,
                "recording_path": self._raw_path,
            }

    # ---------------- lifecycle ----------------
    def clear(self) -> None:
        with self._lock:
            self._parser.reset()
            # 清空后重建缓冲区，下一次数据到来时按实际列数重新确定
            # 通道数量；通道名称/颜色等元数据仍保留用于复用。
            self._buffers.clear()
            self._group_order.clear()
            self._rate_events.clear()
            self._last_frame_at = 0.0

    def start_raw_record(self, path: str) -> bool:
        with self._lock:
            self._close_raw_file()
            try:
                self._raw_file = open(path, "wb")
            except OSError as exc:
                self._raw_error = str(exc)
                self._raw_file = None
                self._raw_path = ""
                raise
            self._raw_path = str(path)
            self._raw_error = ""
            self._raw_pending = 0
            return True

    def stop_raw_record(self) -> str:
        with self._lock:
            path = self._raw_path
            self._close_raw_file()
            return path

    def _close_raw_file(self) -> None:
        handle = self._raw_file
        self._raw_file = None
        self._raw_pending = 0
        if handle is not None:
            try:
                handle.flush()
                handle.close()
            except OSError:
                pass

    def is_recording(self) -> bool:
        with self._lock:
            return self._raw_file is not None

    def replay_file(self, path: str, chunk_size: int = 65536) -> int:
        total = 0
        with open(path, "rb") as handle:
            while True:
                chunk = handle.read(max(1024, int(chunk_size)))
                if not chunk:
                    break
                total += len(chunk)
                self.feed(chunk, bypass_filters=True)
        with self._lock:
            self._rate_events.clear()
        return total

    def cleanup(self) -> None:
        with self._lock:
            self._close_raw_file()

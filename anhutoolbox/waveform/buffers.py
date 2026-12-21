"""Thread-friendly waveform storage with viewport decimation."""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from .protocols import MAX_CHANNELS


@dataclass
class WaveformSlice:
    """Copy of a visible waveform range (already decimated if needed)."""

    indices: np.ndarray
    times: np.ndarray
    values: np.ndarray
    channel_count: int
    start_index: int
    end_index: int
    total: int


class WaveformBuffer:
    """Contiguous ring buffer per group.

    Storage is compacted by dropping the oldest half when full; this keeps
    slices contiguous for fast NumPy decimation while retaining absolute
    frame indices for the X axis.
    """

    def __init__(
        self,
        capacity: int = 200000,
        max_channels: int = MAX_CHANNELS,
    ) -> None:
        self.capacity = max(16, int(capacity))
        self.max_channels = max(1, min(MAX_CHANNELS, int(max_channels)))
        self.channel_count = 0
        self._values = np.empty((0, self.capacity), dtype=np.float64)
        self._times = np.zeros(self.capacity, dtype=np.float64)
        self._length = 0
        self._total = 0
        self.last_values: list[float] = []

    @property
    def total(self) -> int:
        return self._total

    @property
    def length(self) -> int:
        return self._length

    @property
    def base_index(self) -> int:
        return self._total - self._length

    def _ensure_channels(self, count: int) -> None:
        count = max(0, min(self.max_channels, int(count)))
        if count <= self.channel_count:
            return
        extra = count - self.channel_count
        rows = np.full((extra, self.capacity), np.nan, dtype=np.float64)
        if self.channel_count:
            self._values = np.concatenate((self._values, rows), axis=0)
        else:
            self._values = rows
        self.channel_count = count
        self.last_values.extend([float("nan")] * extra)

    def append_frame(self, values, timestamp: float) -> None:
        row = np.asarray(values, dtype=np.float64)
        if row.ndim != 1:
            row = row.reshape(-1)
        self.append_batch(row.reshape(1, -1), np.asarray([timestamp], dtype=np.float64))

    def append_batch(self, rows, timestamps) -> None:
        matrix = np.asarray(rows, dtype=np.float64)
        if matrix.ndim == 1:
            matrix = matrix.reshape(1, -1)
        if matrix.ndim != 2 or matrix.shape[0] == 0:
            return
        times = np.asarray(timestamps, dtype=np.float64).reshape(-1)
        if times.size != matrix.shape[0]:
            times = np.resize(times, matrix.shape[0])
        self._ensure_channels(matrix.shape[1])
        rows_total = matrix.shape[0]
        if matrix.shape[0] > self.capacity:
            matrix = matrix[-self.capacity:]
            times = times[-self.capacity:]
        rows_count = matrix.shape[0]
        if self._length + rows_count > self.capacity:
            drop = self._length + rows_count - self.capacity
            if drop >= self._length:
                self._length = 0
            else:
                keep = self._length - drop
                self._values[:, :keep] = self._values[:, drop:self._length]
                self._times[:keep] = self._times[drop:self._length]
                self._length = keep
        block = np.full((self.channel_count, rows_count), np.nan, dtype=np.float64)
        values_count = min(self.channel_count, matrix.shape[1])
        block[:values_count, :] = matrix[:, :values_count].T
        start = self._length
        stop = start + rows_count
        self._values[:, start:stop] = block
        self._times[start:stop] = times
        self._length = stop
        self._total += rows_total
        self.last_values = [
            float(block[index, -1]) for index in range(self.channel_count)
        ]

    def clear(self) -> None:
        self._length = 0
        self._total = 0
        self.last_values = [
            float("nan") for _ in range(self.channel_count)
        ]

    def latest_values(self) -> list[float]:
        return list(self.last_values)

    def sample_at(self, index: int):
        """Return (timestamp, values) for one absolute frame index."""
        if self._length <= 0 or self.channel_count <= 0:
            return None
        index = int(index)
        if index < self.base_index or index >= self._total:
            return None
        offset = index - self.base_index
        return (
            float(self._times[offset]),
            [
                float(self._values[channel, offset])
                for channel in range(self.channel_count)
            ],
        )

    def snapshot(self):
        """Full stored range copy for export (no decimation)."""

        if self._length <= 0 or self.channel_count <= 0:
            return None
        return (
            np.arange(self.base_index, self._total, dtype=np.int64),
            self._times[:self._length].copy(),
            self._values[:, :self._length].copy(),
        )

    def memory_bytes(self) -> int:
        return int(self._values.nbytes + self._times.nbytes)

    def view_data(
        self,
        start_index: float,
        end_index: float,
        max_points: int = 2000,
    ) -> WaveformSlice | None:
        """Return a copy of frames in [start_index, end_index) for plotting."""

        if self._length <= 0 or self.channel_count <= 0:
            return None
        stored_start = self.base_index
        stored_end = self._total
        start = int(math.floor(float(start_index)))
        end = int(math.ceil(float(end_index)))
        start = max(stored_start, start)
        end = min(stored_end, end)
        if end <= start:
            return None
        left = start - stored_start
        right = end - stored_start
        count = right - left
        values = self._values[:, left:right]
        times = self._times[left:right]
        indices = np.arange(start, end, dtype=np.int64)
        max_points = max(2, int(max_points))
        if count <= max_points:
            return WaveformSlice(
                indices=indices,
                times=times.copy(),
                values=values.copy(),
                channel_count=self.channel_count,
                start_index=start,
                end_index=end,
                total=self._total,
            )
        buckets = max(1, min(count, max_points // 2))
        edges = np.linspace(0, count, buckets + 1).astype(np.int64)
        starts = edges[:-1]
        # fmin/fmax ignore NaN so gaps in one channel do not poison a bucket.
        mins = np.fmin.reduceat(values, starts, axis=1)
        maxs = np.fmax.reduceat(values, starts, axis=1)
        envelope = np.empty((self.channel_count, buckets * 2), dtype=np.float64)
        envelope[:, 0::2] = mins
        envelope[:, 1::2] = maxs

        out_times = np.empty(buckets * 2, dtype=np.float64)
        out_times[0::2] = times[starts]
        out_times[1::2] = times[np.maximum(starts, edges[1:] - 1)]

        first_indices = start + starts
        last_indices = start + np.maximum(starts, edges[1:] - 1)
        out_indices = np.empty(buckets * 2, dtype=np.int64)
        out_indices[0::2] = first_indices
        out_indices[1::2] = last_indices
        return WaveformSlice(
            indices=out_indices,
            times=out_times,
            values=envelope,
            channel_count=self.channel_count,
            start_index=start,
            end_index=end,
            total=self._total,
        )

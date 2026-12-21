"""CSV export helpers for waveform snapshots."""

from __future__ import annotations

import csv
import math
from pathlib import Path

import numpy as np


def _format_value(value: float) -> str:
    number = float(value)
    if math.isnan(number):
        return ""
    if math.isinf(number):
        return "inf" if number > 0 else "-inf"
    return f"{number:.9g}"


def export_snapshot_csv(
    path: str | Path,
    snapshot: dict,
    dt_ms: float = 10.0,
    x_axis: str = "index",
) -> int:
    """Write a session snapshot to CSV; returns the number of data rows."""

    if not snapshot:
        return 0
    values = np.asarray(snapshot["values"], dtype=np.float64)
    if values.ndim != 2 or values.shape[0] == 0 or values.shape[1] == 0:
        return 0
    indices = np.asarray(snapshot["indices"], dtype=np.int64)
    meta = list(snapshot.get("meta") or [])
    channel_count = values.shape[0]
    row_count = values.shape[1]
    names: list[str] = []
    scales = np.ones(channel_count, dtype=np.float64)
    offsets = np.zeros(channel_count, dtype=np.float64)
    for index in range(channel_count):
        entry = meta[index] if index < len(meta) else {}
        name = str(entry.get("name") or f"CH{index + 1}")
        names.append(name)
        try:
            scales[index] = float(entry.get("scale", 1.0))
        except (TypeError, ValueError):
            scales[index] = 1.0
        try:
            offsets[index] = float(entry.get("offset", 0.0))
        except (TypeError, ValueError):
            offsets[index] = 0.0
    scaled = values * scales[:, None] + offsets[:, None]
    dt = max(0.0, float(dt_ms)) / 1000.0
    base_index = int(indices[0]) if len(indices) else 0
    target = Path(path)
    rows = 0
    with target.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["index", "time_s", *names])
        for row in range(row_count):
            index_value = int(indices[row]) if row < len(indices) else row
            if x_axis in ("time", "time_ms"):
                time_value = (row * dt) if dt else 0.0
            else:
                time_value = (index_value - base_index) * dt
            writer.writerow([
                index_value,
                _format_value(time_value),
                *(_format_value(scaled[col, row]) for col in range(channel_count)),
            ])
            rows += 1
    return rows

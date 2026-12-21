"""Native VOFA+-compatible waveform workspace."""

from __future__ import annotations

from .buffers import WaveformBuffer, WaveformSlice
from .models import ParsedFrame, ParseStats
from .presets import (
    CHANNEL_COLORS,
    DEFAULT_WAVEFORM_CONFIG,
    PROTOCOLS,
    PROTOCOL_FIREWATER,
    PROTOCOL_FIXED,
    PROTOCOL_IDS,
    PROTOCOL_JUSTFLOAT,
    PROTOCOL_LABELS,
    PROTOCOL_RAW,
    VIEW_MODE_LOG,
    VIEW_MODE_WAVEFORM,
    VIEW_MODES,
    X_AXIS_INDEX,
    X_AXIS_TIME,
    X_AXIS_TIME_MS,
    normalize_waveform_config,
)
from .protocols import create_parser
from .session import WaveformSession

__all__ = [
    "CHANNEL_COLORS",
    "DEFAULT_WAVEFORM_CONFIG",
    "PROTOCOLS",
    "PROTOCOL_FIREWATER",
    "PROTOCOL_FIXED",
    "PROTOCOL_IDS",
    "PROTOCOL_JUSTFLOAT",
    "PROTOCOL_LABELS",
    "PROTOCOL_RAW",
    "ParsedFrame",
    "ParseStats",
    "VIEW_MODES",
    "VIEW_MODE_LOG",
    "VIEW_MODE_WAVEFORM",
    "WaveformBuffer",
    "WaveformSession",
    "WaveformSlice",
    "X_AXIS_INDEX",
    "X_AXIS_TIME",
    "X_AXIS_TIME_MS",
    "create_parser",
    "normalize_waveform_config",
]

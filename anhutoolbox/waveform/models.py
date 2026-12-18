"""Small data structures shared by waveform parsers and sessions."""

from __future__ import annotations

from dataclasses import dataclass, replace


@dataclass(frozen=True)
class ParsedFrame:
    """One decoded data frame: channel values plus an optional FireWater group."""

    values: tuple[float, ...]
    group: str = ""


@dataclass
class ParseStats:
    bytes_in: int = 0
    frames: int = 0
    bad_frames: int = 0
    invalid_bytes: int = 0
    resyncs: int = 0
    ignored_frames: int = 0
    partial_bytes: int = 0
    last_error: str = ""

    def copy(self) -> "ParseStats":
        return replace(self)

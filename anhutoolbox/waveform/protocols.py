"""Incremental protocol decoders compatible with VOFA+ data formats."""

from __future__ import annotations

from typing import Any

import numpy as np

from .models import ParsedFrame, ParseStats
from .presets import (
    PROTOCOL_FIREWATER,
    PROTOCOL_FIXED,
    PROTOCOL_JUSTFLOAT,
    PROTOCOL_RAW,
)

JUSTFLOAT_TAIL = b"\x00\x00\x80\x7f"
MAX_CHANNELS = 256


class BaseParser:
    protocol_name = PROTOCOL_RAW

    def __init__(self) -> None:
        self.stats = ParseStats()

    def feed(self, data: bytes) -> list[ParsedFrame]:
        if data:
            self.stats.bytes_in += len(data)
        return []

    def reset(self) -> None:
        self.stats = ParseStats()


class RawParser(BaseParser):
    protocol_name = PROTOCOL_RAW


class LineTextParser(BaseParser):
    """Incremental newline-delimited parser for FireWater / fixed text."""

    protocol_name = PROTOCOL_FIREWATER

    def __init__(
        self,
        *,
        delimiter: str = ",",
        max_line_bytes: int = 4096,
        invalid_policy: str = "drop",
        allow_group_prefix: bool = True,
        fixed_channels: int = 0,
        protocol_name: str = PROTOCOL_FIREWATER,
    ) -> None:
        super().__init__()
        self.protocol_name = protocol_name
        self.delimiter = delimiter or ","
        self.max_line_bytes = max(64, int(max_line_bytes))
        self.invalid_policy = (
            invalid_policy if invalid_policy in ("drop", "nan") else "drop"
        )
        self.allow_group_prefix = bool(allow_group_prefix)
        self.fixed_channels = max(0, int(fixed_channels))
        self._buffer = bytearray()
        self._discarding = False

    def reset(self) -> None:
        super().reset()
        self._buffer.clear()
        self._discarding = False

    def feed(self, data: bytes) -> list[ParsedFrame]:
        if not data:
            return []
        self.stats.bytes_in += len(data)
        frames: list[ParsedFrame] = []
        chunk = bytes(data)
        if self._discarding:
            newline = chunk.find(b"\n")
            if newline < 0:
                self.stats.invalid_bytes += len(chunk)
                return frames
            self.stats.invalid_bytes += newline + 1
            chunk = chunk[newline + 1:]
            self._discarding = False
        if not chunk:
            return frames
        self._buffer.extend(chunk)

        while True:
            newline = self._buffer.find(b"\n")
            if newline < 0:
                break
            raw_line = bytes(self._buffer[:newline])
            del self._buffer[:newline + 1]
            self._parse_line(raw_line, frames)

        if len(self._buffer) > self.max_line_bytes:
            self.stats.bad_frames += 1
            self.stats.invalid_bytes += len(self._buffer)
            self.stats.resyncs += 1
            self.stats.last_error = "超过单行最大长度，已丢弃并等待下一帧"
            self._buffer.clear()
            self._discarding = True
        self.stats.partial_bytes = len(self._buffer)
        return frames

    def _parse_line(self, raw_line: bytes, frames: list[ParsedFrame]) -> None:
        line_bytes = raw_line.rstrip(b"\r")
        if not line_bytes.strip():
            return
        if len(line_bytes) > self.max_line_bytes:
            self._bad_frame(len(line_bytes) + 1, "单行超过最大长度")
            return
        try:
            text = line_bytes.decode("utf-8")
        except UnicodeDecodeError:
            text = line_bytes.decode("utf-8", errors="replace")
            if "\ufffd" in text:
                self._bad_frame(len(line_bytes) + 1, "帧包含无法解码的字节")
                return
        text = text.strip()
        if not text:
            return
        group = ""
        body = text
        if self.allow_group_prefix and ":" in text:
            prefix, body = text.split(":", 1)
            prefix = prefix.strip()
            if prefix.lower() == "image":
                self.stats.ignored_frames += 1
                return
            group = prefix[:128]
        parts = [part.strip() for part in body.split(self.delimiter)]
        if parts and parts[-1] == "":
            parts.pop()
        if not parts:
            self._bad_frame(len(line_bytes) + 1, "数据帧为空")
            return
        if self.fixed_channels and len(parts) != self.fixed_channels:
            self._bad_frame(
                len(line_bytes) + 1,
                f"通道数量不匹配：期望 {self.fixed_channels}，实际 {len(parts)}",
            )
            return
        if len(parts) > MAX_CHANNELS:
            self._bad_frame(len(line_bytes) + 1, "通道数量超过上限")
            return
        values: list[float] = []
        invalid: str = ""
        for part in parts:
            try:
                number = float(part)
            except (TypeError, ValueError):
                if self.invalid_policy == "nan":
                    values.append(float("nan"))
                    invalid = invalid or f"无效数值：{part[:24]}"
                    continue
                self._bad_frame(
                    len(line_bytes) + 1, f"无效数值：{part[:24]}")
                return
            values.append(number)
        if invalid:
            self.stats.last_error = invalid
        self.stats.frames += 1
        frames.append(ParsedFrame(tuple(values), group))

    def _bad_frame(self, line_bytes: int, message: str) -> None:
        self.stats.bad_frames += 1
        self.stats.invalid_bytes += max(1, int(line_bytes))
        self.stats.last_error = message


class JustFloatParser(BaseParser):
    """Incremental VOFA+ JustFloat decoder (little-endian floats + tail)."""

    protocol_name = PROTOCOL_JUSTFLOAT

    def __init__(
        self,
        *,
        channels: int = 0,
        max_frame_bytes: int = 65536,
    ) -> None:
        super().__init__()
        self.fixed_channels = max(0, min(MAX_CHANNELS, int(channels or 0)))
        self.max_frame_bytes = max(16, int(max_frame_bytes or 65536))
        self._buffer = bytearray()

    def reset(self) -> None:
        super().reset()
        self._buffer.clear()

    def feed(self, data: bytes) -> list[ParsedFrame]:
        if not data:
            return []
        self.stats.bytes_in += len(data)
        self._buffer.extend(data)
        frames: list[ParsedFrame] = []
        guard = 0
        while self._buffer and guard < 100000:
            guard += 1
            if self.fixed_channels > 0:
                if not self._consume_fixed(frames):
                    break
            else:
                if not self._consume_auto(frames):
                    break
        self.stats.partial_bytes = len(self._buffer)
        return frames

    def _consume_fixed(self, frames: list[ParsedFrame]) -> bool:
        expected = self.fixed_channels * 4
        frame_size = expected + len(JUSTFLOAT_TAIL)
        if len(self._buffer) < frame_size:
            # 尾部可能是半截帧；超长仍未找到完整帧时做一次上限保护
            if len(self._buffer) > self.max_frame_bytes + frame_size:
                drop = len(self._buffer) - len(JUSTFLOAT_TAIL) + 1
                if drop > 0:
                    self._drop_noise(drop)
            return False
        search_from = 0
        while True:
            pos = self._buffer.find(JUSTFLOAT_TAIL, search_from)
            if pos < 0:
                if len(self._buffer) > self.max_frame_bytes + frame_size:
                    drop = len(self._buffer) - len(JUSTFLOAT_TAIL) + 1
                    if drop > 0:
                        self._drop_noise(drop)
                return False
            if pos < expected:
                # 帧数据里恰好出现 +Inf 的字节序列，继续寻找真正的帧尾
                search_from = pos + 1
                continue
            noise = pos - expected
            if noise > 0:
                if noise > self.max_frame_bytes:
                    drop = noise + len(JUSTFLOAT_TAIL)
                    self._drop_noise(drop)
                    return True
                self._drop_noise(noise)
                if len(self._buffer) < frame_size:
                    return False
                pos = expected
            payload = bytes(self._buffer[:expected])
            del self._buffer[:frame_size]
            self._emit_payload(payload, frames)
            return True

    def _consume_auto(self, frames: list[ParsedFrame]) -> bool:
        pos = self._buffer.find(JUSTFLOAT_TAIL)
        if pos < 0:
            if len(self._buffer) > self.max_frame_bytes + len(JUSTFLOAT_TAIL):
                drop = len(self._buffer) - len(JUSTFLOAT_TAIL) + 1
                if drop > 0:
                    self._drop_noise(drop)
            return False
        payload_len = pos
        if payload_len < 4 or payload_len % 4:
            misalign = payload_len % 4
            if misalign:
                # 常见情况：帧前有噪声字节，丢弃 misalign 个字节即可对齐
                self._drop_noise(misalign)
                return True
            # payload_len == 0 或过短/过大，丢弃这个帧尾继续找
            self._drop_noise(payload_len + len(JUSTFLOAT_TAIL))
            self.stats.last_error = "JustFloat 帧长度无效"
            return True
        if (
            payload_len > self.max_frame_bytes
            or payload_len // 4 > MAX_CHANNELS
        ):
            self._drop_noise(payload_len + len(JUSTFLOAT_TAIL))
            self.stats.last_error = (
                "JustFloat 帧超过长度上限或通道数上限")
            return True
        payload = bytes(self._buffer[:payload_len])
        del self._buffer[:payload_len + len(JUSTFLOAT_TAIL)]
        self._emit_payload(payload, frames)
        return True

    def _drop_noise(self, count: int) -> None:
        count = max(0, min(int(count), len(self._buffer)))
        if count <= 0:
            return
        del self._buffer[:count]
        self.stats.invalid_bytes += count
        self.stats.resyncs += 1

    def _emit_payload(self, payload: bytes, frames: list[ParsedFrame]) -> None:
        try:
            array = np.frombuffer(payload, dtype="<f4")
        except ValueError:
            self.stats.bad_frames += 1
            self.stats.invalid_bytes += len(payload) + len(JUSTFLOAT_TAIL)
            self.stats.last_error = "JustFloat 数据长度不是 4 的倍数"
            return
        if array.size == 0 or array.size > MAX_CHANNELS:
            self.stats.bad_frames += 1
            self.stats.invalid_bytes += len(payload) + len(JUSTFLOAT_TAIL)
            self.stats.last_error = "JustFloat 通道数无效"
            return
        values = tuple(float(v) for v in array.tolist())
        self.stats.frames += 1
        frames.append(ParsedFrame(values, ""))


def create_parser(config: dict[str, Any]) -> BaseParser:
    """Build a parser from a normalized waveform config dict."""

    protocol = str(config.get("protocol") or PROTOCOL_FIREWATER)
    if protocol == PROTOCOL_JUSTFLOAT:
        opts = config.get("justfloat") or {}
        return JustFloatParser(
            channels=int(opts.get("channels", 0) or 0),
            max_frame_bytes=int(opts.get("max_frame_bytes", 65536) or 65536),
        )
    if protocol == PROTOCOL_FIXED:
        opts = config.get("fixed") or {}
        return LineTextParser(
            delimiter=str(opts.get("delimiter", ",") or ","),
            max_line_bytes=int(opts.get("max_line_bytes", 4096) or 4096),
            invalid_policy=str(opts.get("invalid_policy", "drop") or "drop"),
            allow_group_prefix=False,
            fixed_channels=int(opts.get("channels", 0) or 0),
            protocol_name=PROTOCOL_FIXED,
        )
    if protocol == PROTOCOL_FIREWATER:
        opts = config.get("firewater") or {}
        return LineTextParser(
            delimiter=str(opts.get("delimiter", ",") or ","),
            max_line_bytes=int(opts.get("max_line_bytes", 4096) or 4096),
            invalid_policy=str(opts.get("invalid_policy", "drop") or "drop"),
            allow_group_prefix=True,
        )
    return RawParser()

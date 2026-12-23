"""Configuration defaults and normalization for the waveform workspace."""

from __future__ import annotations

import copy
from typing import Any

PROTOCOL_RAW = "raw"
PROTOCOL_FIREWATER = "firewater"
PROTOCOL_JUSTFLOAT = "justfloat"
PROTOCOL_FIXED = "fixed"

PROTOCOLS = (
    (PROTOCOL_FIREWATER, "FireWater"),
    (PROTOCOL_JUSTFLOAT, "JustFloat"),
    (PROTOCOL_FIXED, "固定格式"),
    (PROTOCOL_RAW, "RawData (仅原始)"),
)
PROTOCOL_IDS = frozenset(key for key, _label in PROTOCOLS)
PROTOCOL_LABELS = dict(PROTOCOLS)

VIEW_MODE_LOG = "log"
VIEW_MODE_WAVEFORM = "waveform"
VIEW_MODES = (VIEW_MODE_LOG, VIEW_MODE_WAVEFORM)

X_AXIS_INDEX = "index"
X_AXIS_TIME = "time"
X_AXIS_TIME_MS = "time_ms"
X_AXIS_MODES = (X_AXIS_INDEX, X_AXIS_TIME, X_AXIS_TIME_MS)

PLOT_LAYOUT_SINGLE = "single"
PLOT_LAYOUT_DUAL = "dual"
PLOT_LAYOUT_QUAD = "quad"
PLOT_LAYOUTS = {
    PLOT_LAYOUT_SINGLE: 1,
    PLOT_LAYOUT_DUAL: 2,
    PLOT_LAYOUT_QUAD: 4,
}

CHANNEL_COLORS = (
    "#0078D4",
    "#D6497A",
    "#16A34A",
    "#EA580C",
    "#7C3AED",
    "#0891B2",
    "#CA8A04",
    "#DC2626",
    "#0D9488",
    "#9333EA",
    "#4F46E5",
    "#B45309",
)

DEFAULT_WAVEFORM_CONFIG: dict[str, Any] = {
    "protocol": PROTOCOL_FIREWATER,
    "view_mode": VIEW_MODE_LOG,
    "send_bar_expanded": False,
    "source": "",
    "x_axis": X_AXIS_INDEX,
    "dt_ms": 10.0,
    "max_points": 200000,
    "visible_points": 2000,
    "auto_y": True,
    "follow_latest": True,
    "y_decimals": 3,
    "y_axis_visible": True,
    "plot_layout": PLOT_LAYOUT_SINGLE,
    "plots": [{
        "channels": None,
        "auto_y": True,
        "y_decimals": 3,
        "y_axis_visible": True,
    }],
    "firewater": {
        "delimiter": ",",
        "max_line_bytes": 4096,
        "invalid_policy": "drop",
    },
    "justfloat": {
        "channels": 0,
        "max_frame_bytes": 65536,
    },
    "fixed": {
        "delimiter": ",",
        "channels": 0,
        "invalid_policy": "drop",
    },
    "channel_groups": {},
    "selected_group": "",
}


def clamp_int(value: Any, default: int, lo: int, hi: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        number = int(default)
    return max(lo, min(hi, number))


def clamp_float(value: Any, default: float, lo: float, hi: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        number = float(default)
    if number != number:  # NaN
        number = float(default)
    return max(lo, min(hi, number))


def _normalize_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "true", "yes", "on"):
            return True
        if text in ("0", "false", "no", "off", ""):
            return False
    return bool(default)


def _normalize_delimiter(value: Any) -> str:
    text = str(value) if value is not None else ","
    if not text:
        return ","
    return text[:4]


def _normalize_invalid_policy(value: Any) -> str:
    text = str(value or "drop").strip().lower()
    return text if text in ("drop", "nan") else "drop"


def _normalize_channel(raw: Any, index: int) -> dict[str, Any]:
    data = raw if isinstance(raw, dict) else {}
    name = str(data.get("name") or "").strip() or f"CH{index + 1}"
    color = str(data.get("color") or "").strip()
    if not _valid_color(color):
        color = CHANNEL_COLORS[index % len(CHANNEL_COLORS)]
    scale = clamp_float(data.get("scale", 1.0), 1.0, -1e9, 1e9)
    offset = clamp_float(data.get("offset", 0.0), 0.0, -1e12, 1e12)
    return {
        "name": name[:64],
        "color": color.lower(),
        "visible": _normalize_bool(data.get("visible", True), True),
        "scale": scale,
        "offset": offset,
    }


def _valid_color(text: str) -> bool:
    if len(text) != 7 or not text.startswith("#"):
        return False
    try:
        int(text[1:], 16)
    except ValueError:
        return False
    return True


def _normalize_plot_channels(value: Any):
    if value is None:
        return None
    if not isinstance(value, (list, tuple, set)):
        return None
    result: list[int] = []
    for item in value:
        try:
            index = int(item)
        except (TypeError, ValueError, OverflowError):
            continue
        if 0 <= index < 256 and index not in result:
            result.append(index)
    return sorted(result)


def _normalize_plot_config(raw: Any, fallback: dict[str, Any]) -> dict[str, Any]:
    data = raw if isinstance(raw, dict) else {}
    return {
        "channels": _normalize_plot_channels(
            data.get("channels", fallback.get("channels"))),
        "auto_y": _normalize_bool(
            data.get("auto_y", fallback.get("auto_y", True)), True),
        "y_decimals": clamp_int(
            data.get("y_decimals", fallback.get("y_decimals", 3)),
            3, 0, 8),
        "y_axis_visible": _normalize_bool(
            data.get("y_axis_visible", fallback.get("y_axis_visible", True)),
            True),
    }


def default_channel_meta(index: int) -> dict[str, Any]:
    return _normalize_channel({}, index)


def normalize_channel_meta(raw: Any, index: int) -> dict[str, Any]:
    return _normalize_channel(raw, index)


def normalize_channel_groups(raw: Any) -> dict[str, list[dict[str, Any]]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    if isinstance(raw, dict):
        items = raw.items()
    else:
        items = [("", raw)]
    for key, entries in items:
        group = str(key or "")[:128]
        if not isinstance(entries, (list, tuple)):
            continue
        metas: list[dict[str, Any]] = []
        for index, entry in enumerate(entries):
            if not isinstance(entry, dict):
                continue
            metas.append(_normalize_channel(entry, len(metas)))
        if metas:
            groups[group] = metas
    return groups


def normalize_waveform_config(raw: Any = None) -> dict[str, Any]:
    """Return a complete, JSON-serializable waveform config."""

    source = raw if isinstance(raw, dict) else {}
    default = copy.deepcopy(DEFAULT_WAVEFORM_CONFIG)
    cfg = copy.deepcopy(default)

    protocol = str(source.get("protocol") or default["protocol"]).strip().lower()
    cfg["protocol"] = protocol if protocol in PROTOCOL_IDS else default["protocol"]

    view_mode = str(source.get("view_mode") or default["view_mode"]).strip().lower()
    if view_mode == "split":
        # 旧项目里的分屏模式已移除，迁移到日志视图。
        view_mode = VIEW_MODE_LOG
    cfg["view_mode"] = view_mode if view_mode in VIEW_MODES else default["view_mode"]
    cfg["send_bar_expanded"] = _normalize_bool(
        source.get("send_bar_expanded", False), False)

    cfg["source"] = str(source.get("source") or "").strip()[:128]

    x_axis = str(source.get("x_axis") or default["x_axis"]).strip().lower()
    cfg["x_axis"] = x_axis if x_axis in X_AXIS_MODES else X_AXIS_INDEX

    cfg["dt_ms"] = clamp_float(source.get("dt_ms", 10.0), 10.0, 0.001, 1e7)
    cfg["max_points"] = clamp_int(
        source.get("max_points", 200000), 200000, 1000, 5_000_000)
    cfg["visible_points"] = clamp_int(
        source.get("visible_points", 2000), 2000, 10, cfg["max_points"])
    cfg["auto_y"] = _normalize_bool(source.get("auto_y", True), True)
    cfg["follow_latest"] = _normalize_bool(
        source.get("follow_latest", True), True)
    cfg["y_decimals"] = clamp_int(
        source.get("y_decimals", 3), 3, 0, 8)
    cfg["y_axis_visible"] = _normalize_bool(
        source.get("y_axis_visible", True), True)

    layout = str(
        source.get("plot_layout") or PLOT_LAYOUT_SINGLE).strip().lower()
    if layout not in PLOT_LAYOUTS:
        layout = PLOT_LAYOUT_SINGLE
    cfg["plot_layout"] = layout
    raw_plots = source.get("plots")
    raw_plots = raw_plots if isinstance(raw_plots, list) else []
    legacy_plot = {
        "channels": None,
        "auto_y": cfg["auto_y"],
        "y_decimals": cfg["y_decimals"],
        "y_axis_visible": cfg["y_axis_visible"],
    }
    default_plot = {
        "channels": [],
        "auto_y": True,
        "y_decimals": 3,
        "y_axis_visible": True,
    }
    plots = []
    for index in range(4):
        if index < len(raw_plots):
            fallback = legacy_plot if index == 0 else default_plot
            plots.append(_normalize_plot_config(raw_plots[index], fallback))
        elif index == 0:
            plots.append(dict(legacy_plot))
        else:
            plots.append(dict(default_plot))
    # 多图布局下每个图默认不选任何 Y 轴，直到用户在右键菜单中为
    # 该图单独勾选；单图模式保留旧版“默认显示全部通道”的行为。
    if cfg["plot_layout"] == PLOT_LAYOUT_SINGLE:
        for plot in plots[1:]:
            if plot["channels"] is None:
                plot["channels"] = []
    else:
        for plot in plots:
            if plot["channels"] is None:
                plot["channels"] = []
    cfg["plots"] = plots
    cfg["auto_y"] = plots[0]["auto_y"]
    cfg["y_decimals"] = plots[0]["y_decimals"]
    cfg["y_axis_visible"] = plots[0]["y_axis_visible"]

    firewater = source.get("firewater")
    firewater = firewater if isinstance(firewater, dict) else {}
    cfg["firewater"] = {
        "delimiter": _normalize_delimiter(firewater.get("delimiter", ",")),
        "max_line_bytes": clamp_int(
            firewater.get("max_line_bytes", 4096), 4096, 64, 1024 * 1024),
        "invalid_policy": _normalize_invalid_policy(
            firewater.get("invalid_policy", "drop")),
    }
    justfloat = source.get("justfloat")
    justfloat = justfloat if isinstance(justfloat, dict) else {}
    cfg["justfloat"] = {
        "channels": clamp_int(justfloat.get("channels", 0), 0, 0, 256),
        "max_frame_bytes": clamp_int(
            justfloat.get("max_frame_bytes", 65536), 65536, 16, 4 * 1024 * 1024),
    }
    fixed = source.get("fixed")
    fixed = fixed if isinstance(fixed, dict) else {}
    cfg["fixed"] = {
        "delimiter": _normalize_delimiter(fixed.get("delimiter", ",")),
        "channels": clamp_int(fixed.get("channels", 0), 0, 0, 256),
        "invalid_policy": _normalize_invalid_policy(
            fixed.get("invalid_policy", "drop")),
    }

    groups = source.get("channel_groups")
    if groups is None and "channels" in source:
        groups = {"": source.get("channels")}
    cfg["channel_groups"] = normalize_channel_groups(groups)
    cfg["selected_group"] = str(source.get("selected_group") or "")[:128]
    return cfg


def parser_signature(cfg: dict[str, Any]) -> tuple:
    protocol = cfg.get("protocol", PROTOCOL_FIREWATER)
    if protocol == PROTOCOL_JUSTFLOAT:
        opts = cfg.get("justfloat") or {}
        return (
            protocol,
            int(opts.get("channels", 0) or 0),
            int(opts.get("max_frame_bytes", 65536) or 65536),
        )
    if protocol == PROTOCOL_FIXED:
        opts = cfg.get("fixed") or {}
        return (
            protocol,
            str(opts.get("delimiter", ",")),
            int(opts.get("channels", 0) or 0),
            str(opts.get("invalid_policy", "drop")),
        )
    if protocol == PROTOCOL_FIREWATER:
        opts = cfg.get("firewater") or {}
        return (
            protocol,
            str(opts.get("delimiter", ",")),
            int(opts.get("max_line_bytes", 4096) or 4096),
            str(opts.get("invalid_policy", "drop")),
        )
    return (protocol,)

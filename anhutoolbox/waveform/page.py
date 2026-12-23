"""Waveform workspace page: toolbar, channel table, plot, recording."""

from __future__ import annotations

import copy
import math
import time
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..ui.ui_tokens import (
    COLOR_BORDER,
    COLOR_DIVIDER,
    COLOR_PRIMARY,
    COLOR_PRIMARY_BORDER,
    COLOR_PRIMARY_SOFT,
    COLOR_SURFACE,
    COLOR_SURFACE_HOVER,
    COLOR_SURFACE_SUBTLE,
    COLOR_TEXT,
    COLOR_TEXT_MUTED,
    COLOR_TEXT_SECONDARY,
)
from .export import export_snapshot_csv
from .plot_view import WaveformPlot
from .presets import (
    PLOT_LAYOUT_DUAL,
    PLOT_LAYOUT_QUAD,
    PLOT_LAYOUT_SINGLE,
    PLOT_LAYOUTS,
    PROTOCOLS,
    PROTOCOL_FIREWATER,
    PROTOCOL_FIXED,
    PROTOCOL_JUSTFLOAT,
    PROTOCOL_RAW,
    VIEW_MODE_LOG,
    VIEW_MODES,
    X_AXIS_INDEX,
    X_AXIS_TIME,
    X_AXIS_TIME_MS,
    normalize_waveform_config,
)
from .session import WaveformSession

_COL_VISIBLE = 0
_COL_COLOR = 1
_COL_NAME = 2
_COL_VALUE = 3
_COL_SCALE = 4
_COL_OFFSET = 5

_PAGE_STYLE = f"""
QWidget#waveformPage {{
    background-color: {COLOR_SURFACE};
}}
QWidget#waveformPage QLabel {{
    color: {COLOR_TEXT_SECONDARY};
}}
QWidget#waveformPage QPushButton {{
    background-color: {COLOR_SURFACE};
    color: {COLOR_TEXT};
    border: 1px solid {COLOR_BORDER};
    border-radius: 4px;
    padding: 2px 8px;
    min-height: 20px;
    max-height: 24px;
}}
QWidget#waveformPage QPushButton:hover {{
    background-color: {COLOR_SURFACE_HOVER};
    border-color: {COLOR_PRIMARY_BORDER};
    color: {COLOR_PRIMARY};
}}
QWidget#waveformPage QPushButton:checked {{
    background-color: {COLOR_PRIMARY_SOFT};
    color: #0067B8;
    border-color: {COLOR_PRIMARY_BORDER};
    font-weight: 600;
}}
QWidget#waveformPage QPushButton:disabled {{
    background-color: {COLOR_SURFACE_SUBTLE};
    color: {COLOR_TEXT_MUTED};
    border-color: {COLOR_DIVIDER};
}}
QWidget#waveformPage QPushButton#waveformDangerButton:checked {{
    background-color: #FDF3F2;
    color: #C42B1C;
    border-color: #E8C5C0;
}}
QWidget#waveformPage QComboBox,
QWidget#waveformPage QSpinBox,
QWidget#waveformPage QDoubleSpinBox,
QWidget#waveformPage QLineEdit {{
    background-color: {COLOR_SURFACE};
    color: {COLOR_TEXT};
    border: 1px solid {COLOR_BORDER};
    border-radius: 4px;
    padding: 1px 5px;
    min-height: 20px;
    max-height: 24px;
}}
QWidget#waveformPage QComboBox:hover,
QWidget#waveformPage QSpinBox:hover,
QWidget#waveformPage QDoubleSpinBox:hover,
QWidget#waveformPage QLineEdit:hover {{
    border-color: {COLOR_PRIMARY_BORDER};
}}
QWidget#waveformPage QComboBox:focus,
QWidget#waveformPage QSpinBox:focus,
QWidget#waveformPage QDoubleSpinBox:focus,
QWidget#waveformPage QLineEdit:focus {{
    border-color: {COLOR_PRIMARY};
}}
QWidget#waveformPage QCheckBox {{
    color: {COLOR_TEXT_SECONDARY};
    spacing: 4px;
}}
QWidget#waveformPage QTableWidget {{
    background-color: {COLOR_SURFACE};
    color: {COLOR_TEXT};
    border: 1px solid {COLOR_BORDER};
    border-radius: 4px;
    gridline-color: {COLOR_DIVIDER};
    selection-background-color: {COLOR_PRIMARY_SOFT};
    selection-color: {COLOR_TEXT};
    outline: 0;
}}
QWidget#waveformPage QTableWidget::item {{
    padding: 2px 4px;
    border: none;
}}
QWidget#waveformPage QHeaderView::section {{
    background-color: {COLOR_SURFACE_SUBTLE};
    color: {COLOR_TEXT_SECONDARY};
    border: none;
    border-right: 1px solid {COLOR_DIVIDER};
    border-bottom: 1px solid {COLOR_BORDER};
    padding: 3px 4px;
    font-weight: 600;
}}
QSplitter#waveformSplit::handle {{
    background-color: {COLOR_DIVIDER};
    width: 4px;
}}
"""

_PROTOCOL_HINTS = {
    PROTOCOL_RAW: (
        "RawData 模式只记录原始字节，不解析曲线。\n"
        "请切换到“日志”查看原始数据，"
        "或切换 FireWater、JustFloat、固定格式显示波形。"
    ),
    PROTOCOL_FIREWATER: (
        "等待 FireWater 数据...\n"
        "文本行格式：1.0,2.0,3.0\\n，可选分组前缀 group:1.0,2.0"
    ),
    PROTOCOL_JUSTFLOAT: (
        "等待 JustFloat 数据...\n"
        "帧格式：float32 小端通道值 + 帧尾 00 00 80 7F"
    ),
    PROTOCOL_FIXED: (
        "等待固定格式数据...\n"
        "按分隔符逐行解析固定通道文本，无需前缀"
    ),
}


def _format_number(value: float) -> str:
    number = float(value)
    if not math.isfinite(number):
        return "--"
    return f"{number:.6g}"


def _format_bytes(count: int) -> str:
    value = float(max(0, int(count)))
    if value < 1024:
        return f"{int(value)} B"
    if value < 1024 * 1024:
        return f"{value / 1024.0:.1f} KB"
    return f"{value / (1024.0 * 1024.0):.1f} MB"


class WaveformPage(QWidget):
    """Full waveform workspace embedded inside a StreamPage."""

    config_changed = Signal()

    def __init__(self, config=None, parent=None, *, session=None) -> None:
        super().__init__(parent)
        self.setObjectName("waveformPage")
        self._loading = True
        self._updating_table = False
        self._updating_controls = False
        self._view_mode = VIEW_MODE_LOG
        self._protocol = PROTOCOL_FIREWATER
        self._source = ""
        self._x_axis = X_AXIS_INDEX
        self._dt_ms = 10.0
        self._max_points = 200000
        self._visible_points = 2000
        self._auto_y = True
        self._follow_latest = True
        self._y_decimals = 3
        self._y_axis_visible = True
        self._plot_layout = PLOT_LAYOUT_SINGLE
        self._active_plot_index = 0
        self._implicit_all_cleared: set[int] = set()
        self._protocol_options = {}
        self._synced_group = None
        self._synced_count = -1
        self._group_combo_state = None
        self._last_plot_key = None
        self._last_frames_stat = None
        self._sources: list[str] = []
        self._notice_text = ""
        self._notice_until = 0.0

        self.session = (
            session if session is not None else WaveformSession(config))
        self._plots = [WaveformPlot() for _ in range(4)]
        for plot in self._plots:
            plot.set_session(self.session)

        self._build_ui()
        self._populate_protocol_combo()
        self._timer = QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self.refresh)
        self.apply_config(
            config if config is not None else normalize_waveform_config(),
            reset_session=session is None,
        )
        self._loading = False
        for index, plot in enumerate(self._plots):
            plot.follow_changed.connect(self._on_plot_follow_changed)
            plot.auto_y_changed.connect(
                lambda enabled, idx=index:
                self._on_plot_auto_y_changed(idx, enabled))
            plot.channels_changed.connect(
                lambda idx=index:
                self._on_plot_channels_changed(idx))
            plot.y_axis_prefs_changed.connect(
                lambda idx=index:
                self._on_plot_y_axis_prefs_changed(idx))
            plot.activated.connect(
                lambda idx=index: self._set_active_plot(idx))
        self.refresh()

    @property
    def plot(self):
        return self._plots[self._active_plot_index]

    def _visible_plot_count(self) -> int:
        return PLOT_LAYOUTS.get(self._plot_layout, 1)

    def _visible_plots(self) -> list[WaveformPlot]:
        return self._plots[:self._visible_plot_count()]

    def _update_plots(self) -> None:
        for plot in self._plots:
            plot.update()

    @staticmethod
    def _plot_snapshot(plot: WaveformPlot) -> dict:
        return {
            "channels": plot.channel_indices(),
            "auto_y": plot.auto_y_enabled(),
            "y_decimals": plot.y_decimals(),
            "y_axis_visible": plot.y_axis_visible(),
        }

    def _set_active_plot(
            self, index: int, *, sync_controls: bool = True) -> None:
        count = self._visible_plot_count()
        index = max(0, min(count - 1, int(index)))
        self._active_plot_index = index
        multi_plot = count > 1
        for plot_index, plot in enumerate(self._plots):
            plot.set_multi_plot(multi_plot)
            plot.set_active(plot_index == index)
        active = self._plots[index]
        self._auto_y = active.auto_y_enabled()
        self._y_decimals = active.y_decimals()
        self._y_axis_visible = active.y_axis_visible()
        if sync_controls:
            if self.chk_auto_y.isChecked() != self._auto_y:
                self._updating_controls = True
                try:
                    self.chk_auto_y.setChecked(self._auto_y)
                finally:
                    self._updating_controls = False

    def _apply_plot_layout(self, layout: str) -> None:
        layout = str(layout or PLOT_LAYOUT_SINGLE).lower()
        if layout not in PLOT_LAYOUTS:
            layout = PLOT_LAYOUT_SINGLE
        count = PLOT_LAYOUTS[layout]
        positions = {
            PLOT_LAYOUT_SINGLE: ((0, 0),),
            PLOT_LAYOUT_DUAL: ((0, 0), (0, 1)),
            PLOT_LAYOUT_QUAD: ((0, 0), (0, 1), (1, 0), (1, 1)),
        }[layout]
        for plot in self._plots:
            self._plot_grid.removeWidget(plot)
            plot.hide()
        for index in range(count):
            row, column = positions[index]
            plot = self._plots[index]
            self._plot_grid.addWidget(plot, row, column)
            plot.show()
        for row in range(2):
            self._plot_grid.setRowStretch(
                row, 1 if row < (2 if layout == PLOT_LAYOUT_QUAD else 1) else 0)
        for column in range(2):
            self._plot_grid.setColumnStretch(
                column,
                1 if column < (2 if layout != PLOT_LAYOUT_SINGLE else 1) else 0)
        self._plot_layout = layout
        self._set_active_plot(min(self._active_plot_index, count - 1))

    # ---------------- UI construction ----------------
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(4, 4, 4, 4)
        root.setSpacing(4)

        self._toolbar_content = QWidget()
        self._toolbar_layout = QVBoxLayout(self._toolbar_content)
        self._toolbar_layout.setContentsMargins(0, 0, 0, 0)
        self._toolbar_layout.setSpacing(4)

        self._row_one_layout = QHBoxLayout()
        row_one = self._row_one_layout
        row_one.setContentsMargins(0, 0, 0, 0)
        row_one.setSpacing(6)
        row_one.addWidget(QLabel("协议"))
        self.cb_protocol = QComboBox()
        self.cb_protocol.setMinimumWidth(118)
        self.cb_protocol.currentIndexChanged.connect(
            self._on_protocol_changed)
        row_one.addWidget(self.cb_protocol)
        self.btn_protocol_options = QPushButton("参数")
        self.btn_protocol_options.setToolTip("配置当前协议的解析参数")
        self.btn_protocol_options.clicked.connect(
            self._edit_protocol_options)
        row_one.addWidget(self.btn_protocol_options)

        self.lbl_source = QLabel("来源")
        row_one.addWidget(self.lbl_source)
        self.cb_source = QComboBox()
        self.cb_source.setMinimumWidth(110)
        self.cb_source.setToolTip(
            "TCP 服务端收到多个客户端数据时，可按来源过滤")
        self.cb_source.currentIndexChanged.connect(
            self._on_source_changed)
        row_one.addWidget(self.cb_source)

        row_one.addWidget(QLabel("分组"))
        self.cb_group = QComboBox()
        self.cb_group.setMinimumWidth(96)
        self.cb_group.currentIndexChanged.connect(self._on_group_changed)
        row_one.addWidget(self.cb_group)

        row_one.addWidget(QLabel("窗口"))
        self.sp_visible = QSpinBox()
        self.sp_visible.setRange(10, 5_000_000)
        self.sp_visible.setSingleStep(100)
        self.sp_visible.setSuffix(" 点")
        self.sp_visible.setKeyboardTracking(False)
        self.sp_visible.setToolTip("波形视口显示的点数 / 默认缩放窗口")
        self.sp_visible.valueChanged.connect(self._on_visible_changed)
        row_one.addWidget(self.sp_visible)
        row_one.addStretch(1)
        self._toolbar_layout.addLayout(row_one)

        self._row_two_layout = QHBoxLayout()
        row_two = self._row_two_layout
        row_two.setContentsMargins(0, 0, 0, 0)
        row_two.setSpacing(6)
        self.btn_freeze = QPushButton("冻结显示")
        self.btn_freeze.setCheckable(True)
        self.btn_freeze.setToolTip("暂停画面刷新，后台仍继续接收数据")
        self.btn_freeze.toggled.connect(self._on_freeze_toggled)
        row_two.addWidget(self.btn_freeze)
        self.btn_clear = QPushButton("清空")
        self.btn_clear.setToolTip("清空当前窗口已缓存的波形数据")
        self.btn_clear.clicked.connect(self.clear_data)
        row_two.addWidget(self.btn_clear)
        self.chk_follow = QCheckBox("跟随最新")
        self.chk_follow.toggled.connect(self._on_follow_toggled)
        row_two.addWidget(self.chk_follow)
        self.chk_auto_y = QCheckBox("自动 Y")
        self.chk_auto_y.setToolTip("当前活动波形图自动计算 Y 轴范围")
        self.chk_auto_y.toggled.connect(self._on_auto_y_toggled)
        row_two.addWidget(self.chk_auto_y)
        self.cb_x_axis = QComboBox()
        self.cb_x_axis.addItem("X: 帧索引", X_AXIS_INDEX)
        self.cb_x_axis.addItem("X: 时间(s)", X_AXIS_TIME)
        self.cb_x_axis.addItem("X: 时间(ms)", X_AXIS_TIME_MS)
        self.cb_x_axis.currentIndexChanged.connect(self._on_x_axis_changed)
        row_two.addWidget(self.cb_x_axis)
        self.sp_dt = QDoubleSpinBox()
        self.sp_dt.setRange(0.001, 1e7)
        self.sp_dt.setDecimals(3)
        self.sp_dt.setSuffix(" ms")
        self.sp_dt.setKeyboardTracking(False)
        self.sp_dt.setToolTip("时间轴每个采样点的间隔")
        self.sp_dt.valueChanged.connect(self._on_dt_changed)
        row_two.addWidget(self.sp_dt)
        self.btn_reset_view = QPushButton("重置视图")
        self.btn_reset_view.setToolTip("恢复默认窗口并跟随最新（也可双击绘图区）")
        self.btn_reset_view.clicked.connect(self._on_reset_view)
        row_two.addWidget(self.btn_reset_view)
        self.btn_export = QPushButton("导出 CSV")
        self.btn_export.clicked.connect(self._on_export_csv)
        row_two.addWidget(self.btn_export)
        self.btn_record = QPushButton("开始录制")
        self.btn_record.setCheckable(True)
        self.btn_record.setObjectName("waveformDangerButton")
        self.btn_record.setToolTip("把收到的原始字节保存为文件，便于之后回放")
        self.btn_record.clicked.connect(self._on_toggle_record)
        row_two.addWidget(self.btn_record)
        self.btn_open_record = QPushButton("打开记录")
        self.btn_open_record.setToolTip("选择原始记录文件并回放解析")
        self.btn_open_record.clicked.connect(self._on_open_recording)
        row_two.addWidget(self.btn_open_record)
        row_two.addStretch(1)
        self._toolbar_layout.addLayout(row_two)

        self._toolbar_scroll = QScrollArea()
        self._toolbar_scroll.setObjectName("waveformToolbarScroll")
        self._toolbar_scroll.setWidgetResizable(True)
        self._toolbar_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._toolbar_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._toolbar_scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._toolbar_scroll.setAlignment(
            Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self._toolbar_scroll.horizontalScrollBar().setFixedHeight(8)
        self._toolbar_scroll.setStyleSheet(
            "QScrollArea#waveformToolbarScroll{background:transparent;"
            "border:none;}"
            "QScrollArea#waveformToolbarScroll>QWidget>QWidget"
            "{background:transparent;}"
        )
        self._toolbar_scroll.setWidget(self._toolbar_content)
        self._fit_toolbar_width()
        root.addWidget(self._toolbar_scroll)

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setObjectName("waveformSplit")
        self.splitter.setChildrenCollapsible(True)
        plot_host = QWidget()
        self._plot_grid = QGridLayout(plot_host)
        self._plot_grid.setContentsMargins(0, 0, 0, 0)
        self._plot_grid.setHorizontalSpacing(4)
        self._plot_grid.setVerticalSpacing(4)
        for plot in self._plots:
            plot.set_empty_text(_PROTOCOL_HINTS[PROTOCOL_FIREWATER])
        self.lbl_stats = QLabel("")
        self.lbl_stats.setStyleSheet(
            f"color:{COLOR_TEXT_MUTED}; padding:0 2px;")
        self.lbl_stats.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        # 统计行由 StreamModeWorkspace 放到与“发送栏”同一行,
        # 让绘图区与右侧通道表高度保持一致。
        self.splitter.addWidget(plot_host)

        channel_host = QWidget()
        channel_layout = QVBoxLayout(channel_host)
        channel_layout.setContentsMargins(0, 0, 0, 0)
        channel_layout.setSpacing(2)
        header_row = QHBoxLayout()
        header_row.setContentsMargins(6, 0, 0, 0)
        header_row.setSpacing(4)
        lbl_channels = QLabel("通道")
        lbl_channels.setStyleSheet(
            f"color:{COLOR_TEXT}; font-weight:600;")
        header_row.addWidget(lbl_channels)
        header_row.addStretch(1)
        self.lbl_channel_hint = QLabel("双击编辑")
        self.lbl_channel_hint.setToolTip("双击名称 / 比例 / 偏移单元格可编辑")
        self.lbl_channel_hint.setStyleSheet(f"color:{COLOR_TEXT_MUTED};")
        header_row.addWidget(self.lbl_channel_hint)
        channel_layout.addLayout(header_row)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(
            ["显", "色", "通道", "最新值", "比例", "偏移"])
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(24)
        self.table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(
            QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(
            QTableWidget.EditTrigger.DoubleClicked
            | QTableWidget.EditTrigger.EditKeyPressed
            | QTableWidget.EditTrigger.SelectedClicked
        )
        self.table.setMinimumWidth(230)
        header = self.table.horizontalHeader()
        header.setStretchLastSection(False)
        header.setMinimumSectionSize(24)
        header.setSectionResizeMode(_COL_VISIBLE, header.ResizeMode.Fixed)
        header.setSectionResizeMode(_COL_COLOR, header.ResizeMode.Fixed)
        header.setSectionResizeMode(_COL_NAME, header.ResizeMode.Stretch)
        header.setSectionResizeMode(_COL_VALUE, header.ResizeMode.Stretch)
        header.setSectionResizeMode(_COL_SCALE, header.ResizeMode.Fixed)
        header.setSectionResizeMode(_COL_OFFSET, header.ResizeMode.Fixed)
        self.table.setColumnWidth(_COL_VISIBLE, 24)
        self.table.setColumnWidth(_COL_COLOR, 24)
        self.table.setColumnWidth(_COL_SCALE, 42)
        self.table.setColumnWidth(_COL_OFFSET, 46)
        self.table.itemChanged.connect(self._on_channel_item_changed)
        channel_layout.addWidget(self.table, 1)
        self.splitter.addWidget(channel_host)
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 0)
        self.splitter.setSizes([640, 270])
        root.addWidget(self.splitter, 1)
        self.setStyleSheet(_PAGE_STYLE)
        self._color_buttons: list[QPushButton] = []
        self._apply_plot_layout(PLOT_LAYOUT_SINGLE)

    def _populate_protocol_combo(self) -> None:
        self._updating_controls = True
        self.cb_protocol.clear()
        for key, label in PROTOCOLS:
            self.cb_protocol.addItem(label, key)
        self._updating_controls = False

    # ---------------- config / lifecycle ----------------
    def _build_config(self) -> dict:
        first_plot = self._plots[0]
        return normalize_waveform_config({
            "protocol": self._protocol,
            "view_mode": self._view_mode,
            "source": self._source,
            "x_axis": self._x_axis,
            "dt_ms": self._dt_ms,
            "max_points": self._max_points,
            "visible_points": self._visible_points,
            "auto_y": first_plot.auto_y_enabled(),
            "follow_latest": self._follow_latest,
            "y_decimals": first_plot.y_decimals(),
            "y_axis_visible": first_plot.y_axis_visible(),
            "plot_layout": self._plot_layout,
            "plots": [
                self._plot_snapshot(plot) for plot in self._plots
            ],
            "firewater": self._protocol_options.get(
                "firewater", {"delimiter": ",", "max_line_bytes": 4096,
                              "invalid_policy": "drop"}),
            "justfloat": self._protocol_options.get(
                "justfloat", {"channels": 0, "max_frame_bytes": 65536}),
            "fixed": self._protocol_options.get(
                "fixed", {"delimiter": ",", "channels": 0,
                          "invalid_policy": "drop"}),
            "channel_groups": self.session.channel_groups_snapshot(),
            "selected_group": self.session.current_group(),
        })

    def config(self) -> dict:
        return self._build_config()

    def view_mode(self) -> str:
        return self._view_mode

    def set_view_mode(self, mode: str, emit: bool = False) -> None:
        mode = str(mode or VIEW_MODE_LOG).strip().lower()
        if mode not in VIEW_MODES:
            mode = VIEW_MODE_LOG
        if mode == self._view_mode:
            return
        self._view_mode = mode
        if emit and not self._loading:
            self.config_changed.emit()

    def apply_config(self, config, *, reset_session=True) -> None:
        cfg = normalize_waveform_config(config)
        previous_loading = self._loading
        self._loading = True
        try:
            if reset_session and self.session.is_recording():
                self.stop_record()
            self._protocol = cfg["protocol"]
            self._view_mode = cfg["view_mode"]
            self._source = cfg["source"]
            self._x_axis = cfg["x_axis"]
            self._dt_ms = float(cfg["dt_ms"])
            self._max_points = int(cfg["max_points"])
            self._visible_points = int(cfg["visible_points"])
            self._auto_y = bool(cfg["auto_y"])
            self._follow_latest = bool(cfg["follow_latest"])
            self._y_decimals = int(cfg["y_decimals"])
            self._y_axis_visible = bool(cfg["y_axis_visible"])
            self._plot_layout = str(cfg["plot_layout"])
            self._protocol_options = {
                "firewater": copy.deepcopy(cfg["firewater"]),
                "justfloat": copy.deepcopy(cfg["justfloat"]),
                "fixed": copy.deepcopy(cfg["fixed"]),
            }
            self._updating_controls = True
            index = self.cb_protocol.findData(self._protocol)
            if index >= 0:
                self.cb_protocol.setCurrentIndex(index)
            if self._source and self._source not in self._sources:
                self._sources.append(self._source)
            self._refresh_source_combo()
            self._refresh_group_combo()
            self.sp_visible.setValue(self._visible_points)
            self.sp_dt.setValue(self._dt_ms)
            x_index = self.cb_x_axis.findData(self._x_axis)
            if x_index >= 0:
                self.cb_x_axis.setCurrentIndex(x_index)
            self.chk_follow.setChecked(self._follow_latest)
            self.chk_auto_y.setChecked(self._auto_y)
            self.btn_freeze.setChecked(False)
            self.btn_freeze.setText("冻结显示")
            self._updating_controls = False
            if reset_session:
                self.session.configure(cfg, reset=True)
            else:
                # Re-applying the same session state (pane/mode switches)
                # must not discard buffered waveform data.
                self.session.configure(cfg, reset=False)
            plot_configs = cfg.get("plots") or []
            empty_text = _PROTOCOL_HINTS.get(
                self._protocol, "等待波形数据...")
            current_group = self.session.current_group()
            for plot_index, plot in enumerate(self._plots):
                plot_config = (
                    plot_configs[plot_index]
                    if plot_index < len(plot_configs)
                    else {
                        "channels": [],
                        "auto_y": True,
                        "y_decimals": 3,
                        "y_axis_visible": True,
                    }
                )
                plot.set_group(current_group)
                plot.set_x_options(self._x_axis, self._dt_ms)
                plot.set_visible_points(self._visible_points)
                plot.set_channel_indices(
                    plot_config.get("channels"), notify=False)
                plot.set_auto_y(bool(plot_config.get("auto_y", True)))
                plot.set_y_decimals(
                    int(plot_config.get("y_decimals", 3)))
                plot.set_y_axis_visible(
                    bool(plot_config.get("y_axis_visible", True)))
                plot.set_follow(self._follow_latest)
                plot.set_frozen(False)
                plot.set_empty_text(empty_text)
            self._active_plot_index = 0
            self._implicit_all_cleared.clear()
            self._apply_plot_layout(self._plot_layout)
            self._synced_group = None
            self._synced_count = -1
            self._group_combo_state = None
            self._last_plot_key = None
            self._last_frames_stat = None
            self._refresh_group_combo()
            self._rebuild_channel_table()
        finally:
            self._loading = previous_loading
        self.refresh()

    def set_sources(self, sources) -> None:
        cleaned: list[str] = []
        for item in sources or []:
            text = str(item or "").strip()[:128]
            if text and text not in cleaned:
                cleaned.append(text)
        self._sources = cleaned
        if self._source and self._source not in cleaned:
            self._source = ""
            self.session.set_source("")
            if not self._loading:
                self._emit_config_changed()
        self._refresh_source_combo()

    def sources(self) -> list[str]:
        return list(self._sources)

    def _refresh_source_combo(self) -> None:
        previous = self._updating_controls
        self._updating_controls = True
        try:
            self.cb_source.clear()
            self.cb_source.addItem("全部来源", "")
            for source in self._sources:
                self.cb_source.addItem(source, source)
            index = self.cb_source.findData(self._source)
            self.cb_source.setCurrentIndex(index if index >= 0 else 0)
            has_sources = bool(self._sources)
            self.lbl_source.setVisible(has_sources)
            self.cb_source.setVisible(has_sources)
        finally:
            self._updating_controls = previous
        self._fit_toolbar_width()

    def _emit_config_changed(self) -> None:
        if not self._loading:
            self.config_changed.emit()

    def _fit_toolbar_width(self) -> None:
        self._toolbar_layout.activate()
        content_width = max(
            self._row_one_layout.sizeHint().width(),
            self._row_two_layout.sizeHint().width(),
        )
        content_height = max(
            24, self._toolbar_layout.minimumSize().height())
        self._toolbar_content.setMinimumWidth(content_width)
        self._toolbar_content.setFixedHeight(content_height)
        scrollbar_height = max(
            8,
            self._toolbar_scroll.horizontalScrollBar().sizeHint().height(),
        )
        self._toolbar_scroll.setFixedHeight(
            content_height + scrollbar_height)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        QTimer.singleShot(0, self._fit_toolbar_width)
        if not self._timer.isActive():
            self._timer.start()

    def hideEvent(self, event) -> None:  # noqa: N802
        self._timer.stop()
        super().hideEvent(event)

    def cleanup(self) -> None:
        self._timer.stop()
        self.session.cleanup()

    # ---------------- control handlers ----------------
    def _on_protocol_changed(self, _index: int) -> None:
        if self._updating_controls:
            return
        key = self.cb_protocol.currentData()
        if not key or key == self._protocol:
            return
        self._protocol = str(key)
        cfg = self._build_config()
        self._loading = True
        try:
            self.session.configure(cfg, reset=True)
        finally:
            self._loading = False
        empty_text = _PROTOCOL_HINTS.get(
            self._protocol, "等待波形数据...")
        for plot in self._plots:
            plot.set_group(self.session.current_group())
            plot.set_empty_text(empty_text)
        self._synced_group = None
        self._synced_count = -1
        self._group_combo_state = None
        self._last_plot_key = None
        self._refresh_group_combo()
        self._rebuild_channel_table()
        self._update_plots()
        self._emit_config_changed()
        self.refresh()

    def _on_source_changed(self, _index: int) -> None:
        if self._updating_controls:
            return
        source = str(self.cb_source.currentData() or "")
        if source == self._source:
            return
        self._source = source
        self.session.set_source(source)
        self._emit_config_changed()

    def _on_group_changed(self, _index: int) -> None:
        if self._updating_controls:
            return
        group = self.cb_group.currentData()
        if group is None:
            return
        group = str(group)
        if group == self.session.current_group():
            return
        if self.session.set_current_group(group):
            for plot in self._plots:
                plot.set_group(self.session.current_group())
            self._synced_group = None
            self._synced_count = -1
            self._last_plot_key = None
            self._rebuild_channel_table()
            self._update_plots()
            self._emit_config_changed()

    def _on_visible_changed(self, value: int) -> None:
        if self._updating_controls:
            return
        normalized = int(max(10, value))
        if normalized == self._visible_points:
            return
        self._visible_points = normalized
        for plot in self._plots:
            plot.set_visible_points(normalized)
        self._emit_config_changed()

    def _on_freeze_toggled(self, checked: bool) -> None:
        if self._updating_controls:
            return
        checked = bool(checked)
        for plot in self._plots:
            plot.set_frozen(checked)
        self.btn_freeze.setText("继续显示" if checked else "冻结显示")
        if not checked:
            self._update_plots()
        self.refresh()

    def _on_follow_toggled(self, checked: bool) -> None:
        if self._updating_controls:
            return
        self._follow_latest = bool(checked)
        for plot in self._plots:
            plot.set_follow(self._follow_latest)
        self._emit_config_changed()

    def _on_plot_follow_changed(self, following: bool) -> None:
        self._follow_latest = bool(following)
        for plot in self._plots:
            if plot.is_following() != self._follow_latest:
                plot.set_follow(self._follow_latest)
        if self.chk_follow.isChecked() != self._follow_latest:
            self._updating_controls = True
            try:
                self.chk_follow.setChecked(self._follow_latest)
            finally:
                self._updating_controls = False
        self._emit_config_changed()

    def _on_plot_auto_y_changed(self, index: int, enabled: bool) -> None:
        enabled = bool(enabled)
        if index == self._active_plot_index:
            self._auto_y = enabled
            if self.chk_auto_y.isChecked() != enabled:
                self._updating_controls = True
                try:
                    self.chk_auto_y.setChecked(enabled)
                finally:
                    self._updating_controls = False
        self._emit_config_changed()

    def _on_plot_channels_changed(self, index: int) -> None:
        self._implicit_all_cleared.discard(index)
        self._plots[index].update()
        self._emit_config_changed()

    def _on_plot_y_axis_prefs_changed(self, index: int) -> None:
        if index == self._active_plot_index:
            plot = self._plots[index]
            self._y_decimals = plot.y_decimals()
            self._y_axis_visible = plot.y_axis_visible()
        self._emit_config_changed()

    def _on_auto_y_toggled(self, checked: bool) -> None:
        if self._updating_controls:
            return
        self._auto_y = bool(checked)
        self._plots[self._active_plot_index].set_auto_y(self._auto_y)
        self._emit_config_changed()

    def plot_layout(self) -> str:
        return self._plot_layout

    def set_plot_layout(self, layout: str, *, emit: bool = True) -> None:
        layout = str(layout or PLOT_LAYOUT_SINGLE).strip().lower()
        if layout not in PLOT_LAYOUTS:
            layout = PLOT_LAYOUT_SINGLE
        if layout == self._plot_layout:
            return
        previous_layout = self._plot_layout
        if layout != PLOT_LAYOUT_SINGLE:
            visible_count = PLOT_LAYOUTS[layout]
            for plot_index in range(visible_count):
                plot = self._plots[plot_index]
                if plot.channel_indices() is None:
                    plot.set_channel_indices([], notify=False)
                    self._implicit_all_cleared.add(plot_index)
        elif previous_layout != PLOT_LAYOUT_SINGLE:
            if (
                0 in self._implicit_all_cleared
                and self._plots[0].channel_indices() == []
            ):
                self._plots[0].set_channel_indices(None, notify=False)
            self._implicit_all_cleared.clear()
        self._apply_plot_layout(layout)
        self._last_plot_key = None
        if emit:
            self._emit_config_changed()
        self._update_plots()
        self.refresh()

    def _on_x_axis_changed(self, _index: int) -> None:
        if self._updating_controls:
            return
        axis = str(self.cb_x_axis.currentData() or X_AXIS_INDEX)
        if axis == self._x_axis:
            return
        self._x_axis = axis
        for plot in self._plots:
            plot.set_x_options(self._x_axis, self._dt_ms)
        self._emit_config_changed()

    def _on_dt_changed(self, value: float) -> None:
        if self._updating_controls:
            return
        number = float(value)
        if abs(number - self._dt_ms) <= 1e-9:
            return
        self._dt_ms = number
        for plot in self._plots:
            plot.set_x_options(self._x_axis, self._dt_ms)
        self._emit_config_changed()

    def _on_reset_view(self) -> None:
        if self.btn_freeze.isChecked():
            self.btn_freeze.setChecked(False)
        for plot in self._plots:
            plot.reset_view()
            plot.update()

    # ---------------- protocol options ----------------
    def _edit_protocol_options(self) -> None:
        if self._protocol == PROTOCOL_RAW:
            QMessageBox.information(
                self, "协议参数",
                "RawData 模式不解析数据，不需要额外参数。")
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("协议参数 - {}".format(self._protocol_label()))
        dialog.setMinimumWidth(320)
        form = QFormLayout(dialog)
        form.setContentsMargins(14, 12, 14, 10)
        form.setSpacing(8)
        options = self._protocol_options.get(self._protocol, {})
        delimiter_edit = None
        channels_spin = None
        policy_combo = None
        max_bytes_spin = None
        if self._protocol in (PROTOCOL_FIREWATER, PROTOCOL_FIXED):
            delimiter_edit = QLineEdit(str(options.get("delimiter", ",")))
            delimiter_edit.setMaxLength(4)
            form.addRow("分隔符", delimiter_edit)
            if self._protocol == PROTOCOL_FIXED:
                channels_spin = QSpinBox()
                channels_spin.setRange(0, 256)
                channels_spin.setSpecialValueText("自动")
                channels_spin.setValue(int(options.get("channels", 0)))
                form.addRow("固定通道数", channels_spin)
            else:
                max_bytes_spin = QSpinBox()
                max_bytes_spin.setRange(64, 1024 * 1024)
                max_bytes_spin.setValue(
                    int(options.get("max_line_bytes", 4096)))
                form.addRow("单行上限", max_bytes_spin)
            policy_combo = QComboBox()
            policy_combo.addItem("丢弃整帧", "drop")
            policy_combo.addItem("NaN 占位", "nan")
            policy_index = policy_combo.findData(
                str(options.get("invalid_policy", "drop")))
            if policy_index >= 0:
                policy_combo.setCurrentIndex(policy_index)
            form.addRow("非法字段处理", policy_combo)
        elif self._protocol == PROTOCOL_JUSTFLOAT:
            channels_spin = QSpinBox()
            channels_spin.setRange(0, 256)
            channels_spin.setSpecialValueText("自动")
            channels_spin.setValue(int(options.get("channels", 0)))
            form.addRow("固定通道数", channels_spin)
            max_bytes_spin = QSpinBox()
            max_bytes_spin.setRange(16, 4 * 1024 * 1024)
            max_bytes_spin.setValue(
                int(options.get("max_frame_bytes", 65536)))
            form.addRow("帧上限字节", max_bytes_spin)
        hint = QLabel("应用后会用新参数重新解析，当前波形数据将被清空。")
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color:{COLOR_TEXT_MUTED};")
        form.addRow(hint)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        updated = copy.deepcopy(options)
        if delimiter_edit is not None:
            delimiter = delimiter_edit.text()
            if not delimiter:
                QMessageBox.warning(self, "协议参数", "分隔符不能为空。")
                return
            updated["delimiter"] = delimiter[:4]
        if self._protocol == PROTOCOL_FIREWATER:
            if max_bytes_spin is not None:
                updated["max_line_bytes"] = int(max_bytes_spin.value())
            if policy_combo is not None:
                updated["invalid_policy"] = str(
                    policy_combo.currentData() or "drop")
        elif self._protocol == PROTOCOL_FIXED:
            if channels_spin is not None:
                updated["channels"] = int(channels_spin.value())
            if policy_combo is not None:
                updated["invalid_policy"] = str(
                    policy_combo.currentData() or "drop")
        elif self._protocol == PROTOCOL_JUSTFLOAT:
            if channels_spin is not None:
                updated["channels"] = int(channels_spin.value())
            if max_bytes_spin is not None:
                updated["max_frame_bytes"] = int(max_bytes_spin.value())
        self._protocol_options[self._protocol] = updated
        cfg = self._build_config()
        self._loading = True
        try:
            self.session.configure(cfg, reset=True)
        finally:
            self._loading = False
        self._synced_group = None
        self._synced_count = -1
        self._group_combo_state = None
        self._last_plot_key = None
        self._refresh_group_combo()
        self._rebuild_channel_table()
        self._update_plots()
        self._emit_config_changed()
        self.refresh()

    def _protocol_label(self) -> str:
        index = self.cb_protocol.findData(self._protocol)
        return self.cb_protocol.itemText(index) if index >= 0 else self._protocol

    # ---------------- data actions ----------------
    def clear_data(self) -> None:
        self.session.clear()
        self._synced_group = None
        self._synced_count = -1
        self._group_combo_state = None
        self._last_plot_key = None
        self._refresh_group_combo()
        self._rebuild_channel_table()
        self._update_plots()
        self.refresh()

    def export_csv_to(self, path: str | Path) -> int:
        snapshot = self.session.snapshot_group(self.session.current_group())
        if snapshot is None:
            return 0
        return export_snapshot_csv(
            path,
            snapshot,
            dt_ms=self._dt_ms,
            x_axis=self._x_axis,
        )

    def start_record_to(self, path: str | Path) -> bool:
        self.session.start_raw_record(str(path))
        self.btn_record.setText("停止录制")
        self.btn_record.setChecked(True)
        return True

    def stop_record(self) -> str:
        path = self.session.stop_raw_record()
        self.btn_record.setText("开始录制")
        self.btn_record.setChecked(False)
        return path

    def replay_recording(self, path: str | Path) -> int:
        if self.session.is_recording():
            self.stop_record()
        self.session.clear()
        self._loading = True
        self._updating_controls = True
        try:
            was_frozen = self.btn_freeze.isChecked()
            if was_frozen:
                self.btn_freeze.setChecked(False)
                for plot in self._plots:
                    plot.set_frozen(False)
                self.btn_freeze.setText("冻结显示")
            self._follow_latest = True
            self.chk_follow.setChecked(True)
            for plot in self._plots:
                plot.set_follow(True)
        finally:
            self._updating_controls = False
            self._loading = False
        try:
            total = self.session.replay_file(str(path))
        except OSError:
            raise
        self._synced_group = None
        self._synced_count = -1
        self._group_combo_state = None
        self._last_plot_key = None
        self._refresh_group_combo()
        self._rebuild_channel_table()
        for plot in self._plots:
            plot.set_group(self.session.current_group())
            plot.reset_view()
            plot.update()
        self._emit_config_changed()
        self.refresh()
        return total

    def _on_export_csv(self) -> None:
        default_dir = Path.home()
        default_name = "waveform_{}.csv".format(
            time.strftime("%Y%m%d_%H%M%S"))
        path, _filter = QFileDialog.getSaveFileName(
            self, "导出波形 CSV", str(default_dir / default_name),
            "CSV 文件 (*.csv)")
        if not path:
            return
        if self.session.snapshot_group(self.session.current_group()) is None:
            QMessageBox.information(self, "导出 CSV", "当前没有可导出的波形数据。")
            return
        try:
            rows = self.export_csv_to(path)
        except OSError as exc:
            QMessageBox.warning(
                self, "导出 CSV", "写入文件失败：{}".format(exc))
            return
        self._notice_text = "已导出 {} 行到 {}".format(
            rows, Path(path).name)
        self._notice_until = time.monotonic() + 6.0
        self.refresh()

    def _on_toggle_record(self, checked: bool) -> None:
        if self._loading or self._updating_controls:
            return
        if not checked:
            if self.session.is_recording():
                self.stop_record()
            self.refresh()
            return
        default_dir = Path.home()
        default_name = "waveform_raw_{}.bin".format(
            time.strftime("%Y%m%d_%H%M%S"))
        path, _filter = QFileDialog.getSaveFileName(
            self, "保存原始记录", str(default_dir / default_name),
            "原始数据 (*.bin);;所有文件 (*)")
        if not path:
            self._updating_controls = True
            try:
                self.btn_record.setChecked(False)
            finally:
                self._updating_controls = False
            return
        try:
            self.start_record_to(path)
        except OSError as exc:
            self._updating_controls = True
            try:
                self.btn_record.setChecked(False)
            finally:
                self._updating_controls = False
            QMessageBox.warning(
                self, "保存原始记录", "无法开始录制：{}".format(exc))
            return
        self.refresh()

    def _on_open_recording(self) -> None:
        path, _filter = QFileDialog.getOpenFileName(
            self, "打开原始记录", str(Path.home()),
            "原始数据 (*.bin *.dat *.txt *.log *.csv);;所有文件 (*)")
        if not path:
            return
        try:
            self.replay_recording(path)
        except OSError as exc:
            QMessageBox.warning(
                self, "打开记录", "读取文件失败：{}".format(exc))

    # ---------------- group combo / table ----------------
    def _refresh_group_combo(self) -> None:
        groups = self.session.groups()
        current = self.session.current_group()
        if not groups:
            groups = [current] if current else [""]
        if current and current not in groups:
            groups.insert(0, current)
        state = (tuple(groups), current)
        if state == self._group_combo_state:
            return
        self._group_combo_state = state
        previous = self._updating_controls
        self._updating_controls = True
        try:
            self.cb_group.clear()
            for group in groups:
                label = "(默认分组)" if group == "" else group
                self.cb_group.addItem(label, group)
            index = self.cb_group.findData(current)
            if index >= 0:
                self.cb_group.setCurrentIndex(index)
        finally:
            self._updating_controls = previous

    def _rebuild_channel_table(self) -> None:
        meta = self.session.channel_meta()
        self._updating_table = True
        try:
            self.table.clearContents()
            self._color_buttons = []
            self.table.setRowCount(len(meta))
            for row, entry in enumerate(meta):
                visible_item = QTableWidgetItem()
                visible_item.setFlags(
                    Qt.ItemFlag.ItemIsEnabled
                    | Qt.ItemFlag.ItemIsSelectable
                    | Qt.ItemFlag.ItemIsUserCheckable)
                visible_item.setCheckState(
                    Qt.CheckState.Checked
                    if entry.get("visible", True)
                    else Qt.CheckState.Unchecked)
                self.table.setItem(row, _COL_VISIBLE, visible_item)

                color_button = QPushButton()
                color_button.setFixedSize(20, 20)
                color_button.setToolTip("点击修改通道颜色")
                color_button.setStyleSheet(
                    "QPushButton{{background-color:{};border:1px solid {};"
                    "border-radius:3px;padding:0;min-height:0;"
                    "max-height:20px;}}".format(
                        entry["color"], COLOR_BORDER))
                color_button.clicked.connect(
                    lambda _checked=False, r=row: self._pick_color(r))
                self.table.setCellWidget(row, _COL_COLOR, color_button)
                self._color_buttons.append(color_button)

                self.table.setItem(
                    row, _COL_NAME, QTableWidgetItem(entry["name"]))
                value_item = QTableWidgetItem("--")
                value_item.setFlags(
                    Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                self.table.setItem(row, _COL_VALUE, value_item)
                self.table.setItem(
                    row, _COL_SCALE,
                    QTableWidgetItem(_format_number(entry["scale"])))
                self.table.setItem(
                    row, _COL_OFFSET,
                    QTableWidgetItem(_format_number(entry["offset"])))
            self._synced_group = self.session.current_group()
            self._synced_count = len(meta)
        finally:
            self._updating_table = False

    def _on_channel_item_changed(self, item: QTableWidgetItem) -> None:
        if self._updating_table or self._updating_controls:
            return
        row = int(item.row())
        column = int(item.column())
        meta = self.session.channel_meta()
        if row < 0 or row >= len(meta):
            return
        key = None
        value = None
        if column == _COL_VISIBLE:
            key = "visible"
            value = item.checkState() == Qt.CheckState.Checked
        elif column == _COL_NAME:
            key = "name"
            value = item.text().strip() or f"CH{row + 1}"
        elif column == _COL_SCALE:
            try:
                value = float(item.text().strip())
            except ValueError:
                self._restore_channel_item(row, column, meta[row])
                return
            key = "scale"
        elif column == _COL_OFFSET:
            try:
                value = float(item.text().strip())
            except ValueError:
                self._restore_channel_item(row, column, meta[row])
                return
            key = "offset"
        else:
            return
        updated = self.session.update_channel_meta(
            self.session.current_group(), row, key, value)
        if updated is None:
            self._restore_channel_item(row, column, meta[row])
            return
        if column in (_COL_NAME, _COL_SCALE, _COL_OFFSET):
            self._updating_table = True
            try:
                if column == _COL_NAME:
                    item.setText(updated["name"])
                elif column == _COL_SCALE:
                    item.setText(_format_number(updated["scale"]))
                elif column == _COL_OFFSET:
                    item.setText(_format_number(updated["offset"]))
            finally:
                self._updating_table = False
        self._update_plots()
        self._emit_config_changed()

    def _restore_channel_item(self, row: int, column: int, meta: dict) -> None:
        item = self.table.item(row, column)
        if item is None:
            return
        self._updating_table = True
        try:
            if column == _COL_NAME:
                item.setText(str(meta["name"]))
            elif column == _COL_SCALE:
                item.setText(_format_number(meta["scale"]))
            elif column == _COL_OFFSET:
                item.setText(_format_number(meta["offset"]))
        finally:
            self._updating_table = False

    def _pick_color(self, row: int) -> None:
        meta = self.session.channel_meta()
        if row < 0 or row >= len(meta):
            return
        color = QColorDialog.getColor(
            QColor(meta[row]["color"]), self, "选择通道颜色")
        if not color.isValid():
            return
        updated = self.session.update_channel_meta(
            self.session.current_group(), row, "color", color.name())
        if updated is None:
            return
        if row < len(self._color_buttons):
            self._color_buttons[row].setStyleSheet(
                "QPushButton{{background-color:{};border:1px solid {};"
                "border-radius:3px;padding:0;min-height:0;"
                "max-height:20px;}}".format(
                    updated["color"], COLOR_BORDER))
        self._update_plots()
        self._emit_config_changed()

    def _update_channel_values(self, meta: list[dict], latest: list[float]) -> None:
        if len(meta) != self.table.rowCount():
            self._rebuild_channel_table()
        for row, entry in enumerate(meta):
            raw = latest[row] if row < len(latest) else float("nan")
            try:
                transformed = raw * float(entry.get("scale", 1.0)) + float(
                    entry.get("offset", 0.0))
            except (TypeError, ValueError):
                transformed = float("nan")
            text = _format_number(transformed)
            item = self.table.item(row, _COL_VALUE)
            if item is not None and item.text() != text:
                self._updating_table = True
                try:
                    item.setText(text)
                    item.setToolTip(text if text != "--" else "")
                finally:
                    self._updating_table = False

    # ---------------- periodic refresh ----------------
    def refresh(self) -> None:
        if self._loading:
            return
        stats = self.session.stats()
        current_group = stats.get("current_group", "")
        self._refresh_group_combo()
        meta = self.session.channel_meta(current_group)
        if (
            current_group != self._synced_group
            or len(meta) != self._synced_count
        ):
            self._rebuild_channel_table()
        self._update_channel_values(meta, stats.get("last_values") or [])
        self._update_stats_label(stats)
        has_data = int(stats.get("buffer_points", 0)) > 0
        self.btn_export.setEnabled(has_data)
        self.btn_clear.setEnabled(
            has_data
            or int(stats.get("frames", 0)) > 0
            or int(stats.get("bytes_in", 0)) > 0)
        if self.session.is_recording():
            if self.btn_record.text() != "停止录制":
                self._updating_controls = True
                try:
                    self.btn_record.setText("停止录制")
                    self.btn_record.setChecked(True)
                finally:
                    self._updating_controls = False
        else:
            if self.btn_record.text() != "开始录制":
                self._updating_controls = True
                try:
                    self.btn_record.setText("开始录制")
                    self.btn_record.setChecked(False)
                finally:
                    self._updating_controls = False
        visible_plots = self._visible_plots()
        for plot in visible_plots:
            plot.set_group(current_group)
        plot_key = (
            current_group,
            int(stats.get("frames", 0)),
            int(stats.get("bytes_in", 0)),
            int(stats.get("buffer_points", 0)),
        )
        if plot_key != self._last_plot_key:
            self._last_plot_key = plot_key
            for plot in visible_plots:
                if not plot.is_frozen():
                    plot.update()

    def _update_stats_label(self, stats: dict) -> None:
        protocol = str(stats.get("protocol") or self._protocol)
        frames = int(stats.get("frames", 0))
        rate = float(stats.get("sample_rate", 0.0))
        points = int(stats.get("buffer_points", 0))
        channels = int(stats.get("channels", 0))
        bad = int(stats.get("bad_frames", 0))
        invalid_bytes = int(stats.get("invalid_bytes", 0))
        resyncs = int(stats.get("resyncs", 0))
        ignored = int(stats.get("ignored_frames", 0))
        memory = _format_bytes(int(stats.get("memory_bytes", 0)))
        if self._protocol == PROTOCOL_RAW:
            text = "RawData · 接收 {} · 缓存 {}/{} · 内存 {}".format(
                _format_bytes(int(stats.get("bytes_in", 0))),
                points,
                self._max_points,
                memory,
            )
        else:
            parts = [
                "{} 帧 {}".format(protocol, frames),
                "{:.1f} Hz".format(rate),
                "缓存 {}/{}".format(points, self._max_points),
                "通道 {}".format(channels),
                "内存 {}".format(memory),
            ]
            if bad:
                parts.append("丢弃/非法 {}".format(bad))
            if invalid_bytes:
                parts.append("异常字节 {}".format(invalid_bytes))
            if resyncs:
                parts.append("重同步 {}".format(resyncs))
            if ignored:
                parts.append("忽略 {}".format(ignored))
            error = str(stats.get("last_error") or "")
            if error:
                parts.append("错误: {}".format(error[:60]))
            text = " · ".join(parts)
        if stats.get("recording"):
            name = Path(str(stats.get("recording_path") or "")).name
            text += " · ● 录制中" + (f" ({name})" if name else "")
        if self._notice_text and time.monotonic() < self._notice_until:
            text += " · " + self._notice_text
        if self.lbl_stats.text() != text:
            self.lbl_stats.setText(text)

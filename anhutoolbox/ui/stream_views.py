# -*- coding: utf-8 -*-
"""串口与 TCP 各自独立的消息、发送工作区。"""

import threading

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QButtonGroup, QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton,
    QSplitter, QVBoxLayout, QWidget,
)

from ..waveform.presets import (
    VIEW_MODES,
    VIEW_MODE_LOG,
    VIEW_MODE_WAVEFORM,
    normalize_waveform_config,
)
from .panels import LogPanel, SendBar


class StreamPage(QWidget):
    """一套独立日志/波形/发送栏，供串口、TCP 服务端、TCP 客户端复用。"""

    preset_toggled = Signal(bool)
    view_mode_changed = Signal(str)
    waveform_config_changed = Signal()

    def __init__(self):
        super().__init__()
        self._view_mode = VIEW_MODE_LOG
        self._compact_scale = 1.0
        self._compact_scale_applied = False
        self._waveform_lock = threading.RLock()
        self._waveform_page = None
        self._waveform_session = None
        self._waveform_config = normalize_waveform_config()
        self._waveform_send_expanded = bool(
            self._waveform_config["send_bar_expanded"])
        self._waveform_sources = []
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)
        self._content = QWidget()
        root_layout.addWidget(self._content)
        layout = QVBoxLayout(self._content)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._view_bar = QWidget()
        self._view_bar.setObjectName("streamViewBar")
        view_bar_layout = QHBoxLayout(self._view_bar)
        view_bar_layout.setContentsMargins(4, 2, 4, 2)
        view_bar_layout.setSpacing(2)
        self._view_group = QButtonGroup(self)
        self._view_group.setExclusive(True)
        self._view_buttons = {}
        for index, (mode, text) in enumerate((
            (VIEW_MODE_LOG, "日志"),
            (VIEW_MODE_WAVEFORM, "波形"),
        )):
            button = QPushButton(text)
            button.setCheckable(True)
            button.setFixedHeight(22)
            button.setStyleSheet(
                "QPushButton{padding:1px 10px;border-radius:4px;"
                "min-height:18px;max-height:22px;"
                "background:#FFFFFF;color:#5F6B7A;"
                "border:1px solid #D8E0E8;}"
                "QPushButton:hover{background:#F1F6FB;color:#0078D4;}"
                "QPushButton:checked{background:#EAF4FF;color:#0078D4;"
                "border-color:#B8D9F5;font-weight:600;}"
                "QPushButton:disabled{background:#F8FAFC;color:#A8B3BF;"
                "border-color:#E5EAF0;}"
            )
            self._view_group.addButton(button, index)
            self._view_buttons[mode] = button
            view_bar_layout.addWidget(button)
        self._view_buttons[VIEW_MODE_LOG].setChecked(True)
        self._view_group.idClicked.connect(self._on_view_button_clicked)
        view_bar_layout.addStretch(1)
        self.btn_toggle_preset = QPushButton("≡ 预设")
        self.btn_toggle_preset.setCheckable(True)
        self.btn_toggle_preset.setFixedHeight(22)
        self.btn_toggle_preset.setToolTip("显示或隐藏命令预设面板")
        self.btn_toggle_preset.setStyleSheet(
            "QPushButton{padding:1px 10px;border-radius:4px;"
            "min-height:18px;max-height:22px;"
            "background:#FFFFFF;color:#5F6B7A;"
            "border:1px solid #D8E0E8;}"
            "QPushButton:hover{background:#F1F6FB;color:#0078D4;}"
            "QPushButton:checked{background:#EAF4FF;color:#0078D4;"
            "border-color:#B8D9F5;font-weight:600;}"
        )
        self.btn_toggle_preset.toggled.connect(self.preset_toggled.emit)
        view_bar_layout.addWidget(self.btn_toggle_preset)
        self._view_bar.setStyleSheet(
            "QWidget#streamViewBar{background:#FFFFFF;"
            "border-bottom:1px solid #E9EEF3;}")
        # Owned by the workspace's fixed top row so switching view modes
        # (which hides the log toolbar) never shifts these buttons.

        self.log_panel = LogPanel()

        self.body_splitter = QSplitter(Qt.Orientation.Vertical)
        self.body_splitter.setObjectName("streamBodySplitter")
        self.body_splitter.setChildrenCollapsible(True)
        self.body_splitter.addWidget(self.log_panel)
        self.body_splitter.setStretchFactor(0, 1)
        self.body_splitter.setStretchFactor(1, 1)
        layout.addWidget(self.body_splitter, stretch=1)

        self.toolbar = self.log_panel.take_toolbar()
        self.toolbar.setParent(None)
        self.toolbar.hide()
        self.send_bar = SendBar()
        self.send_bar.hide()

    # ---------------- waveform (lazy) ----------------
    def _ensure_waveform_session_locked(self):
        if self._waveform_page is not None:
            return self._waveform_page.session
        if self._waveform_session is None:
            from ..waveform.session import WaveformSession
            self._waveform_session = WaveformSession(
                normalize_waveform_config(self._waveform_config))
        return self._waveform_session

    def _ensure_waveform_session(self):
        with self._waveform_lock:
            return self._ensure_waveform_session_locked()

    @property
    def waveform_session(self):
        return self._ensure_waveform_session()

    def feed_waveform(self, data, source=""):
        session = self._ensure_waveform_session()
        return session.feed(data, source)

    def _ensure_waveform_page(self):
        with self._waveform_lock:
            if self._waveform_page is not None:
                return self._waveform_page
            session = self._ensure_waveform_session_locked()
            from ..waveform.page import WaveformPage
            page = WaveformPage(
                normalize_waveform_config(self._waveform_config),
                session=session,
            )
            self._waveform_page = page
            page.set_view_mode(self._view_mode, emit=False)
            page.set_sources(self._waveform_sources)
            self.body_splitter.addWidget(page)
            self.body_splitter.setStretchFactor(1, 1)
            page.config_changed.connect(
                self.waveform_config_changed.emit)
            page.setVisible(self._view_mode == VIEW_MODE_WAVEFORM)
            if self._compact_scale_applied and self._compact_scale < 0.99:
                self._apply_compact_fonts(self._compact_scale)
            return page

    @property
    def waveform_page(self):
        return self._ensure_waveform_page()

    def waveform_config(self):
        with self._waveform_lock:
            if self._waveform_page is not None:
                cfg = self._waveform_page.config()
            else:
                cfg = normalize_waveform_config(self._waveform_config)
                if self._waveform_session is not None:
                    cfg["channel_groups"] = (
                        self._waveform_session.channel_groups_snapshot())
                    cfg["selected_group"] = (
                        self._waveform_session.current_group())
            cfg["send_bar_expanded"] = bool(
                self._waveform_send_expanded)
            return cfg

    def waveform_send_expanded(self):
        return bool(self._waveform_send_expanded)

    def waveform_stats_label(self):
        with self._waveform_lock:
            if self._waveform_page is None:
                return None
            return self._waveform_page.lbl_stats

    def set_waveform_send_expanded(self, expanded, *, emit=True):
        expanded = bool(expanded)
        changed = expanded != self._waveform_send_expanded
        self._waveform_send_expanded = expanded
        if changed and emit:
            self.waveform_config_changed.emit()
        return changed

    def set_waveform_sources(self, sources):
        cleaned = []
        for item in sources or []:
            text = str(item or "").strip()[:128]
            if text and text not in cleaned:
                cleaned.append(text)
        with self._waveform_lock:
            self._waveform_sources = cleaned
            if self._waveform_page is not None:
                self._waveform_page.set_sources(cleaned)
                return
            cfg = normalize_waveform_config(self._waveform_config)
            if cfg["source"] and cfg["source"] not in cleaned:
                cfg["source"] = ""
                self._waveform_config = cfg
                if self._waveform_session is not None:
                    self._waveform_session.set_source("")
                self.waveform_config_changed.emit()

    def cleanup_waveform(self):
        with self._waveform_lock:
            if self._waveform_page is not None:
                self._waveform_page.cleanup()
            elif self._waveform_session is not None:
                self._waveform_session.cleanup()

    # ---------------- view mode ----------------
    def view_mode(self):
        return self._view_mode

    def _on_view_button_clicked(self, index):
        modes = (VIEW_MODE_LOG, VIEW_MODE_WAVEFORM)
        if 0 <= index < len(modes):
            self.set_view_mode(modes[index], emit=True)

    def set_view_mode(self, mode, emit=True):
        mode = str(mode or VIEW_MODE_LOG).strip().lower()
        if mode not in VIEW_MODES:
            mode = VIEW_MODE_LOG
        changed = mode != self._view_mode
        self._view_mode = mode
        button = self._view_buttons.get(mode)
        if button is not None and not button.isChecked():
            button.blockSignals(True)
            button.setChecked(True)
            button.blockSignals(False)
        show_log = mode == VIEW_MODE_LOG
        show_wave = mode == VIEW_MODE_WAVEFORM
        self.log_panel.setVisible(show_log)
        if show_wave:
            page = self._ensure_waveform_page()
            page.set_view_mode(mode, emit=False)
            page.setVisible(True)
        elif self._waveform_page is not None:
            self._waveform_page.set_view_mode(mode, emit=False)
            self._waveform_page.setVisible(False)
        if show_wave:
            page = self._ensure_waveform_page()
            page.refresh()
        if changed and emit:
            self.view_mode_changed.emit(mode)

    def apply_waveform_config(self, config, *, reset_session=True):
        cfg = normalize_waveform_config(config)
        send_changed = (
            bool(cfg["send_bar_expanded"])
            != self._waveform_send_expanded)
        self._waveform_send_expanded = bool(cfg["send_bar_expanded"])
        with self._waveform_lock:
            self._waveform_config = cfg
            if self._waveform_page is not None:
                self._waveform_page.apply_config(
                    cfg, reset_session=bool(reset_session))
            elif self._waveform_session is not None:
                self._waveform_session.configure(
                    cfg, reset=bool(reset_session))
        self.set_view_mode(cfg["view_mode"], emit=True)
        if send_changed:
            self.waveform_config_changed.emit()

    def set_compact_scale(self, scale):
        scale = max(0.7, min(1.0, float(scale)))
        if (
            self._compact_scale_applied
            and abs(scale - self._compact_scale) < 1e-6
        ):
            return
        self._compact_scale = scale
        self._compact_scale_applied = True
        if scale >= 0.99:
            if self.styleSheet():
                self.setStyleSheet("")
        else:
            pixel_size = 12 if scale >= 0.86 else 11
            self.setStyleSheet(
                "QWidget{{font-size:{}px;}}".format(pixel_size))
        self._apply_compact_fonts(scale)

    def _apply_compact_fonts(self, scale):
        widgets = [self, *self.findChildren(QWidget)]
        seen = set()
        for widget in widgets:
            if id(widget) in seen:
                continue
            seen.add(id(widget))
            base = getattr(widget, "_anhu_base_font", None)
            if base is None:
                base = QFont(widget.font())
                widget._anhu_base_font = base
            font = QFont(base)
            if font.pointSizeF() > 0:
                font.setPointSizeF(max(6.5, font.pointSizeF() * scale))
            elif font.pixelSize() > 0:
                font.setPixelSize(
                    max(9, int(round(font.pixelSize() * scale))))
            widget.setFont(font)
        if scale >= 0.95:
            mono_size = 10
        elif scale >= 0.86:
            mono_size = 9
        else:
            mono_size = 8
        self.log_panel.text.setFont(QFont("Consolas", mono_size))


class StreamWindowFrame(QFrame):
    """One selectable split-screen pane."""

    selected = Signal(int)

    def __init__(self, index, page, parent=None):
        super().__init__(parent)
        self.index = int(index)
        self.page = page
        self._selected = False
        self._multi_mode = False
        self.setObjectName("streamWindowFrame")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.setSpacing(0)
        self.header = QWidget()
        header_layout = QHBoxLayout(self.header)
        header_layout.setContentsMargins(8, 2, 8, 2)
        header_layout.setSpacing(8)
        self.title = QLabel("窗口{}".format(self.index + 1))
        self.title.setStyleSheet(
            "color:#4B5563;font-size:11px;font-weight:600;")
        self.status = QLabel("未连接")
        self.status.setStyleSheet("color:#6B7280;font-size:11px;")
        header_layout.addWidget(self.title)
        header_layout.addWidget(self.status)
        header_layout.addStretch()
        self.header.setFixedHeight(24)
        layout.addWidget(self.header)
        layout.addWidget(page, 1)
        self.header.hide()
        for widget in [self, *self.findChildren(QWidget)]:
            widget.installEventFilter(self)
        self._apply_style()

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.MouseButtonPress:
            self.selected.emit(self.index)
        return False

    def set_selected(self, selected):
        selected = bool(selected)
        if selected == self._selected:
            return
        self._selected = selected
        self._apply_style()

    def set_multi_mode(self, enabled):
        self._multi_mode = bool(enabled)
        self.header.hide()
        self._apply_style()

    def set_status_text(self, text):
        self.status.setText(str(text or "未连接"))

    def set_compact_scale(self, scale):
        font = QFont(self.header.font())
        font.setPointSizeF(max(6.5, 9.0 * float(scale)))
        self.header.setFont(font)
        pixel_size = 11 if scale >= 0.86 else 10
        self.title.setStyleSheet(
            "color:#4B5563;font-size:{}px;font-weight:600;".format(
                pixel_size))
        self.status.setStyleSheet(
            "color:#6B7280;font-size:{}px;".format(pixel_size))

    def _apply_style(self):
        color = (
            "#0078D4"
            if self._multi_mode and self._selected
            else "#D8DEE8"
        )
        self.setStyleSheet(
            "QFrame#streamWindowFrame{{background:#FFFFFF;"
            "border:2px solid {color};border-radius:4px;}}".format(
                color=color))


class StreamModeWorkspace(QWidget):
    """Single/dual/quad workspace for one serial or TCP mode."""

    active_changed = Signal(int)
    preset_toggled = Signal(int, bool)
    page_created = Signal(int, object)
    # Emitted when waveform view automatically switches the workspace to a
    # single-window focus (or restores the previous multi-window layout).
    layout_changed = Signal(str, int)

    LAYOUT_COUNTS = {
        "single": 1,
        "dual": 2,
        "quad": 4,
    }

    def __init__(self, mode, log_dir, log_prefix, parent=None):
        super().__init__(parent)
        self.mode = str(mode)
        self._log_dir = str(log_dir)
        self._log_prefix = str(log_prefix)
        self._layout_mode = "single"
        self._active_index = 0
        self._pages = {}
        self._frames = {}
        self._root = QVBoxLayout(self)
        self._root.setContentsMargins(2, 2, 2, 2)
        self._root.setSpacing(2)
        self.view_bar_host = QWidget()
        self._view_bar_layout = QVBoxLayout(self.view_bar_host)
        self._view_bar_layout.setContentsMargins(0, 0, 0, 0)
        self._view_bar_layout.setSpacing(0)
        self.toolbar_host = QWidget()
        self._toolbar_layout = QVBoxLayout(self.toolbar_host)
        self._toolbar_layout.setContentsMargins(0, 0, 0, 0)
        self._toolbar_layout.setSpacing(0)
        self.grid_host = QWidget()
        self._grid = QGridLayout(self.grid_host)
        self._grid.setContentsMargins(2, 2, 2, 2)
        self._grid.setHorizontalSpacing(6)
        self._grid.setVerticalSpacing(6)
        self.send_host = QWidget()
        self._send_layout = QVBoxLayout(self.send_host)
        self._send_layout.setContentsMargins(0, 0, 0, 0)
        self._send_layout.setSpacing(0)
        self.send_toggle_host = QWidget()
        self.send_toggle_host.setObjectName("streamSendToggle")
        self._send_toggle_layout = QHBoxLayout(self.send_toggle_host)
        self._send_toggle_layout.setContentsMargins(6, 1, 4, 1)
        self._send_toggle_layout.setSpacing(4)
        self._send_toggle_layout.addStretch(1)
        self.btn_send_toggle = QPushButton("发送栏 ▸")
        self.btn_send_toggle.setFixedHeight(22)
        self.btn_send_toggle.setStyleSheet(
            "QPushButton{padding:1px 10px;border-radius:4px;"
            "min-height:18px;max-height:22px;"
            "background:#FFFFFF;color:#5F6B7A;"
            "border:1px solid #D8E0E8;}"
            "QPushButton:hover{background:#F1F6FB;color:#0078D4;}"
        )
        self.btn_send_toggle.clicked.connect(self._toggle_send_bar)
        self._send_toggle_layout.addWidget(self.btn_send_toggle)
        self._shared_stats_label = None
        self.send_toggle_host.setStyleSheet(
            "QWidget#streamSendToggle{background:#FFFFFF;"
            "border-top:1px solid #E9EEF3;}")
        self.send_toggle_host.hide()
        self._root.addWidget(self.view_bar_host)
        self._root.addWidget(self.toolbar_host)
        self._root.addWidget(self.grid_host, 1)
        self._root.addWidget(self.send_toggle_host)
        self._root.addWidget(self.send_host)
        self._shared_view_bar = None
        self._shared_toolbar = None
        self._shared_send_bar = None
        self._toolbar_height = 0
        self._waveform_restore_layout = None
        self.ensure_window(0)
        self.set_layout("single", emit=False)

    @property
    def layout_mode(self):
        return self._layout_mode

    @property
    def active_index(self):
        return self._active_index

    @property
    def active_page(self):
        return self.page(self._active_index)

    def visible_indices(self):
        if self._layout_mode == "single":
            return [self._active_index]
        return list(range(self.LAYOUT_COUNTS[self._layout_mode]))

    def reset_waveform_focus(self):
        """Drop any remembered pre-waveform layout (e.g. loading a project)."""
        self._waveform_restore_layout = None

    def ensure_window(self, index):
        index = int(index)
        if index not in range(4):
            raise ValueError("stream window index must be 0..3")
        if index in self._pages:
            return self._pages[index]
        page = StreamPage()
        page.log_panel.set_log_directory(
            self._log_dir,
            "{}_window{}".format(self._log_prefix, index + 1),
        )
        page.preset_toggled.connect(
            lambda checked, idx=index:
            self.preset_toggled.emit(idx, checked))
        page.view_mode_changed.connect(
            lambda _mode, idx=index:
            self._on_page_view_mode_changed(idx))
        page.waveform_config_changed.connect(
            lambda idx=index:
            self._on_page_waveform_config_changed(idx))
        frame = StreamWindowFrame(index, page, self)
        frame.selected.connect(self.set_active)
        self._pages[index] = page
        self._frames[index] = frame
        self._grid.addWidget(frame)
        self.page_created.emit(index, page)
        return page

    def page(self, index=None):
        index = self._active_index if index is None else int(index)
        return self.ensure_window(index)

    def frame(self, index):
        self.ensure_window(index)
        return self._frames[int(index)]

    def set_layout(self, layout_mode, active=None, emit=False):
        layout_mode = str(layout_mode or "single").lower()
        if layout_mode not in self.LAYOUT_COUNTS:
            layout_mode = "single"
        count = self.LAYOUT_COUNTS[layout_mode]
        if layout_mode == "single":
            active = (
                self._active_index if active is None else int(active))
            active = max(0, min(3, active))
            self.ensure_window(active)
        else:
            # Waveform is a single-window monitor. Any explicit multi-window
            # layout keeps panes in log mode.
            self._waveform_restore_layout = None
            for index in range(count):
                self.ensure_window(index)
            for page in list(self._pages.values()):
                if page.view_mode() == VIEW_MODE_WAVEFORM:
                    page.set_view_mode(VIEW_MODE_LOG, emit=True)
            active = (
                self._active_index if active is None else int(active))
            active = max(0, min(count - 1, active))
        for frame in self._frames.values():
            self._grid.removeWidget(frame)
            frame.hide()
        positions = {
            "single": ((0, 0),),
            "dual": ((0, 0), (0, 1)),
            "quad": ((0, 0), (0, 1), (1, 0), (1, 1)),
        }[layout_mode]
        if layout_mode == "single":
            frame = self._frames[active]
            frame.set_multi_mode(False)
            self._grid.addWidget(frame, 0, 0)
            frame.show()
        else:
            for index, (row, column) in enumerate(positions):
                frame = self._frames[index]
                frame.set_multi_mode(True)
                self._grid.addWidget(frame, row, column)
                frame.show()
        for row in range(2):
            self._grid.setRowStretch(
                row,
                1 if row < (2 if layout_mode == "quad" else 1) else 0)
        for column in range(2):
            self._grid.setColumnStretch(
                column,
                1 if column < (2 if layout_mode != "single" else 1) else 0)
        scale = {"single": 1.0, "dual": 0.9, "quad": 0.82}[layout_mode]
        for frame in self._frames.values():
            frame.set_compact_scale(scale)
            frame.page.set_compact_scale(scale)
        self._layout_mode = layout_mode
        changed = active != self._active_index
        self._active_index = active
        self._update_selection()
        self._bind_view_bars()
        self._bind_shared_controls(active)
        if emit and changed:
            self.active_changed.emit(active)

    def set_active(self, index, emit=True):
        index = int(index)
        if index not in self.visible_indices():
            return
        changed = index != self._active_index
        self._active_index = index
        self._update_selection()
        if changed:
            self._bind_view_bars()
        self._bind_shared_controls(index)
        if emit:
            self.active_changed.emit(index)
        return changed

    def _bind_view_bars(self):
        if self._shared_view_bar is not None:
            self._view_bar_layout.removeWidget(self._shared_view_bar)
            self._shared_view_bar.hide()
            self._shared_view_bar = None
        self.view_bar_host.show()
        page = self.page(self._active_index)
        self._shared_view_bar = page._view_bar
        self._view_bar_layout.addWidget(self._shared_view_bar)
        self._shared_view_bar.show()

    def _bind_shared_controls(self, index):
        page = self.page(index)
        if self._shared_toolbar is not None:
            self._toolbar_layout.removeWidget(self._shared_toolbar)
            self._shared_toolbar.hide()
        if self._shared_send_bar is not None:
            self._send_layout.removeWidget(self._shared_send_bar)
            self._shared_send_bar.hide()
        self._shared_toolbar = page.toolbar
        self._shared_send_bar = page.send_bar
        self._toolbar_layout.addWidget(self._shared_toolbar)
        self._send_layout.addWidget(self._shared_send_bar)
        self._bind_stats_label(page)
        self._update_shared_toolbar_visibility()
        self._update_send_controls_visibility()

    def _bind_stats_label(self, page):
        label = (
            page.waveform_stats_label()
            if page.view_mode() == VIEW_MODE_WAVEFORM
            else None
        )
        if label is self._shared_stats_label:
            if label is not None:
                label.show()
            return
        if self._shared_stats_label is not None:
            old = self._shared_stats_label
            self._send_toggle_layout.removeWidget(old)
            old.hide()
            old.setParent(None)
        self._shared_stats_label = label
        if label is not None:
            self._send_toggle_layout.insertWidget(0, label, 1)
            label.show()

    def _focus_waveform_single(self, index):
        previous_layout = self._layout_mode
        if previous_layout == "single":
            return
        index = int(index)
        self.set_layout("single", active=index, emit=False)
        self._waveform_restore_layout = (previous_layout, index)
        self.layout_changed.emit("single", index)

    def _restore_layout_after_waveform(self, index):
        restore = self._waveform_restore_layout
        if restore is None:
            return False
        layout, active = restore
        self._waveform_restore_layout = None
        if layout not in ("dual", "quad"):
            return False
        self.set_layout(layout, active=active, emit=False)
        self.layout_changed.emit(layout, int(active))
        return True

    def _on_page_view_mode_changed(self, index):
        index = int(index)
        page = self.page(index)
        if page.view_mode() == VIEW_MODE_WAVEFORM:
            if self._layout_mode != "single":
                self._focus_waveform_single(index)
                return
            if index != self._active_index:
                return
            self._bind_stats_label(page)
            self._update_shared_toolbar_visibility()
            self._update_send_controls_visibility()
            return
        if (
            self._layout_mode == "single"
            and index == self._active_index
            and self._waveform_restore_layout is not None
        ):
            if self._restore_layout_after_waveform(index):
                return
        if index != self._active_index:
            return
        self._bind_stats_label(page)
        self._update_shared_toolbar_visibility()
        self._update_send_controls_visibility()

    def _on_page_waveform_config_changed(self, index):
        if int(index) != self._active_index:
            return
        if self.page(index).view_mode() == VIEW_MODE_WAVEFORM:
            self._update_send_controls_visibility()

    def _toggle_send_bar(self):
        page = self.page(self._active_index)
        if page.view_mode() != VIEW_MODE_WAVEFORM:
            return
        page.set_waveform_send_expanded(
            not page.waveform_send_expanded())
        self._update_send_controls_visibility()

    def _update_send_controls_visibility(self):
        if self._shared_send_bar is None:
            return
        page = self.page(self._active_index)
        if page.view_mode() == VIEW_MODE_WAVEFORM:
            expanded = page.waveform_send_expanded()
            self.send_toggle_host.show()
            self.btn_send_toggle.setText(
                "收起发送栏 ▾" if expanded else "发送栏 ▸")
            if expanded:
                self._shared_send_bar.show()
            else:
                self._shared_send_bar.hide()
            return
        self.send_toggle_host.hide()
        self._shared_send_bar.show()

    def _update_shared_toolbar_visibility(self):
        if self._shared_toolbar is None:
            return
        page = self.page(self._active_index)
        if page.view_mode() == VIEW_MODE_WAVEFORM:
            self._shared_toolbar.hide()
            if self._layout_mode != "single":
                height = self._toolbar_height
                if height <= 0:
                    height = self._shared_toolbar.minimumHeight()
                if height <= 0:
                    height = max(
                        30, self._shared_toolbar.sizeHint().height())
                self._toolbar_height = height
                self.toolbar_host.setFixedHeight(height)
            else:
                self.toolbar_host.setMinimumHeight(0)
                self.toolbar_host.setMaximumHeight(16777215)
            return
        self.toolbar_host.setMinimumHeight(0)
        self.toolbar_host.setMaximumHeight(16777215)
        self._shared_toolbar.show()
        page.log_panel._fit_toolbar_width()
        if self._layout_mode != "single":
            height = self.toolbar_host.height()
            if height <= 24:
                height = self._shared_toolbar.minimumHeight()
            if height <= 24:
                height = self._shared_toolbar.sizeHint().height()
            if height > 24:
                self._toolbar_height = height

    def set_status(self, index, text):
        self.frame(index).set_status_text(text)

    def _update_selection(self):
        for index, frame in self._frames.items():
            frame.set_selected(index == self._active_index)

    def cleanup(self):
        if self._shared_stats_label is not None:
            self._send_toggle_layout.removeWidget(self._shared_stats_label)
            self._shared_stats_label.hide()
            self._shared_stats_label.setParent(None)
            self._shared_stats_label = None
        for page in self._pages.values():
            page.send_bar.stop_repeat()
            page.log_panel.cleanup()
            page.cleanup_waveform()
            page.toolbar.hide()
            page.toolbar.deleteLater()
            page._view_bar.hide()
            page._view_bar.deleteLater()
            page.send_bar.hide()
            page.send_bar.deleteLater()
        self.send_toggle_host.hide()

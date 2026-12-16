# -*- coding: utf-8 -*-
"""FinalShell-style remote operations page."""

import os
import uuid

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QIcon, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTabBar,
    QTabWidget,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from anhutoolbox.app import settings as app_settings
from ..ui.dialogs import ask_yes_no, get_text
from ..ui.styles import _find_assets_dir
from .command_panel import CommandLibraryPanel
from .host_dialog import RemoteHostDialog
from .monitor_panel import LinuxMonitorPanel
from .rdp import RemoteDesktopLauncher, RemoteDesktopLaunchError
from .sftp_panel import RemoteFileBrowser
from .ssh import SSHSessionWorker
from .store import (
    HostKeyChangedError,
    RemoteHostStore,
    RemoteStoreError,
    default_remote_store_path,
)
from .terminal import TerminalWidget
from .transfer_history import TransferHistoryPanel
from .worker_utils import (
    delete_worker_later,
    request_worker_stop,
    stop_worker,
    worker_is_running,
)


_HOST_ID_ROLE = Qt.ItemDataRole.UserRole
_ITEM_KIND_ROLE = Qt.ItemDataRole.UserRole + 1
_HOST_SEARCH_ROLE = Qt.ItemDataRole.UserRole + 2
_GROUP_NAME_ROLE = Qt.ItemDataRole.UserRole + 3


def _live_qobject(value):
    """Return False for a Python wrapper whose C++ object was deleted."""
    if value is None:
        return False
    try:
        value.objectName()
    except (AttributeError, RuntimeError):
        return False
    return True


class RemoteSessionTabBar(QTabBar):
    """Centered session labels with the HTTP page's hover close button."""

    layout_changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setElideMode(Qt.TextElideMode.ElideRight)
        self.currentChanged.connect(self._sync_label_styles)

    def showEvent(self, event):
        super().showEvent(event)
        self.layout_changed.emit()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.layout_changed.emit()

    def tabInserted(self, index):
        super().tabInserted(index)
        controls = QWidget(self)
        controls.setFixedSize(170, 20)
        label = QLabel("", controls)
        label.setObjectName("remoteSessionTabLabel")
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setGeometry(0, 0, 170, 20)

        close_button = QToolButton(controls)
        close_button.setObjectName("remoteTabClose")
        close_button.setFixedSize(15, 15)
        close_button.move(148, 2)
        icon = QIcon(os.path.join(_find_assets_dir(), "http_close.svg"))
        if icon.isNull():
            close_button.setText("×")
        else:
            close_button.setIcon(icon)
            close_button.setIconSize(QSize(10, 10))
        close_button.setCursor(Qt.CursorShape.PointingHandCursor)
        close_button.setToolTip("关闭")
        close_button.clicked.connect(
            lambda _checked=False, button=close_button:
            self._close_button_clicked(button))
        close_button.hide()
        controls._label = label
        controls._close_button = close_button
        self.setTabButton(index, QTabBar.ButtonPosition.LeftSide, controls)
        self._sync_label_styles()

    def tabLayoutChange(self):
        super().tabLayoutChange()
        self.layout_changed.emit()

    def tabSizeHint(self, _index):
        return QSize(170, 32)

    def set_tab_name(self, index, name):
        label = self._label_for(index)
        if label is not None:
            label.setText(str(name))
            label.setToolTip(str(name))
        self._sync_label_styles()

    def tab_name(self, index):
        label = self._label_for(index)
        return label.text() if label is not None else ""

    def _label_for(self, index):
        controls = self.tabButton(
            index, QTabBar.ButtonPosition.LeftSide)
        return getattr(controls, "_label", None)

    def _close_button_clicked(self, button):
        for index in range(self.count()):
            controls = self.tabButton(
                index, QTabBar.ButtonPosition.LeftSide)
            if getattr(controls, "_close_button", None) is button:
                self.tabCloseRequested.emit(index)
                return

    def _show_close_for(self, index):
        for current in range(self.count()):
            controls = self.tabButton(
                current, QTabBar.ButtonPosition.LeftSide)
            button = getattr(controls, "_close_button", None)
            if button is not None:
                button.setVisible(current == index)
            label = getattr(controls, "_label", None)
            if label is not None:
                label.setProperty("hover", current == index)
                label.style().unpolish(label)
                label.style().polish(label)

    def _sync_label_styles(self):
        for index in range(self.count()):
            label = self._label_for(index)
            if label is None:
                continue
            label.setProperty("selected", index == self.currentIndex())
            label.style().unpolish(label)
            label.style().polish(label)

    def mouseMoveEvent(self, event):
        super().mouseMoveEvent(event)
        self._show_close_for(self.tabAt(event.position().toPoint()))

    def leaveEvent(self, event):
        self._show_close_for(-1)
        super().leaveEvent(event)


class RemoteHostInspector(QFrame):
    """Compact live session summary for the application sidebar."""

    monitor_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("remoteHostInspector")
        self._host_id = ""
        self._snapshot = None

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(6)

        header = QHBoxLayout()
        header.setSpacing(7)
        caption = QLabel("当前会话")
        caption.setObjectName("remoteInspectorCaption")
        caption.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.status_label = QLabel("")
        self.status_label.setObjectName("remoteInspectorStatus")
        self.status_label.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        header.addWidget(caption)
        header.addStretch()
        header.addWidget(self.status_label)
        root.addLayout(header)

        self.host_label = QLabel("未连接")
        self.host_label.setObjectName("remoteInspectorHost")
        self.host_label.setWordWrap(True)
        self.host_label.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.address_label = QLabel("")
        self.address_label.setObjectName("remoteInspectorAddress")
        self.address_label.setWordWrap(True)
        self.address_label.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.address_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        root.addWidget(self.host_label)
        root.addWidget(self.address_label)

        metrics = QGridLayout()
        metrics.setContentsMargins(0, 2, 0, 0)
        metrics.setHorizontalSpacing(8)
        metrics.setVerticalSpacing(5)
        self.cpu_bar, self.cpu_value = self._add_metric(
            metrics, 0, "CPU")
        self.memory_bar, self.memory_value = self._add_metric(
            metrics, 1, "内存")
        self.swap_bar, self.swap_value = self._add_metric(
            metrics, 2, "交换")
        root.addLayout(metrics)

        details = QGridLayout()
        details.setContentsMargins(0, 2, 0, 0)
        details.setHorizontalSpacing(8)
        details.setVerticalSpacing(5)
        self.uptime_value = self._detail(details, 0, "运行")
        self.load_value = self._detail(details, 1, "负载")
        self.tasks_value = self._detail(details, 2, "任务")
        root.addLayout(details)

        self.network_label = QLabel("网络：等待监控数据")
        self.network_label.setObjectName("remoteInspectorNetwork")
        self.network_label.setWordWrap(True)
        root.addWidget(self.network_label)

        footer = QHBoxLayout()
        footer.setSpacing(7)
        self.disk_label = QLabel("磁盘：等待监控数据")
        self.disk_label.setObjectName("remoteInspectorDisk")
        self.disk_label.setWordWrap(True)
        self.details_button = QPushButton("监控详情")
        self.details_button.setObjectName("remoteInspectorButton")
        self.details_button.setFixedHeight(28)
        self.details_button.clicked.connect(self.monitor_requested)
        footer.addWidget(self.disk_label, 1)
        footer.addWidget(self.details_button, 0)
        root.addLayout(footer)
        root.addStretch(1)
        self.hide()

    @staticmethod
    def _add_metric(layout, row, label):
        caption = QLabel(label)
        caption.setObjectName("remoteInspectorMetricLabel")
        value = QLabel("—")
        value.setObjectName("remoteInspectorMetricValue")
        value.setWordWrap(True)
        value.setMinimumWidth(68)
        value.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        value.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        progress = QProgressBar()
        progress.setObjectName("remoteInspectorProgress")
        progress.setRange(0, 100)
        progress.setValue(0)
        progress.setTextVisible(False)
        progress.setFixedHeight(6)
        progress.setMinimumWidth(34)
        progress.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        layout.addWidget(caption, row, 0)
        layout.addWidget(progress, row, 1)
        layout.addWidget(value, row, 2)
        layout.setColumnStretch(1, 1)
        layout.setColumnStretch(2, 1)
        layout.setColumnMinimumWidth(2, 68)
        return progress, value

    @staticmethod
    def _detail(layout, row, label):
        caption = QLabel(label)
        caption.setObjectName("remoteInspectorDetailLabel")
        value = QLabel("—")
        value.setObjectName("remoteInspectorDetailValue")
        value.setWordWrap(True)
        layout.addWidget(caption, row, 0)
        layout.addWidget(value, row, 1)
        layout.setColumnStretch(1, 1)
        return value

    def set_session(self, host, state_text, state_tone):
        host_changed = str(host.id) != self._host_id
        self._host_id = str(host.id)
        if host_changed:
            self.clear_metrics()
        self.host_label.setText(host.name)
        self.address_label.setText(
            "{}@{}:{}".format(
                host.username, host.hostname, host.port))
        self.status_label.setText(str(state_text or "正在连接"))
        self.status_label.setProperty(
            "tone", str(state_tone or "busy"))
        self.status_label.style().unpolish(self.status_label)
        self.status_label.style().polish(self.status_label)
        self.show()

    def clear_metrics(self):
        self._snapshot = None
        for bar, value in (
            (self.cpu_bar, self.cpu_value),
            (self.memory_bar, self.memory_value),
            (self.swap_bar, self.swap_value),
        ):
            bar.setValue(0)
            self._set_metric_text(value, "—")
        for label in (
            self.uptime_value,
            self.load_value,
            self.tasks_value,
        ):
            label.setText("—")
        self.network_label.setText("网络：等待监控数据")
        self.disk_label.setText("磁盘：等待监控数据")

    def update_snapshot(self, snapshot):
        self._snapshot = snapshot
        cpu = snapshot.cpu_percent
        cpu_percent = 0 if cpu is None else max(0, min(100, cpu))
        memory_percent = _percent(
            snapshot.memory_used, snapshot.memory_total)
        swap_percent = _percent(
            snapshot.swap_used, snapshot.swap_total)
        self.cpu_bar.setValue(round(cpu_percent))
        self.memory_bar.setValue(round(memory_percent))
        self.swap_bar.setValue(round(swap_percent))
        self._set_metric_text(
            self.cpu_value,
            "—" if cpu is None else "{:.1f}%".format(cpu))
        self._set_metric_text(
            self.memory_value,
            _format_remote_byte_pair(
                snapshot.memory_used, snapshot.memory_total))
        self._set_metric_text(
            self.swap_value,
            _format_remote_byte_pair(
                snapshot.swap_used, snapshot.swap_total))
        self.uptime_value.setText(
            _format_remote_duration(snapshot.uptime_seconds))
        self.load_value.setText(
            "{:.2f}  {:.2f}  {:.2f}".format(
                snapshot.load_1,
                snapshot.load_5,
                snapshot.load_15,
            ))
        self.tasks_value.setText(
            "{} 运行 / {} 总计".format(
                snapshot.running_tasks,
                snapshot.total_tasks,
            ))
        if snapshot.networks:
            item = snapshot.networks[0]
            self.network_label.setText(
                "{}  ↓ {}/s  ↑ {}/s".format(
                    item["interface"],
                    _format_remote_bytes(
                        item["download_bytes_per_second"]),
                    _format_remote_bytes(
                        item["upload_bytes_per_second"]),
                ))
        else:
            self.network_label.setText("网络：暂无可用接口")
        if snapshot.disks:
            disk = snapshot.disks[0]
            self.disk_label.setText(
                "{}  {:.0f}%".format(
                    disk.mount_point, disk.percent))
        else:
            self.disk_label.setText("磁盘：暂无挂载数据")

    @staticmethod
    def _set_metric_text(label, text):
        label.setText(text)
        label.ensurePolished()
        required = label.fontMetrics().horizontalAdvance(text) + 4
        label.setMinimumWidth(min(140, max(68, required)))


def _percent(used, total):
    try:
        total_value = float(total or 0)
        if total_value <= 0:
            return 0.0
        return max(0.0, min(100.0, float(used or 0) * 100.0 / total_value))
    except (TypeError, ValueError):
        return 0.0


def _format_remote_bytes(value):
    amount = max(0.0, float(value or 0))
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if amount < 1024 or unit == "TiB":
            break
        amount /= 1024.0
    if unit == "B":
        return "{:.0f} B".format(amount)
    return "{:.1f} {}".format(amount, unit)


def _format_remote_byte_pair(used, total):
    total_value = max(0.0, float(total or 0))
    used_value = max(0.0, float(used or 0))
    factor = 1.0
    unit = "B"
    for candidate in ("B", "KiB", "MiB", "GiB", "TiB"):
        unit = candidate
        if total_value < factor * 1024 or candidate == "TiB":
            break
        factor *= 1024.0
    if unit == "B":
        return "{:.0f} / {:.0f} B".format(used_value, total_value)
    return "{:.1f} / {:.1f} {}".format(
        used_value / factor, total_value / factor, unit)


def _format_remote_duration(seconds):
    total = max(0, int(seconds))
    days, remainder = divmod(total, 86400)
    hours, remainder = divmod(remainder, 3600)
    minutes, _seconds = divmod(remainder, 60)
    if days:
        return "{} 天 {} 小时".format(days, hours)
    if hours:
        return "{} 小时 {} 分钟".format(hours, minutes)
    return "{} 分钟".format(minutes)


class HostKeyTrustDialog(QDialog):
    """Explicit trust prompt for a first-seen SSH host key."""

    def __init__(self, candidate, parent=None):
        super().__init__(parent)
        self.candidate = candidate
        self.setWindowTitle("验证 SSH 主机密钥")
        self.setModal(True)
        self.setMinimumWidth(560)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 20)
        layout.setSpacing(14)

        title = QLabel("这是第一次连接该服务器")
        title.setObjectName("hostKeyTitle")
        message = QLabel(
            "请通过服务器管理控制台核对下面的 SHA-256 指纹。"
            "主机密钥用于证明你连接的是目标服务器；指纹不一致时不要信任。")
        message.setWordWrap(True)
        message.setObjectName("hostKeyMessage")
        layout.addWidget(title)
        layout.addWidget(message)

        form = QFormLayout()
        form.setHorizontalSpacing(18)
        form.setVerticalSpacing(10)
        form.addRow("服务器", QLabel(
            "{}:{}".format(candidate.hostname, candidate.port)))
        form.addRow("算法", QLabel(candidate.algorithm))
        fingerprint = QLineEdit(candidate.fingerprint)
        fingerprint.setReadOnly(True)
        fingerprint.setObjectName("hostKeyFingerprint")
        form.addRow("SHA-256", fingerprint)
        layout.addLayout(form)

        public_key = QLineEdit(candidate.public_key)
        public_key.setReadOnly(True)
        public_key.setToolTip(candidate.public_key)
        public_key.setObjectName("hostKeyPublic")
        layout.addWidget(public_key)

        copy_row = QHBoxLayout()
        copy_fingerprint = QPushButton("复制指纹")
        copy_fingerprint.clicked.connect(
            lambda: QApplication.clipboard().setText(candidate.fingerprint))
        copy_key = QPushButton("复制公钥")
        copy_key.clicked.connect(
            lambda: QApplication.clipboard().setText(candidate.public_key))
        copy_row.addWidget(copy_fingerprint)
        copy_row.addWidget(copy_key)
        copy_row.addStretch()
        layout.addLayout(copy_row)

        warning = QLabel(
            "信任后会固定此密钥。以后如果服务器返回不同密钥，"
            "连接将被拒绝，必须人工检查后才能重新信任。")
        warning.setWordWrap(True)
        warning.setObjectName("hostKeyWarning")
        layout.addWidget(warning)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Cancel)
        trust_button = buttons.addButton(
            "信任并连接", QDialogButtonBox.ButtonRole.AcceptRole)
        trust_button.setObjectName("hostKeyTrustButton")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.setStyleSheet("""
            QDialog { background: #FFFFFF; color: #20242B; }
            QLabel#hostKeyTitle {
                font-size: 18px; font-weight: 600;
            }
            QLabel#hostKeyMessage { color: #5F6875; }
            QLabel#hostKeyWarning {
                color: #8A5411; background: #FFF7E8;
                border: 1px solid #F1D49B; border-radius: 8px;
                padding: 9px 11px;
            }
            QLineEdit {
                min-height: 32px; padding: 0 9px;
                border: 1px solid #D9DEE5; border-radius: 7px;
                background: #F8F9FA; selection-background-color: #B9D7F5;
            }
            QPushButton {
                min-height: 32px; padding: 0 13px;
                border: 1px solid #D7DCE3; border-radius: 7px;
                background: #FFFFFF;
            }
            QPushButton#hostKeyTrustButton {
                color: white; border: 0; background: #3478C5;
                font-weight: 600;
            }
        """)


class RemoteSessionView(QWidget):
    """Terminal area for one saved host."""

    reconnect_requested = Signal()
    auxiliary_host_key_required = Signal(object, str)
    transfer_event = Signal(object)

    def __init__(
        self,
        host,
        parent=None,
        *,
        store,
        sftp_worker_factory=None,
        monitor_worker_factory=None,
    ):
        super().__init__(parent)
        self.host = host
        self._store = store
        self._sftp_worker_factory = sftp_worker_factory
        self._monitor_worker_factory = monitor_worker_factory
        self.session_token = uuid.uuid4().hex
        self.worker = None
        self.connected = False
        self._state = "正在连接"
        self._last_snapshot = None
        self._monitor_dialog = None
        self._build_ui()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self._session_header = QFrame(self)
        self._session_header.setObjectName("remoteSessionHeader")
        header_layout = QHBoxLayout(self._session_header)
        header_layout.setContentsMargins(14, 8, 12, 8)
        header_layout.setSpacing(8)
        self.status_dot = QLabel("●")
        self.status_dot.setObjectName("remoteStatusDot")
        self.status_label = QLabel("正在连接")
        self.status_label.setObjectName("remoteStatusLabel")
        address = QLabel("{}@{}".format(
            self.host.username, self.host.hostname))
        address.setObjectName("remoteSessionAddress")
        header_layout.addWidget(self.status_dot)
        header_layout.addWidget(self.status_label)
        header_layout.addSpacing(8)
        header_layout.addWidget(address)
        header_layout.addStretch()
        self._session_header.hide()

        self._terminal_page = QWidget()
        terminal_layout = QVBoxLayout(self._terminal_page)
        terminal_layout.setContentsMargins(0, 0, 0, 0)
        terminal_layout.setSpacing(0)
        self.terminal = TerminalWidget()
        self.terminal.data_input.connect(self._write_remote)
        self.terminal.size_changed.connect(self._resize_remote)
        terminal_layout.addWidget(self.terminal, 1)
        self.reconnect_button = QPushButton(
            "重新连接", self._terminal_page)
        self.reconnect_button.setObjectName("remoteReconnectButton")
        self.reconnect_button.clicked.connect(self.reconnect_requested)
        self.reconnect_button.hide()

        self.content_splitter = QSplitter(Qt.Orientation.Vertical)
        self.content_splitter.setObjectName("remoteHostContentSplitter")
        self.content_splitter.setChildrenCollapsible(False)
        self.content_splitter.setHandleWidth(5)
        self.content_splitter.addWidget(self._terminal_page)

        self.content_tabs = QTabWidget()
        self.content_tabs.setObjectName("remoteHostContentTabs")
        self.content_tabs.setDocumentMode(False)
        self.content_tabs.setMinimumHeight(210)
        self.content_tabs.tabBar().setExpanding(False)
        self.content_splitter.addWidget(self.content_tabs)
        self.content_splitter.setStretchFactor(0, 7)
        self.content_splitter.setStretchFactor(1, 3)
        self.content_splitter.setSizes([460, 340])
        root.addWidget(self.content_splitter, 1)

        self.file_browser = RemoteFileBrowser(
            self._store,
            self.host.id,
            self,
            worker_factory=self._sftp_worker_factory,
        )
        self.file_browser.host_key_required.connect(
            lambda candidate: self.auxiliary_host_key_required.emit(
                candidate, "sftp"))
        self.file_browser.transfer_event.connect(
            self._relay_transfer_event)
        self.content_tabs.addTab(self.file_browser, "文件")

        self.command_panel = CommandLibraryPanel()
        self.command_panel.set_session_name(self.host.name)
        self.command_panel.command_requested.connect(self.send_command)
        self.content_tabs.addTab(self.command_panel, "命令")

        self.monitor_panel = LinuxMonitorPanel(
            self._store,
            self.host.id,
            self,
            worker_factory=self._monitor_worker_factory,
        )
        # The monitor is started in the background for the sidebar summary,
        # but its full panel belongs to a dialog and must not float over the
        # terminal before that dialog is opened.
        self.monitor_panel.hide()
        self.monitor_panel.host_key_required.connect(
            lambda candidate: self.auxiliary_host_key_required.emit(
                candidate, "monitor"))
        self.monitor_panel.snapshot_received.connect(
            self._remember_snapshot)
        self.content_tabs.currentChanged.connect(
            self._content_tab_changed)
        self._set_state("正在连接", "connecting")

    def _content_tab_changed(self, _index):
        current = self.content_tabs.currentWidget()
        if current is self.file_browser:
            self.file_browser.ensure_connected()

    def _position_reconnect_overlay(self):
        self.reconnect_button.adjustSize()
        self.reconnect_button.move(
            max(
                12,
                self._terminal_page.width()
                - self.reconnect_button.width()
                - 14,
            ),
            12,
        )
        self.reconnect_button.raise_()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "reconnect_button"):
            self._position_reconnect_overlay()

    def _remember_snapshot(self, snapshot):
        self._last_snapshot = snapshot

    def _relay_transfer_event(self, event):
        if not isinstance(event, dict):
            return
        payload = dict(event)
        payload["session_token"] = self.session_token
        payload["host_id"] = str(self.host.id)
        payload["host_name"] = self.host.name
        payload["transfer_id"] = "{}:{}".format(
            self.session_token,
            payload.get("request_id") or "",
        )
        self.transfer_event.emit(payload)

    @property
    def monitor_dialog(self):
        return self._monitor_dialog

    def show_monitor_details(self):
        if self._monitor_dialog is None:
            dialog = QDialog(self)
            dialog.setObjectName("remoteMonitorDialog")
            dialog.setWindowTitle("{} - 监控详情".format(self.host.name))
            dialog.resize(960, 610)
            dialog.setStyleSheet(
                "QDialog#remoteMonitorDialog { background: #FFFFFF; }")
            layout = QVBoxLayout(dialog)
            layout.setContentsMargins(0, 0, 0, 0)
            self.monitor_panel.setParent(dialog)
            layout.addWidget(self.monitor_panel)
            self.monitor_panel.show()
            self._monitor_dialog = dialog
        self.monitor_panel.ensure_started()
        self._monitor_dialog.show()
        self._monitor_dialog.raise_()
        self._monitor_dialog.activateWindow()

    def restart_auxiliary(self, service):
        if service == "sftp":
            self.file_browser.restart_after_host_key_trusted()
        elif service == "monitor":
            self.monitor_panel.restart_after_host_key_trusted()

    def _write_remote(self, data):
        worker = self.worker
        if worker is not None and self.connected:
            worker.write(data)

    def send_command(self, command):
        if not command or not self.connected:
            return
        self._write_remote(command)
        QTimer.singleShot(0, self.terminal.setFocus)

    def _resize_remote(self, columns, rows):
        worker = self.worker
        if worker is not None and self.connected:
            worker.resize(columns, rows)

    def begin_connecting(self):
        self.connected = False
        self.terminal.set_connected(False)
        self.command_panel.set_connected(False)
        self.content_tabs.hide()
        self.reconnect_button.hide()
        self._set_state("正在连接", "connecting")

    def set_state(self, text):
        tone = "busy"
        if "已连接" in text:
            tone = "ok"
        elif "失败" in text or "变化" in text:
            tone = "error"
        elif "断开" in text or "结束" in text:
            tone = "offline"
        self._set_state(text, tone)

    def _set_state(self, text, tone):
        self._state = tone
        self.status_label.setText(text)
        self.status_dot.setProperty("tone", tone)
        self.status_dot.style().unpolish(self.status_dot)
        self.status_dot.style().polish(self.status_dot)

    def mark_connected(self, details):
        self.connected = True
        self.terminal.set_connected(True)
        self.command_panel.set_connected(True)
        self.content_tabs.show()
        self.reconnect_button.hide()
        self._set_state("已连接", "ok")
        server = str(details.get("server_version") or "").strip()
        if server:
            self.terminal.setToolTip(server)
        self.file_browser.ensure_connected()
        self.monitor_panel.ensure_started()
        QTimer.singleShot(0, self.terminal.setFocus)

    def mark_disconnected(self, details=None):
        self.connected = False
        self.terminal.set_connected(False)
        self.command_panel.set_connected(False)
        self.content_tabs.hide()
        summary = "已断开"
        if isinstance(details, dict) and details.get("summary"):
            summary = "已断开：{}".format(details["summary"])
        self._set_state(summary, "offline")
        self.reconnect_button.show()
        self._position_reconnect_overlay()
        QTimer.singleShot(0, self._position_reconnect_overlay)

    def mark_error(self, message):
        self.connected = False
        self.terminal.set_connected(False)
        self.command_panel.set_connected(False)
        self.content_tabs.hide()
        self._set_state("连接失败", "error")
        self.reconnect_button.show()
        self._position_reconnect_overlay()
        QTimer.singleShot(0, self._position_reconnect_overlay)
        escaped = str(message).replace("\r", "").replace("\n", "\r\n")
        self.terminal.feed(
            "\r\n\x1b[31m[错误] {}\x1b[0m\r\n".format(escaped)
            .encode("utf-8", "replace"))

    def append_notice(self, text):
        escaped = str(text).replace("\r", "").replace("\n", "\r\n")
        self.terminal.feed(
            "\r\n\x1b[33m{}\x1b[0m\r\n".format(escaped)
            .encode("utf-8", "replace"))

    def cleanup(self):
        if self._monitor_dialog is not None:
            self._monitor_dialog.close()
        files_stopped = self.file_browser.cleanup()
        monitor_stopped = self.monitor_panel.cleanup()
        return files_stopped and monitor_stopped


class RemoteIdleWorkspace(QWidget):
    """Persistent workspace shell shown before the first SSH connection."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("remoteIdleWorkspace")

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.setObjectName("remoteHostContentSplitter")
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(5)

        terminal = QFrame()
        terminal.setObjectName("remoteIdleTerminal")
        terminal_layout = QVBoxLayout(terminal)
        terminal_layout.setContentsMargins(24, 24, 24, 24)
        title = QLabel("选择左侧主机并点击“连接”")
        title.setObjectName("remoteIdleTitle")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        subtitle = QLabel("连接后，终端、远程文件与命令会固定在下半部分")
        subtitle.setObjectName("remoteIdleSubtitle")
        subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        terminal_layout.addStretch()
        terminal_layout.addWidget(title)
        terminal_layout.addWidget(subtitle)
        terminal_layout.addStretch()
        splitter.addWidget(terminal)

        self.content_tabs = QTabWidget()
        self.content_tabs.setObjectName("remoteHostContentTabs")
        self.content_tabs.setDocumentMode(True)
        self.content_tabs.setMinimumHeight(210)
        self.content_tabs.tabBar().setExpanding(False)

        self.file_view = QTreeWidget()
        self.file_view.setObjectName("remoteIdleFileView")
        self.file_view.setColumnCount(6)
        self.file_view.setHeaderLabels(
            ["名称", "大小", "类型", "修改时间", "权限", "用户/用户组"])
        self.file_view.setRootIsDecorated(False)
        self.file_view.setSelectionMode(
            QAbstractItemView.SelectionMode.NoSelection)
        self.file_view.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        placeholder_text = "连接主机后显示远程文件"
        placeholder = QTreeWidgetItem(
            [placeholder_text, "", "", "", "", ""])
        placeholder.setFirstColumnSpanned(True)
        self.file_view.addTopLevelItem(placeholder)
        file_font = self.file_view.font()
        file_font.setPixelSize(11)
        self.file_view.setFont(file_font)
        self.file_view.header().resizeSection(
            0,
            max(
                260,
                self.file_view.fontMetrics().horizontalAdvance(
                    placeholder_text) + 48,
            ),
        )
        self.content_tabs.addTab(self.file_view, "文件")

        self.command_panel = CommandLibraryPanel()
        self.command_panel.set_session_name("未连接")
        self.command_panel.set_connected(False)
        self.content_tabs.addTab(self.command_panel, "命令")
        self.content_tabs.hide()
        splitter.addWidget(self.content_tabs)
        splitter.setStretchFactor(0, 7)
        splitter.setStretchFactor(1, 3)
        splitter.setSizes([460, 340])
        root.addWidget(splitter, 1)

        self.setStyleSheet("""
            QWidget#remoteIdleWorkspace { background: #F5F7FA; }
            QFrame#remoteIdleTerminal {
                background: #F8FAFC;
                border-bottom: 1px solid #D0D0D0;
            }
            QLabel#remoteIdleTitle {
                color: #303740; font-size: 17px; font-weight: 600;
            }
            QLabel#remoteIdleSubtitle {
                color: #687381; font-size: 12px;
            }
            QTreeWidget#remoteIdleFileView {
                border: 1px solid #D8E0E8; border-radius: 4px;
                background: #FFFFFF; color: #596674;
                alternate-background-color: #FAFBFC;
                selection-background-color: #E5F0FB;
            }
            QTreeWidget#remoteIdleFileView::item {
                min-height: 20px;
                padding: 1px 6px;
                border: none; border-bottom: 1px solid #EEF1F4;
            }
            QTreeWidget#remoteIdleFileView QHeaderView::section {
                background: #FAFBFC; color: #596674;
                border: none; border-right: 1px solid #EEF1F4;
                border-bottom: 1px solid #D8E0E8;
                padding: 4px 6px; font-size: 12px; font-weight: 600;
            }
        """)


class RemoteOperationsPage(QWidget):
    """Saved hosts plus multiple independent SSH terminal sessions."""

    def __init__(
        self,
        data_dir,
        parent=None,
        *,
        store=None,
        worker_factory=None,
        sftp_worker_factory=None,
        monitor_worker_factory=None,
        rdp_launcher=None,
        settings_api=None,
    ):
        super().__init__(parent)
        self.setObjectName("remoteOperationsPage")
        self._owns_store = store is None
        self._store = store or RemoteHostStore(
            default_remote_store_path(data_dir))
        self._worker_factory = worker_factory or SSHSessionWorker
        self._sftp_worker_factory = sftp_worker_factory
        self._monitor_worker_factory = monitor_worker_factory
        self._rdp_launcher = rdp_launcher or RemoteDesktopLauncher()
        self._settings = settings_api or app_settings
        self._terminal_background_path = str(
            self._settings.get("remote.terminal_background", "") or "")
        self._sessions = {}
        self._workers = {}
        self._closing_workers = []
        self._detached_sessions = []
        self._host_items = {}
        self._closing = False
        self._cleanup_complete = False
        self._build_ui()
        self._reload_hosts()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setObjectName("remoteSplitter")
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(1)
        root.addWidget(splitter, 1)

        self._transfer_history = TransferHistoryPanel(self)
        self._transfer_history.collapsed.connect(
            self._collapse_transfer_history)
        self._transfer_history.hide()
        self._transfer_history_toggle = QToolButton(self)
        self._transfer_history_toggle.setObjectName(
            "remoteTransferHistoryToggle")
        self._transfer_history_toggle.setText("")
        self._transfer_history_toggle.setIcon(QIcon(os.path.join(
            _find_assets_dir(), "remote_transfer_history.svg")))
        self._transfer_history_toggle.setIconSize(QSize(18, 18))
        self._transfer_history_toggle.setAccessibleName("传输记录")
        self._transfer_history_toggle.setToolTip(
            "查看本次运行中的上传和下载记录")
        self._transfer_history_toggle.setFixedSize(28, 28)
        self._transfer_history_toggle.clicked.connect(
            self._open_transfer_history)

        self.host_panel = QFrame()
        self.host_panel.setObjectName("remoteHostPanel")
        self.host_panel.setMinimumWidth(230)
        self.host_panel.setMaximumWidth(390)
        host_layout = QVBoxLayout(self.host_panel)
        host_layout.setContentsMargins(12, 12, 12, 10)
        host_layout.setSpacing(8)

        search_row = QHBoxLayout()
        self._search = QLineEdit()
        self._search.setPlaceholderText("搜索主机")
        self._search.setClearButtonEnabled(True)
        self._search.textChanged.connect(self._filter_hosts)
        self._new_button = QPushButton("＋")
        self._new_button.setObjectName("remoteIconButton")
        self._new_button.setFixedSize(32, 32)
        self._new_button.setToolTip("新建远程主机")
        self._new_button.clicked.connect(self._show_new_host_menu)
        search_row.addWidget(self._search, 1)
        search_row.addWidget(self._new_button)
        host_layout.addLayout(search_row)

        self._host_tree = QTreeWidget()
        self._host_tree.setObjectName("remoteHostTree")
        self._host_tree.setHeaderHidden(True)
        self._host_tree.setColumnCount(1)
        self._host_tree.setIndentation(16)
        self._host_tree.setRootIsDecorated(True)
        self._host_tree.setItemsExpandable(True)
        self._host_tree.setAnimated(True)
        self._host_tree.setIconSize(QSize(16, 16))
        self._host_tree.setContextMenuPolicy(
            Qt.ContextMenuPolicy.CustomContextMenu)
        self._host_tree.customContextMenuRequested.connect(
            self._show_host_menu)
        self._host_tree.itemDoubleClicked.connect(
            self._on_host_item_double_clicked)

        self._host_inspector = RemoteHostInspector()
        self._host_inspector.monitor_requested.connect(
            self._show_active_monitor)
        host_layout.addWidget(self._host_tree, 1)
        host_layout.addWidget(self._host_inspector, 0)

        splitter.addWidget(self.host_panel)

        terminal_panel = QFrame()
        terminal_panel.setObjectName("remoteTerminalPanel")
        terminal_layout = QVBoxLayout(terminal_panel)
        terminal_layout.setContentsMargins(0, 0, 0, 0)
        terminal_layout.setSpacing(0)
        self._session_tabs = QTabWidget()
        self._session_tabs.setObjectName("remoteSessionTabs")
        session_tab_bar = RemoteSessionTabBar(self._session_tabs)
        self._session_tabs.setTabBar(session_tab_bar)
        self._transfer_history_toggle.setParent(self._session_tabs)
        session_tab_bar.layout_changed.connect(
            self._schedule_transfer_overlay_position)
        session_tab_bar.currentChanged.connect(
            lambda _index: self._schedule_transfer_overlay_position())
        self._session_tabs.setTabsClosable(False)
        self._session_tabs.setMovable(True)
        self._session_tabs.setDocumentMode(False)
        # QTabWidget does not forward this signal when a custom QTabBar has
        # been installed, so connect the tab bar that actually owns the
        # close controls.
        session_tab_bar.tabCloseRequested.connect(self._close_session)
        self._session_tabs.currentChanged.connect(self._focus_current_session)
        self._workspace_stack = QStackedWidget()
        self._workspace_stack.setObjectName("remoteWorkspaceStack")
        self._idle_workspace = RemoteIdleWorkspace()
        self._workspace_stack.addWidget(self._idle_workspace)
        self._workspace_stack.addWidget(self._session_tabs)
        self._workspace_stack.setCurrentWidget(self._idle_workspace)
        terminal_layout.addWidget(self._workspace_stack, 1)
        splitter.addWidget(terminal_panel)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([280, 900])

        self.setStyleSheet("""
            QWidget#remoteOperationsPage { background: #F5F7FA; }
            QFrame#remoteHostPanel { background: #FFFFFF; }
            QFrame#remoteTerminalPanel { background: #F5F7FA; }
            QFrame#remoteHostInspector {
                background: #F8FAFC; border-top: 1px solid #E2E7ED;
            }
            QLabel#remoteInspectorCaption {
                color: #7A8491; font-size: 11px; font-weight: 600;
            }
            QLabel#remoteInspectorStatus {
                color: #8A94A1; font-size: 11px;
            }
            QLabel#remoteInspectorStatus[tone="ok"] { color: #238553; }
            QLabel#remoteInspectorStatus[tone="busy"] { color: #9A6A16; }
            QLabel#remoteInspectorStatus[tone="error"] { color: #B33A3A; }
            QLabel#remoteInspectorHost {
                color: #202833; font-size: 14px; font-weight: 700;
            }
            QLabel#remoteInspectorAddress {
                color: #687482; font-size: 11px;
            }
            QLabel#remoteInspectorMetricLabel,
            QLabel#remoteInspectorDetailLabel {
                color: #7A8491; font-size: 10px;
            }
            QLabel#remoteInspectorMetricValue,
            QLabel#remoteInspectorDetailValue {
                color: #3B4552; font-size: 10px;
            }
            QLabel#remoteInspectorMetricValue { min-width: 54px; }
            QProgressBar#remoteInspectorProgress {
                border: 0; border-radius: 3px; background: #E3E8EE;
            }
            QProgressBar#remoteInspectorProgress::chunk {
                border-radius: 3px; background: #4E8CC8;
            }
            QLabel#remoteInspectorNetwork,
            QLabel#remoteInspectorDisk {
                color: #596674; background: #FFFFFF;
                border: 1px solid #E4E8ED; border-radius: 7px;
                padding: 6px 7px; font-size: 10px;
            }
            QPushButton#remoteInspectorButton {
                min-height: 28px; max-height: 28px;
                padding: 0 9px; font-size: 11px;
                background: #FFFFFF; border-color: #D7DEE6;
            }
            QLineEdit {
                min-height: 32px; padding: 0 9px;
                border: 1px solid #D9DEE5; border-radius: 8px;
                background: #F8F9FA;
            }
            QLineEdit:focus { border-color: #7AA9DA; background: #FFFFFF; }
            QTreeWidget#remoteHostTree {
                border: 0; background: #FFFFFF; outline: 0;
            }
            QTreeWidget#remoteHostTree::item {
                height: 32px; border-radius: 7px;
                padding-left: 5px; color: #303640;
            }
            QTreeWidget#remoteHostTree::item:hover {
                background: #F2F5F8;
            }
            QTreeWidget#remoteHostTree::item:selected {
                background: #E8F1FB; color: #1F5F9F;
            }
            QPushButton {
                min-height: 30px; padding: 0 10px;
                border: 1px solid #D8DEE6; border-radius: 7px;
                background: #FFFFFF; color: #343B46;
            }
            QPushButton:hover { background: #F5F7FA; border-color: #BBC8D7; }
            QPushButton#remotePrimaryButton {
                color: white; background: #3478C5; border-color: #3478C5;
                font-weight: 600;
            }
            QPushButton#remoteDangerButton { color: #A43838; }
            QPushButton#remoteIconButton {
                font-size: 17px; padding: 0; background: #F7F8FA;
            }
            QToolButton#remoteTransferHistoryToggle {
                padding: 0;
                border: 1px solid #C9D3DD;
                border-radius: 6px;
                background: #FFFFFF;
            }
            QToolButton#remoteTransferHistoryToggle:hover {
                background: #EEF4FA;
                border-color: #AFC2D5;
                color: #245E9B;
            }
            QFrame#remoteSessionHeader {
                background: #F5F5F5;
                border-bottom: 1px solid #D0D0D0;
            }
            QLabel#remoteStatusDot[text="●"] { color: #8A929E; }
            QLabel#remoteStatusDot[tone="ok"] { color: #2E9B61; }
            QLabel#remoteStatusDot[tone="busy"] { color: #C08A28; }
            QLabel#remoteStatusDot[tone="error"] { color: #D64F4F; }
            QLabel#remoteStatusLabel {
                color: #4F5965; font-size: 12px;
            }
            QLabel#remoteSessionAddress {
                color: #737D89; font-size: 12px;
            }
            QPushButton#remoteReconnectButton {
                min-height: 26px; color: #4F5965;
                background: #FFFFFF; border-color: #D0D0D0;
            }
            QTabWidget#remoteSessionTabs::pane {
                border: 1px solid #D0D0D0; border-top: none;
                background: #FFFFFF;
            }
            QTabWidget#remoteSessionTabs QTabBar::tab {
                background: #F5F5F5; color: #666666;
                border: 1px solid #D0D0D0; border-bottom: none;
                margin-right: 2px; padding: 8px 7px;
                font-size: 13px;
            }
            QTabWidget#remoteSessionTabs QTabBar::tab:hover {
                background: #E8F0FE; color: #0078D4;
            }
            QTabWidget#remoteSessionTabs QTabBar::tab:selected {
                background: #FFFFFF; color: #0078D4;
                font-weight: 600;
                border-bottom: 2px solid #0078D4;
            }
            QLabel#remoteSessionTabLabel {
                background: transparent; border: 0;
                color: #666666; font-size: 13px;
            }
            QLabel#remoteSessionTabLabel[hover="true"] {
                color: #0078D4;
            }
            QLabel#remoteSessionTabLabel[selected="true"] {
                color: #0078D4; font-weight: 600;
            }
            QToolButton#remoteTabClose {
                background: transparent; border: none;
                color: #7A8490; font-size: 14px; font-weight: 600;
                padding: 0;
            }
            QToolButton#remoteTabClose:hover {
                background: #E3E7EC; border-radius: 7px;
                color: #1A1A1A;
            }
            QTabWidget#remoteHostContentTabs::pane {
                border: 1px solid #D0D0D0; border-top: none;
                background: #FFFFFF;
            }
            QTabWidget#remoteHostContentTabs QTabBar::tab {
                background: #F5F5F5; color: #666666;
                border: 1px solid #D0D0D0; border-bottom: none;
                margin-right: 2px; padding: 7px 18px;
                min-width: 72px; font-size: 13px;
            }
            QTabWidget#remoteHostContentTabs QTabBar::tab:hover {
                background: #E8F0FE; color: #0078D4;
            }
            QTabWidget#remoteHostContentTabs QTabBar::tab:selected {
                background: #FFFFFF; color: #0078D4;
                font-weight: 600;
                border-bottom: 2px solid #0078D4;
            }
            QSplitter#remoteSplitter::handle { background: #E0E4E9; }
            QSplitter#remoteHostSidebarSplitter::handle {
                background: #E5E9EE;
            }
            QSplitter#remoteHostContentSplitter::handle {
                background: #D5DBE1;
            }
            QSplitter#remoteHostContentSplitter::handle:hover {
                background: #AFC4D8;
            }
        """)
        QTimer.singleShot(0, self._position_transfer_overlays)
        branch_assets = _find_assets_dir().replace("\\", "/")
        self._host_tree.setStyleSheet(
            """
            QTreeWidget#remoteHostTree { show-decoration-selected: 0; }
            QTreeWidget#remoteHostTree::branch {
                background: #FFFFFF;
                border: 0;
            }
            QTreeWidget#remoteHostTree::branch:selected,
            QTreeWidget#remoteHostTree::branch:focus {
                background: #FFFFFF;
                border: 0;
            }
            QTreeWidget#remoteHostTree::branch:has-children:closed {
                image: url("__ASSETS__/remote_tree_branch_closed.svg");
            }
            QTreeWidget#remoteHostTree::branch:has-children:open {
                image: url("__ASSETS__/remote_tree_branch_open.svg");
            }
            """.replace("__ASSETS__", branch_assets)
        )
        # The main window moves this panel into the application sidebar. Keep
        # its own styles so controls look identical after leaving this page.
        self.host_panel.setStyleSheet(self.styleSheet())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._position_transfer_overlays()

    def _position_transfer_overlays(self):
        if not hasattr(self, "_transfer_history"):
            return
        page_width = max(1, self.width())
        page_height = max(1, self.height())
        panel_width = min(390, max(280, page_width - 24))
        panel_height = min(270, max(190, page_height - 24))
        self._transfer_history.setFixedSize(panel_width, panel_height)
        self._transfer_history.move(
            max(8, page_width - panel_width - 6),
            8,
        )
        toggle = self._transfer_history_toggle
        if toggle.parentWidget() is self._session_tabs:
            tab_bar = self._session_tabs.tabBar()
            if tab_bar.count():
                tab_index = max(0, tab_bar.currentIndex())
                tab_rect = tab_bar.tabRect(tab_index)
                tab_top_left = tab_bar.mapTo(
                    self._session_tabs, tab_rect.topLeft())
                toggle.move(
                    max(
                        0,
                        self._session_tabs.width() - toggle.width() - 6,
                    ),
                    max(
                        0,
                        tab_top_left.y()
                        + (tab_rect.height() - toggle.height()) // 2,
                    ),
                )
                if not self._transfer_history.isVisible():
                    toggle.show()
            else:
                toggle.hide()
            toggle.raise_()
        if self._transfer_history.isVisible():
            self._transfer_history.raise_()

    def _schedule_transfer_overlay_position(self):
        QTimer.singleShot(0, self._position_transfer_overlays)

    def _apply_terminal_background(self, terminal):
        path = self._terminal_background_path
        if path and terminal.set_background_image(path):
            return True
        terminal.clear_background_image()
        return False

    def _choose_terminal_background(self):
        path, _selected_filter = QFileDialog.getOpenFileName(
            self,
            "选择终端背景图片",
            self._terminal_background_path,
            "图片文件 (*.png *.jpg *.jpeg *.bmp *.webp);;所有文件 (*)",
        )
        if not path:
            return
        path = os.path.abspath(path)
        if QPixmap(path).isNull():
            QMessageBox.warning(
                self, "无法使用背景图片", "所选文件不是可读取的图片。")
            return
        self._terminal_background_path = path
        for view in tuple(self._sessions.values()):
            if _live_qobject(view.terminal):
                view.terminal.set_background_image(path)
        self._settings.set("remote.terminal_background", path)
        self._settings.save()

    def _clear_terminal_background(self):
        self._terminal_background_path = ""
        for view in tuple(self._sessions.values()):
            if _live_qobject(view.terminal):
                view.terminal.clear_background_image()
        self._settings.set("remote.terminal_background", "")
        self._settings.save()

    def _open_transfer_history(self, _checked=False):
        self._position_transfer_overlays()
        self._transfer_history_toggle.hide()
        self._transfer_history.show()
        self._transfer_history.raise_()

    def _collapse_transfer_history(self):
        self._transfer_history.hide()
        self._transfer_history_toggle.show()
        self._position_transfer_overlays()

    def _on_transfer_event(self, event):
        self._transfer_history.update_event(event)
        if isinstance(event, dict) and event.get("kind") == "started":
            self._open_transfer_history()

    def _reload_hosts(self, selected_id=None):
        selected_id = selected_id or self._selected_host_id()
        expanded_groups = {
            str(group.data(0, _GROUP_NAME_ROLE) or "")
            for group in (
                self._host_tree.topLevelItem(index)
                for index in range(self._host_tree.topLevelItemCount())
            )
            if group.isExpanded()
        }
        known_groups = {
            str(group.data(0, _GROUP_NAME_ROLE) or "")
            for group in (
                self._host_tree.topLevelItem(index)
                for index in range(self._host_tree.topLevelItemCount())
            )
        }
        self._host_tree.clear()
        self._host_items = {}
        try:
            hosts = self._store.list_hosts()
        except RemoteStoreError:
            hosts = []
        try:
            group_names = self._store.list_group_names()
        except RemoteStoreError:
            group_names = []
        groups = {name: [] for name in group_names}
        for host in hosts:
            groups.setdefault(host.group_name or "默认分组", []).append(host)
        ordered_groups = sorted(
            groups,
            key=lambda name: (
                name != "默认分组",
                name.casefold(),
            ),
        )
        folder_icon = QIcon(os.path.join(
            _find_assets_dir(), "folder.svg"))
        ssh_icon = QIcon(os.path.join(
            _find_assets_dir(), "browser_globe.svg"))
        rdp_icon = QIcon(os.path.join(
            _find_assets_dir(), "http_environment.svg"))
        for group_name in ordered_groups:
            group_item = QTreeWidgetItem([group_name])
            group_item.setData(0, _ITEM_KIND_ROLE, "group")
            group_item.setData(0, _GROUP_NAME_ROLE, group_name)
            group_item.setFlags(
                Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsSelectable)
            group_item.setIcon(0, folder_icon)
            font = group_item.font(0)
            font.setBold(True)
            group_item.setFont(0, font)
            group_item.setForeground(0, Qt.GlobalColor.darkGray)
            self._host_tree.addTopLevelItem(group_item)
            group_hosts = sorted(
                groups[group_name],
                key=lambda item: (
                    not item.favorite,
                    item.name.casefold(),
                    item.hostname.casefold(),
                ),
            )
            for host in group_hosts:
                prefix = "★ " if host.favorite else ""
                protocol = (
                    "Windows 远程桌面"
                    if host.connection_type == "rdp"
                    else "SSH"
                )
                item = QTreeWidgetItem([prefix + host.name])
                item.setData(0, _ITEM_KIND_ROLE, "host")
                item.setData(0, _HOST_ID_ROLE, host.id)
                item.setIcon(
                    0,
                    rdp_icon
                    if host.connection_type == "rdp"
                    else ssh_icon,
                )
                item.setData(
                    0,
                    _HOST_SEARCH_ROLE,
                    "{} {} {} {}".format(
                        host.name,
                        host.hostname,
                        host.username,
                        host.group_name,
                    ).casefold(),
                )
                item.setToolTip(
                    0,
                    "{}@{}:{}\n{}\n{}".format(
                        host.username, host.hostname, host.port,
                        protocol, host.note or "无备注"),
                )
                group_item.addChild(item)
                self._host_items[host.id] = item
                if host.id == selected_id:
                    self._host_tree.setCurrentItem(item)
            group_item.setExpanded(
                group_name not in known_groups
                or group_name in expanded_groups)
        self._filter_hosts(self._search.text())

    def _filter_hosts(self, text):
        needle = str(text or "").strip().casefold()
        for index in range(self._host_tree.topLevelItemCount()):
            group = self._host_tree.topLevelItem(index)
            group_matches = bool(
                needle and needle in group.text(0).casefold())
            visible_children = 0
            for child_index in range(group.childCount()):
                child = group.child(child_index)
                searchable = str(
                    child.data(0, _HOST_SEARCH_ROLE) or child.text(0)
                ).casefold()
                visible = (
                    not needle
                    or group_matches
                    or needle in searchable)
                child.setHidden(not visible)
                visible_children += int(visible)
            group.setHidden(
                bool(needle)
                and visible_children == 0
                and not group_matches)
            if needle and not group.isHidden():
                group.setExpanded(True)

    def _on_host_item_double_clicked(self, item, _column):
        if item is None or item.data(0, _ITEM_KIND_ROLE) != "host":
            return
        self._host_tree.setCurrentItem(item)
        self._connect_selected()

    def _selected_host_id(self):
        item = self._host_tree.currentItem()
        if item is None or item.data(0, _ITEM_KIND_ROLE) != "host":
            return None
        value = item.data(0, _HOST_ID_ROLE)
        return str(value) if value else None

    def _selected_group_name(self):
        item = self._host_tree.currentItem()
        if item is None or item.data(0, _ITEM_KIND_ROLE) != "group":
            return ""
        return str(item.data(0, _GROUP_NAME_ROLE) or "")

    def _selected_host(self):
        host_id = self._selected_host_id()
        if not host_id:
            return None
        try:
            return self._store.get_host(host_id)
        except RemoteStoreError:
            return None

    def _build_new_host_menu(self):
        menu = QMenu(self)
        group_action = QAction("新建分组…", menu)
        group_action.setData("__new_group__")
        ssh_action = QAction("SSH 连接(Linux)", menu)
        ssh_action.setData("ssh")
        rdp_action = QAction("远程桌面连接(Windows)", menu)
        rdp_action.setData("rdp")
        menu.addAction(group_action)
        menu.addSeparator()
        menu.addAction(ssh_action)
        menu.addAction(rdp_action)
        return menu

    def _show_new_host_menu(self):
        menu = self._build_new_host_menu()
        try:
            chosen = menu.exec(
                self._new_button.mapToGlobal(
                    self._new_button.rect().bottomLeft()))
        finally:
            menu.deleteLater()
        if chosen is None:
            return
        choice = str(chosen.data() or "ssh")
        if choice == "__new_group__":
            self._create_group()
            return
        self._open_new_host_dialog(choice)

    def _create_group(self):
        name, accepted = get_text(
            self, "新建分组", "分组名称：")
        if not accepted:
            return
        try:
            group_name = self._store.create_group(name)
        except RemoteStoreError as exc:
            QMessageBox.warning(self, "新建分组失败", str(exc))
            return
        self._reload_hosts()
        self._select_group(group_name)

    def _rename_group(self, group_name):
        new_name, accepted = get_text(
            self,
            "修改分组",
            "分组名称：",
            str(group_name),
        )
        if not accepted:
            return
        try:
            renamed = self._store.rename_group(group_name, new_name)
        except RemoteStoreError as exc:
            QMessageBox.warning(self, "修改分组失败", str(exc))
            return
        self._reload_hosts()
        self._select_group(renamed)

    def _delete_group(self, group_name):
        try:
            hosts = self._store.list_hosts(group_name=group_name)
        except RemoteStoreError as exc:
            QMessageBox.warning(self, "删除分组失败", str(exc))
            return
        active_hosts = [
            host for host in hosts if self._host_has_session(host.id)]
        if active_hosts:
            QMessageBox.information(
                self,
                "无法删除分组",
                "分组内仍有打开的终端：{}。\n"
                "请先关闭这些终端标签页，再删除分组。".format(
                    "、".join(host.name for host in active_hosts)),
            )
            return
        if hosts:
            target = (
                "确定删除分组“{}”及其下 {} 台服务器"
                "（包含保存的主机密钥）吗？此操作不可撤销。"
            ).format(group_name, len(hosts))
        else:
            target = "确定删除空分组“{}”吗？".format(group_name)
        if not ask_yes_no(
                self,
                "删除分组",
                target,
                confirm_text="删除",
                danger=True):
            return
        try:
            self._store.delete_group(group_name)
        except RemoteStoreError as exc:
            QMessageBox.warning(self, "删除分组失败", str(exc))
            return
        self._reload_hosts()

    def _select_group(self, group_name):
        for index in range(self._host_tree.topLevelItemCount()):
            item = self._host_tree.topLevelItem(index)
            if (
                    item.data(0, _ITEM_KIND_ROLE) == "group"
                    and str(item.data(0, _GROUP_NAME_ROLE) or "")
                    == group_name):
                self._host_tree.setCurrentItem(item)
                item.setExpanded(True)
                self._host_tree.scrollToItem(item)
                return

    def _open_new_host_dialog(self, connection_type):
        dialog = RemoteHostDialog(
            self._store,
            self,
            connection_type=connection_type,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        host = dialog.saved_host
        if host is not None:
            self._reload_hosts(selected_id=host.id)

    def _edit_selected_host(self):
        host = self._selected_host()
        if host is None:
            return
        dialog = RemoteHostDialog(self._store, self, host=host)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        saved = dialog.saved_host
        if saved is not None:
            self._reload_hosts(selected_id=saved.id)

    def _delete_selected_host(self):
        host = self._selected_host()
        if host is None:
            return
        if self._host_has_session(host.id):
            QMessageBox.information(
                self, "无法删除",
                "该主机仍有终端标签页。请先关闭对应终端，再删除主机。")
            return
        target_text = (
            "确定删除“{}”吗？".format(host.name)
            if host.connection_type == "rdp"
            else "确定删除“{}”及其固定主机密钥吗？".format(host.name)
        )
        if not ask_yes_no(
            self,
            "删除远程主机",
            target_text,
            confirm_text="删除",
            danger=True,
        ):
            return
        try:
            self._store.delete_host(host.id)
        except RemoteStoreError as exc:
            QMessageBox.warning(self, "删除失败", str(exc))
            return
        self._reload_hosts()

    def _forget_selected_host_key(self):
        host = self._selected_host()
        if host is None:
            return
        if host.connection_type != "ssh":
            return
        result = QMessageBox.question(
            self,
            "忘记主机密钥",
            "下次连接将重新提示你核对并信任服务器密钥。"
            "只有在已确认服务器更换密钥时才继续。是否忘记？",
            QMessageBox.StandardButton.Yes
            | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if result != QMessageBox.StandardButton.Yes:
            return
        try:
            self._store.forget_host_key(host.hostname, host.port)
        except RemoteStoreError as exc:
            QMessageBox.warning(self, "操作失败", str(exc))

    def _show_host_menu(self, position):
        item = self._host_tree.itemAt(position)
        if item is None:
            return
        item_kind = item.data(0, _ITEM_KIND_ROLE)
        self._host_tree.setCurrentItem(item)
        if item_kind == "group":
            self._show_group_menu(item, position)
            return
        if item_kind != "host":
            return
        menu = QMenu(self)
        connect_action = QAction("连接", menu)
        connect_action.triggered.connect(self._connect_selected)
        edit_action = QAction("编辑主机", menu)
        edit_action.triggered.connect(self._edit_selected_host)
        host = self._selected_host()
        forget_action = None
        if host is not None and host.connection_type == "ssh":
            forget_action = QAction("忘记主机密钥…", menu)
            forget_action.triggered.connect(self._forget_selected_host_key)
        delete_action = QAction("删除主机…", menu)
        delete_action.triggered.connect(self._delete_selected_host)
        menu.addAction(connect_action)
        menu.addAction(edit_action)
        if forget_action is not None:
            menu.addSeparator()
            menu.addAction(forget_action)
        menu.addAction(delete_action)
        menu.exec(self._host_tree.viewport().mapToGlobal(position))

    def _build_group_menu(self, group_name):
        menu = QMenu(self)
        rename_action = QAction("修改分组…", menu)
        rename_action.triggered.connect(
            lambda _checked=False, name=group_name:
            self._rename_group(name))
        delete_action = QAction("删除分组…", menu)
        delete_action.triggered.connect(
            lambda _checked=False, name=group_name:
            self._delete_group(name))
        menu.addAction(rename_action)
        menu.addSeparator()
        menu.addAction(delete_action)
        return menu

    def _show_group_menu(self, item, position):
        group_name = str(item.data(0, _GROUP_NAME_ROLE) or "")
        if not group_name:
            return
        menu = self._build_group_menu(group_name)
        menu.exec(self._host_tree.viewport().mapToGlobal(position))

    def _host_has_session(self, host_id):
        return any(
            view.host.id == host_id for view in self._sessions.values())

    def _connect_selected(self):
        host = self._selected_host()
        if host is not None:
            self.connect_host(host.id)

    def connect_host(self, host_id):
        try:
            host = self._store.get_host(host_id)
        except RemoteStoreError as exc:
            QMessageBox.warning(self, "无法连接", str(exc))
            return None
        if host.connection_type == "rdp":
            try:
                credentials = self._store.credentials(host.id)
                profile_path = self._rdp_launcher.launch(
                    host, password=credentials.password)
            except (
                    RemoteDesktopLaunchError,
                    RemoteStoreError,
                    OSError,
            ) as exc:
                QMessageBox.warning(
                    self, "无法启动 Windows 远程桌面", str(exc))
                return None
            self._last_rdp_profile = profile_path
            return None
        existing = next(
            (view for view in self._sessions.values()
             if view.host.id == host.id),
            None,
        )
        if existing is not None:
            self._workspace_stack.setCurrentWidget(self._session_tabs)
            self._session_tabs.setCurrentWidget(existing)
            self._refresh_session_inspector()
            if existing.worker is None or not existing.worker.isRunning():
                self._start_worker(existing)
            return existing

        view = RemoteSessionView(
            host,
            self,
            store=self._store,
            sftp_worker_factory=self._sftp_worker_factory,
            monitor_worker_factory=self._monitor_worker_factory,
        )
        self._sessions[view.session_token] = view
        view.reconnect_requested.connect(
            lambda view=view: self._start_worker(view))
        view.auxiliary_host_key_required.connect(
            lambda candidate, service, view=view:
            self._auxiliary_host_key_required(
                view, candidate, service))
        view.transfer_event.connect(self._on_transfer_event)
        view.terminal.background_requested.connect(
            self._choose_terminal_background)
        view.terminal.background_cleared.connect(
            self._clear_terminal_background)
        self._apply_terminal_background(view.terminal)
        view.monitor_panel.snapshot_received.connect(
            lambda snapshot, view=view:
            self._session_monitor_snapshot(view, snapshot))
        self._session_tabs.addTab(view, "")
        self._sync_tab_title(view)
        self._session_tabs.setCurrentWidget(view)
        self._workspace_stack.setCurrentWidget(self._session_tabs)
        self._refresh_session_inspector()
        self._start_worker(view)
        QTimer.singleShot(0, self._position_transfer_overlays)
        return view

    def _start_worker(self, view):
        if self._closing or view.session_token not in self._sessions:
            return
        previous = view.worker
        if worker_is_running(previous):
            previous.force_stop()
            self._retain_closing_worker(previous)
        view.begin_connecting()
        self._refresh_session_inspector()
        worker = self._worker_factory(self._store, view.host.id)
        worker.setParent(self)
        view.worker = worker
        self._workers[view.session_token] = worker
        token = view.session_token
        worker.output_received.connect(
            lambda data, token=token, worker=worker:
            self._session_output(token, worker, data))
        worker.stderr_received.connect(
            lambda data, token=token, worker=worker:
            self._session_output(token, worker, data))
        auth_banner_signal = getattr(
            worker, "auth_banner_received", None)
        if auth_banner_signal is not None:
            auth_banner_signal.connect(
                lambda message, token=token, worker=worker:
                self._session_auth_banner(token, worker, message))
        worker.state_changed.connect(
            lambda text, token=token, worker=worker:
            self._session_state(token, worker, text))
        worker.connected.connect(
            lambda details, token=token, worker=worker:
            self._session_connected(token, worker, details))
        worker.host_key_required.connect(
            lambda candidate, token=token, worker=worker:
            self._host_key_required(token, worker, candidate))
        worker.error_occurred.connect(
            lambda message, token=token, worker=worker:
            self._session_error(token, worker, message))
        worker.disconnected.connect(
            lambda details, token=token, worker=worker:
            self._session_disconnected(token, worker, details))
        worker.finished.connect(
            lambda token=token, worker=worker: self._worker_finished(
                token, worker))
        worker.start()

    def _session_for_token(self, token):
        return self._sessions.get(token)

    def _current_session_worker(self, token, worker):
        return self._workers.get(token) is worker

    def _session_output(self, token, worker, data):
        if not self._current_session_worker(token, worker):
            return
        view = self._session_for_token(token)
        if view is not None:
            view.terminal.feed(bytes(data))

    def _session_auth_banner(self, token, worker, message):
        if not self._current_session_worker(token, worker):
            return
        view = self._session_for_token(token)
        text = str(message or "").replace("\r\n", "\n")
        text = text.replace("\r", "\n").rstrip("\n")
        if view is not None and text:
            view.terminal.feed(
                (text.replace("\n", "\r\n") + "\r\n").encode("utf-8"))

    def _session_state(self, token, worker, text):
        if not self._current_session_worker(token, worker):
            return
        view = self._session_for_token(token)
        if view is not None:
            view.set_state(text)
            if self._session_tabs.currentWidget() is view:
                self._refresh_session_inspector()

    def _session_connected(self, token, worker, details):
        if not self._current_session_worker(token, worker):
            return
        view = self._session_for_token(token)
        if view is None:
            return
        view.mark_connected(details)
        columns, rows = view.terminal.terminal_size()
        if view.worker is not None:
            view.worker.resize(columns, rows)
        self._sync_tab_title(view)
        self._refresh_session_inspector()

    def _session_error(self, token, worker, message):
        if not self._current_session_worker(token, worker):
            return
        view = self._session_for_token(token)
        if view is None:
            return
        view.mark_error(message)
        self._sync_tab_title(view)
        self._refresh_session_inspector()

    def _session_disconnected(self, token, worker, details):
        if not self._current_session_worker(token, worker):
            return
        view = self._session_for_token(token)
        if view is None:
            return
        view.mark_disconnected(details)
        self._sync_tab_title(view)
        self._refresh_session_inspector()

    def _session_monitor_snapshot(self, view, snapshot):
        if (
            self._session_tabs.currentWidget() is view
            and _live_qobject(self._host_inspector)
        ):
            self._host_inspector.update_snapshot(snapshot)

    def _sync_tab_title(self, view):
        index = self._session_tabs.indexOf(view)
        if index < 0:
            return
        tab_bar = self._session_tabs.tabBar()
        tab_bar.set_tab_name(index, view.host.name)
        tab_bar.setTabToolTip(
            index,
            "{}\n{}@{}:{}".format(
                view.host.name,
                view.host.username,
                view.host.hostname,
                view.host.port,
            ),
        )

    def _worker_finished(self, token, worker):
        if self._workers.get(token) is worker:
            self._workers.pop(token, None)
        delete_worker_later(worker)

    def _retain_closing_worker(self, worker):
        if worker not in self._closing_workers:
            self._closing_workers.append(worker)
        worker.finished.connect(
            lambda worker=worker: self._closing_worker_finished(worker))

    def _closing_worker_finished(self, worker):
        if worker in self._closing_workers:
            self._closing_workers.remove(worker)
        delete_worker_later(worker)

    def _host_key_required(self, token, worker, candidate):
        if not self._current_session_worker(token, worker):
            return
        view = self._session_for_token(token)
        if view is None:
            return
        view.set_state("等待确认主机密钥")
        dialog = HostKeyTrustDialog(candidate, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            view.append_notice("已取消：服务器主机密钥尚未信任。")
            view.mark_disconnected({"summary": "主机密钥未信任"})
            return
        try:
            self._store.trust_host_key(
                candidate.hostname,
                candidate.port,
                candidate.algorithm,
                candidate.public_key,
                candidate.fingerprint,
            )
        except HostKeyChangedError as exc:
            view.mark_error(
                "主机密钥已变化。旧指纹：{}\n新指纹：{}".format(
                    exc.expected, exc.actual))
            return
        except RemoteStoreError as exc:
            view.mark_error(str(exc))
            return
        view.append_notice("主机密钥已固定，正在建立 SSH 会话。")
        view.set_state("正在建立 SSH 会话")
        self._refresh_session_inspector()
        self._restart_worker_after_host_key_trust(view, worker)

    def _restart_worker_after_host_key_trust(self, view, previous):
        """Reconnect after trusting a key without racing the retired worker."""
        token = view.session_token
        if token not in self._sessions:
            return
        if getattr(view, "_host_key_restart_scheduled", False):
            return
        view._host_key_restart_scheduled = True

        def launch_replacement():
            view._host_key_restart_scheduled = False
            if self._closing or token not in self._sessions:
                return
            self._start_worker(view)

        if worker_is_running(previous):
            previous.finished.connect(
                lambda: QTimer.singleShot(0, launch_replacement))
        else:
            QTimer.singleShot(0, launch_replacement)

    def _auxiliary_host_key_required(self, view, candidate, service):
        if view.session_token not in self._sessions:
            return
        dialog = HostKeyTrustDialog(candidate, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            self._store.trust_host_key(
                candidate.hostname,
                candidate.port,
                candidate.algorithm,
                candidate.public_key,
                candidate.fingerprint,
            )
        except (HostKeyChangedError, RemoteStoreError) as exc:
            QMessageBox.warning(self, "无法信任主机密钥", str(exc))
            return
        view.restart_auxiliary(service)

    def _close_session(self, index):
        if index < 0:
            return
        view = self._session_tabs.widget(index)
        if not isinstance(view, RemoteSessionView):
            return
        worker = self._workers.pop(view.session_token, None)
        if worker is not None and not stop_worker(worker):
            self._retain_closing_worker(worker)
        view.worker = None
        auxiliary_stopped = view.cleanup()
        # A closed tab is no longer an active session even if an auxiliary
        # worker needs more time to retire. Keeping it in _sessions makes the
        # next Connect click select an already-removed tab and leaves a blank
        # workspace.
        self._sessions.pop(view.session_token, None)
        self._session_tabs.removeTab(index)
        if self._session_tabs.count() == 0:
            self._workspace_stack.setCurrentWidget(self._idle_workspace)
        if auxiliary_stopped:
            view.deleteLater()
        else:
            view.hide()
            self._detached_sessions.append(view)
        self._refresh_session_inspector()

    def _focus_current_session(self, _index):
        view = self._session_tabs.currentWidget()
        if isinstance(view, RemoteSessionView) and view.connected:
            QTimer.singleShot(0, view.terminal.setFocus)
        self._refresh_session_inspector()

    def _show_active_monitor(self):
        view = self._session_tabs.currentWidget()
        if isinstance(view, RemoteSessionView):
            view.show_monitor_details()

    def _refresh_session_inspector(self):
        if not _live_qobject(self._host_inspector):
            return
        view = self._session_tabs.currentWidget()
        if not isinstance(view, RemoteSessionView):
            self._host_inspector.hide()
            return
        self._host_inspector.set_session(
            view.host, view.status_label.text(), view._state)
        if view._last_snapshot is not None:
            self._host_inspector.update_snapshot(view._last_snapshot)
        else:
            self._host_inspector.clear_metrics()
        self._host_inspector.show()

    def cleanup(self):
        if self._cleanup_complete:
            return True
        self._closing = True
        workers = []
        for worker in list(self._workers.values()):
            request_worker_stop(worker)
            workers.append(worker)
        for worker in list(self._closing_workers):
            request_worker_stop(worker)
            if worker not in workers:
                workers.append(worker)
        all_stopped = True
        for worker in workers:
            if not stop_worker(worker):
                all_stopped = False
                if worker not in self._closing_workers:
                    self._closing_workers.append(worker)
        self._workers = {
            token: worker for token, worker in self._workers.items()
            if worker_is_running(worker)
        }
        self._closing_workers = [
            worker for worker in self._closing_workers
            if worker_is_running(worker)
        ]
        retained_detached = []
        for view in list(self._detached_sessions):
            if not _live_qobject(view):
                continue
            if view.cleanup():
                view.deleteLater()
            else:
                retained_detached.append(view)
                all_stopped = False
        self._detached_sessions = retained_detached
        for view in list(self._sessions.values()):
            if _live_qobject(view) and not view.cleanup():
                all_stopped = False
        if all_stopped:
            self._sessions.clear()
        if self._owns_store and all_stopped:
            self._store.close()
        if all_stopped:
            self._workers.clear()
            self._closing_workers.clear()
            self._cleanup_complete = True
        return all_stopped

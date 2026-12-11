# -*- coding: utf-8 -*-
"""FinalShell-style Linux performance monitor panel."""

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .monitor import LinuxMonitorWorker
from .worker_utils import stop_worker


class LinuxMonitorPanel(QWidget):
    """Display fixed Linux metrics without accepting arbitrary commands."""

    host_key_required = Signal(object)
    snapshot_received = Signal(object)

    def __init__(
        self,
        store,
        host_id,
        parent=None,
        *,
        worker_factory=None,
    ):
        super().__init__(parent)
        self.setObjectName("remoteMonitorPanel")
        self.setAttribute(
            Qt.WidgetAttribute.WA_StyledBackground, True)
        self._store = store
        self._host_id = str(host_id)
        self._worker_factory = worker_factory or LinuxMonitorWorker
        self._worker = None
        self._closing_workers = []
        self._closing = False
        self._build_ui()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 16, 14)
        root.setSpacing(10)

        header = QHBoxLayout()
        title = QLabel("Linux 性能监控")
        title.setObjectName("remoteMonitorTitle")
        self.status_label = QLabel("尚未开始")
        self.status_label.setObjectName("remoteMonitorStatus")
        self.refresh_button = QPushButton("刷新")
        self.refresh_button.setObjectName("remoteMonitorRefresh")
        self.refresh_button.clicked.connect(self.restart)
        header.addWidget(title)
        header.addSpacing(10)
        header.addWidget(self.status_label)
        header.addStretch()
        header.addWidget(self.refresh_button)
        root.addLayout(header)

        cards = QGridLayout()
        cards.setHorizontalSpacing(8)
        cards.setVerticalSpacing(8)
        self.cpu_value = _metric_card(
            cards, 0, 0, "CPU 使用率", "—")
        self.memory_value = _metric_card(
            cards, 0, 1, "内存", "—")
        self.swap_value = _metric_card(
            cards, 0, 2, "交换分区", "—")
        self.load_value = _metric_card(
            cards, 1, 0, "系统负载", "—")
        self.tasks_value = _metric_card(
            cards, 1, 1, "任务", "—")
        self.uptime_value = _metric_card(
            cards, 1, 2, "运行时间", "—")
        root.addLayout(cards)

        self.disk_label = QLabel("磁盘：等待采样")
        self.disk_label.setObjectName("remoteMonitorDetail")
        self.network_label = QLabel("网络：等待采样")
        self.network_label.setObjectName("remoteMonitorDetail")
        self.network_label.setWordWrap(True)
        self.hostname_label = QLabel("主机：—")
        self.hostname_label.setObjectName("remoteMonitorDetail")
        root.addWidget(self.hostname_label)
        root.addWidget(self.disk_label)
        root.addWidget(self.network_label)

        self.error_label = QLabel("")
        self.error_label.setObjectName("remoteMonitorError")
        self.error_label.setWordWrap(True)
        self.error_label.hide()
        root.addWidget(self.error_label)
        root.addStretch(1)

        self.setStyleSheet("""
            QWidget#remoteMonitorPanel {
                background: #FFFFFF; color: #27303A;
            }
            QLabel#remoteMonitorTitle {
                color: #202833; font-size: 14px; font-weight: 650;
            }
            QLabel#remoteMonitorStatus {
                color: #687482; background: #F3F5F7;
                border-radius: 8px; padding: 2px 8px; font-size: 11px;
            }
            QFrame#remoteMonitorCard {
                background: #F8FAFC; border: 1px solid #E8ECF1;
                border-radius: 8px;
            }
            QLabel#remoteMonitorCardLabel {
                color: #7A8491; font-size: 11px;
            }
            QLabel#remoteMonitorCardValue {
                color: #202831; font-size: 17px; font-weight: 650;
            }
            QLabel#remoteMonitorDetail {
                background: #F8FAFC; border: 1px solid #ECF0F4;
                border-radius: 7px; padding: 7px 9px;
                color: #4A5562; font-size: 11px;
            }
            QLabel#remoteMonitorError {
                color: #A43E3E; background: #FFF3F3;
                border: 1px solid #F0CECE; border-radius: 8px;
                padding: 8px 10px;
            }
            QPushButton#remoteMonitorRefresh {
                min-height: 28px; max-height: 28px; padding: 0 11px;
                border: 1px solid #D7DEE6; border-radius: 7px;
                background: #FFFFFF; color: #3F4A57; font-size: 11px;
            }
            QPushButton#remoteMonitorRefresh:hover {
                background: #F5F7F9;
            }
        """)

    def ensure_started(self):
        if self._closing:
            return
        worker = self._worker
        if worker is not None and worker.isRunning():
            return
        self._start_worker()

    def restart(self):
        if self._closing:
            return
        previous = self._worker
        if previous is not None and previous.isRunning():
            self._retire_worker(previous)
        self._start_worker()

    def _retire_worker(self, worker):
        if worker in self._closing_workers:
            return
        self._closing_workers.append(worker)
        finished = getattr(worker, "finished", None)
        if finished is not None:
            finished.connect(
                lambda worker=worker: self._closing_worker_finished(worker))
        worker.force_stop()
        if not worker.isRunning():
            self._closing_worker_finished(worker)

    def _closing_worker_finished(self, worker):
        if worker in self._closing_workers:
            self._closing_workers.remove(worker)
        worker.deleteLater()

    def _start_worker(self):
        if self._closing:
            return
        self.error_label.hide()
        self.status_label.setText("正在连接监控…")
        worker = self._worker_factory(self._store, self._host_id)
        worker.setParent(self)
        self._worker = worker
        worker.connected.connect(
            lambda details, worker=worker:
            self._on_connected(worker, details))
        worker.snapshot.connect(
            lambda snapshot, worker=worker:
            self._on_snapshot(worker, snapshot))
        worker.sample_error.connect(
            lambda message, count, worker=worker:
            self._on_sample_error(worker, message, count))
        worker.host_key_required.connect(
            lambda candidate, worker=worker:
            self._on_host_key_required(worker, candidate))
        worker.error_occurred.connect(
            lambda message, worker=worker:
            self._on_error(worker, message))
        worker.state_changed.connect(
            lambda text, worker=worker:
            self._on_state_changed(worker, text))
        worker.start()

    def _is_current_worker(self, worker):
        return (
            not self._closing
            and worker is not None
            and worker is self._worker
        )

    def _on_state_changed(self, worker, text):
        if self._is_current_worker(worker):
            self.status_label.setText(str(text))

    def _on_host_key_required(self, worker, candidate):
        if self._is_current_worker(worker):
            self.host_key_required.emit(candidate)

    def _on_connected(self, worker, _details):
        if not self._is_current_worker(worker):
            return
        self.status_label.setText("监控中")

    def _on_snapshot(self, worker, snapshot):
        if not self._is_current_worker(worker):
            return
        self.snapshot_received.emit(snapshot)
        self.error_label.hide()
        self.status_label.setText("监控中")
        cpu = snapshot.cpu_percent
        self.cpu_value.setText(
            "—" if cpu is None else "{:.1f}%".format(cpu))
        self.memory_value.setText(
            "{} / {}".format(
                _format_bytes(snapshot.memory_used),
                _format_bytes(snapshot.memory_total)))
        self.swap_value.setText(
            "{} / {}".format(
                _format_bytes(snapshot.swap_used),
                _format_bytes(snapshot.swap_total)))
        self.load_value.setText(
            "{:.2f}  {:.2f}  {:.2f}".format(
                snapshot.load_1, snapshot.load_5, snapshot.load_15))
        self.tasks_value.setText(
            "{} 运行 / {} 总计".format(
                snapshot.running_tasks, snapshot.total_tasks))
        self.uptime_value.setText(_format_uptime(snapshot.uptime_seconds))
        self.hostname_label.setText("主机：{}".format(snapshot.hostname))
        if snapshot.disks:
            self.disk_label.setText("\n".join(
                "磁盘 {}：{} / {}（{}）".format(
                    disk.mount_point,
                    _format_bytes(disk.used_bytes),
                    _format_bytes(disk.total_bytes),
                    "{:.0f}%".format(disk.percent),
                )
                for disk in snapshot.disks))
        else:
            self.disk_label.setText("磁盘：未返回挂载数据")
        if snapshot.networks:
            self.network_label.setText("\n".join(
                "{}：↓ {}/s  ↑ {}/s".format(
                    item["interface"],
                    _format_bytes(item["download_bytes_per_second"]),
                    _format_bytes(item["upload_bytes_per_second"]),
                )
                for item in snapshot.networks))
        else:
            self.network_label.setText("网络：没有可显示的非回环接口")

    def _on_sample_error(self, worker, message, count):
        if not self._is_current_worker(worker):
            return
        self.status_label.setText("采样异常，正在重试")
        self.error_label.setText(
            "连续采样失败 {} 次：{}".format(count, message))
        self.error_label.show()

    def _on_error(self, worker, message):
        if not self._is_current_worker(worker):
            return
        self.status_label.setText("连接失败")
        self.error_label.setText(str(message))
        self.error_label.show()

    def restart_after_host_key_trusted(self):
        self.restart()

    def cleanup(self):
        self._closing = True
        workers = []
        if self._worker is not None:
            workers.append(self._worker)
        for worker in self._closing_workers:
            if worker not in workers:
                workers.append(worker)
        self._worker = None
        self._closing_workers.clear()
        stopped = True
        for worker in workers:
            if not stop_worker(worker):
                stopped = False
                if worker not in self._closing_workers:
                    self._closing_workers.append(worker)
        return stopped


def _metric_card(layout, row, column, label, value):
    card = QFrame()
    card.setObjectName("remoteMonitorCard")
    card_layout = QVBoxLayout(card)
    card_layout.setContentsMargins(12, 10, 12, 10)
    card_layout.setSpacing(5)
    label_widget = QLabel(label)
    label_widget.setObjectName("remoteMonitorCardLabel")
    value_widget = QLabel(value)
    value_widget.setObjectName("remoteMonitorCardValue")
    card_layout.addWidget(label_widget)
    card_layout.addWidget(value_widget)
    layout.addWidget(card, row, column)
    return value_widget


def _format_bytes(value):
    amount = max(0.0, float(value or 0))
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if amount < 1024 or unit == "TiB":
            break
        amount /= 1024.0
    if unit == "B":
        return "{:.0f} B".format(amount)
    return "{:.1f} {}".format(amount, unit)


def _format_uptime(seconds):
    total = max(0, int(seconds))
    days, remainder = divmod(total, 86400)
    hours, remainder = divmod(remainder, 3600)
    minutes, _seconds = divmod(remainder, 60)
    if days:
        return "{} 天 {} 小时".format(days, hours)
    if hours:
        return "{} 小时 {} 分钟".format(hours, minutes)
    return "{} 分钟".format(minutes)


__all__ = ["LinuxMonitorPanel"]

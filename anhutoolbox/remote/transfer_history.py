# -*- coding: utf-8 -*-
"""Compact upload/download history for remote file transfers."""

import os
import time

from PySide6.QtCore import QProcess, Qt, QUrl, Signal
from PySide6.QtGui import QBrush, QColor, QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMenu,
    QMessageBox,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)


_MAX_HISTORY_RECORDS = 100
_TERMINAL_STATUSES = {"completed", "failed", "interrupted"}


class TransferHistoryPanel(QFrame):
    """Floating current-session transfer list styled like FinalShell."""

    collapsed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("remoteTransferHistoryPanel")
        self.setFixedSize(390, 270)
        self._records = {}
        self._items = {}
        self._order = []
        self._build_ui()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 9)
        root.setSpacing(6)

        header = QHBoxLayout()
        header.setSpacing(7)
        title = QLabel("传输记录")
        title.setObjectName("remoteTransferHistoryTitle")
        self.summary_label = QLabel("暂无记录")
        self.summary_label.setObjectName("remoteTransferHistorySummary")
        self.clear_button = QToolButton()
        self.clear_button.setObjectName("remoteTransferHistoryHeaderButton")
        self.clear_button.setText("清空")
        self.clear_button.setToolTip("清空已结束的传输记录")
        self.clear_button.clicked.connect(self.clear_finished)
        self.minimize_button = QToolButton()
        self.minimize_button.setObjectName(
            "remoteTransferHistorySquareButton")
        self.minimize_button.setText("—")
        self.minimize_button.setFixedSize(22, 22)
        self.minimize_button.setToolTip("收起传输记录")
        self.minimize_button.clicked.connect(self.collapsed)
        header.addWidget(title)
        header.addWidget(self.summary_label, 1)
        header.addWidget(self.clear_button)
        header.addWidget(self.minimize_button)
        root.addLayout(header)

        self.tree = QTreeWidget()
        self.tree.setObjectName("remoteTransferHistoryTree")
        self.tree.setColumnCount(3)
        self.tree.setHeaderLabels(["方向", "文件", "状态"])
        self.tree.setRootIsDecorated(False)
        self.tree.setAlternatingRowColors(False)
        self.tree.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection)
        self.tree.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tree.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.tree.setUniformRowHeights(True)
        self.tree.setIndentation(0)
        self.tree.setVerticalScrollMode(
            QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.tree.setContextMenuPolicy(
            Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(
            self._show_context_menu)
        header_view = self.tree.header()
        header_view.setStretchLastSection(False)
        header_view.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        header_view.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header_view.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        header_view.resizeSection(0, 66)
        header_view.resizeSection(2, 86)
        root.addWidget(self.tree, 1)

        self.empty_label = QLabel("暂无上传或下载记录")
        self.empty_label.setObjectName("remoteTransferHistoryEmpty")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        root.addWidget(self.empty_label, 1)

        self.detail_label = QLabel("")
        self.detail_label.setObjectName("remoteTransferHistoryDetail")
        self.detail_label.setWordWrap(True)
        self.detail_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        root.addWidget(self.detail_label)
        self._sync_summary()

        self.setStyleSheet("""
            QFrame#remoteTransferHistoryPanel {
                background: #FFFFFF;
                border: 1px solid #C9D2DC;
                border-radius: 7px;
            }
            QLabel#remoteTransferHistoryTitle {
                color: #242B34;
                font-size: 12px;
                font-weight: 700;
            }
            QLabel#remoteTransferHistorySummary {
                color: #7A8491;
                font-size: 11px;
            }
            QLabel#remoteTransferHistoryEmpty {
                color: #929BA6;
                font-size: 11px;
            }
            QLabel#remoteTransferHistoryDetail {
                color: #697481;
                font-size: 10px;
                padding-top: 2px;
            }
            QToolButton#remoteTransferHistoryHeaderButton {
                min-width: 24px;
                max-width: 42px;
                min-height: 20px;
                max-height: 20px;
                padding: 0 5px;
                border: 0;
                border-radius: 4px;
                background: transparent;
                color: #5F6A77;
                font-size: 11px;
            }
            QToolButton#remoteTransferHistoryHeaderButton:hover {
                background: #EEF2F6;
                color: #245E9B;
            }
            QToolButton#remoteTransferHistorySquareButton {
                min-width: 22px;
                max-width: 22px;
                min-height: 22px;
                max-height: 22px;
                padding: 0;
                border: 0;
                border-radius: 4px;
                background: transparent;
                color: #5F6A77;
                font-size: 11px;
            }
            QToolButton#remoteTransferHistorySquareButton:hover {
                background: #EEF2F6;
                color: #245E9B;
            }
            QTreeWidget#remoteTransferHistoryTree {
                border: 1px solid #E0E5EA;
                border-radius: 4px;
                background: #FFFFFF;
                color: #3C4652;
                selection-background-color: #E7F0FA;
                selection-color: #25313E;
                outline: 0;
            }
            QTreeWidget#remoteTransferHistoryTree::item {
                min-height: 23px;
                padding: 1px 4px;
                border-bottom: 1px solid #F0F2F4;
            }
            QTreeWidget#remoteTransferHistoryTree::item:selected {
                background: #E7F0FA;
                color: #25313E;
            }
            QTreeWidget#remoteTransferHistoryTree QHeaderView::section {
                min-height: 21px;
                padding: 2px 5px;
                border: 0;
                border-right: 1px solid #E7EAEE;
                border-bottom: 1px solid #D9E0E7;
                background: #F7F9FB;
                color: #65717E;
                font-size: 10px;
                font-weight: 600;
            }
        """)

    @property
    def records(self):
        return tuple(self._records[key] for key in self._order)

    def update_event(self, event):
        """Apply one normalized transfer event from a remote file browser."""
        if not isinstance(event, dict):
            return
        transfer_id = str(event.get("transfer_id") or "").strip()
        kind = str(event.get("kind") or "").strip()
        if not transfer_id or kind not in {
            "started",
            "progress",
            "completed",
            "failed",
            "interrupted",
        }:
            return
        now = time.time()
        record = self._records.get(transfer_id)
        if record is None:
            record = {
                "transfer_id": transfer_id,
                "direction": str(event.get("direction") or ""),
                "name": str(event.get("name") or "未命名文件"),
                "local_path": str(event.get("local_path") or ""),
                "remote_path": str(event.get("remote_path") or ""),
                "host_name": str(event.get("host_name") or ""),
                "transferred": 0,
                "total": 0,
                "status": "running",
                "message": "",
                "created_at": now,
                "updated_at": now,
            }
            self._records[transfer_id] = record
            self._order.append(transfer_id)
            item = QTreeWidgetItem(["", "", ""])
            item.setData(0, Qt.ItemDataRole.UserRole, transfer_id)
            self.tree.insertTopLevelItem(0, item)
            self._items[transfer_id] = item
        else:
            for field in (
                "direction",
                "name",
                "local_path",
                "remote_path",
                "host_name",
            ):
                value = event.get(field)
                if value not in (None, ""):
                    record[field] = str(value)

        record["updated_at"] = now
        for field in ("transferred", "total", "size"):
            if field in event:
                try:
                    record[field] = max(0, int(event[field] or 0))
                except (TypeError, ValueError):
                    pass
        if kind == "started":
            record["status"] = "running"
            record["message"] = ""
        elif kind == "progress":
            record["status"] = "running"
        elif kind == "completed":
            record["status"] = "completed"
            record["message"] = ""
            if record.get("size"):
                record["transferred"] = record["size"]
                record["total"] = record["size"]
        elif kind == "failed":
            record["status"] = "failed"
            record["message"] = str(event.get("message") or "")
        else:
            record["status"] = "interrupted"
            record["message"] = str(
                event.get("message") or "SFTP 连接已断开")

        self._update_item(record)
        self._trim_history()
        self._sync_summary()
        self.detail_label.setText(self._detail_text(record))

    def clear_finished(self):
        for transfer_id in list(self._order):
            record = self._records.get(transfer_id)
            if record is None or record["status"] not in _TERMINAL_STATUSES:
                continue
            item = self._items.pop(transfer_id, None)
            if item is not None:
                index = self.tree.indexOfTopLevelItem(item)
                if index >= 0:
                    self.tree.takeTopLevelItem(index)
            self._records.pop(transfer_id, None)
            self._order.remove(transfer_id)
        self._sync_summary()
        self._sync_empty_state()
        if not self._order:
            self.detail_label.clear()

    def remove_record(self, transfer_id):
        """Remove one finished transfer record without touching local files."""
        transfer_id = str(transfer_id or "")
        record = self._records.get(transfer_id)
        if record is None or record["status"] not in _TERMINAL_STATUSES:
            return False
        item = self._items.pop(transfer_id, None)
        if item is not None:
            index = self.tree.indexOfTopLevelItem(item)
            if index >= 0:
                self.tree.takeTopLevelItem(index)
        self._records.pop(transfer_id, None)
        self._order.remove(transfer_id)
        self._sync_summary()
        self._sync_empty_state()
        if not self._order:
            self.detail_label.clear()
        return True

    def _show_context_menu(self, position):
        item = self.tree.itemAt(position)
        if item is None:
            return
        self.tree.setCurrentItem(item)
        transfer_id = item.data(0, Qt.ItemDataRole.UserRole)
        menu = self._transfer_context_menu(str(transfer_id or ""))
        menu.exec(self.tree.viewport().mapToGlobal(position))

    def _transfer_context_menu(self, transfer_id):
        record = self._records.get(str(transfer_id or ""))
        menu = QMenu(self)

        open_action = menu.addAction("打开")
        reveal_action = menu.addAction("打开所在位置")
        menu.addSeparator()
        delete_action = menu.addAction("删除")
        clear_action = menu.addAction("清空")

        local_path = self._existing_local_path(record)
        open_action.setEnabled(
            bool(local_path) and os.path.isfile(local_path))
        open_action.triggered.connect(
            lambda: self._open_transfer_file(str(transfer_id or "")))

        reveal_action.setEnabled(bool(self._existing_parent_path(record)))
        reveal_action.triggered.connect(
            lambda: self._reveal_transfer_file(str(transfer_id or "")))

        delete_action.setEnabled(
            record is not None
            and record["status"] in _TERMINAL_STATUSES)
        delete_action.triggered.connect(
            lambda: self.remove_record(str(transfer_id or "")))

        clear_action.setEnabled(any(
            item["status"] in _TERMINAL_STATUSES
            for item in self._records.values()))
        clear_action.triggered.connect(self.clear_finished)
        return menu

    def _open_transfer_file(self, transfer_id):
        record = self._records.get(str(transfer_id or ""))
        local_path = self._existing_local_path(record)
        if not local_path or not os.path.isfile(local_path):
            QMessageBox.warning(
                self, "传输记录", "找不到该传输对应的本地文件。")
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(local_path)):
            QMessageBox.warning(
                self, "传输记录", "系统无法打开这个本地文件。")

    def _reveal_transfer_file(self, transfer_id):
        record = self._records.get(str(transfer_id or ""))
        local_path = self._existing_local_path(record)
        parent = self._existing_parent_path(record)
        if not parent:
            QMessageBox.warning(
                self, "传输记录", "找不到该传输对应的本地文件位置。")
            return
        if local_path and os.path.isfile(local_path):
            arguments = ["/select,", os.path.normpath(local_path)]
        else:
            arguments = [os.path.normpath(parent)]
        result = QProcess.startDetached("explorer.exe", arguments)
        started = result[0] if isinstance(result, tuple) else bool(result)
        if not started:
            QMessageBox.warning(
                self, "传输记录", "无法打开文件所在位置。")

    @staticmethod
    def _existing_local_path(record):
        if not record:
            return ""
        raw_path = str(record.get("local_path") or "").strip()
        if not raw_path:
            return ""
        path = os.path.abspath(os.path.expanduser(raw_path))
        return path if os.path.exists(path) else ""

    @staticmethod
    def _existing_parent_path(record):
        if not record:
            return ""
        raw_path = str(record.get("local_path") or "").strip()
        if not raw_path:
            return ""
        path = os.path.abspath(os.path.expanduser(raw_path))
        parent = path if os.path.isdir(path) else os.path.dirname(path)
        return parent if os.path.isdir(parent) else ""

    def _update_item(self, record):
        item = self._items.get(record["transfer_id"])
        if item is None:
            return
        direction = "下载" if record["direction"] == "download" else "上传"
        arrow = "↓" if record["direction"] == "download" else "↑"
        item.setText(0, "{}  {}".format(arrow, direction))
        item.setText(1, record["name"])
        item.setText(2, self._status_text(record))
        item.setToolTip(0, "{}://{}".format(
            direction, record["host_name"] or "远程主机"))
        item.setToolTip(1, self._path_tooltip(record))
        item.setToolTip(2, record["message"] or self._detail_text(record))
        color = (
            "#238553"
            if record["status"] == "completed"
            else "#B33A3A"
            if record["status"] in {"failed", "interrupted"}
            else "#245E9B"
        )
        item.setForeground(2, QBrush(QColor(color)))

    @staticmethod
    def _status_text(record):
        status = record["status"]
        if status == "completed":
            return "已完成"
        if status == "failed":
            return "失败"
        if status == "interrupted":
            return "已中断"
        total = max(0, int(record.get("total") or 0))
        transferred = max(0, int(record.get("transferred") or 0))
        if total <= 0:
            return "进行中"
        percent = min(100, max(0, round(transferred * 100 / total)))
        return "{}%".format(percent)

    @staticmethod
    def _path_tooltip(record):
        lines = []
        if record.get("remote_path"):
            lines.append("远程：{}".format(record["remote_path"]))
        if record.get("local_path"):
            lines.append("本地：{}".format(record["local_path"]))
        return "\n".join(lines) or record.get("name", "")

    @staticmethod
    def _detail_text(record):
        if record.get("message"):
            return record["message"]
        if record["direction"] == "download" and record.get("local_path"):
            return "保存到：{}".format(record["local_path"])
        if record.get("remote_path"):
            return "上传到：{}".format(record["remote_path"])
        return record.get("name", "")

    def _sync_summary(self):
        running = sum(
            1 for record in self._records.values()
            if record["status"] == "running")
        count = len(self._records)
        if running:
            text = "{} 个进行中 · {} 条".format(running, count)
        elif count:
            text = "{} 条记录".format(count)
        else:
            text = "暂无记录"
        self.summary_label.setText(text)
        self.clear_button.setEnabled(
            any(record["status"] in _TERMINAL_STATUSES
                for record in self._records.values()))
        self._sync_empty_state()

    def _sync_empty_state(self):
        empty = not self._records
        self.tree.setVisible(not empty)
        self.empty_label.setVisible(empty)

    def _trim_history(self):
        while len(self._order) > _MAX_HISTORY_RECORDS:
            removable = next((
                transfer_id for transfer_id in self._order
                if self._records[transfer_id]["status"]
                in _TERMINAL_STATUSES
            ), None)
            if removable is None:
                break
            item = self._items.pop(removable, None)
            if item is not None:
                index = self.tree.indexOfTopLevelItem(item)
                if index >= 0:
                    self.tree.takeTopLevelItem(index)
            self._order.remove(removable)
            self._records.pop(removable, None)


__all__ = ["TransferHistoryPanel"]

# -*- coding: utf-8 -*-
"""FinalShell-style remote file browser backed by the strict SFTP worker."""

from datetime import datetime
import os
import posixpath
import re

from PySide6.QtCore import QEvent, QItemSelectionModel, QSize, Qt, Signal
from PySide6.QtGui import QFont, QIcon
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QFileDialog,
    QHeaderView,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSplitter,
    QStyle,
    QStyledItemDelegate,
    QTableWidget,
    QTableWidgetItem,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..ui.ui_tokens import FONT_UI, HTTP_TABLE_STYLE
from ..ui.styles import _find_assets_dir
from .file_editor import RemoteFileEditorDialog
from .sftp import SFTPWorker
from .worker_utils import stop_worker


class _RemoteNameItemDelegate(QStyledItemDelegate):
    """Keep the inline rename editor inside the filename row."""

    def createEditor(self, parent, option, index):
        if index.column() != 0:
            return super().createEditor(parent, option, index)
        editor = QLineEdit(parent)
        editor.setObjectName("remoteSftpNameEditor")
        editor.setFrame(False)
        editor.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        editor.setTextMargins(4, 0, 4, 0)
        return editor

    def updateEditorGeometry(self, editor, option, index):
        if index.column() != 0:
            super().updateEditorGeometry(editor, option, index)
            return
        # Leave the row icon visible and start the editor at the filename text.
        editor.setGeometry(option.rect.adjusted(22, 1, -2, -1))


class RemoteFileBrowser(QWidget):
    """Browse and transfer files without exposing arbitrary shell input."""

    host_key_required = Signal(object)
    transfer_event = Signal(object)

    def __init__(
        self,
        store,
        host_id,
        parent=None,
        *,
        worker_factory=None,
    ):
        super().__init__(parent)
        self._store = store
        self._host_id = str(host_id)
        self._worker_factory = worker_factory or SFTPWorker
        self._worker = None
        self._connected = False
        self._pending = {}
        self._active_transfers = {}
        self._download_batch = None
        self._closing_workers = []
        self._current_path = "."
        self._home_path = "."
        self._navigation_generation = 0
        self._navigation_request_id = None
        self._navigation_requests = set()
        self._tree_items = {}
        self._tree_loaded_paths = set()
        self._tree_loading_paths = set()
        self._tree_request_paths = {}
        self._loading_directory = False
        self._closing = False
        self._context_menu = None
        self._drop_upload_queue = []
        self._drop_upload_active = False
        self._drop_status_before = ""
        self._drop_preview_active = False
        self._populating_table = False
        self._build_ui()
        self._configure_drop_targets()
        self._reset_directory_tree()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        toolbar_host = QWidget()
        toolbar_host.setObjectName("remoteSftpToolbar")
        toolbar = QHBoxLayout(toolbar_host)
        toolbar.setContentsMargins(7, 4, 7, 4)
        toolbar.setSpacing(5)
        self.back_button = QPushButton()
        self.back_button.setObjectName("remoteSftpIconButton")
        self.back_button.setFixedWidth(34)
        self.back_button.setIcon(QIcon(os.path.join(
            _find_assets_dir(), "remote_parent.svg")))
        self.back_button.setIconSize(QSize(16, 16))
        self.back_button.setAccessibleName("返回上级目录")
        self.back_button.setToolTip("返回上级目录")
        self.back_button.clicked.connect(self._go_up)
        self.refresh_button = QPushButton("刷新")
        self.refresh_button.clicked.connect(self.refresh)
        self.path_edit = QLineEdit()
        self.path_edit.setObjectName("remoteSftpPath")
        self.path_edit.setPlaceholderText("远程目录，例如 /opt/app")
        self.path_edit.returnPressed.connect(
            lambda: self.navigate(self.path_edit.text()))
        self.upload_button = QPushButton("上传")
        self.upload_button.clicked.connect(self._upload)
        self.download_button = QPushButton("下载")
        self.download_button.clicked.connect(self._download)
        self.edit_button = QPushButton("编辑")
        self.edit_button.setObjectName("remoteSftpEditButton")
        self.edit_button.clicked.connect(self._edit_selected)
        self.new_folder_button = QPushButton("新建文件夹")
        self.new_folder_button.clicked.connect(self._new_folder)
        self.rename_button = QPushButton("重命名")
        self.rename_button.clicked.connect(self._rename)
        self.delete_button = QPushButton("删除")
        self.delete_button.setObjectName("remoteSftpDeleteButton")
        self.delete_button.clicked.connect(self._delete_selected)
        toolbar.addWidget(self.back_button)
        toolbar.addWidget(self.path_edit, 1)
        toolbar.addWidget(self.refresh_button)
        toolbar.addWidget(self.upload_button)
        toolbar.addWidget(self.download_button)
        toolbar.addWidget(self.edit_button)
        toolbar.addWidget(self.new_folder_button)
        toolbar.addWidget(self.rename_button)
        toolbar.addWidget(self.delete_button)
        root.addWidget(toolbar_host)

        self.browser_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.browser_splitter.setObjectName("remoteSftpSplitter")
        self.browser_splitter.setChildrenCollapsible(False)
        self.browser_splitter.setHandleWidth(5)

        self.directory_tree = QTreeWidget()
        self.directory_tree.setObjectName("remoteSftpTree")
        self.directory_tree.setHeaderHidden(True)
        self.directory_tree.setMinimumWidth(145)
        self.directory_tree.setMaximumWidth(260)
        self.directory_tree.setIndentation(15)
        self.directory_tree.setRootIsDecorated(True)
        self.directory_tree.itemClicked.connect(
            self._tree_directory_clicked)
        self.directory_tree.itemExpanded.connect(
            self._tree_directory_expanded)
        self.browser_splitter.addWidget(self.directory_tree)

        self.table = QTableWidget(0, 6)
        self.table.setObjectName("remoteSftpTable")
        self.table.setHorizontalHeaderLabels(
            ["名称", "大小", "类型", "修改时间", "权限", "用户/用户组"])
        self.table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(False)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(22)
        self.table.verticalHeader().setMinimumSectionSize(20)
        table_font = self.table.font()
        table_font.setPixelSize(11)
        self.table.setFont(table_font)
        self.table.horizontalHeader().setFont(
            QFont(FONT_UI, 9, QFont.Weight.DemiBold))
        self.table.setIconSize(QSize(16, 16))
        self.table.setItemDelegateForColumn(
            0, _RemoteNameItemDelegate(self.table))
        header = self.table.horizontalHeader()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.resizeSection(1, 78)
        header.resizeSection(2, 68)
        header.resizeSection(3, 132)
        header.resizeSection(4, 92)
        header.resizeSection(5, 106)
        self.table.setStyleSheet(
            HTTP_TABLE_STYLE
            + """
            QTableWidget#remoteSftpTable {
                font-size: 11px;
                selection-background-color: #E8F0FE;
                selection-color: #1A1A1A;
            }
            QTableWidget#remoteSftpTable::item {
                padding: 1px 6px;
                border: none;
                border-bottom: 1px solid #EDF0F3;
            }
            QTableWidget#remoteSftpTable::item:hover {
                background: #F7F9FB;
            }
            QTableWidget#remoteSftpTable::item:selected {
                background: #E8F0FE;
                color: #1A1A1A;
            }
            QTableWidget#remoteSftpTable QHeaderView::section {
                padding: 4px 6px;
                font-size: 12px;
            }
            QLineEdit#remoteSftpNameEditor {
                min-height: 0px;
                padding: 0 4px;
                border: 1px solid #4B82D0;
                border-radius: 2px;
                background: #FFFFFF;
                color: #1A1A1A;
                selection-background-color: #5B91E8;
            }
            """
        )
        self.table.cellDoubleClicked.connect(self._open_row)
        self.table.itemSelectionChanged.connect(self._sync_actions)
        self.table.itemChanged.connect(self._on_name_item_changed)
        self.table.setContextMenuPolicy(
            Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(
            self._show_context_menu)
        self.browser_splitter.addWidget(self.table)
        self.browser_splitter.setStretchFactor(0, 0)
        self.browser_splitter.setStretchFactor(1, 1)
        self.browser_splitter.setSizes([170, 760])
        root.addWidget(self.browser_splitter, 1)

        footer = QHBoxLayout()
        footer.setContentsMargins(9, 4, 9, 5)
        self.status_label = QLabel("尚未连接 SFTP")
        self.status_label.setObjectName("remoteSftpStatus")
        self.progress = QProgressBar()
        self.progress.setObjectName("remoteSftpProgress")
        self.progress.setRange(0, 100)
        self.progress.setFixedWidth(180)
        self.progress.hide()
        footer.addWidget(self.status_label, 1)
        footer.addWidget(self.progress)
        root.addLayout(footer)

        self.setStyleSheet("""
            QWidget { background: #F6F8FA; color: #27303A; }
            QWidget#remoteSftpToolbar {
                background: #F0F2F4;
                border-bottom: 1px solid #D9DEE4;
            }
            QLineEdit {
                min-height: 27px; padding: 0 7px;
                border: 1px solid #D7DDE5; border-radius: 7px;
                background: #FFFFFF;
            }
            QLineEdit:focus { border-color: #70A2D8; }
            QPushButton {
                min-height: 27px; padding: 0 8px; font-size: 11px;
                border: 1px solid #D6DCE4; border-radius: 7px;
                background: #FFFFFF;
            }
            QPushButton:hover { background: #EEF3F8; }
            QPushButton:disabled { color: #A6ADB6; background: #F4F5F6; }
            QPushButton#remoteSftpDeleteButton { color: #A43E3E; }
            QPushButton#remoteSftpIconButton { padding: 0; font-size: 16px; }
            QTreeWidget#remoteSftpTree {
                border: 1px solid #D8E0E8; border-right: 0;
                border-radius: 4px; background: #FAFBFC; outline: 0;
            }
            QTreeWidget#remoteSftpTree::item {
                min-height: 20px; padding: 0 4px;
            }
            QTreeWidget#remoteSftpTree::item:selected {
                background: #DDEAF6; color: #1D5D99;
            }
            QSplitter#remoteSftpSplitter::handle {
                background: #E1E5EA;
            }
            QLabel#remoteSftpStatus { color: #687381; font-size: 12px; }
            QProgressBar {
                height: 7px; border: 0; border-radius: 3px;
                background: #E3E7EC;
            }
            QProgressBar::chunk { background: #3D86D0; border-radius: 3px; }
        """)
        self._set_connected(False)

    def _configure_drop_targets(self):
        self.setAcceptDrops(True)
        targets = (
            self.table,
            self.table.viewport(),
            self.directory_tree,
            self.directory_tree.viewport(),
        )
        for target in targets:
            target.setAcceptDrops(True)
            target.installEventFilter(self)

    def eventFilter(self, watched, event):
        event_type = event.type()
        if watched is self.table and event_type == QEvent.Type.KeyPress:
            entries = self._selected_entries()
            can_browse = self._connected and not self._loading_directory
            if event.key() == Qt.Key.Key_F2 and can_browse:
                if len(entries) == 1:
                    self._rename()
                elif len(entries) > 1:
                    self.status_label.setText("F2 一次只能重命名一个项目")
                return True
            if (
                event.key() == Qt.Key.Key_Delete
                and can_browse
                and entries
            ):
                self._delete_selected()
                return True
        if event_type == QEvent.Type.DragEnter:
            self.dragEnterEvent(event)
            return event.isAccepted()
        if event_type == QEvent.Type.DragMove:
            self.dragMoveEvent(event)
            return event.isAccepted()
        if event_type == QEvent.Type.DragLeave:
            self.dragLeaveEvent(event)
            return True
        if event_type == QEvent.Type.Drop:
            self.dropEvent(event)
            return event.isAccepted()
        return super().eventFilter(watched, event)

    def dragEnterEvent(self, event):
        paths = self._local_drop_paths(event.mimeData())
        if not self._can_accept_file_drop() or not paths:
            event.ignore()
            return
        self._show_drop_preview(paths)
        event.acceptProposedAction()

    def dragMoveEvent(self, event):
        paths = self._local_drop_paths(event.mimeData())
        if not self._can_accept_file_drop() or not paths:
            event.ignore()
            return
        if not self._drop_preview_active:
            self._show_drop_preview(paths)
        event.acceptProposedAction()

    def dragLeaveEvent(self, _event):
        self._clear_drop_preview()

    def dropEvent(self, event):
        paths = self._local_drop_paths(event.mimeData())
        self._clear_drop_preview()
        if not self._can_accept_file_drop() or not paths:
            event.ignore()
            return
        event.acceptProposedAction()
        self.upload_local_files(paths)

    def _can_accept_file_drop(self):
        return bool(
            not self._closing
            and self._connected
            and self._worker is not None
            and not self._loading_directory
        )

    @staticmethod
    def _local_drop_paths(mime_data):
        if mime_data is None or not mime_data.hasUrls():
            return []
        paths = []
        for url in mime_data.urls():
            if not url.isLocalFile():
                continue
            path = str(url.toLocalFile() or "").strip()
            if path:
                paths.append(path)
        return paths

    def _show_drop_preview(self, paths):
        if not self._drop_preview_active:
            self._drop_status_before = self.status_label.text()
            self._drop_preview_active = True
        files = sum(1 for path in paths if os.path.isfile(path))
        folders = len(paths) - files
        if files:
            message = "松开鼠标，将 {} 个文件上传到 {}".format(
                files,
                self._current_path,
            )
            if folders:
                message += "（将跳过 {} 个文件夹）".format(folders)
        else:
            message = "这里只支持拖拽本地文件，文件夹不会上传。"
        self.status_label.setText(message)

    def _clear_drop_preview(self):
        if not self._drop_preview_active:
            return
        self._drop_preview_active = False
        self.status_label.setText(self._drop_status_before)
        self._drop_status_before = ""

    def upload_local_files(self, local_paths):
        """Upload local files dropped onto the browser to the current folder."""
        if not self._can_accept_file_drop():
            return False
        files = []
        seen = set()
        folders = 0
        for raw_path in local_paths:
            path = os.path.abspath(os.fspath(raw_path))
            key = os.path.normcase(path)
            if key in seen:
                continue
            seen.add(key)
            if os.path.isfile(path):
                files.append(path)
            else:
                folders += 1
        if not files:
            QMessageBox.warning(
                self,
                "无法拖拽上传",
                "这里只支持拖拽本地文件，暂不支持直接上传文件夹。",
            )
            return False
        destination = self._current_path or "."
        self._drop_upload_queue.extend(
            (path, destination) for path in files)
        if folders:
            self.status_label.setText(
                "已跳过 {} 个文件夹，正在上传 {} 个文件…".format(
                    folders, len(files)))
        if not self._drop_upload_active:
            self._start_next_drop_upload()
        return True

    def _start_next_drop_upload(self):
        if self._drop_upload_active:
            return
        if self._closing or not self._connected:
            self._clear_drop_upload_queue()
            return
        while self._drop_upload_queue:
            local_path, destination = self._drop_upload_queue.pop(0)
            if not os.path.isfile(local_path):
                continue
            self._drop_upload_active = True
            local_name = os.path.basename(local_path)
            remote_path = posixpath.join(destination, local_name)
            self.status_label.setText(
                "正在检查远程文件 {}…".format(local_name))
            self._check_upload_collision(
                local_path,
                remote_path,
                local_name,
                on_complete=self._finish_drop_upload,
            )
            return
        self._drop_upload_active = False

    def _finish_drop_upload(self):
        self._drop_upload_active = False
        if self._closing or not self._connected:
            self._clear_drop_upload_queue()
            return
        self._start_next_drop_upload()

    def _clear_drop_upload_queue(self):
        self._drop_upload_queue.clear()
        self._drop_upload_active = False

    def _set_connected(self, connected):
        self._connected = bool(connected)
        self.path_edit.setEnabled(self._connected)
        self._sync_actions()

    def ensure_connected(self):
        if self._closing or self._connected:
            return
        worker = self._worker
        if worker is not None and worker.isRunning():
            return
        self._start_worker()

    def _start_worker(self):
        if self._closing:
            return
        previous = self._worker
        if previous is not None and previous.isRunning():
            self._retire_worker(previous)
        self._interrupt_active_transfers("SFTP 正在重新连接")
        self._clear_drop_upload_queue()
        self._pending.clear()
        self._set_connected(False)
        self.status_label.setText("正在连接 SFTP…")
        worker = self._worker_factory(self._store, self._host_id)
        worker.setParent(self)
        self._worker = worker
        worker.connected.connect(
            lambda details, worker=worker:
            self._on_connected(worker, details))
        worker.request_finished.connect(
            lambda request_id, result, worker=worker:
            self._on_request_finished(worker, request_id, result))
        worker.request_failed.connect(
            lambda request_id, message, worker=worker:
            self._on_request_failed(worker, request_id, message))
        worker.progress.connect(
            lambda request_id, sent, total, worker=worker:
            self._on_progress(worker, request_id, sent, total))
        worker.host_key_required.connect(
            lambda candidate, worker=worker:
            self._on_host_key_required(worker, candidate))
        worker.error_occurred.connect(
            lambda message, worker=worker:
            self._on_error(worker, message))
        worker.disconnected.connect(
            lambda details, worker=worker:
            self._on_disconnected(worker, details))
        worker.start()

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

    def _is_current_worker(self, worker):
        return (
            not self._closing
            and worker is not None
            and worker is self._worker
        )

    def _on_connected(self, worker, details):
        if not self._is_current_worker(worker):
            return
        self._set_connected(True)
        self.status_label.setText("已连接")
        home_path = str((details or {}).get("home_path") or ".").strip() or "."
        self._home_path = home_path
        self.navigate(home_path)

    def _on_host_key_required(self, worker, candidate):
        if self._is_current_worker(worker):
            self.host_key_required.emit(candidate)

    def _on_disconnected(self, worker, details):
        if not self._is_current_worker(worker):
            return
        self._interrupt_active_transfers("SFTP 连接已断开")
        self._clear_drop_upload_queue()
        self._set_connected(False)
        self._pending.clear()
        self._loading_directory = False
        self._navigation_request_id = None
        self._reset_directory_tree()
        summary = details.get("summary") if isinstance(details, dict) else ""
        self.status_label.setText(str(summary or "SFTP 已断开"))
        self._sync_actions()

    def _on_error(self, worker, message):
        if not self._is_current_worker(worker):
            return
        self._interrupt_active_transfers(str(message))
        self._clear_drop_upload_queue()
        self._set_connected(False)
        self._loading_directory = False
        self._navigation_request_id = None
        self._reset_directory_tree()
        self.status_label.setText(str(message))
        self._sync_actions()

    def _on_progress(self, worker, request_id, transferred, total):
        if not self._is_current_worker(worker):
            return
        if request_id not in self._pending:
            return
        if request_id in self._active_transfers:
            info = self._active_transfers[request_id]
            self._emit_transfer(
                info,
                "progress",
                transferred=transferred,
                total=total,
            )
        self.progress.show()
        percent = int(transferred * 100 / total) if total > 0 else 0
        self.progress.setValue(max(0, min(100, percent)))

    def _on_request_finished(self, worker, request_id, result):
        if not self._is_current_worker(worker):
            return
        if request_id in self._active_transfers:
            info = self._active_transfers.pop(request_id)
            size = (result or {}).get("size") if isinstance(result, dict) else 0
            self._emit_transfer(
                info,
                "completed",
                size=size,
                transferred=size,
                total=size,
            )
        request = self._pending.pop(request_id, None)
        self._navigation_requests.discard(request_id)
        tree_path = self._tree_request_paths.pop(request_id, None)
        if tree_path is not None:
            self._tree_loading_paths.discard(tree_path)
        self.progress.hide()
        if request is None:
            return
        callback, _notify_error, _on_error = request
        if callback is not None:
            callback(result)

    def _on_request_failed(self, worker, request_id, message):
        if not self._is_current_worker(worker):
            return
        if request_id in self._active_transfers:
            info = self._active_transfers.pop(request_id)
            self._emit_transfer(
                info,
                "failed",
                message=str(message),
            )
        request = self._pending.pop(request_id, None)
        was_navigation = request_id in self._navigation_requests
        self._navigation_requests.discard(request_id)
        tree_path = self._tree_request_paths.pop(request_id, None)
        if tree_path is not None:
            self._tree_loading_paths.discard(tree_path)
            item = self._tree_items.get(tree_path)
            if item is not None:
                item.setChildIndicatorPolicy(
                    QTreeWidgetItem.ChildIndicatorPolicy
                    .DontShowIndicatorWhenChildless)
            return
        self.progress.hide()
        if was_navigation and request_id != self._navigation_request_id:
            return
        self.status_label.setText(str(message))
        if request_id == self._navigation_request_id:
            self._navigation_request_id = None
            self._loading_directory = False
            self._sync_actions()
        if request is None:
            return
        _callback, notify_error, failure_callback = request
        if failure_callback is not None:
            failure_callback(str(message))
        if notify_error:
            QMessageBox.warning(self, "文件操作失败", str(message))

    def _request(
        self,
        method,
        callback,
        *args,
        notify_error=True,
        on_error=None,
        **kwargs,
    ):
        worker = self._worker
        if worker is None or not self._connected:
            return None
        try:
            request_id = method(*args, **kwargs)
        except Exception as exc:
            message = "无法提交文件操作：{}".format(exc)
            if on_error is not None:
                on_error(message)
            elif notify_error:
                QMessageBox.warning(self, "文件操作失败", message)
            return None
        self._pending[request_id] = (callback, notify_error, on_error)
        return request_id

    def _start_transfer(
        self,
        request_id,
        direction,
        name,
        *,
        local_path="",
        remote_path="",
        total=0,
    ):
        if request_id is None:
            return
        info = {
            "request_id": str(request_id),
            "direction": str(direction),
            "name": str(name or os.path.basename(
                str(local_path or remote_path)) or "未命名文件"),
            "local_path": str(local_path or ""),
            "remote_path": str(remote_path or ""),
            "total": max(0, int(total or 0)),
            "transferred": 0,
        }
        self._active_transfers[str(request_id)] = info
        self._emit_transfer(info, "started")

    def _emit_transfer(self, info, kind, **payload):
        event = dict(info)
        event["kind"] = str(kind)
        event.update(payload)
        self.transfer_event.emit(event)

    def _interrupt_active_transfers(self, message):
        if self._download_batch is not None:
            self._download_batch["cancelled"] = True
            self._download_batch = None
        if not self._active_transfers:
            return
        transfers = list(self._active_transfers.values())
        self._active_transfers.clear()
        for info in transfers:
            self._emit_transfer(
                info,
                "interrupted",
                message=str(message or "SFTP 连接已断开"),
            )

    def navigate(self, path):
        raw_path = str(path or ".").strip() or "."
        if raw_path == "~":
            raw_path = self._home_path
        elif raw_path.startswith("~/"):
            raw_path = posixpath.join(self._home_path, raw_path[2:])
        if (
            not raw_path.startswith("/")
            and self._current_path.startswith("/")
        ):
            raw_path = posixpath.join(self._current_path, raw_path)
        normalized = posixpath.normpath(raw_path)
        if normalized == "//":
            normalized = "/"
        self._navigation_generation += 1
        generation = self._navigation_generation
        self._loading_directory = True
        self._navigation_request_id = None
        self.path_edit.setText(normalized)
        self.table.setRowCount(0)
        self.status_label.setText("正在读取目录…")
        self._sync_actions()

        def loaded(entries):
            if self._closing or generation != self._navigation_generation:
                return
            self._current_path = normalized
            self._loading_directory = False
            self._navigation_request_id = None
            self._tree_loaded_paths.add(normalized)
            self._populate(entries)
            self._load_tree_ancestors(normalized)
            self.status_label.setText(
                "{} 个项目".format(len(entries)))
            self._sync_actions()

        request_id = self._request(
            self._worker.listdir,
            loaded,
            normalized,
            notify_error=False,
        )
        self._navigation_request_id = request_id
        if request_id is not None:
            self._navigation_requests.add(request_id)

    def refresh(self):
        if self._connected:
            self.navigate(self._current_path)

    def _go_up(self):
        if self._current_path in ("", ".", "/"):
            return
        self.navigate(posixpath.dirname(self._current_path) or "/")

    def _populate(self, entries):
        self._populating_table = True
        try:
            self.table.setRowCount(0)
            folder_icon = self.style().standardIcon(
                QStyle.StandardPixmap.SP_DirIcon)
            file_icon = self.style().standardIcon(
                QStyle.StandardPixmap.SP_FileIcon)
            for entry in entries:
                row = self.table.rowCount()
                self.table.insertRow(row)
                name = str(entry.name)
                name_item = QTableWidgetItem(name)
                name_item.setIcon(
                    folder_icon if entry.is_dir else file_icon)
                name_item.setData(Qt.ItemDataRole.UserRole, entry.path)
                name_item.setData(
                    Qt.ItemDataRole.UserRole + 1, entry.is_dir)
                name_item.setData(
                    Qt.ItemDataRole.UserRole + 2, entry.is_symlink)
                name_item.setToolTip(entry.path)
                name_item.setFlags(
                    name_item.flags() | Qt.ItemFlag.ItemIsEditable)
                size_item = QTableWidgetItem(
                    "" if entry.is_dir else _format_size(entry.size))
                type_text = "文件夹" if entry.is_dir else "文件"
                if entry.is_symlink:
                    type_text = "链接"
                type_item = QTableWidgetItem(type_text)
                modified_item = QTableWidgetItem(_format_time(entry.mtime))
                mode_item = QTableWidgetItem(str(entry.permissions))
                mode_item.setData(
                    Qt.ItemDataRole.UserRole, int(entry.mode))
                owner_item = QTableWidgetItem(str(entry.owner))
                for item in (
                    size_item,
                    type_item,
                    modified_item,
                    mode_item,
                    owner_item,
                ):
                    item.setFlags(
                        item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.table.setItem(row, 0, name_item)
                self.table.setItem(row, 1, size_item)
                self.table.setItem(row, 2, type_item)
                self.table.setItem(row, 3, modified_item)
                self.table.setItem(row, 4, mode_item)
                self.table.setItem(row, 5, owner_item)
        finally:
            self._populating_table = False
        self._populate_directory_tree(entries)
        self._sync_actions()

    def _populate_directory_tree(self, entries):
        self._sync_tree_directory(self._current_path, entries)

    @staticmethod
    def _normalize_tree_path(path):
        normalized = posixpath.normpath(str(path or "/").strip() or "/")
        if not normalized.startswith("/"):
            return "/"
        return "/" if normalized == "//" else normalized

    @staticmethod
    def _tree_ancestors(path):
        normalized = posixpath.normpath(str(path or "/"))
        if not normalized.startswith("/") or normalized == "/":
            return []
        parts = [part for part in normalized.split("/") if part]
        paths = []
        current = ""
        for part in parts:
            current += "/" + part
            paths.append(current)
        return paths

    def _reset_directory_tree(self):
        self.directory_tree.clear()
        self._tree_items.clear()
        self._tree_loaded_paths.clear()
        self._tree_loading_paths.clear()
        self._tree_request_paths.clear()
        root = QTreeWidgetItem(["/"])
        root.setData(0, Qt.ItemDataRole.UserRole, "/")
        root.setIcon(0, self.style().standardIcon(
            QStyle.StandardPixmap.SP_DirIcon))
        root.setToolTip(0, "/")
        root.setChildIndicatorPolicy(
            QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator)
        self.directory_tree.addTopLevelItem(root)
        self._tree_items["/"] = root
        root.setExpanded(True)

    def _ensure_tree_item(self, path):
        normalized = self._normalize_tree_path(path)
        item = self._tree_items.get(normalized)
        if item is not None:
            return item
        if normalized == "/":
            self._reset_directory_tree()
            return self._tree_items["/"]
        parent = self._ensure_tree_item(
            posixpath.dirname(normalized) or "/")
        label = posixpath.basename(normalized) or normalized
        item = QTreeWidgetItem([label])
        item.setData(0, Qt.ItemDataRole.UserRole, normalized)
        item.setIcon(0, self.style().standardIcon(
            QStyle.StandardPixmap.SP_DirIcon))
        item.setToolTip(0, normalized)
        item.setChildIndicatorPolicy(
            QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator)
        parent.addChild(item)
        self._tree_items[normalized] = item
        return item

    def _discard_tree_item(self, item):
        while item.childCount():
            self._discard_tree_item(item.child(0))
        path = item.data(0, Qt.ItemDataRole.UserRole)
        if path is not None:
            self._tree_items.pop(str(path), None)
            self._tree_loaded_paths.discard(str(path))
            self._tree_loading_paths.discard(str(path))
        parent = item.parent()
        if parent is not None:
            parent.removeChild(item)
        else:
            index = self.directory_tree.indexOfTopLevelItem(item)
            if index >= 0:
                self.directory_tree.takeTopLevelItem(index)

    def _sync_tree_directory(self, path, entries):
        normalized = self._normalize_tree_path(path)
        parent_item = self._ensure_tree_item(normalized)
        desired = {}
        for entry in entries:
            if not entry.is_dir:
                continue
            entry_path = str(entry.path or entry.name)
            if not entry_path.startswith("/"):
                entry_path = posixpath.join(normalized, entry_path)
            child_path = self._normalize_tree_path(entry_path)
            desired[child_path] = entry
        for index in range(parent_item.childCount() - 1, -1, -1):
            child = parent_item.child(index)
            child_path = self._normalize_tree_path(
                child.data(0, Qt.ItemDataRole.UserRole))
            if child_path not in desired:
                self._discard_tree_item(child)
        for child_path in sorted(desired, key=str.casefold):
            child = self._ensure_tree_item(child_path)
            if child_path not in self._tree_loaded_paths:
                child.setChildIndicatorPolicy(
                    QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator)
        if not desired:
            parent_item.setChildIndicatorPolicy(
                QTreeWidgetItem.ChildIndicatorPolicy
                .DontShowIndicatorWhenChildless)
        parent_item.setExpanded(True)

    def _request_tree_directory(self, path):
        normalized = self._normalize_tree_path(path)
        if (
            normalized in self._tree_loaded_paths
            or normalized in self._tree_loading_paths
            or not self._connected
        ):
            return
        item = self._ensure_tree_item(normalized)
        self._tree_loading_paths.add(normalized)

        def loaded(entries):
            if self._closing:
                return
            self._tree_loaded_paths.add(normalized)
            self._sync_tree_directory(normalized, entries)

        request_id = self._request(
            self._worker.listdir,
            loaded,
            normalized,
            notify_error=False,
        )
        if request_id is None:
            self._tree_loading_paths.discard(normalized)
            item.setChildIndicatorPolicy(
                QTreeWidgetItem.ChildIndicatorPolicy
                .DontShowIndicatorWhenChildless)
            return
        self._tree_request_paths[request_id] = normalized

    def _load_tree_ancestors(self, path):
        self._request_tree_directory("/")
        for ancestor in self._tree_ancestors(path):
            if ancestor != path:
                self._request_tree_directory(ancestor)

    def _tree_directory_expanded(self, item):
        path = item.data(0, Qt.ItemDataRole.UserRole)
        if path is not None:
            self._request_tree_directory(str(path))

    def _tree_directory_clicked(self, item, _column):
        path = item.data(0, Qt.ItemDataRole.UserRole)
        if path is None:
            return
        normalized = self._normalize_tree_path(path)
        if normalized != self._current_path:
            self.navigate(normalized)

    def _entry_for_row(self, row):
        row = int(row)
        if row < 0:
            return None
        item = self.table.item(row, 0)
        if item is None:
            return None
        mode_item = self.table.item(row, 4)
        mode_value = (
            mode_item.data(Qt.ItemDataRole.UserRole)
            if mode_item is not None else None
        )
        return {
            "path": str(item.data(Qt.ItemDataRole.UserRole)),
            "name": item.text().split("] ", 1)[-1],
            "is_dir": bool(
                item.data(Qt.ItemDataRole.UserRole + 1)),
            "is_symlink": bool(
                item.data(Qt.ItemDataRole.UserRole + 2)),
            "mode": (
                int(mode_value) if isinstance(mode_value, int) else None
            ),
        }

    def _selected_entries(self):
        rows = sorted({
            int(index.row())
            for index in self.table.selectionModel().selectedRows(0)
        })
        if not rows and self.table.currentRow() >= 0:
            rows = [self.table.currentRow()]
        entries = []
        for row in rows:
            entry = self._entry_for_row(row)
            if entry is not None:
                entries.append(entry)
        return entries

    def _selected_entry(self):
        entries = self._selected_entries()
        return entries[0] if entries else None

    def _sync_actions(self):
        entries = self._selected_entries() if self.table.rowCount() else []
        selected = entries[0] if len(entries) == 1 else None
        can_browse = self._connected and not self._loading_directory
        can_download = (
            can_browse
            and bool(entries)
            and self._download_batch is None
            and all(not entry["is_dir"] for entry in entries)
        )
        self.refresh_button.setEnabled(can_browse)
        self.upload_button.setEnabled(can_browse)
        self.new_folder_button.setEnabled(can_browse)
        self.back_button.setEnabled(can_browse)
        self.download_button.setEnabled(can_download)
        if len(entries) > 1 and not all(
            not entry["is_dir"] for entry in entries
        ):
            self.download_button.setToolTip(
                "批量下载仅支持文件，请取消选择文件夹。")
        elif len(entries) > 1:
            self.download_button.setToolTip(
                "选择目标文件夹并下载所选全部文件。")
        else:
            self.download_button.setToolTip("下载当前文件。")
        self.edit_button.setEnabled(
            can_browse and selected is not None
            and not selected["is_dir"])
        self.rename_button.setEnabled(
            can_browse and selected is not None)
        self.delete_button.setEnabled(
            can_browse and bool(entries))

    def _open_selected(self):
        entry = self._selected_entry()
        if entry is None:
            return
        if entry["is_dir"]:
            self.navigate(entry["path"])
        else:
            self._open_file_editor(entry)

    def _open_row(self, row, _column):
        self.table.setCurrentCell(row, 0)
        self._open_selected()

    def _edit_selected(self):
        entry = self._selected_entry()
        if entry is None or entry["is_dir"]:
            return
        self._open_file_editor(entry)

    def _open_file_editor(self, entry):
        if not self._connected or self._worker is None:
            return
        dialog = RemoteFileEditorDialog(
            entry["path"],
            entry["name"],
            read_request=self._editor_read_request,
            write_request=self._editor_write_request,
            parent=self.window(),
        )
        dialog.exec()

    def _editor_read_request(self, path, on_success, on_error):
        if self._closing or not self._connected or self._worker is None:
            on_error("SFTP 尚未连接。")
            return None
        return self._request(
            self._worker.read_text,
            on_success,
            path,
            notify_error=False,
            on_error=on_error,
        )

    def _editor_write_request(self, path, text, on_success, on_error):
        if self._closing or not self._connected or self._worker is None:
            on_error("SFTP 尚未连接。")
            return None
        return self._request(
            self._worker.write_text,
            on_success,
            path,
            text,
            notify_error=False,
            on_error=on_error,
        )

    def _show_context_menu(self, position):
        index = self.table.indexAt(position)
        if index.isValid():
            selected_rows = {
                selected.row()
                for selected in self.table.selectionModel().selectedRows(0)
            }
            if index.row() not in selected_rows:
                self.table.clearSelection()
                self.table.selectRow(index.row())
            self.table.selectionModel().setCurrentIndex(
                self.table.model().index(index.row(), 0),
                QItemSelectionModel.SelectionFlag.NoUpdate,
            )
        else:
            self.table.clearSelection()
            self.table.setCurrentCell(-1, -1)
        self._sync_actions()
        menu = self._build_context_menu()
        self._context_menu = menu
        menu.exec(self.table.viewport().mapToGlobal(position))

    def _build_context_menu(self):
        entries = self._selected_entries()
        entry = entries[0] if len(entries) == 1 else None
        menu = QMenu(self.table)
        menu.setObjectName("remoteSftpContextMenu")
        add = menu.addAction
        refresh_action = add("刷新", self.refresh)
        open_action = edit_action = download_action = None
        if entry is not None:
            menu.addSeparator()
            open_action = add("打开", self._open_selected)
            edit_action = add("编辑", self._edit_selected)
            download_action = add("下载…", self._download)
        elif len(entries) > 1:
            menu.addSeparator()
            download_action = add(
                "下载所选 {} 项…".format(len(entries)),
                self._download,
            )
        upload_action = add("上传…", self._upload)
        copy_action = add("复制路径", self._copy_selected_path)
        menu.addSeparator()
        folder_action = add("新建文件夹…", self._new_folder)
        rename_action = add("重命名…", self._rename)
        permission_action = add("文件权限…", self._change_permissions)
        menu.addSeparator()
        delete_text = (
            "删除所选 {} 项…".format(len(entries))
            if len(entries) > 1
            else "删除"
        )
        delete_action = add(delete_text, self._delete_selected)
        can_browse = self._connected and not self._loading_directory
        has_entry = entry is not None
        has_single_entry = len(entries) == 1
        is_file = has_single_entry and not entry["is_dir"]
        can_download = (
            can_browse
            and bool(entries)
            and self._download_batch is None
            and all(not item["is_dir"] for item in entries)
        )
        refresh_action.setEnabled(can_browse)
        upload_action.setEnabled(can_browse)
        folder_action.setEnabled(can_browse)
        copy_action.setEnabled(has_entry)
        rename_action.setEnabled(can_browse and has_single_entry)
        permission_action.setEnabled(can_browse and has_single_entry)
        delete_action.setEnabled(can_browse and bool(entries))
        if open_action is not None:
            open_action.setEnabled(can_browse)
            edit_action.setEnabled(can_browse and is_file)
        if download_action is not None:
            download_action.setEnabled(can_download)
            if len(entries) > 1 and any(
                item["is_dir"] for item in entries
            ):
                download_action.setToolTip(
                    "批量下载仅支持文件，请取消选择文件夹。")
        return menu

    def _copy_selected_path(self):
        entry = self._selected_entry()
        if entry is not None:
            QApplication.clipboard().setText(entry["path"])
            self.status_label.setText("已复制远程路径")

    def _change_permissions(self):
        entry = self._selected_entry()
        if entry is None:
            return
        mode_value = entry.get("mode")
        initial = (
            format(int(mode_value) & 0o7777, "o")
            if isinstance(mode_value, int) else "755"
        )
        value, accepted = QInputDialog.getText(
            self,
            "修改文件权限",
            "八进制权限（例如 644、755）：",
            text=initial,
        )
        if not accepted:
            return
        raw = str(value or "").strip()
        try:
            mode = int(raw, 8)
        except ValueError:
            mode = -1
        if mode < 0 or mode > 0o7777:
            QMessageBox.warning(
                self,
                "权限无效",
                "请输入 0 到 7777 之间的八进制权限。",
            )
            return
        self._request(
            self._worker.chmod,
            lambda _result: self.refresh(),
            entry["path"],
            mode,
        )

    def _upload(self):
        if not self._connected or self._loading_directory:
            return
        local_path, _filter = QFileDialog.getOpenFileName(
            self, "选择要上传的文件")
        if not local_path:
            return
        local_name = os.path.basename(local_path)
        remote_path = posixpath.join(
            self._current_path, local_name)
        navigation_generation = self._navigation_generation
        self._check_upload_collision(
            local_path,
            remote_path,
            local_name,
            navigation_generation=navigation_generation,
        )

    def _check_upload_collision(
        self,
        local_path,
        remote_path,
        local_name,
        *,
        navigation_generation=None,
        on_complete=None,
    ):
        completed = False

        def finish():
            nonlocal completed
            if completed:
                return
            completed = True
            if on_complete is not None:
                on_complete()

        def checked(existing):
            if (
                self._closing
                or (
                    navigation_generation is not None
                    and navigation_generation != self._navigation_generation
                )
            ):
                finish()
                return
            if existing is not None:
                if existing.is_dir:
                    QMessageBox.warning(
                        self,
                        "无法上传",
                        "远端存在同名文件夹，不能覆盖。",
                    )
                    finish()
                    return
                result = QMessageBox.question(
                    self,
                    "覆盖远程文件",
                    "远程目录中已存在“{}”，确定覆盖吗？".format(
                        local_name),
                    QMessageBox.StandardButton.Yes
                    | QMessageBox.StandardButton.Cancel,
                    QMessageBox.StandardButton.Cancel,
                )
                if result != QMessageBox.StandardButton.Yes:
                    finish()
                    return
            request_id = self._upload_to(
                local_path,
                remote_path,
                local_name,
                on_complete=finish,
                notify_error=on_complete is None,
            )
            if request_id is None:
                finish()

        request_id = self._request(
            self._worker.stat_optional,
            checked,
            remote_path,
            notify_error=on_complete is None,
            on_error=(
                (lambda _message: finish())
                if on_complete is not None
                else None
            ),
        )
        if request_id is None:
            finish()

    def _upload_to(
        self,
        local_path,
        remote_path,
        local_name,
        *,
        on_complete=None,
        notify_error=True,
    ):
        self.status_label.setText("正在上传 {}…".format(
            local_name))

        def finished(result):
            self._upload_finished(result)
            if on_complete is not None:
                on_complete()

        request_id = self._request(
            self._worker.upload,
            finished,
            local_path,
            remote_path,
            notify_error=notify_error,
            on_error=(
                (lambda _message: on_complete())
                if on_complete is not None
                else None
            ),
        )
        self._start_transfer(
            request_id,
            "upload",
            local_name,
            local_path=local_path,
            remote_path=remote_path,
            total=self._safe_file_size(local_path),
        )
        return request_id

    def _upload_finished(self, result):
        local_path = str((result or {}).get("local_path") or "")
        if local_path:
            self.status_label.setText(
                "上传完成：{}".format(os.path.basename(local_path)))
        else:
            self.status_label.setText("上传完成")
        self.refresh()

    def _download(self):
        entries = self._selected_entries()
        if not entries or self._download_batch is not None:
            return
        if not self._connected or self._worker is None:
            self.status_label.setText("SFTP 尚未连接。")
            return
        if any(entry["is_dir"] for entry in entries):
            if len(entries) > 1:
                self.status_label.setText(
                    "批量下载仅支持文件，请取消选择文件夹。")
            return
        if len(entries) > 1:
            self._download_selected_files(entries)
            return
        entry = entries[0]
        local_path, _filter = QFileDialog.getSaveFileName(
            self,
            "保存远程文件",
            entry["name"],
        )
        if not local_path:
            return
        local_path = self._usable_download_path(local_path)
        self.status_label.setText("正在下载 {}…".format(entry["name"]))
        request_id = self._request(
            self._worker.download,
            self._download_finished,
            entry["path"],
            local_path,
        )
        self._start_transfer(
            request_id,
            "download",
            entry["name"],
            local_path=local_path,
            remote_path=entry["path"],
        )

    def _download_selected_files(self, entries):
        directory = QFileDialog.getExistingDirectory(
            self,
            "选择下载文件夹",
        )
        if not directory:
            return
        directory = os.path.abspath(directory)
        targets = self._batch_download_targets(entries, directory)
        state = {
            "total": len(targets),
            "finished": 0,
            "succeeded": 0,
            "failures": [],
            "completed": set(),
            "cancelled": False,
        }
        self._download_batch = state
        self._sync_actions()
        self.status_label.setText(
            "正在下载所选 {} 个文件…".format(len(targets)))
        for index, (entry, local_path) in enumerate(targets):
            if self._download_batch is not state:
                break

            def succeeded(
                _result=None,
                index=index,
                name=entry["name"],
            ):
                self._complete_download_batch_item(state, index, name)

            def failed(
                message,
                index=index,
                name=entry["name"],
            ):
                self._complete_download_batch_item(
                    state, index, name, str(message))

            request_id = self._request(
                self._worker.download,
                succeeded,
                entry["path"],
                local_path,
                notify_error=False,
                on_error=failed,
            )
            if request_id is None:
                failed("无法提交下载请求。")
                continue
            self._start_transfer(
                request_id,
                "download",
                entry["name"],
                local_path=local_path,
                remote_path=entry["path"],
            )

    def _complete_download_batch_item(
        self,
        state,
        index,
        name,
        error="",
    ):
        if state.get("cancelled") or index in state["completed"]:
            return
        state["completed"].add(index)
        state["finished"] += 1
        if error:
            state["failures"].append((name, error))
        else:
            state["succeeded"] += 1
        if state["finished"] < state["total"]:
            return
        if self._download_batch is state:
            self._download_batch = None
        self._sync_actions()
        if not state["failures"]:
            self.status_label.setText(
                "已下载所选 {} 个文件".format(state["succeeded"]))
            return
        summary = "批量下载完成：成功 {} 个，失败 {} 个".format(
            state["succeeded"],
            len(state["failures"]),
        )
        self.status_label.setText(summary)
        lines = [
            "{}：{}".format(name, message)
            for name, message in state["failures"][:5]
        ]
        remaining = len(state["failures"]) - len(lines)
        if remaining > 0:
            lines.append("另有 {} 个文件下载失败。".format(remaining))
        QMessageBox.warning(
            self,
            "部分文件下载失败",
            "{}\n\n{}".format(summary, "\n".join(lines)),
        )

    @classmethod
    def _batch_download_targets(cls, entries, directory):
        targets = []
        reserved = set()
        for entry in entries:
            name = cls._safe_download_file_name(entry["name"])
            target = os.path.abspath(os.path.join(directory, name))
            if os.path.exists(target) or (
                os.path.normcase(target) in reserved
            ):
                target = cls._next_copy_path(target, reserved)
            reserved.add(os.path.normcase(target))
            targets.append((entry, target))
        return targets

    @staticmethod
    def _safe_download_file_name(name):
        value = str(name or "").replace("\\", "/").rsplit("/", 1)[-1]
        value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", value)
        value = value.strip().rstrip(" .")
        if not value or value in (".", ".."):
            return "未命名文件"
        return value

    def _download_finished(self, result):
        local_path = str((result or {}).get("local_path") or "")
        if local_path:
            self.status_label.setText(
                "下载完成：{}".format(os.path.basename(local_path)))
        else:
            self.status_label.setText("下载完成")

    @staticmethod
    def _safe_file_size(path):
        try:
            return max(0, int(os.path.getsize(path)))
        except OSError:
            return 0

    def _usable_download_path(self, local_path):
        local_path = os.path.abspath(os.fspath(local_path))
        if not os.path.exists(local_path) or self._target_is_writable(local_path):
            return local_path
        alternative = self._next_copy_path(local_path)
        QMessageBox.information(
            self,
            "目标文件无法覆盖",
            "目标文件可能正被其他程序占用，或文件为只读。\n\n"
            "本次将另存为：\n{}".format(alternative),
        )
        return alternative

    @staticmethod
    def _target_is_writable(path):
        try:
            with open(path, "r+b"):
                return True
        except OSError:
            return False

    @staticmethod
    def _next_copy_path(path, reserved=None):
        directory, filename = os.path.split(path)
        stem, extension = os.path.splitext(filename)
        reserved_paths = {
            os.path.normcase(os.path.abspath(candidate))
            for candidate in (reserved or ())
        }
        match = re.match(r"^(.*) \((\d+)\)$", stem)
        if match is not None:
            base = match.group(1)
            number = int(match.group(2)) + 1
        else:
            base = stem
            number = 1
        while True:
            candidate = os.path.join(
                directory, "{} ({}){}".format(base, number, extension))
            normalized = os.path.normcase(os.path.abspath(candidate))
            if (
                not os.path.exists(candidate)
                and normalized not in reserved_paths
            ):
                return candidate
            number += 1

    def _new_folder(self):
        name, accepted = QInputDialog.getText(
            self, "新建远程文件夹", "文件夹名称：")
        name = str(name or "").strip()
        if not accepted or not name:
            return
        if "/" in name or "\\" in name or name in (".", ".."):
            QMessageBox.warning(self, "名称无效", "请输入单个文件夹名称。")
            return
        path = posixpath.join(self._current_path, name)
        self._request(
            self._worker.mkdir,
            lambda _result: self.refresh(),
            path,
            0o755,
        )

    def _rename(self):
        entries = self._selected_entries()
        if len(entries) != 1:
            if len(entries) > 1:
                self.status_label.setText("一次只能重命名一个项目")
            return
        row = self.table.currentRow()
        item = self.table.item(row, 0)
        if item is None:
            return
        self.table.setCurrentCell(row, 0)
        self.table.editItem(item)

    def _on_name_item_changed(self, item):
        if self._populating_table or item.column() != 0:
            return
        path = str(item.data(Qt.ItemDataRole.UserRole) or "")
        original_name = posixpath.basename(path)
        new_name = str(item.text() or "").strip()
        if new_name == original_name:
            return

        self.table.blockSignals(True)
        try:
            item.setText(original_name)
        finally:
            self.table.blockSignals(False)

        if (
            not new_name
            or new_name in (".", "..")
            or "/" in new_name
            or "\\" in new_name
            or "\x00" in new_name
        ):
            self.status_label.setText(
                "名称无效：请输入单个文件或文件夹名称。")
            return
        if not path or not self._connected:
            return
        destination = posixpath.join(posixpath.dirname(path), new_name)
        self._request(
            self._worker.rename,
            lambda _result: self.refresh(),
            path,
            destination,
            on_error=lambda _message: self.refresh(),
        )

    def _delete(self):
        self._delete_selected()

    def _delete_selected(self):
        entries = self._selected_entries()
        if not entries:
            return
        if len(entries) == 1:
            entry = entries[0]
            label = "文件夹" if entry["is_dir"] else "文件"
            title = "删除远程{}".format(label)
            message = "确定永久删除远程{}“{}”吗？".format(
                label, entry["name"])
        else:
            names = "、".join(entry["name"] for entry in entries[:8])
            if len(entries) > 8:
                names += " 等 {} 个项目".format(len(entries))
            title = "删除远程项目"
            message = (
                "确定永久删除选中的 {} 个项目吗？\n\n{}"
                .format(len(entries), names)
            )
        result = QMessageBox.question(
            self,
            title,
            message,
            QMessageBox.StandardButton.Yes
            | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if result != QMessageBox.StandardButton.Yes:
            return
        remaining = len(entries)
        completed = set()

        def finish_one(index):
            nonlocal remaining
            if index in completed:
                return
            completed.add(index)
            remaining -= 1
            if remaining <= 0:
                self.refresh()

        for index, entry in enumerate(entries):
            done = (
                lambda _result=None, index=index:
                finish_one(index)
            )
            request_id = self._request(
                self._worker.remove,
                done,
                entry["path"],
                is_dir=entry["is_dir"],
                on_error=done,
            )
            if request_id is None:
                finish_one(index)

    def restart_after_host_key_trusted(self):
        self._start_worker()

    def cleanup(self):
        self._closing = True
        self._clear_drop_preview()
        self._clear_drop_upload_queue()
        self._interrupt_active_transfers("远程会话已关闭")
        self._pending.clear()
        self._navigation_requests.clear()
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


def _format_size(value):
    size = max(0, int(value or 0))
    units = ("B", "KiB", "MiB", "GiB", "TiB")
    amount = float(size)
    unit = units[0]
    for unit in units:
        if amount < 1024 or unit == units[-1]:
            break
        amount /= 1024.0
    if unit == "B":
        return "{} {}".format(size, unit)
    return "{:.1f} {}".format(amount, unit)


def _format_time(value):
    try:
        timestamp = float(value)
    except (TypeError, ValueError):
        return ""
    if timestamp <= 0:
        return ""
    return datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M")


__all__ = ["RemoteFileBrowser"]

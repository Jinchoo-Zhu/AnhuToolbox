# -*- coding: utf-8 -*-
"""Reusable command editor for an active remote terminal session."""

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)


_COMMAND_ROLE = Qt.ItemDataRole.UserRole


class CommandLibraryPanel(QWidget):
    """Bottom command drawer that sends reviewed text to the active session."""

    command_requested = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("remoteCommandPanel")
        self._connected = False
        self._session_name = "当前会话"
        self._build_ui()
        self.set_connected(False)

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 9)
        root.setSpacing(7)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        title = QLabel("命令")
        title.setObjectName("remoteCommandTitle")
        self.hint_label = QLabel("双击左侧命令可填入编辑器")
        self.hint_label.setObjectName("remoteCommandHint")
        toolbar.addWidget(title)
        toolbar.addWidget(self.hint_label)
        toolbar.addStretch()
        self.connection_label = QLabel("未连接")
        self.connection_label.setObjectName("remoteCommandConnection")
        toolbar.addWidget(self.connection_label)
        root.addLayout(toolbar)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setObjectName("remoteCommandSplitter")
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(1)

        self.command_tree = QTreeWidget()
        self.command_tree.setObjectName("remoteCommandTree")
        self.command_tree.setHeaderHidden(True)
        self.command_tree.setRootIsDecorated(True)
        self.command_tree.setIndentation(14)
        self.command_tree.setMinimumWidth(150)
        self.command_tree.setMaximumWidth(260)
        self.command_tree.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.command_tree.itemDoubleClicked.connect(
            self._load_command_item)
        self._populate_commands()
        splitter.addWidget(self.command_tree)

        editor_frame = QFrame()
        editor_frame.setObjectName("remoteCommandEditorFrame")
        editor_layout = QVBoxLayout(editor_frame)
        editor_layout.setContentsMargins(0, 0, 0, 0)
        editor_layout.setSpacing(6)

        self.editor = QPlainTextEdit()
        self.editor.setObjectName("remoteCommandEditor")
        self.editor.setPlaceholderText(
            "输入要发送到当前 SSH 会话的命令，支持多行。")
        self.editor.setLineWrapMode(
            QPlainTextEdit.LineWrapMode.NoWrap)
        fixed_font = QFontDatabase.systemFont(
            QFontDatabase.SystemFont.FixedFont)
        fixed_font.setPointSize(10)
        self.editor.setFont(fixed_font)
        editor_layout.addWidget(self.editor, 1)

        footer = QHBoxLayout()
        footer.setSpacing(8)
        self.target_label = QLabel("发送到 [当前会话]")
        self.target_label.setObjectName("remoteCommandTarget")
        self.send_button = QPushButton("发送")
        self.send_button.setObjectName("remoteCommandSend")
        self.send_button.setMinimumWidth(86)
        self.send_button.setDefault(True)
        self.send_button.clicked.connect(self.send_current_text)
        footer.addWidget(self.target_label)
        footer.addStretch()
        footer.addWidget(self.send_button)
        editor_layout.addLayout(footer)
        splitter.addWidget(editor_frame)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([190, 780])
        root.addWidget(splitter, 1)

        self.setStyleSheet("""
            QWidget#remoteCommandPanel {
                background: #FFFFFF; color: #28313C;
            }
            QLabel#remoteCommandTitle {
                color: #202833; font-size: 13px; font-weight: 650;
            }
            QLabel#remoteCommandHint {
                color: #8A94A1; font-size: 11px;
            }
            QLabel#remoteCommandConnection {
                color: #687482; background: #F3F5F7;
                border-radius: 8px; padding: 2px 8px; font-size: 11px;
            }
            QLabel#remoteCommandConnection[connected="true"] {
                color: #216E48; background: #EAF7F0;
            }
            QTreeWidget#remoteCommandTree {
                border: 1px solid #E1E6EB; border-radius: 6px;
                background: #FAFBFC; outline: 0;
                padding: 4px; show-decoration-selected: 0;
            }
            QTreeWidget#remoteCommandTree::item {
                min-height: 25px; border-radius: 4px;
                color: #46515E;
            }
            QTreeWidget#remoteCommandTree::item:hover {
                background: #EEF3F7;
            }
            QTreeWidget#remoteCommandTree::item:selected {
                background: #E5F0FB; color: #1E5E9E;
            }
            QFrame#remoteCommandEditorFrame {
                border: 1px solid #E1E6EB; border-radius: 6px;
                background: #FFFFFF;
            }
            QPlainTextEdit#remoteCommandEditor {
                border: 0; background: #FFFFFF; color: #202830;
                selection-background-color: #CFE4F8;
                padding: 7px 9px;
            }
            QLabel#remoteCommandTarget {
                color: #6B7683; font-size: 11px; padding-left: 9px;
            }
            QPushButton#remoteCommandSend {
                min-height: 30px; padding: 0 16px;
                border: 1px solid #2E73BE; border-radius: 6px;
                background: #3478C5; color: #FFFFFF;
                font-weight: 600;
            }
            QPushButton#remoteCommandSend:hover {
                background: #2F70B8;
            }
            QPushButton#remoteCommandSend:disabled {
                background: #BCC5CF; border-color: #BCC5CF;
                color: #F6F8FA;
            }
            QSplitter#remoteCommandSplitter::handle {
                background: #EEF1F4;
            }
        """)

    def _populate_commands(self):
        root = QTreeWidgetItem(["默认分类"])
        self.command_tree.addTopLevelItem(root)
        root.setExpanded(True)
        categories = {
            "系统状态": [
                ("查看系统信息", "uname -a"),
                ("查看运行时间", "uptime"),
                ("查看内存", "free -h"),
                ("查看磁盘占用", "df -h"),
            ],
            "目录与文件": [
                ("查看当前目录", "pwd"),
                ("列出目录内容", "ls -lah"),
                ("查看目录大小", "du -sh * | sort -h"),
            ],
            "网络": [
                ("查看网络地址", "ip addr"),
                ("查看监听端口", "ss -tulpn"),
            ],
            "日志": [
                ("查看系统日志", "journalctl -n 100 --no-pager"),
                ("查看 Syslog", "tail -n 100 /var/log/syslog"),
            ],
        }
        for category_name, commands in categories.items():
            category = QTreeWidgetItem([category_name])
            root.addChild(category)
            for label, command in commands:
                item = QTreeWidgetItem([label])
                item.setData(0, _COMMAND_ROLE, command)
                item.setToolTip(0, command)
                category.addChild(item)
            category.setExpanded(True)

    def _load_command_item(self, item, _column):
        command = item.data(0, _COMMAND_ROLE)
        if not command:
            return
        self.editor.setPlainText(str(command))
        self.editor.setFocus()

    @staticmethod
    def normalize_command(text):
        """Convert editor line endings to the CR sequence terminals expect."""
        normalized = str(text).replace("\r\n", "\n").replace("\r", "\n")
        normalized = normalized.strip("\n")
        if not normalized.strip():
            return ""
        return normalized.replace("\n", "\r") + "\r"

    def command_text(self):
        return self.normalize_command(self.editor.toPlainText())

    def send_current_text(self):
        command = self.command_text()
        if not command or not self._connected:
            return
        self.command_requested.emit(command)

    def set_connected(self, connected):
        self._connected = bool(connected)
        self.send_button.setEnabled(self._connected)
        self.connection_label.setText(
            "已连接" if self._connected else "未连接")
        self.connection_label.setProperty(
            "connected", "true" if self._connected else "false")
        self.connection_label.style().unpolish(self.connection_label)
        self.connection_label.style().polish(self.connection_label)

    def set_session_name(self, name):
        self._session_name = str(name).strip() or "当前会话"
        self.target_label.setText(
            "发送到 [{}]".format(self._session_name))

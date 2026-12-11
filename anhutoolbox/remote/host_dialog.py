# -*- coding: utf-8 -*-
"""Create and edit saved SSH and Windows Remote Desktop hosts."""

import os

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QWidget,
    QVBoxLayout,
)

from ..styles import _find_assets_dir
from .store import (
    RemoteCredentials,
    RemoteHostInput,
    RemoteStoreError,
)


class RemoteHostDialog(QDialog):
    """Host editor with masked secrets and explicit reveal controls."""

    def __init__(
            self, store, parent=None, *, host=None, connection_type="ssh"):
        super().__init__(parent)
        self._store = store
        self._host = host
        self._connection_type = (
            host.connection_type
            if host is not None
            else str(connection_type or "ssh").strip().lower()
        )
        if self._connection_type not in {"ssh", "rdp"}:
            self._connection_type = "ssh"
        self._existing = RemoteCredentials(auth_type="password")
        self.saved_host = None
        self.setWindowTitle("编辑远程主机" if host else "新建远程主机")
        self.setModal(True)
        self.setMinimumWidth(520)
        self._build_ui()
        self._load_existing()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 22, 24, 20)
        root.setSpacing(16)

        if self._connection_type == "rdp":
            title_text = "编辑远程桌面主机" if self._host else "添加远程桌面主机"
            subtitle_text = (
                "连接时打开 Windows 自带远程桌面客户端；密码使用 Windows "
                "DPAPI 加密保存，并仅写入短时删除的 RDP 配置文件。")
        else:
            title_text = "编辑 SSH 主机" if self._host else "添加 SSH 主机"
            subtitle_text = (
                "登录凭据使用 Windows DPAPI 加密；首次连接会固定服务器"
                "主机密钥。")
        title = QLabel(title_text)
        title.setObjectName("remoteDialogTitle")
        subtitle = QLabel(subtitle_text)
        subtitle.setObjectName("remoteDialogSubtitle")
        subtitle.setWordWrap(True)
        root.addWidget(title)
        root.addWidget(subtitle)

        form = QFormLayout()
        self._form = form
        form.setHorizontalSpacing(18)
        form.setVerticalSpacing(12)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("例如：生产服务器")
        self.name_edit.setMaxLength(80)

        self.group_combo = QComboBox()
        self.group_combo.setEditable(True)
        self.group_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        groups = sorted({
            host.group_name for host in self._store.list_hosts()
            if host.group_name
        })
        self.group_combo.addItems(groups or ["默认分组"])

        self.hostname_edit = QLineEdit()
        self.hostname_edit.setPlaceholderText("IP、域名或 IPv6 地址")
        self.hostname_edit.setMaxLength(255)
        self.port_spin = QSpinBox()
        self.port_spin.setRange(1, 65535)
        self.port_spin.setValue(3389 if self._connection_type == "rdp" else 22)
        self.port_spin.setMinimumWidth(100)
        host_row = QHBoxLayout()
        host_row.setSpacing(8)
        host_row.addWidget(self.hostname_edit, 1)
        host_row.addWidget(self.port_spin)

        self.username_edit = QLineEdit()
        self.username_edit.setPlaceholderText(
            "Windows 用户名" if self._connection_type == "rdp" else "root")
        self.username_edit.setMaxLength(128)

        self.auth_combo = QComboBox()
        self.auth_combo.addItem("密码认证", "password")
        self.auth_combo.addItem("私钥认证", "private_key")
        self.auth_combo.addItem("SSH Agent", "agent")

        self.password_edit = QLineEdit()
        self.password_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.password_edit.setPlaceholderText("输入密码")
        self.password_toggle_action = self._add_password_toggle(
            self.password_edit)

        self.private_key_edit = QLineEdit()
        self.private_key_edit.setPlaceholderText("选择 OpenSSH / PEM 私钥文件")
        self.private_key_button = QPushButton("浏览…")
        self.private_key_button.setObjectName("remoteBrowseButton")
        self.private_key_button.clicked.connect(self._browse_private_key)
        self.private_key_button.setFixedWidth(78)
        key_container = QWidget()
        key_row = QHBoxLayout()
        key_row.setContentsMargins(0, 0, 0, 0)
        key_row.setSpacing(8)
        key_container.setLayout(key_row)
        key_row.addWidget(self.private_key_edit, 1)
        key_row.addWidget(self.private_key_button)

        self.passphrase_edit = QLineEdit()
        self.passphrase_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.passphrase_edit.setPlaceholderText("私钥口令；没有口令则留空")
        self.passphrase_toggle_action = self._add_password_toggle(
            self.passphrase_edit)

        self.favorite_check = QCheckBox("收藏到分组顶部")
        self.note_edit = QLineEdit()
        self.note_edit.setPlaceholderText("可选备注")
        self.note_edit.setMaxLength(500)

        self._rows = [
            ("名称", self.name_edit),
            ("分组", self.group_combo),
            ("地址", host_row),
            ("用户名", self.username_edit),
            ("认证方式", self.auth_combo),
            ("密码", self.password_edit),
            ("私钥文件", key_container),
            ("私钥口令", self.passphrase_edit),
            ("", self.favorite_check),
            ("备注", self.note_edit),
        ]
        for label, field in self._rows:
            if isinstance(field, QHBoxLayout):
                form.addRow(label, field)
            else:
                form.addRow(label, field)
        root.addLayout(form)

        if self._connection_type == "rdp":
            hint_text = (
                "Windows 远程桌面由系统 mstsc.exe 打开。保存的密码会先用 "
                "DPAPI 加密，生成的临时 RDP 配置文件在启动后短时间自动删除；"
                "密码不会出现在命令行中。留空时仍由 Windows 提示输入。")
        else:
            hint_text = (
                "工作区权限不会影响远程主机。完全权限会直接执行远程命令；"
                "工作区权限会先显示审批抽屉。")
        hint = QLabel(hint_text)
        hint.setObjectName("remoteDialogHint")
        hint.setWordWrap(True)
        root.addWidget(hint)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("保存")
        buttons.button(QDialogButtonBox.StandardButton.Save).setObjectName(
            "remotePrimaryButton")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

        self.auth_combo.currentIndexChanged.connect(
            self._sync_auth_fields)
        self.setStyleSheet("""
            QDialog {
                background: #FFFFFF;
                color: #20242B;
            }
            QLabel#remoteDialogTitle {
                font-size: 18px;
                font-weight: 600;
            }
            QLabel#remoteDialogSubtitle, QLabel#remoteDialogHint {
                color: #697381;
                font-size: 12px;
            }
            QLineEdit, QComboBox, QSpinBox {
                min-height: 34px;
                padding: 0 10px;
                border: 1px solid #D9DEE5;
                border-radius: 8px;
                background: #FFFFFF;
            }
            QLineEdit:focus, QComboBox:focus, QSpinBox:focus {
                border-color: #4B82D0;
            }
            QPushButton#remoteBrowseButton {
                min-height: 32px;
                border: 1px solid #D9DEE5;
                border-radius: 8px;
                background: #F6F7F9;
            }
            QPushButton#remotePrimaryButton {
                min-height: 34px;
                min-width: 82px;
                color: white;
                border: 0;
                border-radius: 8px;
                background: #3478C5;
                font-weight: 600;
            }
            QDialogButtonBox QPushButton {
                min-height: 34px;
                min-width: 82px;
                border: 1px solid #D9DEE5;
                border-radius: 8px;
                background: #FFFFFF;
            }
        """)

    def _load_existing(self):
        if self._host is None:
            self.auth_combo.setCurrentIndex(0)
            self._sync_auth_fields()
            self.name_edit.setFocus()
            return
        host = self._host
        self.name_edit.setText(host.name)
        self.group_combo.setCurrentText(host.group_name)
        self.hostname_edit.setText(host.hostname)
        self.port_spin.setValue(host.port)
        self.username_edit.setText(host.username)
        index = self.auth_combo.findData(host.auth_type)
        self.auth_combo.setCurrentIndex(max(0, index))
        self.private_key_edit.setText(host.private_key_path)
        self.favorite_check.setChecked(host.favorite)
        self.note_edit.setText(host.note or "")
        try:
            self._existing = self._store.credentials(host.id)
        except RemoteStoreError:
            self._existing = RemoteCredentials(auth_type=host.auth_type)
        if self._existing.auth_type == "password":
            self.password_edit.setText(self._existing.password or "")
        elif self._existing.auth_type == "private_key":
            self.passphrase_edit.setText(self._existing.passphrase or "")
        self._set_secret_placeholder()
        self._sync_auth_fields()

    def _add_password_toggle(self, field):
        action = field.addAction(
            QIcon(os.path.join(
                _find_assets_dir(), "password_show.svg")),
            QLineEdit.ActionPosition.TrailingPosition,
        )
        action.setToolTip("显示密码")
        action.triggered.connect(
            lambda _checked=False: self._toggle_password_visibility(
                field, action))
        return action

    @staticmethod
    def _toggle_password_visibility(field, action):
        visible = field.echoMode() == QLineEdit.EchoMode.Normal
        if visible:
            field.setEchoMode(QLineEdit.EchoMode.Password)
            action.setIcon(QIcon(os.path.join(
                _find_assets_dir(), "password_show.svg")))
            action.setToolTip("显示密码")
        else:
            field.setEchoMode(QLineEdit.EchoMode.Normal)
            action.setIcon(QIcon(os.path.join(
                _find_assets_dir(), "password_hide.svg")))
            action.setToolTip("隐藏密码")

    def _set_secret_placeholder(self):
        if self._host and self._host.has_password:
            self.password_edit.setPlaceholderText(
                "已保存密码，留空则保持不变")
        else:
            self.password_edit.setPlaceholderText("输入密码")
        if self._host and self._host.has_passphrase:
            self.passphrase_edit.setPlaceholderText(
                "已保存私钥口令，留空则保持不变")
        else:
            self.passphrase_edit.setPlaceholderText(
                "私钥口令；没有口令则留空")

    def _sync_auth_fields(self):
        if self._connection_type == "rdp":
            self.password_edit.show()
            self.private_key_edit.hide()
            self.private_key_button.hide()
            self.passphrase_edit.hide()
            self._set_form_row_visible(self.auth_combo, False)
            self._set_form_row_visible(self.password_edit, True)
            self._set_form_row_visible(self.passphrase_edit, False)
            for label, field in self._rows:
                if label == "私钥文件":
                    self._set_form_row_visible(field, False)
            return
        auth_type = self.auth_combo.currentData()
        show_password = auth_type == "password"
        show_key = auth_type == "private_key"
        self.password_edit.setVisible(show_password)
        self.private_key_edit.setVisible(show_key)
        self.private_key_button.setVisible(show_key)
        self.passphrase_edit.setVisible(show_key)
        for label, field in self._rows:
            if not label:
                continue
            if field in (self.password_edit,):
                self._set_form_row_visible(field, show_password)
            elif field in (self.passphrase_edit,):
                self._set_form_row_visible(field, show_key)
            elif label == "私钥文件":
                self._set_form_row_visible(field, show_key)

    def _set_form_row_visible(self, field, visible):
        try:
            self._form.setRowVisible(field, visible)
        except (AttributeError, TypeError):
            field.setVisible(visible)

    def _browse_private_key(self):
        start = self.private_key_edit.text().strip() or os.path.join(
            os.path.expanduser("~"), ".ssh")
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择 SSH 私钥",
            start,
            "私钥文件 (*)",
        )
        if path:
            self.private_key_edit.setText(os.path.normpath(path))

    def _credential_values(self, auth_type):
        if self._connection_type == "rdp":
            password = self.password_edit.text()
            if (
                    not password
                    and self._host is not None
                    and self._existing.auth_type == "password"):
                password = self._existing.password
            return RemoteHostInput(
                name=self.name_edit.text().strip(),
                hostname=self.hostname_edit.text().strip(),
                port=self.port_spin.value(),
                username=self.username_edit.text().strip(),
                group_name=(
                    self.group_combo.currentText().strip() or "默认分组"),
                auth_type="password",
                password=password if password else None,
                favorite=self.favorite_check.isChecked(),
                note=self.note_edit.text().strip(),
                connection_type="rdp",
            )
        same_auth = (
            self._host is not None
            and self._existing.auth_type == auth_type
        )
        password = self.password_edit.text()
        if not password and same_auth:
            password = self._existing.password

        private_key_path = self.private_key_edit.text().strip()
        private_key = ""
        passphrase = self.passphrase_edit.text()
        if auth_type == "private_key":
            if same_auth and not private_key_path:
                private_key_path = self._existing.private_key_path
                private_key = self._existing.private_key
            if not passphrase and same_auth:
                passphrase = self._existing.passphrase
            if not private_key and not private_key_path:
                raise ValueError("请选择 SSH 私钥文件。")
        private_key_value = None
        if auth_type == "private_key":
            # A selected key file supersedes any previously stored inline key.
            private_key_value = "" if private_key_path else private_key
        return RemoteHostInput(
            name=self.name_edit.text().strip(),
            hostname=self.hostname_edit.text().strip(),
            port=self.port_spin.value(),
            username=self.username_edit.text().strip(),
            group_name=self.group_combo.currentText().strip() or "默认分组",
            auth_type=auth_type,
            password=password if auth_type == "password" else None,
            private_key_path=private_key_path,
            private_key=private_key_value,
            passphrase=(
                passphrase if auth_type == "private_key" and passphrase
                else None
            ),
            favorite=self.favorite_check.isChecked(),
            note=self.note_edit.text().strip(),
            connection_type="ssh",
        )

    def _save(self):
        try:
            payload = self._credential_values(self.auth_combo.currentData())
            if self._host is None:
                self.saved_host = self._store.create_host(payload)
            else:
                self.saved_host = self._store.update_host(
                    self._host.id, payload)
        except (ValueError, RemoteStoreError) as exc:
            QMessageBox.warning(self, "无法保存远程主机", str(exc))
            return
        self.accept()

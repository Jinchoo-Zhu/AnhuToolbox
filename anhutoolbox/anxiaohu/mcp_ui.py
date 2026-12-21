# -*- coding: utf-8 -*-
"""安小护 MCP 外部工具服务器管理对话框。"""

import copy

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFormLayout,
    QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QPlainTextEdit, QPushButton, QVBoxLayout, QWidget,
)

from ..ui.dialogs import ask_yes_no
from ..ui.ui_tokens import (
    COLOR_BORDER, COLOR_PRIMARY, COLOR_SURFACE,
    COLOR_SURFACE_HOVER, COLOR_TEXT, COLOR_TEXT_MUTED,
    COLOR_TEXT_SECONDARY,
)
from .agent_mcp import (
    MCP_TRANSPORT_HTTP,
    MCP_TRANSPORT_STDIO,
    McpConfigError,
    McpServerConfig,
    normalize_mcp_server_config,
)


_DIALOG_STYLE = f"""
QDialog#aiMcpDialog, QDialog#aiMcpServerEditDialog {{
    background: {COLOR_SURFACE};
}}
QLabel#aiMcpTitle {{
    color: {COLOR_TEXT};
    font-size: 18px;
    font-weight: 600;
}}
QLabel#aiMcpSubtitle,
QLabel#aiMcpStatus,
QLabel#aiMcpDetail {{
    color: {COLOR_TEXT_MUTED};
    font-size: 12px;
}}
QLineEdit, QPlainTextEdit, QComboBox, QDoubleSpinBox {{
    background: #FFFFFF;
    border: 1px solid {COLOR_BORDER};
    border-radius: 7px;
    color: {COLOR_TEXT};
    min-height: 30px;
    padding: 0 8px;
    font-size: 12px;
}}
QPlainTextEdit {{
    padding: 6px 8px;
}}
QListWidget#aiMcpServerList {{
    background: #FFFFFF;
    border: 1px solid {COLOR_BORDER};
    border-radius: 9px;
    outline: 0;
    padding: 4px;
    color: {COLOR_TEXT};
    font-size: 13px;
}}
QListWidget#aiMcpServerList::item {{
    border: 1px solid transparent;
    border-radius: 7px;
    padding: 8px 10px;
    margin: 2px 0;
}}
QListWidget#aiMcpServerList::item:hover {{
    background: {COLOR_SURFACE_HOVER};
}}
QListWidget#aiMcpServerList::item:selected {{
    background: #EAF4FF;
    border-color: #B8D9F5;
    color: {COLOR_TEXT};
}}
QPushButton#aiMcpAdd,
QPushButton#aiMcpSave {{
    background: {COLOR_PRIMARY};
    color: #FFFFFF;
    border: none;
    border-radius: 7px;
    min-height: 32px;
    padding: 0 14px;
    font-size: 12px;
    font-weight: 600;
}}
QPushButton#aiMcpAdd:hover,
QPushButton#aiMcpSave:hover {{
    background: #106EBE;
}}
QPushButton#aiMcpEdit,
QPushButton#aiMcpDelete,
QPushButton#aiMcpRefresh,
QPushButton#aiMcpCancel,
QPushButton#aiMcpClose {{
    background: #FFFFFF;
    border: 1px solid {COLOR_BORDER};
    border-radius: 7px;
    color: {COLOR_TEXT_SECONDARY};
    min-height: 32px;
    padding: 0 13px;
    font-size: 12px;
}}
QPushButton#aiMcpEdit:hover,
QPushButton#aiMcpDelete:hover,
QPushButton#aiMcpRefresh:hover,
QPushButton#aiMcpCancel:hover,
QPushButton#aiMcpClose:hover {{
    background: {COLOR_SURFACE_HOVER};
    color: {COLOR_TEXT};
}}
QPushButton#aiMcpEdit:disabled,
QPushButton#aiMcpDelete:disabled,
QPushButton#aiMcpRefresh:disabled {{
    color: #B8C0CC;
    background: #F8FAFC;
}}
QLabel#aiMcpError {{
    color: #C42B1C;
    font-size: 12px;
}}
"""


def _parse_line_map(text, separator, label):
    result = {}
    for raw_line in str(text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if separator not in line:
            raise McpConfigError(
                "{}格式无效：{}".format(label, line[:80]))
        key, value = line.split(separator, 1)
        key = key.strip()
        value = value.strip()
        if not key:
            raise McpConfigError("{}缺少名称。".format(label))
        result[key] = value
    return result


class McpServerEditDialog(QDialog):
    """新增或编辑一个 MCP 服务器配置。"""

    def __init__(self, server=None, parent=None):
        super().__init__(parent)
        self.setObjectName("aiMcpServerEditDialog")
        self.setWindowTitle(
            "编辑 MCP 服务器" if server is not None else "新增 MCP 服务器")
        self.setModal(True)
        self.resize(560, 520)
        self.setStyleSheet(_DIALOG_STYLE)
        self._config = None
        self._server = (
            normalize_mcp_server_config(server)
            if isinstance(server, (dict, McpServerConfig))
            else None
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)
        title = QLabel(
            "编辑 MCP 服务器" if self._server is not None else "新增 MCP 服务器")
        title.setObjectName("aiMcpTitle")
        layout.addWidget(title)
        hint = QLabel(
            "stdio 会在本机以当前用户权限启动你配置的命令，请只添加可信服务器。"
            "MCP 配置（包括环境变量和请求头）保存在本机数据目录，"
            "工作区权限下每次工具调用都需要确认。")
        hint.setObjectName("aiMcpSubtitle")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        form = QFormLayout()
        form.setSpacing(9)
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("例如：文件系统")
        form.addRow("名称", self.name_edit)
        self.transport_combo = QComboBox()
        self.transport_combo.addItem("本地命令（stdio）", MCP_TRANSPORT_STDIO)
        self.transport_combo.addItem("HTTP 端点", MCP_TRANSPORT_HTTP)
        self.transport_combo.currentIndexChanged.connect(
            self._sync_transport_fields)
        form.addRow("传输方式", self.transport_combo)

        self.enabled_check = QCheckBox("启用此服务器")
        self.enabled_check.setChecked(True)
        form.addRow("", self.enabled_check)
        self.timeout_spin = QDoubleSpinBox()
        self.timeout_spin.setRange(3, 120)
        self.timeout_spin.setDecimals(0)
        self.timeout_spin.setValue(20)
        self.timeout_spin.setSuffix(" 秒")
        form.addRow("超时", self.timeout_spin)

        self.stdio_box = QWidget()
        stdio_form = QFormLayout(self.stdio_box)
        stdio_form.setContentsMargins(0, 0, 0, 0)
        stdio_form.setSpacing(9)
        self.command_edit = QLineEdit()
        self.command_edit.setPlaceholderText(
            "例如：python、npx 或服务器可执行文件")
        stdio_form.addRow("启动命令", self.command_edit)
        self.args_edit = QPlainTextEdit()
        self.args_edit.setPlaceholderText("每行一个参数")
        self.args_edit.setFixedHeight(84)
        stdio_form.addRow("启动参数", self.args_edit)
        self.env_edit = QPlainTextEdit()
        self.env_edit.setPlaceholderText("KEY=VALUE，每行一个（可选）")
        self.env_edit.setFixedHeight(72)
        stdio_form.addRow("环境变量", self.env_edit)
        form.addRow(self.stdio_box)

        self.http_box = QWidget()
        http_form = QFormLayout(self.http_box)
        http_form.setContentsMargins(0, 0, 0, 0)
        http_form.setSpacing(9)
        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText("http://127.0.0.1:8000/mcp")
        http_form.addRow("HTTP 地址", self.url_edit)
        self.headers_edit = QPlainTextEdit()
        self.headers_edit.setPlaceholderText(
            "Authorization: Bearer ...，每行一个（可选）")
        self.headers_edit.setFixedHeight(84)
        http_form.addRow("请求头", self.headers_edit)
        form.addRow(self.http_box)
        layout.addLayout(form, 1)

        self.error_label = QLabel()
        self.error_label.setObjectName("aiMcpError")
        self.error_label.setWordWrap(True)
        layout.addWidget(self.error_label)

        button_row = QHBoxLayout()
        button_row.setContentsMargins(0, 0, 0, 0)
        button_row.addStretch(1)
        self.cancel_button = QPushButton("取消")
        self.cancel_button.setObjectName("aiMcpCancel")
        self.cancel_button.clicked.connect(self.reject)
        button_row.addWidget(self.cancel_button)
        self.save_button = QPushButton("保存")
        self.save_button.setObjectName("aiMcpSave")
        self.save_button.setDefault(True)
        self.save_button.clicked.connect(self.accept)
        button_row.addWidget(self.save_button)
        layout.addLayout(button_row)

        if self._server is not None:
            self._load_server(self._server)
        self._sync_transport_fields()

    def _load_server(self, server):
        self.name_edit.setText(server.name)
        index = self.transport_combo.findData(server.transport)
        if index >= 0:
            self.transport_combo.setCurrentIndex(index)
        self.enabled_check.setChecked(bool(server.enabled))
        self.timeout_spin.setValue(float(server.timeout))
        self.command_edit.setText(server.command)
        self.args_edit.setPlainText("\n".join(server.args))
        self.env_edit.setPlainText(
            "\n".join(
                "{}={}".format(key, value)
                for key, value in server.env.items()))
        self.url_edit.setText(server.url)
        self.headers_edit.setPlainText(
            "\n".join(
                "{}: {}".format(key, value)
                for key, value in server.headers.items()))

    def _sync_transport_fields(self, *_args):
        is_http = (
            self.transport_combo.currentData() == MCP_TRANSPORT_HTTP)
        self.stdio_box.setVisible(not is_http)
        self.http_box.setVisible(is_http)

    def config(self):
        return self._config

    def accept(self):
        transport = str(
            self.transport_combo.currentData() or MCP_TRANSPORT_STDIO)
        data = {
            "id": self._server.id if self._server is not None else "",
            "name": self.name_edit.text(),
            "transport": transport,
            "enabled": self.enabled_check.isChecked(),
            "timeout": float(self.timeout_spin.value()),
        }
        try:
            if transport == MCP_TRANSPORT_HTTP:
                data["url"] = self.url_edit.text()
                data["headers"] = _parse_line_map(
                    self.headers_edit.toPlainText(), ":", "请求头")
            else:
                data["command"] = self.command_edit.text()
                data["args"] = [
                    line.strip()
                    for line in self.args_edit.toPlainText().splitlines()
                    if line.strip()
                ]
                data["env"] = _parse_line_map(
                    self.env_edit.toPlainText(), "=", "环境变量")
            self._config = normalize_mcp_server_config(
                data, existing_id=(
                    self._server.id if self._server is not None else ""))
        except McpConfigError as exc:
            self.error_label.setText(str(exc))
            return
        super().accept()


class McpServersDialog(QDialog):
    """查看、增删、刷新 MCP 服务器并缓存工具目录。"""

    def __init__(self, manager, parent=None):
        super().__init__(parent)
        self._manager = manager
        self.setObjectName("aiMcpDialog")
        self.setWindowTitle("安小护 · MCP 工具")
        self.resize(780, 580)
        self.setStyleSheet(_DIALOG_STYLE)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(10)
        title = QLabel("MCP 外部工具")
        title.setObjectName("aiMcpTitle")
        root.addWidget(title)
        subtitle = QLabel(
            "MCP 服务器由你自行配置并启用，工具、资源和提示词目录会缓存到本地。"
            "所有 MCP 调用都标记为高风险外部工具，返回内容按外部不可信数据处理；"
            "只有 Agent 模式可使用，工作区权限下每次调用都需要确认。")
        subtitle.setObjectName("aiMcpSubtitle")
        subtitle.setWordWrap(True)
        root.addWidget(subtitle)

        self.list_widget = QListWidget()
        self.list_widget.setObjectName("aiMcpServerList")
        self.list_widget.setWordWrap(True)
        self.list_widget.currentRowChanged.connect(
            self._on_selection_changed)
        root.addWidget(self.list_widget, 1)

        self.detail_label = QLabel()
        self.detail_label.setObjectName("aiMcpDetail")
        self.detail_label.setWordWrap(True)
        root.addWidget(self.detail_label)
        self.status_label = QLabel()
        self.status_label.setObjectName("aiMcpStatus")
        self.status_label.setWordWrap(True)
        root.addWidget(self.status_label)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(7)
        self.add_button = QPushButton("新增")
        self.add_button.setObjectName("aiMcpAdd")
        self.add_button.clicked.connect(self._on_add)
        row.addWidget(self.add_button)
        self.edit_button = QPushButton("编辑")
        self.edit_button.setObjectName("aiMcpEdit")
        self.edit_button.clicked.connect(self._on_edit)
        row.addWidget(self.edit_button)
        self.delete_button = QPushButton("删除")
        self.delete_button.setObjectName("aiMcpDelete")
        self.delete_button.clicked.connect(self._on_delete)
        row.addWidget(self.delete_button)
        self.test_button = QPushButton("测试连接")
        self.test_button.setObjectName("aiMcpRefresh")
        self.test_button.clicked.connect(self._on_test)
        row.addWidget(self.test_button)
        self.refresh_button = QPushButton("刷新工具")
        self.refresh_button.setObjectName("aiMcpRefresh")
        self.refresh_button.clicked.connect(self._on_refresh)
        row.addWidget(self.refresh_button)
        row.addStretch(1)
        self.close_button = QPushButton("关闭")
        self.close_button.setObjectName("aiMcpClose")
        self.close_button.clicked.connect(self.accept)
        row.addWidget(self.close_button)
        root.addLayout(row)
        self.refresh()

    def selected_server(self):
        item = self.list_widget.currentItem()
        if item is None:
            return None
        server_id = str(item.data(Qt.ItemDataRole.UserRole) or "")
        if not server_id:
            return None
        return self._manager.server(server_id)

    def refresh(self, select_id=""):
        selected_id = str(select_id or "")
        if not selected_id:
            selected = self.selected_server()
            selected_id = selected.id if selected is not None else ""
        self.list_widget.blockSignals(True)
        self.list_widget.clear()
        selected_row = -1
        for index, server in enumerate(self._manager.servers()):
            tools = self._manager.catalog_tools(server.id)
            error = self._manager.last_error(server.id)
            transport = (
                "HTTP" if server.transport == MCP_TRANSPORT_HTTP
                else "stdio")
            state = "启用" if server.enabled else "停用"
            meta = "{} · {} · {} 个工具".format(
                transport, state, len(tools))
            if error:
                meta += " · 最近错误"
            item = QListWidgetItem(
                "{}\n{}".format(server.name, meta))
            item.setData(Qt.ItemDataRole.UserRole, server.id)
            tooltip = [server.name, "ID：{}".format(server.id)]
            if server.transport == MCP_TRANSPORT_HTTP:
                tooltip.append("地址：{}".format(server.url))
            else:
                tooltip.append("命令：{}".format(
                    " ".join((server.command, *server.args)).strip()))
            if error:
                tooltip.append("错误：{}".format(error))
            item.setToolTip("\n".join(tooltip))
            self.list_widget.addItem(item)
            if server.id == selected_id:
                selected_row = index
        if selected_row < 0 and self.list_widget.count() > 0:
            selected_row = 0
        if selected_row >= 0:
            self.list_widget.setCurrentRow(selected_row)
        self.list_widget.blockSignals(False)
        self._update_detail()
        self._update_buttons()

    def _update_detail(self):
        server = self.selected_server()
        if server is None:
            self.detail_label.setText("尚未添加 MCP 服务器。")
            return
        tools = self._manager.catalog_tools(server.id)
        resources = self._manager.catalog_resources(server.id)
        prompts = self._manager.catalog_prompts(server.id)
        error = self._manager.last_error(server.id)
        warnings = self._manager.warnings(server.id)
        health = self._manager.health(server.id)
        lines = []
        lines.append("风险标记：高风险（外部 MCP 服务器）")
        if tools:
            lines.append("已缓存工具：{}".format(
                "、".join(tool.name for tool in tools[:20]) +
                (" 等 {} 个".format(len(tools))
                 if len(tools) > 20 else "")))
        else:
            lines.append("尚未缓存工具。")
        if resources:
            lines.append("已缓存资源：{}".format(
                "、".join(item.name for item in resources[:10]) +
                (" 等 {} 个".format(len(resources))
                 if len(resources) > 10 else "")))
        if prompts:
            lines.append("已缓存提示词：{}".format(
                "、".join(item.name for item in prompts[:10]) +
                (" 等 {} 个".format(len(prompts))
                 if len(prompts) > 10 else "")))
        if health:
            if health.get("ok"):
                lines.append(
                    "最近检查：连接正常，耗时 {} ms，"
                    "{} 个工具 / {} 个资源 / {} 个提示词".format(
                        int(health.get("elapsed_ms") or 0),
                        int(health.get("tool_count") or 0),
                        int(health.get("resource_count") or 0),
                        int(health.get("prompt_count") or 0),
                    ))
            else:
                lines.append("最近检查：连接失败，耗时 {} ms".format(
                    int(health.get("elapsed_ms") or 0)))
        else:
            lines.append("尚未检查连接，点击“测试连接”验证服务器。")
        for warning in warnings[:3]:
            lines.append("提示：{}".format(warning))
        if error:
            lines.append("最近错误：{}".format(error))
        self.detail_label.setText("\n".join(lines))

    def _update_buttons(self, *_args):
        has_selection = self.selected_server() is not None
        self.edit_button.setEnabled(has_selection)
        self.delete_button.setEnabled(has_selection)
        self.test_button.setEnabled(has_selection)
        self.refresh_button.setEnabled(
            has_selection or bool(self._manager.servers()))

    def _on_selection_changed(self, *_args):
        self._update_detail()
        self._update_buttons()

    def add_server(self, config, *, refresh=False):
        server = self._manager.save_server(config, refresh=refresh)
        self.status_label.setText("已保存 MCP 服务器：{}".format(server.name))
        self.refresh(select_id=server.id)
        return server

    def update_server(self, server_id, config, *, refresh=False):
        if isinstance(config, McpServerConfig):
            data = config.to_dict()
        else:
            data = copy.deepcopy(dict(config or {}))
        data["id"] = str(server_id or "")
        server = self._manager.save_server(data, refresh=refresh)
        self.status_label.setText("已更新 MCP 服务器：{}".format(server.name))
        self.refresh(select_id=server.id)
        return server

    def delete_server(self, server_id):
        deleted = self._manager.delete_server(server_id)
        self.status_label.setText(
            "已删除 MCP 服务器。" if deleted else "服务器不存在或已删除。")
        self.refresh()
        return deleted

    def test_server(self, server_id):
        health = self._manager.test_connection(server_id)
        if health.get("ok"):
            self.status_label.setText(
                "连接正常：{} 个工具 / {} 个资源 / {} 个提示词，耗时 {} ms".format(
                    int(health.get("tool_count") or 0),
                    int(health.get("resource_count") or 0),
                    int(health.get("prompt_count") or 0),
                    int(health.get("elapsed_ms") or 0),
                ))
        else:
            self.status_label.setText(
                "连接失败：{}".format(
                    health.get("error") or "未知错误"))
        self.refresh(select_id=server_id)
        return bool(health.get("ok"))

    def refresh_server(self, server_id):
        try:
            tools = self._manager.refresh_server(server_id)
        except Exception as exc:
            self.status_label.setText("刷新失败：{}".format(exc))
            self.refresh(select_id=server_id)
            return False
        self.status_label.setText(
            "已刷新 {} 个 MCP 工具。".format(len(tools)))
        self.refresh(select_id=server_id)
        return True

    def refresh_all(self):
        results = self._manager.refresh_all()
        ok_count = sum(
            1 for item in results.values() if item.get("ok"))
        failed = [
            item.get("error") for item in results.values()
            if not item.get("ok") and not item.get("skipped")
        ]
        text = "已刷新 {} 个服务器。".format(ok_count)
        if failed:
            text += " 失败：{}".format("；".join(failed)[:300])
        self.status_label.setText(text)
        self.refresh()
        return results

    def _on_add(self):
        dialog = McpServerEditDialog(parent=self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            server = self.add_server(dialog.config(), refresh=False)
        except Exception as exc:
            self.status_label.setText("保存失败：{}".format(exc))
            return
        self.refresh_server(server.id)

    def _on_edit(self):
        server = self.selected_server()
        if server is None:
            return
        dialog = McpServerEditDialog(server, parent=self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            updated = self.update_server(
                server.id, dialog.config(), refresh=False)
        except Exception as exc:
            self.status_label.setText("更新失败：{}".format(exc))
            return
        self.refresh_server(updated.id)

    def _on_delete(self):
        server = self.selected_server()
        if server is None:
            return
        if not ask_yes_no(
                self,
                "删除 MCP 服务器",
                "确定删除“{}”及其缓存的工具目录吗？".format(server.name),
                confirm_text="删除",
                danger=True):
            return
        try:
            self.delete_server(server.id)
        except Exception as exc:
            self.status_label.setText("删除失败：{}".format(exc))

    def _on_test(self):
        server = self.selected_server()
        if server is not None:
            self.test_server(server.id)

    def _on_refresh(self):
        server = self.selected_server()
        if server is not None:
            self.refresh_server(server.id)
        else:
            self.refresh_all()

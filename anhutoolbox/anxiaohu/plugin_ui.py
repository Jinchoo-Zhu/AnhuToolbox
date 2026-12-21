# -*- coding: utf-8 -*-
"""安小护本地声明式插件管理对话框。"""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QFileDialog, QHBoxLayout, QLabel, QListWidget,
    QListWidgetItem, QPlainTextEdit, QPushButton, QVBoxLayout,
)

from ..ui.dialogs import ask_yes_no
from ..ui.ui_tokens import (
    COLOR_BORDER, COLOR_PRIMARY, COLOR_SURFACE,
    COLOR_SURFACE_HOVER, COLOR_TEXT, COLOR_TEXT_MUTED,
    COLOR_TEXT_SECONDARY,
)
from .agent_plugins import PluginError


_DIALOG_STYLE = f"""
QDialog#aiPluginsDialog {{
    background: {COLOR_SURFACE};
}}
QLabel#aiPluginTitle {{
    color: {COLOR_TEXT};
    font-size: 18px;
    font-weight: 600;
}}
QLabel#aiPluginSubtitle,
QLabel#aiPluginStatus,
QLabel#aiPluginDetail {{
    color: {COLOR_TEXT_MUTED};
    font-size: 12px;
}}
QListWidget#aiPluginList {{
    background: #FFFFFF;
    border: 1px solid {COLOR_BORDER};
    border-radius: 9px;
    outline: 0;
    padding: 4px;
    color: {COLOR_TEXT};
    font-size: 13px;
}}
QListWidget#aiPluginList::item {{
    border: 1px solid transparent;
    border-radius: 7px;
    padding: 8px 10px;
    margin: 2px 0;
}}
QListWidget#aiPluginList::item:hover {{
    background: {COLOR_SURFACE_HOVER};
}}
QListWidget#aiPluginList::item:selected {{
    background: #EAF4FF;
    border-color: #B8D9F5;
    color: {COLOR_TEXT};
}}
QPlainTextEdit#aiPluginDetailText {{
    background: #FFFFFF;
    border: 1px solid {COLOR_BORDER};
    border-radius: 8px;
    color: {COLOR_TEXT_SECONDARY};
    font-size: 12px;
    padding: 6px 8px;
}}
QPushButton#aiPluginInstallFolder,
QPushButton#aiPluginInstallZip {{
    background: {COLOR_PRIMARY};
    color: #FFFFFF;
    border: none;
    border-radius: 7px;
    min-height: 32px;
    padding: 0 13px;
    font-size: 12px;
    font-weight: 600;
}}
QPushButton#aiPluginInstallFolder:hover,
QPushButton#aiPluginInstallZip:hover {{
    background: #106EBE;
}}
QPushButton#aiPluginToggle,
QPushButton#aiPluginRefresh,
QPushButton#aiPluginExport,
QPushButton#aiPluginUninstall,
QPushButton#aiPluginClose {{
    background: #FFFFFF;
    border: 1px solid {COLOR_BORDER};
    border-radius: 7px;
    color: {COLOR_TEXT_SECONDARY};
    min-height: 32px;
    padding: 0 13px;
    font-size: 12px;
}}
QPushButton#aiPluginToggle:hover,
QPushButton#aiPluginRefresh:hover,
QPushButton#aiPluginExport:hover,
QPushButton#aiPluginUninstall:hover,
QPushButton#aiPluginClose:hover {{
    background: {COLOR_SURFACE_HOVER};
    color: {COLOR_TEXT};
}}
QPushButton#aiPluginToggle:disabled,
QPushButton#aiPluginRefresh:disabled,
QPushButton#aiPluginExport:disabled,
QPushButton#aiPluginUninstall:disabled {{
    color: #B8C0CC;
    background: #F8FAFC;
}}
"""


class PluginsDialog(QDialog):
    """查看、安装、启停和卸载本地声明式插件。"""

    def __init__(self, manager, parent=None):
        super().__init__(parent)
        self._manager = manager
        self.setObjectName("aiPluginsDialog")
        self.setWindowTitle("安小护插件")
        self.setModal(True)
        self.resize(720, 560)
        self.setStyleSheet(_DIALOG_STYLE)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(10)
        title = QLabel("本地插件")
        title.setObjectName("aiPluginTitle")
        root.addWidget(title)
        subtitle = QLabel(
            "插件是纯声明式清单（plugin.json），只提供系统提示词补充和斜杠指令模板，"
            "不会运行插件中的 Python 或可执行代码。启用插件的指令会作为"
            "低优先级背景资料加入对话，不能覆盖用户要求、对话模式或权限边界。")
        subtitle.setObjectName("aiPluginSubtitle")
        subtitle.setWordWrap(True)
        root.addWidget(subtitle)

        self.list_widget = QListWidget()
        self.list_widget.setObjectName("aiPluginList")
        self.list_widget.setWordWrap(True)
        self.list_widget.currentRowChanged.connect(
            self._on_selection_changed)
        root.addWidget(self.list_widget, 1)

        self.detail_label = QLabel()
        self.detail_label.setObjectName("aiPluginDetail")
        self.detail_label.setWordWrap(True)
        root.addWidget(self.detail_label)
        self.detail_text = QPlainTextEdit()
        self.detail_text.setObjectName("aiPluginDetailText")
        self.detail_text.setReadOnly(True)
        self.detail_text.setPlaceholderText(
            "选择插件后在这里查看指令说明和可用斜杠指令。")
        self.detail_text.setFixedHeight(128)
        root.addWidget(self.detail_text)
        self.status_label = QLabel()
        self.status_label.setObjectName("aiPluginStatus")
        self.status_label.setWordWrap(True)
        root.addWidget(self.status_label)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(7)
        self.install_folder_button = QPushButton("安装文件夹…")
        self.install_folder_button.setObjectName("aiPluginInstallFolder")
        self.install_folder_button.clicked.connect(self._on_install_folder)
        row.addWidget(self.install_folder_button)
        self.install_zip_button = QPushButton("安装 ZIP…")
        self.install_zip_button.setObjectName("aiPluginInstallZip")
        self.install_zip_button.clicked.connect(self._on_install_zip)
        row.addWidget(self.install_zip_button)
        self.example_button = QPushButton("安装示例")
        self.example_button.setObjectName("aiPluginRefresh")
        self.example_button.clicked.connect(self._on_install_example)
        row.addWidget(self.example_button)
        self.toggle_button = QPushButton("停用")
        self.toggle_button.setObjectName("aiPluginToggle")
        self.toggle_button.clicked.connect(self._on_toggle)
        row.addWidget(self.toggle_button)
        self.refresh_button = QPushButton("重新扫描")
        self.refresh_button.setObjectName("aiPluginRefresh")
        self.refresh_button.clicked.connect(self._on_refresh)
        row.addWidget(self.refresh_button)
        self.export_button = QPushButton("导出 ZIP…")
        self.export_button.setObjectName("aiPluginExport")
        self.export_button.clicked.connect(self._on_export)
        row.addWidget(self.export_button)
        self.uninstall_button = QPushButton("卸载")
        self.uninstall_button.setObjectName("aiPluginUninstall")
        self.uninstall_button.clicked.connect(self._on_uninstall)
        row.addWidget(self.uninstall_button)
        row.addStretch(1)
        self.close_button = QPushButton("关闭")
        self.close_button.setObjectName("aiPluginClose")
        self.close_button.clicked.connect(self.accept)
        row.addWidget(self.close_button)
        root.addLayout(row)
        self.refresh()

    def selected_plugin(self):
        item = self.list_widget.currentItem()
        if item is None:
            return None
        plugin_id = str(item.data(Qt.ItemDataRole.UserRole) or "")
        if not plugin_id:
            return None
        return self._manager.get(plugin_id)

    def refresh(self, select_id=""):
        selected_id = str(select_id or "")
        if not selected_id:
            selected = self.selected_plugin()
            selected_id = selected.id if selected is not None else ""
        self.list_widget.blockSignals(True)
        self.list_widget.clear()
        selected_row = -1
        for index, package in enumerate(self._manager.packages()):
            enabled = self._manager.is_enabled(package.id)
            state = "已启用" if enabled else "已停用"
            meta = "v{} · {} · {} 条指令".format(
                package.version or "未标注",
                state,
                len(package.commands),
            )
            item = QListWidgetItem(
                "{}\n{}".format(package.name, meta))
            item.setData(Qt.ItemDataRole.UserRole, package.id)
            item.setToolTip(
                "ID：{}\n{}".format(
                    package.id,
                    package.description or "没有说明"))
            self.list_widget.addItem(item)
            if package.id == selected_id:
                selected_row = index
        if selected_row < 0 and self.list_widget.count() > 0:
            selected_row = 0
        if selected_row >= 0:
            self.list_widget.setCurrentRow(selected_row)
        self.list_widget.blockSignals(False)
        self._update_detail()
        self._update_buttons()

    def _update_detail(self):
        package = self.selected_plugin()
        errors = self._manager.errors()
        if package is None:
            self.detail_label.setText(
                "尚未安装插件。可安装包含 plugin.json 的文件夹或 ZIP 包。")
            self.detail_text.setPlainText("")
        else:
            enabled = self._manager.is_enabled(package.id)
            meta = [
                "ID：{}".format(package.id),
                "状态：{}".format("已启用" if enabled else "已停用"),
            ]
            if package.author:
                meta.append("作者：{}".format(package.author))
            if package.description:
                meta.append(package.description)
            self.detail_label.setText("\n".join(meta))
            lines = []
            if package.commands:
                lines.append("斜杠指令：")
                for command in package.commands:
                    usage = "/{}:{}".format(
                        package.id, command.name)
                    if command.argument_hint:
                        usage += " <{}>".format(
                            command.argument_hint)
                    lines.append("{}  {}".format(
                        usage,
                        command.description or "（无说明）"))
                    lines.append("模板：{}".format(
                        command.prompt.replace("\n", " ")[:200]))
            else:
                lines.append("此插件没有声明斜杠指令。")
            if package.instructions:
                lines.append("")
                lines.append("系统提示词补充：")
                lines.append(package.instructions)
            if not enabled:
                lines.append("")
                lines.append("插件当前已停用，以上内容不会注入对话。")
            self.detail_text.setPlainText("\n".join(lines))
        if errors:
            self.status_label.setText(
                "发现 {} 个无法加载的插件：{}".format(
                    len(errors),
                    "；".join(
                        "{}".format(message)
                        for message in list(errors.values())[:3])))
        elif self.status_label.text().startswith("发现 "):
            self.status_label.setText("")

    def _update_buttons(self, *_args):
        package = self.selected_plugin()
        has_selection = package is not None
        if package is None:
            self.toggle_button.setText("停用")
            self.toggle_button.setEnabled(False)
        else:
            enabled = self._manager.is_enabled(package.id)
            self.toggle_button.setText("停用" if enabled else "启用")
            self.toggle_button.setEnabled(True)
        self.export_button.setEnabled(has_selection)
        self.uninstall_button.setEnabled(has_selection)
        self.refresh_button.setEnabled(True)

    def _on_selection_changed(self, *_args):
        self._update_detail()
        self._update_buttons()

    def install_path(self, source):
        try:
            package = self._manager.install_from_path(source)
        except Exception as exc:
            self.status_label.setText("安装失败：{}".format(exc))
            self.refresh()
            return None
        self.status_label.setText(
            "已安装插件：{}（{}）".format(package.name, package.id))
        self.refresh(select_id=package.id)
        return package

    def set_plugin_enabled(self, plugin_id, enabled):
        try:
            changed = self._manager.set_enabled(plugin_id, enabled)
        except Exception as exc:
            self.status_label.setText("保存插件状态失败：{}".format(exc))
            self.refresh(select_id=plugin_id)
            return False
        self.status_label.setText(
            "已{}插件。".format("启用" if enabled else "停用")
            if changed else "插件不存在或已卸载。")
        self.refresh(select_id=plugin_id)
        return changed

    def export_plugin(self, plugin_id, target):
        try:
            path = self._manager.export_plugin(plugin_id, target)
        except PluginError as exc:
            self.status_label.setText(str(exc))
            return ""
        self.status_label.setText("已导出插件：{}".format(path))
        return path

    def install_example(self):
        try:
            package = self._manager.install_example()
        except Exception as exc:
            self.status_label.setText("安装示例失败：{}".format(exc))
            self.refresh()
            return None
        self.status_label.setText(
            "已安装示例插件：{}".format(package.name))
        self.refresh(select_id=package.id)
        return package

    def uninstall_plugin(self, plugin_id):
        try:
            removed = self._manager.uninstall(plugin_id)
        except PluginError as exc:
            self.status_label.setText(str(exc))
            self.refresh(select_id=plugin_id)
            return False
        self.status_label.setText(
            "已卸载插件。" if removed else "插件不存在或已卸载。")
        self.refresh()
        return removed

    def _on_install_folder(self):
        directory = QFileDialog.getExistingDirectory(
            self, "选择插件文件夹")
        if directory:
            self.install_path(directory)

    def _on_install_zip(self):
        archive, _selected = QFileDialog.getOpenFileName(
            self,
            "选择插件 ZIP 包",
            "",
            "插件包 (*.zip)",
        )
        if archive:
            self.install_path(archive)

    def _on_install_example(self):
        self.install_example()

    def _on_export(self):
        package = self.selected_plugin()
        if package is None:
            return
        target, _selected = QFileDialog.getSaveFileName(
            self,
            "导出插件 ZIP",
            "{}.zip".format(package.id),
            "插件包 (*.zip)",
        )
        if target:
            self.export_plugin(package.id, target)

    def _on_toggle(self):
        package = self.selected_plugin()
        if package is None:
            return
        self.set_plugin_enabled(
            package.id, not self._manager.is_enabled(package.id))

    def _on_refresh(self):
        self._manager.reload()
        self.status_label.setText("已重新扫描本机插件目录。")
        self.refresh()

    def _on_uninstall(self):
        package = self.selected_plugin()
        if package is None:
            return
        if not ask_yes_no(
                self,
                "卸载插件",
                "确定从本机插件目录删除“{}”吗？".format(package.name),
                confirm_text="卸载",
                danger=True):
            return
        self.uninstall_plugin(package.id)

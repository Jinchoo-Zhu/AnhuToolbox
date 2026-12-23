# -*- coding: utf-8 -*-
"""安小护长期记忆管理对话框。"""

from datetime import datetime
import json
from pathlib import Path
import tempfile
import time

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QFontMetricsF, QTextLayout, QTextOption
from PySide6.QtWidgets import (
    QComboBox, QDialog, QFileDialog, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QPlainTextEdit, QPushButton,
    QStyledItemDelegate, QVBoxLayout,
)

from ..ui.dialogs import ask_yes_no
from ..ui.ui_tokens import (
    COLOR_BORDER, COLOR_PRIMARY, COLOR_SURFACE,
    COLOR_SURFACE_HOVER, COLOR_TEXT, COLOR_TEXT_MUTED,
    COLOR_TEXT_SECONDARY,
)
from .agent_memory import (
    MEMORY_SCOPE_GLOBAL,
    MEMORY_SCOPE_PROJECT,
    MemoryValidationError,
    memory_matches_query,
    memory_scope_label,
    memory_to_dict,
    normalize_memory_content,
    normalize_memory_scope,
    normalize_memory_tags,
)


_DIALOG_STYLE = f"""
QDialog#aiMemoryDialog, QDialog#aiMemoryEditDialog {{
    background: {COLOR_SURFACE};
}}
QLabel#aiMemoryTitle {{
    color: {COLOR_TEXT};
    font-size: 18px;
    font-weight: 600;
}}
QLabel#aiMemorySubtitle,
QLabel#aiMemoryStatus {{
    color: {COLOR_TEXT_MUTED};
    font-size: 12px;
}}
QComboBox#aiMemoryFilter,
QLineEdit#aiMemorySearch,
QLineEdit#aiMemoryEditTags {{
    background: #FFFFFF;
    border: 1px solid {COLOR_BORDER};
    border-radius: 7px;
    color: {COLOR_TEXT};
    min-height: 30px;
    padding: 0 9px;
    font-size: 12px;
}}
QListWidget#aiMemoryList {{
    background: #FFFFFF;
    border: 1px solid {COLOR_BORDER};
    border-radius: 9px;
    outline: 0;
    padding: 4px;
    color: {COLOR_TEXT};
    font-size: 13px;
}}
QListWidget#aiMemoryList::item {{
    border: 1px solid transparent;
    border-radius: 7px;
    padding: 8px 10px;
    margin: 2px 0;
}}
QListWidget#aiMemoryList::item:hover {{
    background: {COLOR_SURFACE_HOVER};
}}
QListWidget#aiMemoryList::item:selected {{
    background: #EAF4FF;
    border-color: #B8D9F5;
    color: {COLOR_TEXT};
}}
QPushButton#aiMemoryAdd,
QPushButton#aiMemorySave {{
    background: {COLOR_PRIMARY};
    color: #FFFFFF;
    border: none;
    border-radius: 7px;
    min-height: 32px;
    padding: 0 14px;
    font-size: 12px;
    font-weight: 600;
}}
QPushButton#aiMemoryAdd:hover,
QPushButton#aiMemorySave:hover {{
    background: #106EBE;
}}
QPushButton#aiMemoryEdit,
QPushButton#aiMemoryDelete,
QPushButton#aiMemoryExport,
QPushButton#aiMemoryCancel,
QPushButton#aiMemoryClose {{
    background: #FFFFFF;
    border: 1px solid {COLOR_BORDER};
    border-radius: 7px;
    color: {COLOR_TEXT_SECONDARY};
    min-height: 32px;
    padding: 0 13px;
    font-size: 12px;
}}
QPushButton#aiMemoryEdit:hover,
QPushButton#aiMemoryDelete:hover,
QPushButton#aiMemoryExport:hover,
QPushButton#aiMemoryCancel:hover,
QPushButton#aiMemoryClose:hover {{
    background: {COLOR_SURFACE_HOVER};
    color: {COLOR_TEXT};
}}
QPushButton#aiMemoryDelete:hover {{
    color: #C42B1C;
}}
QPushButton#aiMemoryEdit:disabled,
QPushButton#aiMemoryDelete:disabled {{
    color: #B8C0CC;
    background: #F8FAFC;
}}
QPlainTextEdit#aiMemoryEditContent {{
    background: #FFFFFF;
    border: 1px solid {COLOR_BORDER};
    border-radius: 8px;
    color: {COLOR_TEXT};
    padding: 8px;
    font-size: 13px;
}}
QComboBox#aiMemoryEditScope {{
    background: #FFFFFF;
    border: 1px solid {COLOR_BORDER};
    border-radius: 7px;
    color: {COLOR_TEXT};
    min-height: 30px;
    padding: 0 9px;
    font-size: 12px;
}}
QLabel#aiMemoryEditError {{
    color: #C42B1C;
    font-size: 12px;
}}
"""


def _format_time(timestamp):
    try:
        return datetime.fromtimestamp(float(timestamp)).strftime(
            "%Y-%m-%d %H:%M")
    except (OSError, OverflowError, TypeError, ValueError):
        return ""


class MemoryEditDialog(QDialog):
    """新增或编辑一条长期记忆。"""

    def __init__(self, project_name="", memory=None, parent=None):
        super().__init__(parent)
        self.setObjectName("aiMemoryEditDialog")
        self.setWindowTitle("编辑记忆" if memory is not None else "新增记忆")
        self.setModal(True)
        self.resize(520, 360)
        self.setStyleSheet(_DIALOG_STYLE)
        self._values = {}
        self._memory = memory
        target_project = str(project_name or "").strip()
        if (
            memory is not None
            and str(memory.scope or "") == MEMORY_SCOPE_PROJECT
            and str(memory.project_name or "").strip()
        ):
            target_project = str(memory.project_name).strip()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        title = QLabel("编辑长期记忆" if memory is not None else "新增长期记忆")
        title.setObjectName("aiMemoryTitle")
        layout.addWidget(title)

        scope_row = QHBoxLayout()
        scope_row.setContentsMargins(0, 0, 0, 0)
        scope_row.setSpacing(8)
        scope_label = QLabel("作用域")
        scope_label.setObjectName("aiMemorySubtitle")
        scope_row.addWidget(scope_label)
        self.scope_combo = QComboBox()
        self.scope_combo.setObjectName("aiMemoryEditScope")
        self.scope_combo.addItem("全局（所有项目）", MEMORY_SCOPE_GLOBAL)
        if target_project:
            self.scope_combo.addItem(
                "项目：{}".format(target_project),
                MEMORY_SCOPE_PROJECT,
            )
        if memory is not None:
            self.scope_combo.setEnabled(False)
            index = self.scope_combo.findData(str(memory.scope or ""))
            if index >= 0:
                self.scope_combo.setCurrentIndex(index)
        elif target_project:
            index = self.scope_combo.findData(MEMORY_SCOPE_PROJECT)
            if index >= 0:
                self.scope_combo.setCurrentIndex(index)
        scope_row.addWidget(self.scope_combo, 1)
        layout.addLayout(scope_row)

        content_label = QLabel("记忆内容")
        content_label.setObjectName("aiMemorySubtitle")
        layout.addWidget(content_label)
        self.content_edit = QPlainTextEdit()
        self.content_edit.setObjectName("aiMemoryEditContent")
        self.content_edit.setPlaceholderText(
            "保存可复用的偏好、约定或事实，例如：回答先给结论，再补充证据。")
        if memory is not None:
            self.content_edit.setPlainText(str(memory.content or ""))
        layout.addWidget(self.content_edit, 1)

        tags_label = QLabel("标签（可选，用逗号分隔）")
        tags_label.setObjectName("aiMemorySubtitle")
        layout.addWidget(tags_label)
        self.tags_edit = QLineEdit()
        self.tags_edit.setObjectName("aiMemoryEditTags")
        self.tags_edit.setPlaceholderText("例如：回复风格, 偏好")
        if memory is not None:
            self.tags_edit.setText("、".join(memory.tags or ()))
        layout.addWidget(self.tags_edit)

        self.error_label = QLabel()
        self.error_label.setObjectName("aiMemoryEditError")
        self.error_label.setWordWrap(True)
        layout.addWidget(self.error_label)

        button_row = QHBoxLayout()
        button_row.setContentsMargins(0, 0, 0, 0)
        button_row.addStretch(1)
        self.cancel_button = QPushButton("取消")
        self.cancel_button.setObjectName("aiMemoryCancel")
        self.cancel_button.clicked.connect(self.reject)
        button_row.addWidget(self.cancel_button)
        self.save_button = QPushButton("保存")
        self.save_button.setObjectName("aiMemorySave")
        self.save_button.setDefault(True)
        self.save_button.clicked.connect(self.accept)
        button_row.addWidget(self.save_button)
        layout.addLayout(button_row)
        self.content_edit.setFocus()

    def accept(self):
        try:
            scope = normalize_memory_scope(
                self.scope_combo.currentData(),
                default=MEMORY_SCOPE_GLOBAL,
            )
            content = normalize_memory_content(
                self.content_edit.toPlainText())
            tags = normalize_memory_tags(self.tags_edit.text())
        except MemoryValidationError as exc:
            self.error_label.setText(str(exc))
            return
        self._values = {
            "scope": scope,
            "content": content,
            "tags": tags,
        }
        super().accept()

    def values(self):
        return dict(self._values)


def _wrapped_text_height(text, font, width):
    option = QTextOption()
    option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
    line_width = max(1.0, float(width))
    total = 0.0
    for paragraph in str(text or "").split("\n"):
        layout = QTextLayout(paragraph, font)
        layout.setTextOption(option)
        layout.beginLayout()
        created = False
        while True:
            line = layout.createLine()
            if not line.isValid():
                break
            created = True
            line.setLineWidth(line_width)
            total += line.height()
        layout.endLayout()
        if not created:
            total += QFontMetricsF(font).lineSpacing()
    return int(round(total))


class _WrappedListDelegate(QStyledItemDelegate):
    """让列表项按换行后的实际文字高度撑开，避免长记忆只显示几行。"""

    _HORIZONTAL_PADDING = 34
    _VERTICAL_PADDING = 22

    def sizeHint(self, option, index):
        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        width = 0
        widget = option.widget
        if widget is not None and hasattr(widget, "viewport"):
            width = int(widget.viewport().width())
        if width <= 0:
            width = int(option.rect.width())
        if width <= 0:
            width = 600
        content_width = max(80, width - self._HORIZONTAL_PADDING)
        height = _wrapped_text_height(text, option.font, content_width)
        return QSize(
            width,
            max(48, height + self._VERTICAL_PADDING),
        )


class MemoryDialog(QDialog):
    """查看、编辑、删除和导出安小护长期记忆。"""

    def __init__(self, store, project_name="", parent=None):
        super().__init__(parent)
        self._store = store
        self._project_name = str(project_name or "").strip()
        self.setObjectName("aiMemoryDialog")
        self.setWindowTitle("安小护长期记忆")
        self.resize(820, 700)
        self.setStyleSheet(_DIALOG_STYLE)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(10)

        title = QLabel("长期记忆")
        title.setObjectName("aiMemoryTitle")
        root.addWidget(title)
        subtitle = QLabel(
            "这里只保存你明确记住的内容；全局记忆适用于所有项目，"
            "项目记忆只在当前项目生效。Agent 提出的记忆只会进入下方"
            "待审核建议，必须由你接受后才会保存并用于后续对话。")
        subtitle.setObjectName("aiMemorySubtitle")
        subtitle.setWordWrap(True)
        root.addWidget(subtitle)

        filter_row = QHBoxLayout()
        filter_row.setContentsMargins(0, 0, 0, 0)
        filter_row.setSpacing(8)
        self.filter_combo = QComboBox()
        self.filter_combo.setObjectName("aiMemoryFilter")
        self.filter_combo.addItem("全部", "all")
        self.filter_combo.addItem("全局", MEMORY_SCOPE_GLOBAL)
        self.filter_combo.addItem(
            "当前项目：{}".format(self._project_name)
            if self._project_name else "当前项目（未选择）",
            MEMORY_SCOPE_PROJECT,
        )
        self.filter_combo.currentIndexChanged.connect(
            self._on_filter_changed)
        filter_row.addWidget(self.filter_combo)
        self.search_edit = QLineEdit()
        self.search_edit.setObjectName("aiMemorySearch")
        self.search_edit.setPlaceholderText("搜索记忆内容或标签")
        self.search_edit.textChanged.connect(self._on_search_changed)
        filter_row.addWidget(self.search_edit, 1)
        root.addLayout(filter_row)

        self.list_widget = QListWidget()
        self.list_widget.setObjectName("aiMemoryList")
        self.list_widget.setWordWrap(True)
        self.list_widget.setItemDelegate(
            _WrappedListDelegate(self.list_widget))
        self.list_widget.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list_widget.setVerticalScrollMode(
            QListWidget.ScrollMode.ScrollPerPixel)
        self.list_widget.setResizeMode(
            QListWidget.ResizeMode.Adjust)
        self.list_widget.setMinimumHeight(180)
        self.list_widget.setSelectionMode(
            QListWidget.SelectionMode.SingleSelection)
        self.list_widget.currentRowChanged.connect(
            self._update_buttons)
        root.addWidget(self.list_widget, 1)

        suggestion_title = QLabel(
            "待审核的记忆建议（接受后才会保存为长期记忆）")
        suggestion_title.setObjectName("aiMemorySubtitle")
        root.addWidget(suggestion_title)
        self.suggestion_list = QListWidget()
        self.suggestion_list.setObjectName("aiMemoryList")
        self.suggestion_list.setWordWrap(True)
        self.suggestion_list.setItemDelegate(
            _WrappedListDelegate(self.suggestion_list))
        self.suggestion_list.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.suggestion_list.setVerticalScrollMode(
            QListWidget.ScrollMode.ScrollPerPixel)
        self.suggestion_list.setResizeMode(
            QListWidget.ResizeMode.Adjust)
        self.suggestion_list.setFixedHeight(108)
        self.suggestion_list.setSelectionMode(
            QListWidget.SelectionMode.SingleSelection)
        self.suggestion_list.currentRowChanged.connect(
            self._on_suggestion_selected)
        root.addWidget(self.suggestion_list)
        self.suggestion_detail = QLabel()
        self.suggestion_detail.setObjectName("aiMemorySubtitle")
        self.suggestion_detail.setWordWrap(True)
        root.addWidget(self.suggestion_detail)
        suggestion_buttons = QHBoxLayout()
        suggestion_buttons.setContentsMargins(0, 0, 0, 0)
        suggestion_buttons.setSpacing(7)
        self.accept_suggestion_button = QPushButton("接受并保存")
        self.accept_suggestion_button.setObjectName("aiMemoryAdd")
        self.accept_suggestion_button.clicked.connect(
            self._on_accept_suggestion)
        suggestion_buttons.addWidget(self.accept_suggestion_button)
        self.reject_suggestion_button = QPushButton("忽略建议")
        self.reject_suggestion_button.setObjectName("aiMemoryDelete")
        self.reject_suggestion_button.clicked.connect(
            self._on_reject_suggestion)
        suggestion_buttons.addWidget(self.reject_suggestion_button)
        suggestion_buttons.addStretch(1)
        root.addLayout(suggestion_buttons)

        self.status_label = QLabel()
        self.status_label.setObjectName("aiMemoryStatus")
        self.status_label.setWordWrap(True)
        root.addWidget(self.status_label)

        button_row = QHBoxLayout()
        button_row.setContentsMargins(0, 0, 0, 0)
        button_row.setSpacing(7)
        self.add_button = QPushButton("新增")
        self.add_button.setObjectName("aiMemoryAdd")
        self.add_button.clicked.connect(self._on_add)
        button_row.addWidget(self.add_button)
        self.edit_button = QPushButton("编辑")
        self.edit_button.setObjectName("aiMemoryEdit")
        self.edit_button.clicked.connect(self._on_edit)
        button_row.addWidget(self.edit_button)
        self.delete_button = QPushButton("删除")
        self.delete_button.setObjectName("aiMemoryDelete")
        self.delete_button.clicked.connect(self._on_delete)
        button_row.addWidget(self.delete_button)
        self.export_button = QPushButton("导出")
        self.export_button.setObjectName("aiMemoryExport")
        self.export_button.clicked.connect(self._on_export)
        button_row.addWidget(self.export_button)
        button_row.addStretch(1)
        self.close_button = QPushButton("关闭")
        self.close_button.setObjectName("aiMemoryClose")
        self.close_button.clicked.connect(self.accept)
        button_row.addWidget(self.close_button)
        root.addLayout(button_row)

        self.refresh()

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        for view in (self.list_widget, self.suggestion_list):
            view.scheduleDelayedItemsLayout()
            view.viewport().update()

    def visible_memories(self):
        scope_filter = str(self.filter_combo.currentData() or "all")
        search = self.search_edit.text().strip()
        records = []
        for record in self._store.all_memories():
            if scope_filter == MEMORY_SCOPE_GLOBAL:
                if record.scope != MEMORY_SCOPE_GLOBAL:
                    continue
            elif scope_filter == MEMORY_SCOPE_PROJECT:
                if (
                    record.scope != MEMORY_SCOPE_PROJECT
                    or record.project_name != self._project_name
                ):
                    continue
            if search and not memory_matches_query(record, search):
                continue
            records.append(record)
        return records

    def refresh(self, select_id=""):
        selected_id = str(select_id or "")
        if not selected_id:
            selected = self.selected_memory()
            selected_id = selected.id if selected is not None else ""
        self.list_widget.blockSignals(True)
        self.list_widget.clear()
        selected_row = -1
        for index, record in enumerate(self.visible_memories()):
            tags = "、".join(record.tags or ()) or "无"
            meta = "{} · {} · ID {} · 标签：{}".format(
                memory_scope_label(record.scope, record.project_name),
                _format_time(record.updated_at),
                record.id[:8],
                tags,
            )
            item = QListWidgetItem(
                "{}\n{}".format(record.content, meta))
            item.setData(Qt.ItemDataRole.UserRole, record.id)
            item.setToolTip(
                "{}\nID：{}".format(record.content, record.id))
            self.list_widget.addItem(item)
            if record.id == selected_id:
                selected_row = index
        if selected_row < 0 and self.list_widget.count() > 0:
            selected_row = 0
        if selected_row >= 0:
            self.list_widget.setCurrentRow(selected_row)
        self.list_widget.blockSignals(False)
        self._update_buttons()
        self.refresh_suggestions()

    def visible_suggestions(self):
        return list(
            self._store.memory_suggestions_for_project(
                self._project_name) or ())

    def selected_suggestion(self):
        item = self.suggestion_list.currentItem()
        if item is None:
            return None
        suggestion_id = str(
            item.data(Qt.ItemDataRole.UserRole) or "")
        if not suggestion_id:
            return None
        return self._store.memory_suggestion(suggestion_id)

    def refresh_suggestions(self, select_id=""):
        selected_id = str(select_id or "")
        if not selected_id:
            selected = self.selected_suggestion()
            selected_id = selected.id if selected is not None else ""
        self.suggestion_list.blockSignals(True)
        self.suggestion_list.clear()
        selected_row = -1
        for index, suggestion in enumerate(self.visible_suggestions()):
            reason = " ".join(
                str(suggestion.reason or "").split())
            if len(reason) > 80:
                reason = reason[:80] + "…"
            meta = "{} · {} · 建议 ID {}".format(
                memory_scope_label(
                    suggestion.scope, suggestion.project_name),
                _format_time(suggestion.created_at),
                suggestion.id[:8],
            )
            if reason:
                meta += " · 理由：{}".format(reason)
            item = QListWidgetItem(
                "{}\n{}".format(suggestion.content, meta))
            item.setData(Qt.ItemDataRole.UserRole, suggestion.id)
            tooltip = [suggestion.content]
            if suggestion.reason:
                tooltip.append("理由：{}".format(suggestion.reason))
            if suggestion.tags:
                tooltip.append(
                    "标签：{}".format("、".join(suggestion.tags)))
            item.setToolTip("\n".join(tooltip))
            self.suggestion_list.addItem(item)
            if suggestion.id == selected_id:
                selected_row = index
        if selected_row < 0 and self.suggestion_list.count() > 0:
            selected_row = 0
        if selected_row >= 0:
            self.suggestion_list.setCurrentRow(selected_row)
        self.suggestion_list.blockSignals(False)
        self._update_suggestion_detail()
        self._update_suggestion_buttons()

    def _on_suggestion_selected(self, *_args):
        self._update_suggestion_detail()
        self._update_suggestion_buttons()

    def _update_suggestion_detail(self):
        suggestion = self.selected_suggestion()
        if suggestion is None:
            self.suggestion_detail.setText(
                "当前没有待审核的记忆建议。")
            return
        lines = [
            "作用域：{}".format(memory_scope_label(
                suggestion.scope, suggestion.project_name)),
        ]
        if suggestion.tags:
            lines.append("标签：{}".format(
                "、".join(suggestion.tags)))
        if suggestion.reason:
            lines.append("理由：{}".format(suggestion.reason))
        lines.append("内容：{}".format(suggestion.content))
        self.suggestion_detail.setText("\n".join(lines))

    def _update_suggestion_buttons(self, *_args):
        has_selection = self.selected_suggestion() is not None
        self.accept_suggestion_button.setEnabled(has_selection)
        self.reject_suggestion_button.setEnabled(has_selection)

    def accept_suggestion(self, suggestion_id):
        record = self._store.accept_memory_suggestion(suggestion_id)
        if record is None:
            self.status_label.setText(
                "建议不存在、已被处理，或无法保存为长期记忆。")
            self.refresh_suggestions()
            return None
        self.refresh(select_id=record.id)
        self.status_label.setText("已接受建议并保存为长期记忆。")
        return record

    def reject_suggestion(self, suggestion_id):
        deleted = self._store.delete_memory_suggestion(suggestion_id)
        self.status_label.setText(
            "已忽略该记忆建议。" if deleted else "建议不存在或已被处理。")
        self.refresh_suggestions()
        return deleted

    def _on_accept_suggestion(self):
        suggestion = self.selected_suggestion()
        if suggestion is not None:
            self.accept_suggestion(suggestion.id)

    def _on_reject_suggestion(self):
        suggestion = self.selected_suggestion()
        if suggestion is not None:
            self.reject_suggestion(suggestion.id)

    def _update_buttons(self, *_args):
        has_selection = self.selected_memory() is not None
        self.edit_button.setEnabled(has_selection)
        self.delete_button.setEnabled(has_selection)

    def selected_memory(self):
        item = self.list_widget.currentItem()
        if item is None:
            return None
        memory_id = str(
            item.data(Qt.ItemDataRole.UserRole) or "")
        if not memory_id:
            return None
        return self._store.memory(memory_id)

    def add_memory(self, content, scope=MEMORY_SCOPE_PROJECT, tags=()):
        scope = normalize_memory_scope(scope)
        project_name = (
            self._project_name
            if scope == MEMORY_SCOPE_PROJECT else ""
        )
        if scope == MEMORY_SCOPE_PROJECT and not project_name:
            raise ValueError("当前未选择项目，只能保存全局记忆。")
        record = self._store.add_memory(
            content,
            scope=scope,
            project_name=project_name,
            tags=tags,
            source="dialog",
        )
        self.status_label.setText("已保存记忆。")
        self.refresh(select_id=record.id)
        return record

    def edit_memory(self, memory_id, *, content=None, tags=None):
        record = self._store.update_memory(
            memory_id, content=content, tags=tags)
        if record is None:
            self.status_label.setText("记忆不存在或已被删除。")
            return None
        self.status_label.setText("记忆已更新。")
        self.refresh(select_id=record.id)
        return record

    def delete_memory(self, memory_id):
        deleted = self._store.delete_memory(memory_id)
        self.status_label.setText(
            "记忆已删除。" if deleted else "记忆不存在或已被删除。")
        self.refresh()
        return deleted

    def export_memories(self, path):
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        records = self._store.all_memories()
        payload = {
            "schema": "anxiaohu-memory/1",
            "exported_at": time.time(),
            "project_name": self._project_name,
            "memories": [memory_to_dict(item) for item in records],
        }
        temporary = ""
        try:
            with tempfile.NamedTemporaryFile(
                    "w", encoding="utf-8", newline="\n",
                    delete=False, dir=str(target.parent),
                    suffix=".tmp") as handle:
                temporary = handle.name
                json.dump(payload, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
            Path(temporary).replace(target)
            temporary = ""
        finally:
            if temporary:
                try:
                    Path(temporary).unlink()
                except OSError:
                    pass
        self.status_label.setText(
            "已导出 {} 条记忆到：{}".format(len(records), target))
        return target

    def _on_filter_changed(self, *_args):
        self.refresh()

    def _on_search_changed(self, *_args):
        self.refresh()

    def _on_add(self):
        dialog = MemoryEditDialog(self._project_name, parent=self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        values = dialog.values()
        try:
            self.add_memory(
                values["content"],
                scope=values["scope"],
                tags=values["tags"],
            )
        except (MemoryValidationError, ValueError) as exc:
            self.status_label.setText("保存失败：{}".format(exc))

    def _on_edit(self):
        memory = self.selected_memory()
        if memory is None:
            return
        dialog = MemoryEditDialog(
            self._project_name, memory=memory, parent=self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        values = dialog.values()
        try:
            self.edit_memory(
                memory.id,
                content=values["content"],
                tags=values["tags"],
            )
        except (MemoryValidationError, ValueError) as exc:
            self.status_label.setText("更新失败：{}".format(exc))

    def _on_delete(self):
        memory = self.selected_memory()
        if memory is None:
            return
        preview = memory.content
        if len(preview) > 120:
            preview = preview[:120] + "…"
        if not ask_yes_no(
                self,
                "删除长期记忆",
                "确定删除这条记忆吗？\n\n{}".format(preview),
                confirm_text="删除",
                danger=True):
            return
        self.delete_memory(memory.id)

    def _on_export(self):
        target, _selected = QFileDialog.getSaveFileName(
            self,
            "导出长期记忆",
            str(Path.home() / "安小护长期记忆.json"),
            "JSON (*.json)",
        )
        if not target:
            return
        if not target.lower().endswith(".json"):
            target += ".json"
        try:
            self.export_memories(target)
        except OSError as exc:
            self.status_label.setText("导出失败：{}".format(exc))

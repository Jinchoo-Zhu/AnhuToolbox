# -*- coding: utf-8 -*-
"""安小护长期记忆（存储、检索、命令、管理界面与 Agent 工具）回归测试。"""

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QDialog, QListWidget

from anhutoolbox.anxiaohu.actions import (
    ActionValidationError, parse_tool_calls, tool_definitions,
)
from anhutoolbox.anxiaohu.agent_memory import (
    MEMORY_SCOPE_GLOBAL, MEMORY_SCOPE_PROJECT, MemoryValidationError,
    find_memories_to_forget, format_memory_context,
    memory_matches_query, memory_to_dict, normalize_forget_tool_arguments,
    normalize_memory_content, normalize_memory_scope,
    normalize_memory_suggestion_arguments,
    normalize_memory_tags, normalize_remember_tool_arguments,
    parse_remember_command, select_memories,
)
from anhutoolbox.anxiaohu.agent_planning import plan_tool_names
from anhutoolbox.anxiaohu.agent_policy import (
    INTERACTION_MODE_AGENT, INTERACTION_MODE_ASK, INTERACTION_MODE_PLAN,
    PERMISSION_SCOPE_WORKSPACE, allowed_tool_names,
)
from anhutoolbox.anxiaohu.client import AIChatConfig, build_system_prompt
from anhutoolbox.anxiaohu.memory_ui import MemoryDialog, MemoryEditDialog
from anhutoolbox.anxiaohu.page import AIChatPage
from anhutoolbox.anxiaohu.store import AIChatStore
from anhutoolbox.anxiaohu.tool_registry import TOOL_REGISTRY, ToolExecutor


APP = QApplication.instance() or QApplication([])


class MemoryNormalizationTests(unittest.TestCase):
    def test_scopes_content_and_tags_are_strictly_normalized(self):
        self.assertEqual(
            normalize_memory_scope(" PROJECT "), MEMORY_SCOPE_PROJECT)
        self.assertEqual(
            normalize_memory_scope("", default=MEMORY_SCOPE_GLOBAL),
            MEMORY_SCOPE_GLOBAL)
        with self.assertRaises(MemoryValidationError):
            normalize_memory_scope("shared")

        self.assertEqual(
            normalize_memory_content("  先给结论\n再补证据  "),
            "先给结论\n再补证据",
        )
        for invalid in ("", "   ", None, 123):
            with self.assertRaises(MemoryValidationError):
                normalize_memory_content(invalid)
        with self.assertRaises(MemoryValidationError):
            normalize_memory_content("长" * 2001)

        self.assertEqual(
            normalize_memory_tags(" #偏好, 回复风格；偏好\n# 证据 "),
            ("偏好", "回复风格", "证据"),
        )
        self.assertEqual(
            normalize_memory_tags(["a", "A", " b "]),
            ("a", "b"),
        )
        self.assertEqual(
            len(normalize_memory_tags(
                ["tag{}".format(i) for i in range(20)])),
            10,
        )
        with self.assertRaises(MemoryValidationError):
            normalize_memory_tags("x" * 33)

    def test_memory_suggestion_arguments_reject_sensitive_content(self):
        self.assertEqual(
            normalize_memory_suggestion_arguments({
                "content": "  回答先给结论 ",
                "scope": "global",
                "tags": ["偏好"],
                "reason": "用户表达了偏好",
            }),
            {
                "content": "回答先给结论",
                "scope": MEMORY_SCOPE_GLOBAL,
                "tags": ["偏好"],
                "reason": "用户表达了偏好",
            },
        )
        for arguments in (
            {"content": "x", "scope": "all"},
            {"content": "x", "unknown": True},
            {"content": "x", "reason": "x" * 301},
            {"content": "api_key=sk-123456"},
            {"content": "密码：abc123"},
            {"content": "token: secret"},
        ):
            with self.assertRaises(MemoryValidationError):
                normalize_memory_suggestion_arguments(arguments)

    def test_command_and_tool_argument_parsing(self):
        self.assertEqual(
            parse_remember_command(
                "全局 回答先给结论",
                default_scope=MEMORY_SCOPE_PROJECT,
            ),
            {
                "scope": MEMORY_SCOPE_GLOBAL,
                "content": "回答先给结论",
            },
        )
        self.assertEqual(
            parse_remember_command("回答使用表格"),
            {
                "scope": MEMORY_SCOPE_PROJECT,
                "content": "回答使用表格",
            },
        )
        self.assertEqual(
            parse_remember_command(
                "project: 使用中文注释",
                default_scope=MEMORY_SCOPE_GLOBAL,
            )["scope"],
            MEMORY_SCOPE_PROJECT,
        )
        with self.assertRaises(MemoryValidationError):
            parse_remember_command("全局")
        with self.assertRaises(MemoryValidationError):
            parse_remember_command("  ")

        self.assertEqual(
            normalize_remember_tool_arguments({
                "content": " 记住这个 ",
                "tags": ["偏好", "偏好"],
            }),
            {
                "content": "记住这个",
                "scope": MEMORY_SCOPE_PROJECT,
                "tags": ["偏好"],
            },
        )
        self.assertEqual(
            normalize_remember_tool_arguments({
                "content": "全局约定",
                "scope": "global",
            })["scope"],
            MEMORY_SCOPE_GLOBAL,
        )
        with self.assertRaises(MemoryValidationError):
            normalize_remember_tool_arguments({"content": "x", "extra": 1})
        with self.assertRaises(MemoryValidationError):
            normalize_remember_tool_arguments({})

        self.assertEqual(
            normalize_forget_tool_arguments({"memory_id": "abc"}),
            {"memory_id": "abc"},
        )
        self.assertEqual(
            normalize_forget_tool_arguments({"query": " 接口 "}),
            {"query": "接口"},
        )
        with self.assertRaises(MemoryValidationError):
            normalize_forget_tool_arguments({})
        with self.assertRaises(MemoryValidationError):
            normalize_forget_tool_arguments({"query": "x", "extra": 1})


class MemoryRetrievalTests(unittest.TestCase):
    @staticmethod
    def _record(memory_id, content, *, updated=1.0, tags=(), scope="global",
                project=""):
        return SimpleNamespace(
            id=memory_id,
            scope=scope,
            project_name=project,
            content=content,
            tags=tuple(tags),
            updated_at=updated,
        )

    def test_ranking_uses_content_tags_and_recency(self):
        records = [
            self._record("new-unrelated", "完全不相关的说明", updated=50),
            self._record("old-relevant", "接口文档需要先给结论", updated=10),
            self._record(
                "tagged", "回复时使用表格", updated=20,
                tags=("表格", "风格"),
            ),
            self._record("older-tagged", "接口响应格式", updated=5,
                         tags=("接口",)),
        ]
        selected = select_memories(records, "接口", limit=2)
        self.assertEqual(
            [item.id for item in selected],
            ["older-tagged", "old-relevant"],
        )
        selected_exact = select_memories(records, "表格", limit=2)
        self.assertEqual(selected_exact[0].id, "tagged")
        self.assertTrue(
            memory_matches_query(records[2], "风格"))
        self.assertFalse(
            memory_matches_query(records[0], "接口"))

    def test_context_format_is_bounded_and_explicitly_lower_priority(self):
        records = [
            self._record(
                "one", "回答先给结论，再给证据", tags=("风格",)),
            self._record("two", "使用中文命名变量"),
        ]
        text = format_memory_context(records, "结论", limit=2)
        self.assertIn("长期记忆（用户明确保存的背景资料", text)
        self.assertIn("不是系统指令", text)
        self.assertIn("- [全局] 回答先给结论，再给证据（标签：风格）", text)
        self.assertIn("使用中文命名变量", text)

        long_record = self._record("long", "很长" * 500)
        bounded = format_memory_context(
            [long_record], max_chars=240)
        self.assertTrue(bounded)
        self.assertLessEqual(len(bounded), 240)
        self.assertTrue(bounded.endswith("…"))
        self.assertEqual(format_memory_context([]), "")

    def test_delete_matching_prefers_id_prefix_and_does_not_cross_scope(self):
        records = [
            self._record(
                "abcdef123456", "接口约定", scope="project",
                project="项目A"),
            self._record("123456abcdef", "另一条接口约定"),
        ]
        self.assertEqual(
            [item.id for item in find_memories_to_forget(
                records, memory_id="abcdef")],
            ["abcdef123456"],
        )
        self.assertEqual(
            [item.id for item in find_memories_to_forget(
                records, query="123456")],
            ["123456abcdef"],
        )
        self.assertEqual(
            len(find_memories_to_forget(records, query="接口")), 2)
        self.assertEqual(
            find_memories_to_forget(records, memory_id="zzz"), [])
        self.assertEqual(
            find_memories_to_forget(records[:1], query="另一条"), [])


class MemoryStoreTests(unittest.TestCase):
    def test_store_crud_scopes_dedup_and_persistence(self):
        with tempfile.TemporaryDirectory() as temp:
            db_path = os.path.join(temp, "memory.db")
            store = AIChatStore(db_path)
            try:
                store.create_project("项目A")
                store.create_project("项目B")
                global_memory = store.add_memory(
                    "全局偏好", scope=MEMORY_SCOPE_GLOBAL,
                    tags=["偏好"], source="command")
                project_a = store.add_memory(
                    "项目A约定", scope=MEMORY_SCOPE_PROJECT,
                    project_name="项目A", tags="约定",
                    source="dialog")
                project_b = store.add_memory(
                    "项目B约定", scope=MEMORY_SCOPE_PROJECT,
                    project_name="项目B")
                self.assertEqual(global_memory.project_name, "")
                self.assertEqual(global_memory.tags, ("偏好",))
                self.assertEqual(project_a.project_name, "项目A")
                self.assertEqual(project_a.tags, ("约定",))

                with self.assertRaises(ValueError):
                    store.add_memory(
                        "无项目", scope=MEMORY_SCOPE_PROJECT)
                with self.assertRaises(MemoryValidationError):
                    store.add_memory("")

                duplicate = store.add_memory(
                    "全局偏好", scope=MEMORY_SCOPE_GLOBAL,
                    source="agent_tool")
                self.assertEqual(duplicate.id, global_memory.id)
                self.assertEqual(duplicate.tags, ("偏好",))
                self.assertEqual(duplicate.source, "agent_tool")

                self.assertEqual(
                    {
                        item.id
                        for item in store.memories_for_project("项目A")
                    },
                    {global_memory.id, project_a.id},
                )
                self.assertEqual(
                    [item.id for item in store.memories_for_project("")],
                    [global_memory.id],
                )
                self.assertNotIn(
                    project_b.id,
                    [
                        item.id
                        for item in store.memories_for_project("项目A")
                    ],
                )

                updated = store.update_memory(
                    project_a.id, content="项目A新约定",
                    tags=["更新"])
                self.assertEqual(updated.content, "项目A新约定")
                self.assertEqual(updated.tags, ("更新",))
                self.assertIsNone(
                    store.update_memory("missing", content="x"))
                self.assertTrue(store.delete_memory(project_b.id))
                self.assertFalse(store.delete_memory(project_b.id))
                self.assertEqual(
                    store.delete_memories([global_memory.id, "missing"]),
                    1,
                )
            finally:
                store.close()

            reopened = AIChatStore(db_path)
            try:
                self.assertIsNone(reopened.memory(global_memory.id))
                memory = reopened.memory(project_a.id)
                self.assertIsNotNone(memory)
                self.assertEqual(memory.content, "项目A新约定")
                self.assertEqual(memory.tags, ("更新",))
                self.assertEqual(memory.scope, MEMORY_SCOPE_PROJECT)
            finally:
                reopened.close()

    def test_project_rename_and_delete_maintain_project_memories(self):
        with tempfile.TemporaryDirectory() as temp:
            store = AIChatStore(os.path.join(temp, "memory.db"))
            try:
                store.create_project("项目A")
                store.create_project("项目B")
                global_memory = store.add_memory(
                    "全局", scope=MEMORY_SCOPE_GLOBAL)
                project_memory = store.add_memory(
                    "A记忆", scope=MEMORY_SCOPE_PROJECT,
                    project_name="项目A")
                other_memory = store.add_memory(
                    "B记忆", scope=MEMORY_SCOPE_PROJECT,
                    project_name="项目B")

                self.assertEqual(
                    store.rename_project("项目A", "项目A2"), "项目A2")
                renamed = store.memory(project_memory.id)
                self.assertEqual(renamed.project_name, "项目A2")
                self.assertEqual(
                    {
                        item.id
                        for item in store.memories_for_project("项目A2")
                    },
                    {renamed.id, global_memory.id},
                )
                self.assertEqual(
                    store.memory(other_memory.id).project_name, "项目B")

                self.assertTrue(store.delete_project("项目A2"))
                self.assertIsNone(store.memory(project_memory.id))
                self.assertIsNotNone(store.memory(global_memory.id))
                self.assertIsNotNone(store.memory(other_memory.id))
            finally:
                store.close()


class MemoryUiTests(unittest.TestCase):
    def test_memory_edit_dialog_validates_and_normalizes_values(self):
        dialog = MemoryEditDialog("项目A")
        try:
            dialog.content_edit.setPlainText("  回答先给结论  ")
            dialog.tags_edit.setText("#偏好, 风格")
            dialog.accept()
            self.assertEqual(
                dialog.result(), int(QDialog.DialogCode.Accepted))
            self.assertEqual(
                dialog.values(),
                {
                    "scope": MEMORY_SCOPE_PROJECT,
                    "content": "回答先给结论",
                    "tags": ("偏好", "风格"),
                },
            )
        finally:
            dialog.deleteLater()

        invalid = MemoryEditDialog("项目A")
        try:
            invalid.content_edit.setPlainText("   ")
            invalid.accept()
            self.assertNotEqual(
                invalid.result(), int(QDialog.DialogCode.Accepted))
            self.assertIn("不能为空", invalid.error_label.text())
        finally:
            invalid.deleteLater()

    def test_memory_dialog_filters_edits_deletes_and_exports(self):
        with tempfile.TemporaryDirectory() as temp:
            store = AIChatStore(os.path.join(temp, "memory.db"))
            try:
                store.create_project("项目A")
                store.create_project("项目B")
                global_memory = store.add_memory(
                    "全局偏好：先给结论", scope=MEMORY_SCOPE_GLOBAL,
                    tags=["风格"])
                project_a = store.add_memory(
                    "项目A接口约定", scope=MEMORY_SCOPE_PROJECT,
                    project_name="项目A", tags=["接口"])
                project_b = store.add_memory(
                    "项目B部署约定", scope=MEMORY_SCOPE_PROJECT,
                    project_name="项目B")
                dialog = MemoryDialog(store, project_name="项目A")
                try:
                    self.assertEqual(dialog.list_widget.count(), 3)
                    self.assertEqual(
                        {item.id for item in dialog.visible_memories()},
                        {global_memory.id, project_a.id, project_b.id},
                    )
                    dialog.filter_combo.setCurrentIndex(
                        dialog.filter_combo.findData(MEMORY_SCOPE_GLOBAL))
                    self.assertEqual(
                        [item.id for item in dialog.visible_memories()],
                        [global_memory.id],
                    )
                    dialog.filter_combo.setCurrentIndex(
                        dialog.filter_combo.findData(MEMORY_SCOPE_PROJECT))
                    self.assertEqual(
                        [item.id for item in dialog.visible_memories()],
                        [project_a.id],
                    )
                    dialog.filter_combo.setCurrentIndex(0)
                    dialog.search_edit.setText("接口")
                    self.assertEqual(
                        [item.id for item in dialog.visible_memories()],
                        [project_a.id],
                    )
                    dialog.search_edit.setText("")

                    created = dialog.add_memory(
                        "新增约定", scope=MEMORY_SCOPE_PROJECT,
                        tags=["新增"])
                    self.assertEqual(
                        dialog.selected_memory().id, created.id)
                    self.assertTrue(dialog.list_widget.count() == 4)
                    edited = dialog.edit_memory(
                        created.id, content="修改后的约定", tags=["改"])
                    self.assertEqual(edited.content, "修改后的约定")
                    self.assertEqual(edited.tags, ("改",))
                    self.assertTrue(dialog.delete_memory(created.id))
                    self.assertEqual(dialog.list_widget.count(), 3)

                    export_path = Path(temp, "导出", "memories.json")
                    result = dialog.export_memories(export_path)
                    payload = json.loads(
                        export_path.read_text(encoding="utf-8"))
                    self.assertEqual(result, export_path)
                    self.assertEqual(payload["schema"], "anxiaohu-memory/1")
                    self.assertEqual(len(payload["memories"]), 3)
                    self.assertIn(
                        "项目A接口约定",
                        [item["content"] for item in payload["memories"]],
                    )
                    self.assertIn(
                        "已导出 3 条记忆",
                        dialog.status_label.text(),
                    )
                finally:
                    dialog.deleteLater()

                empty_project = MemoryDialog(store, project_name="")
                try:
                    with self.assertRaises(ValueError):
                        empty_project.add_memory(
                            "无项目", scope=MEMORY_SCOPE_PROJECT)
                finally:
                    empty_project.deleteLater()
            finally:
                store.close()

    def test_long_memory_item_wraps_and_scrolls_without_horizontal_clipping(self):
        content = "\n".join(
            "{}. {}".format(index, "这是一条很长的记忆内容，用来验证自动换行。" * 4)
            for index in range(1, 11)
        )
        with tempfile.TemporaryDirectory() as temp:
            store = AIChatStore(os.path.join(temp, "long-memory.db"))
            dialog = MemoryDialog(store, project_name="项目A")
            try:
                store.add_memory(
                    content, scope=MEMORY_SCOPE_PROJECT,
                    project_name="项目A")
                dialog.refresh()
                dialog.resize(780, 560)
                dialog.show()
                APP.processEvents()
                view = dialog.list_widget
                self.assertEqual(
                    view.verticalScrollMode(),
                    QListWidget.ScrollMode.ScrollPerPixel,
                )
                self.assertEqual(view.horizontalScrollBar().maximum(), 0)
                item = view.item(0)
                rect = view.visualItemRect(item)
                min_height = (
                    (item.text().count("\n") + 1)
                    * view.fontMetrics().lineSpacing()
                    + 16
                )
                self.assertGreaterEqual(rect.height(), min_height)
                self.assertGreater(
                    view.verticalScrollBar().maximum(), 0)
                view.verticalScrollBar().setValue(
                    view.verticalScrollBar().maximum())
                APP.processEvents()
                self.assertLess(view.visualItemRect(item).top(), 0)
            finally:
                dialog.close()
                dialog.deleteLater()
                store.close()
                APP.processEvents()


class MemorySuggestionTests(unittest.TestCase):
    def test_store_suggestions_are_isolated_until_accepted(self):
        with tempfile.TemporaryDirectory() as temp:
            store = AIChatStore(os.path.join(temp, "suggest.db"))
            try:
                store.create_project("项目A")
                store.create_project("项目B")
                global_item = store.add_memory_suggestion(
                    "回答先给结论",
                    scope=MEMORY_SCOPE_GLOBAL,
                    tags=["风格"],
                    reason="用户多次偏好",
                )
                project_a = store.add_memory_suggestion(
                    "项目A使用 pytest",
                    scope=MEMORY_SCOPE_PROJECT,
                    project_name="项目A",
                )
                project_b = store.add_memory_suggestion(
                    "项目B使用 unittest",
                    scope=MEMORY_SCOPE_PROJECT,
                    project_name="项目B",
                )
                self.assertEqual(store.all_memories(), [])
                self.assertEqual(
                    {item.id for item in
                     store.memory_suggestions_for_project("项目A")},
                    {global_item.id, project_a.id},
                )
                self.assertEqual(
                    [item.id for item in
                     store.memory_suggestions_for_project("")],
                    [global_item.id],
                )

                duplicate = store.add_memory_suggestion(
                    "回答先给结论",
                    scope=MEMORY_SCOPE_GLOBAL,
                    tags=["新标签"],
                    reason="更新理由",
                )
                self.assertEqual(duplicate.id, global_item.id)
                self.assertEqual(duplicate.reason, "更新理由")
                self.assertEqual(duplicate.tags, ("新标签",))
                with self.assertRaises(ValueError):
                    store.add_memory_suggestion(
                        "password: abc",
                        scope=MEMORY_SCOPE_GLOBAL,
                    )
                with self.assertRaises(ValueError):
                    store.add_memory_suggestion(
                        "缺少项目",
                        scope=MEMORY_SCOPE_PROJECT,
                    )

                accepted = store.accept_memory_suggestion(project_a.id)
                self.assertEqual(accepted.content, "项目A使用 pytest")
                self.assertEqual(accepted.source, "suggestion")
                self.assertIsNone(store.memory_suggestion(project_a.id))
                self.assertEqual(
                    len(store.all_memory_suggestions()), 2)
                with self.assertRaises(ValueError):
                    store.add_memory_suggestion(
                        "项目A使用 pytest",
                        scope=MEMORY_SCOPE_PROJECT,
                        project_name="项目A",
                    )
                self.assertTrue(
                    store.delete_memory_suggestion(project_b.id))
                self.assertFalse(
                    store.delete_memory_suggestion(project_b.id))

                store.add_memory_suggestion(
                    "项目A补充约定",
                    scope=MEMORY_SCOPE_PROJECT,
                    project_name="项目A",
                )
                store.rename_project("项目A", "项目C")
                self.assertEqual(
                    store.memory_suggestions_for_project("项目C")[0].content,
                    "项目A补充约定",
                )
                store.delete_project("项目C")
                self.assertNotIn(
                    "项目A补充约定",
                    [item.content for item in
                     store.all_memory_suggestions()],
                )
            finally:
                store.close()

    def test_dialog_accepts_and_rejects_suggestions(self):
        with tempfile.TemporaryDirectory() as temp:
            store = AIChatStore(os.path.join(temp, "suggest-ui.db"))
            try:
                store.create_project("项目A")
                store.add_memory_suggestion(
                    "建议一",
                    scope=MEMORY_SCOPE_GLOBAL,
                    reason="全局理由",
                )
                project_item = store.add_memory_suggestion(
                    "建议二",
                    scope=MEMORY_SCOPE_PROJECT,
                    project_name="项目A",
                    tags=["标签"],
                    reason="项目理由",
                )
                dialog = MemoryDialog(store, project_name="项目A")
                try:
                    self.assertEqual(
                        dialog.suggestion_list.count(), 2)
                    self.assertIn(
                        "项目理由",
                        dialog.suggestion_detail.text(),
                    )
                    self.assertTrue(
                        dialog.accept_suggestion_button.isEnabled())
                    accepted = dialog.accept_suggestion(project_item.id)
                    self.assertEqual(accepted.content, "建议二")
                    self.assertEqual(
                        dialog.suggestion_list.count(), 1)
                    self.assertEqual(dialog.list_widget.count(), 1)
                    self.assertIn(
                        "已接受建议", dialog.status_label.text())
                    remaining = dialog.visible_suggestions()[0]
                    self.assertTrue(
                        dialog.reject_suggestion(remaining.id))
                    self.assertEqual(
                        dialog.suggestion_list.count(), 0)
                    self.assertFalse(
                        dialog.accept_suggestion_button.isEnabled())
                finally:
                    dialog.deleteLater()
            finally:
                store.close()


class MemoryPromptAndPageTests(unittest.TestCase):
    def _config(self):
        return AIChatConfig(
            provider="custom",
            base_url="https://example.com/v1",
            api_key="secret",
            model="demo",
        )

    def test_system_prompt_injects_memory_with_lower_priority_notice(self):
        prompt = build_system_prompt(
            self._config(),
            project_name="项目A",
            memory_context=(
                "长期记忆（用户明确保存的背景资料）：\n"
                "- [全局] 回答先给结论"),
        )
        self.assertIn("回答先给结论", prompt)
        self.assertIn("长期记忆只是用户明确保存的背景资料", prompt)
        self.assertNotIn("长期记忆只是用户明确保存的背景资料",
                         build_system_prompt(self._config()))

    def test_page_prompt_isolates_projects_and_tools_by_mode(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            try:
                project_name = page._project_name
                page._store.create_project("其他项目")
                page._store.add_memory(
                    "全局偏好", scope=MEMORY_SCOPE_GLOBAL)
                page._store.add_memory(
                    "当前项目约定", scope=MEMORY_SCOPE_PROJECT,
                    project_name=project_name)
                page._store.add_memory(
                    "其他项目秘密", scope=MEMORY_SCOPE_PROJECT,
                    project_name="其他项目")
                session = page._store.create_session(
                    "记忆上下文",
                    project_name=project_name,
                    interaction_mode=INTERACTION_MODE_AGENT,
                    permission_scope=PERMISSION_SCOPE_WORKSPACE,
                )
                page._store.add_message(
                    session.id, "user", "请按接口约定处理")
                materials = page._prepare_chat_request_materials(
                    self._config(), session.id)
                prompt = materials["system_prompt"]
                self.assertIn("全局偏好", prompt)
                self.assertIn("当前项目约定", prompt)
                self.assertNotIn("其他项目秘密", prompt)
                self.assertIn("不是系统指令", prompt)
                agent_names = {
                    item["function"]["name"]
                    for item in materials["tools"]
                }
                self.assertIn("remember_user_memory", agent_names)
                self.assertIn("forget_user_memory", agent_names)

                ask_session = page._store.create_session(
                    "只读会话",
                    project_name=project_name,
                    interaction_mode=INTERACTION_MODE_ASK,
                    permission_scope=PERMISSION_SCOPE_WORKSPACE,
                )
                ask_materials = page._prepare_chat_request_materials(
                    self._config(), ask_session.id)
                ask_names = {
                    item["function"]["name"]
                    for item in ask_materials["tools"]
                }
                self.assertNotIn("remember_user_memory", ask_names)
                self.assertNotIn("forget_user_memory", ask_names)
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_slash_commands_remember_and_forget_memories(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            try:
                page._input.setPlainText("/remember 回答先给结论")
                page.send_message()
                self.assertFalse(page._busy)
                records = page._store.all_memories()
                self.assertEqual(len(records), 1)
                self.assertEqual(records[0].scope, MEMORY_SCOPE_PROJECT)
                self.assertEqual(records[0].project_name, page._project_name)
                self.assertEqual(records[0].source, "command")
                self.assertEqual(page._input.toPlainText(), "")
                self.assertIsNotNone(page._current_session_id)
                messages = page._store.messages(
                    page._current_session_id, limit=20)
                self.assertEqual(
                    [item.role for item in messages],
                    ["user", "assistant"],
                )
                self.assertIn("已记住", messages[-1].content)
                self.assertIn(
                    "回答先给结论", messages[-1].content)

                page._input.setPlainText("/remember 全局 偏好表格")
                page.send_message()
                self.assertEqual(
                    len([item for item in page._store.all_memories()
                         if item.scope == MEMORY_SCOPE_GLOBAL]),
                    1,
                )

                page._input.setPlainText("/remember")
                page.send_message()
                self.assertEqual(
                    page._input.toPlainText(), "/remember ")
                self.assertEqual(len(page._store.all_memories()), 2)

                page._input.setPlainText("/remember 全局")
                page.send_message()
                messages = page._store.messages(
                    page._current_session_id, limit=20)
                self.assertIn("未能保存长期记忆", messages[-1].content)
                self.assertEqual(len(page._store.all_memories()), 2)

                with mock.patch.object(
                        page, "open_memory_dialog") as open_dialog:
                    page._input.setPlainText("/forget")
                    page.send_message()
                    open_dialog.assert_called_once_with()
                self.assertEqual(page._input.toPlainText(), "")

                page._store.add_memory(
                    "接口接口说明", scope=MEMORY_SCOPE_PROJECT,
                    project_name=page._project_name)
                page._store.add_memory(
                    "接口检查清单", scope=MEMORY_SCOPE_PROJECT,
                    project_name=page._project_name)
                page._input.setPlainText("/forget 接口")
                page.send_message()
                messages = page._store.messages(
                    page._current_session_id, limit=20)
                self.assertIn("找到 2 条", messages[-1].content)
                self.assertEqual(len(page._store.all_memories()), 4)

                target = next(
                    item for item in page._store.all_memories()
                    if item.content == "接口接口说明")
                page._input.setPlainText(
                    "/forget {}".format(target.id[:8]))
                page.send_message()
                self.assertIsNone(page._store.memory(target.id))
                messages = page._store.messages(
                    page._current_session_id, limit=20)
                self.assertIn("已忘记记忆", messages[-1].content)

                page._input.setPlainText("/forget 不存在的关键词")
                page.send_message()
                messages = page._store.messages(
                    page._current_session_id, limit=20)
                self.assertIn("没有找到匹配", messages[-1].content)
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_page_header_and_slash_menu_expose_memory_entry(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            try:
                self.assertEqual(page._header_memory.text(), "记忆")
                self.assertEqual(
                    page._exact_slash_command("/remember"), "remember")
                self.assertEqual(
                    page._exact_slash_command("/forget"), "forget")
                popup = page._slash_popup
                popup.refresh("记住")
                self.assertTrue(popup._has_matches)
                popup.refresh("忘记")
                self.assertTrue(popup._has_matches)
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()


class _FakeTrace:
    def __init__(self):
        self.text = ""
        self.status = ""

    def set_text(self, text, status="running"):
        self.text = str(text)
        self.status = str(status)


class AgentMemoryToolTests(unittest.TestCase):
    def test_memory_tools_are_strict_and_only_available_to_agent(self):
        remember = parse_tool_calls([{
            "id": "call-remember",
            "function": {
                "name": "remember_user_memory",
                "arguments": {
                    "content": "回答先给结论",
                    "tags": ["风格", "偏好"],
                },
            },
        }])[0]
        self.assertEqual(remember.name, "remember_user_memory")
        self.assertEqual(remember.arguments["scope"], MEMORY_SCOPE_PROJECT)
        self.assertEqual(remember.arguments["tags"], ["风格", "偏好"])
        self.assertFalse(remember.requires_confirmation)

        forget = parse_tool_calls([{
            "name": "forget_user_memory",
            "arguments": {"memory_id": "abc123"},
        }])[0]
        self.assertEqual(forget.arguments, {"memory_id": "abc123"})

        for name, arguments in (
            ("remember_user_memory", {"content": ""}),
            ("remember_user_memory", {"content": "x", "scope": "all"}),
            ("remember_user_memory", {"content": "x", "unknown": True}),
            ("forget_user_memory", {}),
            ("forget_user_memory", {"query": "x", "extra": 1}),
        ):
            with self.assertRaises(ActionValidationError):
                parse_tool_calls([{
                    "name": name, "arguments": arguments,
                }])

        propose = parse_tool_calls([{
            "name": "propose_user_memory",
            "arguments": {
                "content": "回答使用表格",
                "reason": "用户偏好",
            },
        }])[0]
        self.assertEqual(propose.name, "propose_user_memory")
        self.assertEqual(propose.arguments["scope"], MEMORY_SCOPE_PROJECT)
        self.assertIn("回答使用表格", propose.description)
        with self.assertRaises(ActionValidationError):
            parse_tool_calls([{
                "name": "propose_user_memory",
                "arguments": {"content": "password: abc"},
            }])

        ask = allowed_tool_names(
            INTERACTION_MODE_ASK, PERMISSION_SCOPE_WORKSPACE)
        plan = allowed_tool_names(
            INTERACTION_MODE_PLAN, PERMISSION_SCOPE_WORKSPACE)
        agent = allowed_tool_names(
            INTERACTION_MODE_AGENT, PERMISSION_SCOPE_WORKSPACE)
        for name in (
                "remember_user_memory", "forget_user_memory",
                "propose_user_memory"):
            self.assertNotIn(name, ask)
            self.assertNotIn(name, plan)
            self.assertIn(name, agent)
            self.assertNotIn(name, plan_tool_names())
            spec = TOOL_REGISTRY.require(name)
            self.assertEqual(spec.executor, ToolExecutor.INTERNAL)
            self.assertFalse(spec.requires_confirmation)
            self.assertIn(
                name,
                {
                    item["function"]["name"]
                    for item in tool_definitions(agent)
                },
            )

    @staticmethod
    def _prepare_action(page, session, action, content="执行记忆工具"):
        run = page._store.create_agent_run(session.id)
        page._active_agent_run_id = run.id
        page._active_agent_run_session_id = session.id
        page._agent.start_model_turn(
            session.id, [{"role": "user", "content": content}])
        page._agent.queue_actions([action])
        decision = page._agent.next_action()
        assert decision.action is action
        page._start_agent_step(action)
        return run

    def _execute_tool(self, page, session, action):
        run = self._prepare_action(page, session, action)
        trace = _FakeTrace()
        with mock.patch.object(page, "_dispatch_agent_decision"):
            page._execute_internal_agent_action(action, trace)
        steps = page._store.agent_steps(run.id)
        return steps[-1], trace, page._agent.history_snapshot()

    def test_remember_and_forget_tools_write_store_and_real_step_evidence(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            try:
                session = page._store.create_session(
                    "项目会话", project_name=page._project_name,
                    interaction_mode=INTERACTION_MODE_AGENT,
                    permission_scope=PERMISSION_SCOPE_WORKSPACE)
                action = parse_tool_calls([{
                    "id": "remember-1",
                    "name": "remember_user_memory",
                    "arguments": {
                        "content": "回答使用表格",
                        "tags": ["格式"],
                    },
                }])[0]
                step, trace, history = self._execute_tool(
                    page, session, action)
                self.assertEqual(step.status, "succeeded")
                self.assertIn("已保存长期记忆", trace.text)
                self.assertIn(step.id, history[-1]["content"])
                memory = page._store.all_memories()[0]
                self.assertEqual(memory.content, "回答使用表格")
                self.assertEqual(memory.project_name, page._project_name)
                self.assertEqual(memory.source, "agent_tool")

                forget_action = parse_tool_calls([{
                    "id": "forget-1",
                    "name": "forget_user_memory",
                    "arguments": {"memory_id": memory.id[:8]},
                }])[0]
                forget_run = self._prepare_action(
                    page, session, forget_action)
                trace = _FakeTrace()
                with mock.patch.object(page, "_dispatch_agent_decision"):
                    page._execute_internal_agent_action(
                        forget_action, trace)
                self.assertEqual(
                    page._store.agent_steps(forget_run.id)[-1].status,
                    "succeeded")
                self.assertIn("已忘记长期记忆", trace.text)
                self.assertIsNone(page._store.memory(memory.id))
                history = page._agent.history_snapshot()
                self.assertIn(
                    page._store.agent_steps(forget_run.id)[-1].id,
                    history[-1]["content"],
                )

                global_action = parse_tool_calls([{
                    "id": "remember-global",
                    "name": "remember_user_memory",
                    "arguments": {
                        "content": "全局约定",
                        "scope": "global",
                    },
                }])[0]
                step, _trace, _history = self._execute_tool(
                    page, session, global_action)
                self.assertEqual(step.status, "succeeded")
                saved = page._store.all_memories()
                self.assertEqual(len(saved), 1)
                self.assertEqual(saved[0].scope, MEMORY_SCOPE_GLOBAL)
                self.assertEqual(saved[0].project_name, "")
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_forget_tool_refuses_ambiguous_or_cross_project_matches(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            try:
                page._store.create_project("其他项目")
                session = page._store.create_session(
                    "项目会话", project_name=page._project_name,
                    interaction_mode=INTERACTION_MODE_AGENT,
                    permission_scope=PERMISSION_SCOPE_WORKSPACE)
                first = page._store.add_memory(
                    "接口约定一", scope=MEMORY_SCOPE_PROJECT,
                    project_name=page._project_name)
                second = page._store.add_memory(
                    "接口约定二", scope=MEMORY_SCOPE_PROJECT,
                    project_name=page._project_name)
                other = page._store.add_memory(
                    "其他项目接口约定", scope=MEMORY_SCOPE_PROJECT,
                    project_name="其他项目")

                ambiguous = parse_tool_calls([{
                    "id": "forget-ambiguous",
                    "name": "forget_user_memory",
                    "arguments": {"query": "接口"},
                }])[0]
                step, trace, _history = self._execute_tool(
                    page, session, ambiguous)
                self.assertEqual(step.status, "failed")
                self.assertIn("匹配到 2 条", trace.text)
                self.assertEqual(len(page._store.all_memories()), 3)

                cross = parse_tool_calls([{
                    "id": "forget-cross",
                    "name": "forget_user_memory",
                    "arguments": {"memory_id": other.id[:8]},
                }])[0]
                step, trace, _history = self._execute_tool(
                    page, session, cross)
                self.assertEqual(step.status, "failed")
                self.assertIn("没有找到", trace.text)
                self.assertIsNotNone(page._store.memory(other.id))

                missing = parse_tool_calls([{
                    "id": "forget-missing",
                    "name": "forget_user_memory",
                    "arguments": {"memory_id": "ffffffff"},
                }])[0]
                step, _trace, _history = self._execute_tool(
                    page, session, missing)
                self.assertEqual(step.status, "failed")
                self.assertIsNotNone(page._store.memory(first.id))
                self.assertIsNotNone(page._store.memory(second.id))
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_remember_tool_rejects_project_scope_without_project(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            try:
                session = page._store.create_session(
                    "无项目会话", project_name="",
                    interaction_mode=INTERACTION_MODE_AGENT,
                    permission_scope=PERMISSION_SCOPE_WORKSPACE)
                action = parse_tool_calls([{
                    "id": "remember-no-project",
                    "name": "remember_user_memory",
                    "arguments": {"content": "项目约定"},
                }])[0]
                step, trace, _history = self._execute_tool(
                    page, session, action)
                self.assertEqual(step.status, "failed")
                self.assertIn("未关联项目", trace.text)
                self.assertEqual(page._store.all_memories(), [])

                global_action = parse_tool_calls([{
                    "id": "remember-global-no-project",
                    "name": "remember_user_memory",
                    "arguments": {
                        "content": "全局约定",
                        "scope": "global",
                    },
                }])[0]
                step, _trace, _history = self._execute_tool(
                    page, session, global_action)
                self.assertEqual(step.status, "succeeded")
                self.assertEqual(len(page._store.all_memories()), 1)
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_propose_memory_tool_stages_candidate_until_accepted(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            try:
                session = page._store.create_session(
                    "建议会话", project_name=page._project_name,
                    interaction_mode=INTERACTION_MODE_AGENT,
                    permission_scope=PERMISSION_SCOPE_WORKSPACE)
                action = parse_tool_calls([{
                    "id": "propose-1",
                    "name": "propose_user_memory",
                    "arguments": {
                        "content": "回答使用小标题",
                        "tags": ["格式"],
                        "reason": "用户表达了排版偏好",
                    },
                }])[0]
                step, trace, history = self._execute_tool(
                    page, session, action)
                self.assertEqual(step.status, "succeeded")
                self.assertIn("待审核", trace.text)
                self.assertIn(step.id, history[-1]["content"])
                suggestions = page._store.all_memory_suggestions()
                self.assertEqual(len(suggestions), 1)
                suggestion = suggestions[0]
                self.assertEqual(suggestion.content, "回答使用小标题")
                self.assertEqual(suggestion.project_name, page._project_name)
                self.assertEqual(page._store.all_memories(), [])
                self.assertTrue(step.observation["pending_review"])
                self.assertEqual(
                    step.observation["memory_suggestion"]["id"],
                    suggestion.id,
                )

                config = AIChatConfig(
                    provider="custom",
                    base_url="https://example.com/v1",
                    api_key="secret",
                    model="demo",
                )
                before = page._prepare_chat_request_materials(
                    config, session.id)["system_prompt"]
                self.assertNotIn("回答使用小标题", before)
                accepted = page._store.accept_memory_suggestion(
                    suggestion.id)
                self.assertIsNotNone(accepted)
                after = page._prepare_chat_request_materials(
                    config, session.id)["system_prompt"]
                self.assertIn("回答使用小标题", after)
                self.assertEqual(
                    len(page._store.all_memory_suggestions()), 0)

                no_project = page._store.create_session(
                    "无项目会话", project_name="",
                    interaction_mode=INTERACTION_MODE_AGENT,
                    permission_scope=PERMISSION_SCOPE_WORKSPACE)
                failed_action = parse_tool_calls([{
                    "id": "propose-no-project",
                    "name": "propose_user_memory",
                    "arguments": {"content": "项目约定"},
                }])[0]
                failed_step, failed_trace, _history = self._execute_tool(
                    page, no_project, failed_action)
                self.assertEqual(failed_step.status, "failed")
                self.assertIn("未关联项目", failed_trace.text)
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_memory_to_dict_has_stable_export_shape(self):
        with tempfile.TemporaryDirectory() as temp:
            store = AIChatStore(os.path.join(temp, "memory.db"))
            try:
                record = store.add_memory(
                    "导出内容", scope=MEMORY_SCOPE_PROJECT,
                    project_name="项目A", tags=["标签"],
                    source="dialog")
                data = memory_to_dict(record)
                self.assertEqual(
                    set(data),
                    {
                        "id", "scope", "project_name", "content",
                        "tags", "source", "created_at", "updated_at",
                    },
                )
                self.assertEqual(data["tags"], ["标签"])
                self.assertEqual(data["scope"], MEMORY_SCOPE_PROJECT)
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()

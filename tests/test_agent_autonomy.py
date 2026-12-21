# -*- coding: utf-8 -*-
"""安小护工具风险分级与会话自主等级回归测试。"""

import os
import sqlite3
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from anhutoolbox.anxiaohu.actions import parse_tool_calls
from anhutoolbox.anxiaohu.agent_policy import (
    AUTONOMY_AUTONOMOUS,
    AUTONOMY_CONSERVATIVE,
    AUTONOMY_STANDARD,
    INTERACTION_MODE_AGENT,
    PERMISSION_SCOPE_FULL,
    PERMISSION_SCOPE_WORKSPACE,
    TOOL_RISK_HIGH,
    TOOL_RISK_LOW,
    TOOL_RISK_MEDIUM,
    TOOL_RISK_READ,
    approval_required,
    autonomy_prompt,
    normalize_autonomy,
    tool_risk,
)
from anhutoolbox.anxiaohu.client import AIChatConfig, build_system_prompt
from anhutoolbox.anxiaohu.page import AIChatPage
from anhutoolbox.anxiaohu.store import AIChatStore


APP = QApplication.instance() or QApplication([])


class RiskPolicyTests(unittest.TestCase):
    def test_tool_risk_categories_cover_builtin_and_mcp_tools(self):
        self.assertEqual(tool_risk("workspace_read"), TOOL_RISK_READ)
        self.assertEqual(tool_risk("workspace_write"), TOOL_RISK_LOW)
        self.assertEqual(tool_risk("workspace_check"), TOOL_RISK_MEDIUM)
        self.assertEqual(tool_risk("shell_run"), TOOL_RISK_HIGH)
        self.assertEqual(tool_risk("mcp__demo__echo"), TOOL_RISK_HIGH)
        self.assertEqual(tool_risk("unknown_future_tool"), TOOL_RISK_HIGH)
        self.assertEqual(normalize_autonomy("unknown"), AUTONOMY_STANDARD)
        self.assertEqual(
            normalize_autonomy(AUTONOMY_CONSERVATIVE),
            AUTONOMY_CONSERVATIVE,
        )

    def test_approval_matrix_by_scope_and_autonomy(self):
        cases = [
            # name, scope, autonomy, arguments, requires, expected
            ("workspace_read", PERMISSION_SCOPE_WORKSPACE,
             AUTONOMY_CONSERVATIVE, {}, False, False),
            ("workspace_write", PERMISSION_SCOPE_WORKSPACE,
             AUTONOMY_STANDARD, {}, False, False),
            ("workspace_write", PERMISSION_SCOPE_WORKSPACE,
             AUTONOMY_CONSERVATIVE, {}, False, True),
            ("workspace_write", PERMISSION_SCOPE_WORKSPACE,
             AUTONOMY_AUTONOMOUS, {}, False, False),
            ("workspace_check", PERMISSION_SCOPE_WORKSPACE,
             AUTONOMY_STANDARD, {"kind": "tests"}, True, True),
            ("workspace_check", PERMISSION_SCOPE_WORKSPACE,
             AUTONOMY_AUTONOMOUS, {"kind": "tests"}, True, False),
            ("workspace_check", PERMISSION_SCOPE_WORKSPACE,
             AUTONOMY_CONSERVATIVE, {"kind": "tests"}, True, True),
            ("shell_run", PERMISSION_SCOPE_WORKSPACE,
             AUTONOMY_STANDARD, {}, True, True),
            ("shell_run", PERMISSION_SCOPE_WORKSPACE,
             AUTONOMY_AUTONOMOUS, {}, True, True),
            ("shell_run", PERMISSION_SCOPE_FULL,
             AUTONOMY_STANDARD, {}, True, False),
            ("shell_run", PERMISSION_SCOPE_FULL,
             AUTONOMY_AUTONOMOUS, {}, True, False),
            ("shell_run", PERMISSION_SCOPE_FULL,
             AUTONOMY_CONSERVATIVE, {}, True, True),
            ("workspace_check", PERMISSION_SCOPE_FULL,
             AUTONOMY_CONSERVATIVE, {}, True, True),
            ("browser_upload", PERMISSION_SCOPE_WORKSPACE,
             AUTONOMY_STANDARD, {}, False, False),
            ("browser_upload", PERMISSION_SCOPE_WORKSPACE,
             AUTONOMY_CONSERVATIVE, {}, False, True),
            ("mcp__demo__echo", PERMISSION_SCOPE_WORKSPACE,
             AUTONOMY_STANDARD, {}, True, True),
            ("mcp__demo__echo", PERMISSION_SCOPE_WORKSPACE,
             AUTONOMY_AUTONOMOUS, {}, True, True),
            ("mcp__demo__echo", PERMISSION_SCOPE_FULL,
             AUTONOMY_STANDARD, {}, True, False),
            ("mcp__demo__echo", PERMISSION_SCOPE_FULL,
             AUTONOMY_CONSERVATIVE, {}, True, True),
        ]
        for (name, scope, level, arguments,
             requires, expected) in cases:
            with self.subTest(
                    name=name, scope=scope, level=level):
                self.assertIs(
                    approval_required(
                        name,
                        permission_scope=scope,
                        autonomy=level,
                        arguments=arguments,
                        requires_confirmation=requires,
                    ),
                    expected,
                )

    def test_prompt_describes_autonomy_level(self):
        config = AIChatConfig(
            provider="custom",
            base_url="https://example.com/v1",
            api_key="secret",
            model="demo",
        )
        default_prompt = build_system_prompt(config)
        self.assertIn("当前会话自主等级：标准", default_prompt)
        prompt = build_system_prompt(
            config, autonomy=AUTONOMY_CONSERVATIVE)
        self.assertIn("当前会话自主等级：谨慎", prompt)
        self.assertIn("所有写入或操作都需要确认", prompt)
        ask = autonomy_prompt(
            "ask", PERMISSION_SCOPE_FULL, AUTONOMY_AUTONOMOUS)
        self.assertIn("Ask/Plan 模式下仍只允许只读工具", ask)


class AutonomyStoreAndPageTests(unittest.TestCase):
    def test_store_persists_autonomy_and_migrates_old_sessions(self):
        with tempfile.TemporaryDirectory() as temp:
            store = AIChatStore(os.path.join(temp, "chat.db"))
            session = store.create_session(
                "自主等级",
                autonomy=AUTONOMY_CONSERVATIVE,
            )
            self.assertEqual(session.autonomy, AUTONOMY_CONSERVATIVE)
            updated = store.update_session_settings(
                session.id, autonomy=AUTONOMY_AUTONOMOUS)
            self.assertEqual(updated.autonomy, AUTONOMY_AUTONOMOUS)
            self.assertEqual(
                store.session(session.id).autonomy,
                AUTONOMY_AUTONOMOUS,
            )
            self.assertEqual(
                store.sessions()[0].autonomy,
                AUTONOMY_AUTONOMOUS,
            )
            store.close()

            legacy_path = os.path.join(temp, "legacy.db")
            connection = sqlite3.connect(legacy_path)
            connection.execute(
                "CREATE TABLE sessions ("
                "id TEXT PRIMARY KEY, title TEXT NOT NULL, "
                "created_at REAL NOT NULL, updated_at REAL NOT NULL, "
                "project_name TEXT NOT NULL DEFAULT '', "
                "project_folder TEXT NOT NULL DEFAULT '', "
                "permission_scope TEXT NOT NULL DEFAULT 'workspace', "
                "interaction_mode TEXT NOT NULL DEFAULT 'agent')")
            connection.execute(
                "INSERT INTO sessions(id, title, created_at, updated_at) "
                "VALUES ('legacy', '旧会话', 1, 1)")
            connection.commit()
            connection.close()
            migrated = AIChatStore(legacy_path)
            try:
                self.assertEqual(
                    migrated.session("legacy").autonomy,
                    AUTONOMY_STANDARD,
                )
            finally:
                migrated.close()

    def test_page_autonomy_selector_and_effective_settings(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            try:
                combo = page._session_autonomy
                self.assertEqual(combo.count(), 3)
                self.assertEqual(
                    [combo.itemData(index) for index in range(3)],
                    [
                        AUTONOMY_CONSERVATIVE,
                        AUTONOMY_STANDARD,
                        AUTONOMY_AUTONOMOUS,
                    ],
                )
                page._show_autonomy_popup()
                page._choose_session_autonomy(AUTONOMY_CONSERVATIVE)
                self.assertEqual(
                    page._effective_session_settings()[
                        "ai_agent_autonomy"],
                    AUTONOMY_CONSERVATIVE,
                )
                page._session_mode.setCurrentIndex(
                    page._session_mode.findData(INTERACTION_MODE_AGENT))
                page._session_permission.setCurrentIndex(
                    page._session_permission.findData("workspace"))
                page._session_autonomy.setCurrentIndex(
                    page._session_autonomy.findData(
                        AUTONOMY_AUTONOMOUS))
                page._input.setPlainText("创建会话")
                page._ensure_session()
                session = page._store.session(page._current_session_id)
                self.assertEqual(session.autonomy, AUTONOMY_AUTONOMOUS)

                page._choose_session_autonomy(AUTONOMY_CONSERVATIVE)
                self.assertEqual(
                    page._store.session(
                        page._current_session_id).autonomy,
                    AUTONOMY_CONSERVATIVE,
                )
                self.assertIn(
                    "所有写入或操作都需要确认",
                    page._session_autonomy.toolTip(),
                )
                prompt = page._prepare_chat_request_materials(
                    AIChatConfig(
                        provider="custom",
                        base_url="https://example.com/v1",
                        api_key="secret",
                        model="demo",
                    ),
                    page._current_session_id,
                )["system_prompt"]
                self.assertIn("当前会话自主等级：谨慎", prompt)
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_queue_uses_session_risk_and_shows_risk_in_question(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            try:
                action = parse_tool_calls([{
                    "id": "risk-1",
                    "name": "workspace_check",
                    "arguments": {"kind": "tests"},
                }])[0]
                page._host_action_session_id = "blocked"
                page._queue_host_action(
                    action,
                    None,
                    permission_scope=PERMISSION_SCOPE_WORKSPACE,
                    autonomy=AUTONOMY_AUTONOMOUS,
                )
                entry = page._host_action_queue[-1]
                self.assertEqual(entry["risk_level"], TOOL_RISK_MEDIUM)
                self.assertEqual(
                    entry["autonomy"], AUTONOMY_AUTONOMOUS)
                self.assertFalse(entry["approval_required"])

                page._host_action_queue.clear()
                page._queue_host_action(
                    action,
                    None,
                    permission_scope=PERMISSION_SCOPE_FULL,
                    autonomy=AUTONOMY_CONSERVATIVE,
                )
                entry = page._host_action_queue[-1]
                self.assertTrue(entry["approval_required"])
                self.assertEqual(
                    entry["autonomy"], AUTONOMY_CONSERVATIVE)

                question = page._host_action_approval_question(
                    action, "", entry["risk_level"])
                self.assertIn("允许安小护执行", question)
                self.assertIn("风险等级：中风险", question)
                self.assertIn("有副作用的操作", question)

                shell_action = parse_tool_calls([{
                    "id": "risk-2",
                    "name": "shell_run",
                    "arguments": {"command": "Get-ChildItem"},
                }])[0]
                page._host_action_queue.clear()
                page._queue_host_action(
                    shell_action,
                    None,
                    permission_scope=PERMISSION_SCOPE_WORKSPACE,
                    autonomy=AUTONOMY_STANDARD,
                )
                self.assertTrue(
                    page._host_action_queue[-1]["approval_required"])
                self.assertEqual(
                    page._host_action_queue[-1]["risk_level"],
                    TOOL_RISK_HIGH,
                )
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()


if __name__ == "__main__":
    unittest.main()

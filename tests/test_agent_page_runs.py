# -*- coding: utf-8 -*-
"""安小护页面与 Agent Run 持久化的集成测试。"""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, Signal
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from anhutoolbox.anxiaohu.actions import ProposedAction
from anhutoolbox.anxiaohu.agent_models import (
    AgentApprovalStatus,
    AgentPlanItemStatus,
    AgentRunStatus,
    AgentStepStatus,
    AgentVerification,
    AgentVerificationStatus,
)
from anhutoolbox.anxiaohu.agent_delegation import (
    MAX_SUBAGENT_TOOL_ROUNDS, SUBAGENT_ACCESS_WORKSPACE_READ,
    SUBAGENT_READ_TOOL_NAMES,
)
from anhutoolbox.anxiaohu.agent_planning import (
    finish_plan_item, normalize_task_plan, verify_plan,
)
from anhutoolbox.anxiaohu.agent_policy import (
    INTERACTION_MODE_AGENT, INTERACTION_MODE_PLAN,
)
from anhutoolbox.anxiaohu.page import AIChatPage, AIChatSettingsDialog
from anhutoolbox.anxiaohu.store import AIChatStore


APP = QApplication.instance() or QApplication([])


class FakeSubagentWorker(QObject):
    chunk = Signal(str)
    tool_calls = Signal(object)
    completed = Signal(str)
    cancelled = Signal(str)
    failed = Signal(str)
    finished = Signal()

    instances = []

    def __init__(self, config, history, tools=None,
                 system_prompt="", parent=None):
        super().__init__(parent)
        self.config = config
        self.history = history
        self.tools = tools
        self.system_prompt = system_prompt
        self.started = False
        self.cancelled_requested = False
        self.__class__.instances.append(self)

    def start(self):
        self.started = True

    def cancel(self):
        self.cancelled_requested = True


class FakeSemanticReviewWorker(QObject):
    chunk = Signal(str)
    completed = Signal(str)
    cancelled = Signal(str)
    failed = Signal(str)
    finished = Signal()

    instances = []

    def __init__(self, config, history, tools=None,
                 system_prompt="", parent=None):
        super().__init__(parent)
        self.config = config
        self.history = history
        self.tools = tools
        self.system_prompt = system_prompt
        self.started = False
        self.cancelled_requested = False
        self.__class__.instances.append(self)

    def start(self):
        self.started = True

    def cancel(self):
        self.cancelled_requested = True

    def isRunning(self):
        return False


class FakeAIChatConfig:
    provider = "openai"
    model = "gpt-5"
    api_key = "test-key"
    base_url = "https://example.invalid/v1"
    reasoning_enabled = True
    reasoning_level = "medium"

    def validate(self):
        return ""


def make_action(call_id="call-1", name="workspace_read",
                arguments=None):
    return ProposedAction(
        call_id=call_id,
        name=name,
        arguments=arguments or {"path": "notes.txt"},
    )


class AgentPageRunTests(unittest.TestCase):
    def _make_page(self, temp):
        page = AIChatPage(temp)
        page.new_session()
        return page

    def test_safe_boundary_pause_persists_and_resumes_queue(self):
        with tempfile.TemporaryDirectory() as temp:
            page = self._make_page(temp)
            try:
                session_id = page._current_session_id
                message = page._store.add_message(
                    session_id, "user", "依次读取两个文件")
                run = page._store.create_agent_run(
                    session_id, message.id)
                page._active_agent_run_id = run.id
                page._active_agent_run_session_id = session_id
                page._agent.start_model_turn(
                    session_id,
                    [{"role": "user", "content": "依次读取两个文件"}],
                )
                page._agent.queue_actions([
                    make_action("call-1", arguments={"path": "a.txt"}),
                    make_action("call-2", arguments={"path": "b.txt"}),
                ])
                page._set_busy(True)

                page.request_agent_pause()

                stored = page._store.agent_run(run.id)
                self.assertEqual(
                    stored.status, AgentRunStatus.PAUSED.value)
                self.assertEqual(
                    len(stored.checkpoint["pending_actions"]), 2)
                self.assertFalse(page._busy)
                self.assertEqual(
                    page._store.latest_resumable_agent_run(
                        session_id).id,
                    run.id,
                )

                with mock.patch.object(
                        page, "_run_next_tool_action") as next_action:
                    self.assertTrue(page.resume_agent_run(run.id))
                    next_action.assert_called_once_with()
                self.assertEqual(
                    page._store.agent_run(run.id).status,
                    AgentRunStatus.RUNNING.value,
                )
                self.assertEqual(len(page._pending_tool_queue), 2)
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_resume_interrupted_action_is_not_replayed(self):
        with tempfile.TemporaryDirectory() as temp:
            page = self._make_page(temp)
            try:
                session_id = page._current_session_id
                message = page._store.add_message(
                    session_id, "user", "读取文件")
                page._agent.start_model_turn(
                    session_id,
                    [{"role": "user", "content": "读取文件"}],
                )
                action = make_action()
                page._agent.queue_actions([action])
                page._agent.next_action()
                checkpoint = page._agent.checkpoint()
                run = page._store.create_agent_run(
                    session_id,
                    message.id,
                    checkpoint=checkpoint,
                )
                step = page._store.start_agent_step(
                    run.id,
                    action.call_id,
                    action.name,
                    action.arguments,
                )
                page._store.update_agent_run_status(
                    run.id, AgentRunStatus.INTERRUPTED.value)
                emitted = []
                page.action_requested.connect(
                    lambda name, args: emitted.append((name, args)))

                with mock.patch.object(
                        page, "_continue_agent_browser") as continue_model:
                    self.assertTrue(page.resume_agent_run(run.id))
                    APP.processEvents()
                    continue_model.assert_called_once_with()

                self.assertEqual(emitted, [])
                steps = page._store.agent_steps(run.id)
                self.assertEqual(len(steps), 1)
                self.assertEqual(
                    steps[0].id, step.id)
                self.assertEqual(
                    steps[0].status,
                    AgentStepStatus.INTERRUPTED.value,
                )
                self.assertTrue(steps[0].observation["interrupted"])
                self.assertIn(
                    "未确认",
                    page._agent_history[-1]["content"],
                )
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_action_checkpoint_is_saved_before_host_execution(self):
        with tempfile.TemporaryDirectory() as temp:
            page = self._make_page(temp)
            try:
                session_id = page._current_session_id
                run = page._store.create_agent_run(session_id)
                page._active_agent_run_id = run.id
                page._active_agent_run_session_id = session_id
                page._agent.start_model_turn(
                    session_id,
                    [{"role": "user", "content": "打开网页"}],
                )
                action = make_action(
                    "call-nav",
                    "browser_open",
                    {"url": "https://example.com"},
                )
                page._agent.queue_actions([action])

                page._run_next_tool_action()

                stored = page._store.agent_run(run.id)
                self.assertEqual(
                    stored.checkpoint["current_action"]["call_id"],
                    action.call_id,
                )
                steps = page._store.agent_steps(run.id)
                self.assertEqual(len(steps), 1)
                self.assertEqual(
                    steps[0].status,
                    AgentStepStatus.RUNNING.value,
                )
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_stale_tool_timer_does_not_run_while_paused(self):
        with tempfile.TemporaryDirectory() as temp:
            page = self._make_page(temp)
            try:
                session_id = page._current_session_id
                run = page._store.create_agent_run(session_id)
                page._active_agent_run_id = run.id
                page._active_agent_run_session_id = session_id
                page._agent.start_model_turn(
                    session_id,
                    [{"role": "user", "content": "打开网页"}],
                )
                page._agent.queue_actions([make_action(
                    "call-nav",
                    "browser_open",
                    {"url": "https://example.com"},
                )])
                page._set_busy(True)
                self.assertTrue(page._pause_active_agent_run())
                requested = []
                page.action_requested.connect(
                    lambda name, args: requested.append(name))

                page._run_next_tool_action()

                self.assertEqual(requested, [])
                self.assertIsNone(page._pending_action)
                self.assertEqual(
                    page._store.agent_steps(run.id),
                    [],
                )
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_paused_run_callback_does_not_follow_session_switch(self):
        with tempfile.TemporaryDirectory() as temp:
            page = self._make_page(temp)
            try:
                session_id = page._current_session_id
                run = page._store.create_agent_run(session_id)
                page._active_agent_run_id = run.id
                page._active_agent_run_session_id = session_id
                page._agent.start_model_turn(
                    session_id,
                    [{"role": "user", "content": "打开网页"}],
                )
                page._agent.queue_actions([make_action(
                    "call-nav",
                    "browser_open",
                    {"url": "https://example.com"},
                )])
                requested = []
                page.action_requested.connect(
                    lambda name, args: requested.append(name))
                page._set_busy(True)
                page._schedule_agent_callback(
                    page._run_next_tool_action)

                self.assertTrue(page._pause_active_agent_run())
                page.new_session()
                for _ in range(3):
                    APP.processEvents()

                self.assertEqual(requested, [])
                self.assertIsNone(page._pending_action)
                self.assertEqual(
                    page._store.agent_steps(run.id),
                    [],
                )
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_cleanup_persists_interrupted_run_and_checkpoint(self):
        with tempfile.TemporaryDirectory() as temp:
            db_path = os.path.join(temp, "ai_chat.db")
            page = self._make_page(temp)
            try:
                session_id = page._current_session_id
                page._agent.start_model_turn(
                    session_id,
                    [{"role": "user", "content": "写入文件"}],
                )
                action = make_action(
                    "call-write", "workspace_write",
                    {"path": "result.txt", "content": "完成"})
                page._agent.queue_actions([action])
                page._agent.next_action()
                run = page._store.create_agent_run(
                    session_id,
                    checkpoint=page._agent.checkpoint(),
                )
                page._active_agent_run_id = run.id
                page._active_agent_run_session_id = session_id
                page._persist_agent_plan(run.id, normalize_task_plan({
                    "objective": "写入文件",
                    "acceptance_criteria": ["文件写入完成"],
                    "items": [{
                        "id": "write",
                        "title": "写入结果文件",
                        "tool": "workspace_write",
                    }],
                }))
                step = page._start_agent_step(action)
                self.assertIsNotNone(step)

                page.cleanup()

                reopened = AIChatStore(db_path)
                try:
                    stored_run = reopened.agent_run(run.id)
                    self.assertEqual(
                        stored_run.status,
                        AgentRunStatus.INTERRUPTED.value,
                    )
                    self.assertIsNotNone(stored_run.checkpoint)
                    self.assertEqual(
                        stored_run.plan.items[0].status,
                        AgentPlanItemStatus.FAILED.value,
                    )
                    stored_step = reopened.agent_steps(run.id)[0]
                    self.assertEqual(
                        stored_step.status,
                        AgentStepStatus.INTERRUPTED.value,
                    )
                finally:
                    reopened.close()
            finally:
                page.deleteLater()
                APP.processEvents()

    def test_step_approval_and_artifact_are_recorded_for_active_run(self):
        with tempfile.TemporaryDirectory() as temp:
            page = self._make_page(temp)
            try:
                session_id = page._current_session_id
                run = page._store.create_agent_run(session_id)
                page._active_agent_run_id = run.id
                page._active_agent_run_session_id = session_id
                action = make_action()
                page._start_agent_step(action)
                page._record_agent_approval(
                    "读取工作区文件",
                    AgentApprovalStatus.APPROVED,
                    details={"description": "测试"},
                )
                page._record_download_artifact({
                    "completed": True,
                    "save_path": os.path.join(temp, "result.txt"),
                    "file_name": "result.txt",
                    "received_bytes": 4,
                    "total_bytes": 4,
                    "url": "https://example.com/result.txt",
                })
                page._finish_agent_step(
                    AgentStepStatus.SUCCEEDED,
                    "读取完成",
                    {"ok": True},
                )

                steps = page._store.agent_steps(run.id)
                self.assertEqual(len(steps), 1)
                self.assertEqual(
                    steps[0].status,
                    AgentStepStatus.SUCCEEDED.value,
                )
                approvals = page._store.agent_approvals(run.id)
                self.assertEqual(
                    approvals[0].status,
                    AgentApprovalStatus.APPROVED.value,
                )
                artifacts = page._store.agent_artifacts(run.id)
                self.assertEqual(artifacts[0].name, "result.txt")
                self.assertEqual(artifacts[0].size, 4)
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_file_change_result_records_artifact_and_completion_summary(self):
        with tempfile.TemporaryDirectory() as temp:
            page = self._make_page(temp)
            try:
                session_id = page._current_session_id
                run = page._store.create_agent_run(session_id)
                page._active_agent_run_id = run.id
                page._active_agent_run_session_id = session_id
                action = make_action(
                    "call-write",
                    "workspace_write",
                    {"path": "demo.py", "content": "print('ok')"},
                )
                with mock.patch.object(
                        page, "_dispatch_agent_decision"):
                    page._agent.start_model_turn(
                        session_id,
                        [{"role": "user", "content": "写入文件"}],
                    )
                    page._agent.queue_actions([action])
                    page._agent.next_action()
                    page._start_agent_step(action)
                    page._pending_action = action
                    page._pending_action_session_id = session_id
                    page.handle_action_result(
                        True,
                        "写入完成",
                        {
                            "path": "demo.py",
                            "bytes": 11,
                            "_anhu_file_change": {
                                "path": os.path.join(temp, "demo.py"),
                                "display_path": "demo.py",
                                "added": 1,
                                "removed": 0,
                                "diff": (
                                    "--- a/demo.py\n"
                                    "+++ b/demo.py\n"
                                    "@@ -0,0 +1 @@\n"
                                    "+print('ok')"
                                ),
                                "truncated": False,
                            },
                        },
                    )

                artifacts = page._store.agent_artifacts(run.id)
                self.assertEqual(len(artifacts), 1)
                self.assertEqual(artifacts[0].kind, "edited_file")
                self.assertEqual(
                    artifacts[0].metadata["display_path"], "demo.py")
                steps = page._store.agent_steps(run.id)
                self.assertEqual(len(steps), 1)
                self.assertNotIn(
                    "_anhu_file_change", steps[0].observation)

                page._finish_agent_run(
                    run.id, AgentRunStatus.COMPLETED)
                summary_messages = [
                    message
                    for message in page._store.messages(session_id)
                    if any(
                        isinstance(attachment, dict)
                        and attachment.get("kind") == "agent_edit_summary"
                        for attachment in list(
                            message.attachments or [])
                    )
                ]
                self.assertEqual(len(summary_messages), 1)
                self.assertEqual(
                    summary_messages[0].attachments[0]["files"][0][
                        "display_path"],
                    "demo.py",
                )
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_terminal_run_clears_resume_checkpoint(self):
        with tempfile.TemporaryDirectory() as temp:
            page = self._make_page(temp)
            try:
                session_id = page._current_session_id
                page._agent.start_model_turn(
                    session_id,
                    [{"role": "user", "content": "完成任务"}],
                )
                run = page._store.create_agent_run(
                    session_id,
                    checkpoint=page._agent.checkpoint(),
                )
                page._active_agent_run_id = run.id
                page._active_agent_run_session_id = session_id

                page._finish_active_agent_run(
                    AgentRunStatus.COMPLETED)

                stored = page._store.agent_run(run.id)
                self.assertEqual(
                    stored.status,
                    AgentRunStatus.COMPLETED.value,
                )
                self.assertIsNone(stored.checkpoint)
                self.assertIsNotNone(stored.finished_at)
                self.assertIsNone(
                    page._store.latest_resumable_agent_run(
                        session_id)
                )
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_internal_plan_action_is_hosted_without_main_window_dispatch(self):
        with tempfile.TemporaryDirectory() as temp:
            page = self._make_page(temp)
            try:
                session_id = page._current_session_id
                run = page._store.create_agent_run(session_id)
                page._active_agent_run_id = run.id
                page._active_agent_run_session_id = session_id
                page._agent.start_model_turn(
                    session_id,
                    [{"role": "user", "content": "读取并汇报"}],
                )
                arguments = {
                    "objective": "读取并汇报",
                    "acceptance_criteria": ["取得正文"],
                    "items": [{
                        "id": "read",
                        "title": "读取文件",
                        "tool": "workspace_read",
                    }],
                }
                action = make_action(
                    "call-plan", "update_task_plan", arguments)
                page._agent.queue_actions([action])
                emitted = []
                page.action_requested.connect(
                    lambda name, args: emitted.append(name))

                with mock.patch.object(
                        page, "_dispatch_agent_decision"):
                    page._run_next_tool_action()

                self.assertEqual(emitted, [])
                stored = page._store.agent_run(run.id)
                self.assertEqual(stored.plan.objective, "读取并汇报")
                steps = page._store.agent_steps(run.id)
                self.assertEqual(steps[0].name, "update_task_plan")
                self.assertEqual(
                    steps[0].status,
                    AgentStepStatus.SUCCEEDED.value,
                )
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_plan_item_follows_host_step_status(self):
        with tempfile.TemporaryDirectory() as temp:
            page = self._make_page(temp)
            try:
                session_id = page._current_session_id
                run = page._store.create_agent_run(session_id)
                page._active_agent_run_id = run.id
                page._active_agent_run_session_id = session_id
                action = make_action()
                with mock.patch.object(
                        page, "_dispatch_agent_decision"):
                    page._agent.start_model_turn(
                        session_id,
                        [{"role": "user", "content": "读取文件"}],
                    )
                    page._agent.queue_actions([action])
                    page._agent.next_action()
                    plan_action = make_action(
                        "call-plan", "update_task_plan", {
                            "objective": "读取文件",
                            "acceptance_criteria": ["取得正文"],
                            "items": [{
                                "id": "read",
                                "title": "读取文件",
                                "tool": "workspace_read",
                            }],
                        })
                    page._execute_internal_agent_action(
                        plan_action, mock.Mock())
                    page._start_agent_step(action)
                    page._finish_agent_step(
                        AgentStepStatus.SUCCEEDED,
                        "读取完成",
                        {"ok": True},
                    )

                stored_plan = page._store.agent_run(run.id).plan
                self.assertEqual(
                    stored_plan.items[0].status,
                    AgentPlanItemStatus.SUCCEEDED.value,
                )
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_plan_verification_is_persisted_from_host_steps(self):
        with tempfile.TemporaryDirectory() as temp:
            page = self._make_page(temp)
            try:
                session_id = page._current_session_id
                run = page._store.create_agent_run(session_id)
                page._active_agent_run_id = run.id
                page._active_agent_run_session_id = session_id
                plan_action = make_action(
                    "call-plan", "update_task_plan", {
                        "objective": "读取文件",
                        "acceptance_criteria": ["取得正文"],
                        "items": [{
                            "id": "read",
                            "title": "读取文件",
                            "tool": "workspace_read",
                        }],
                    })
                with mock.patch.object(
                        page, "_dispatch_agent_decision"):
                    page._execute_internal_agent_action(
                        plan_action, mock.Mock())

                verification = page._verify_active_agent_run()

                self.assertEqual(
                    verification.status,
                    AgentVerificationStatus.INCOMPLETE.value,
                )
                self.assertEqual(
                    page._store.agent_run(run.id).verification.status,
                    AgentVerificationStatus.INCOMPLETE.value,
                )
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_completion_report_is_validated_and_persisted(self):
        with tempfile.TemporaryDirectory() as temp:
            page = self._make_page(temp)
            try:
                session_id = page._current_session_id
                run = page._store.create_agent_run(session_id)
                page._active_agent_run_id = run.id
                page._active_agent_run_session_id = session_id
                plan = normalize_task_plan({
                    "objective": "读取并确认正文",
                    "acceptance_criteria": ["取得文件正文"],
                    "items": [{
                        "id": "read",
                        "title": "读取文件",
                        "tool": "workspace_read",
                    }],
                })
                plan = finish_plan_item(
                    plan,
                    "read",
                    AgentPlanItemStatus.SUCCEEDED,
                    "已读取",
                )
                page._store.set_agent_run_plan(run.id, plan)
                read_step = page._store.start_agent_step(
                    run.id,
                    "call-read",
                    "workspace_read",
                    {"path": "notes.txt"},
                )
                page._store.finish_agent_step(
                    read_step.id,
                    AgentStepStatus.SUCCEEDED.value,
                    "读取成功",
                    {"ok": True},
                )
                report = {
                    "criteria": [{
                        "criterion": "取得文件正文",
                        "status": "passed",
                        "evidence_step_ids": [read_step.id],
                        "summary": "宿主读取成功。",
                    }],
                    "limitations": "",
                }
                action = make_action(
                    "call-report",
                    "submit_completion_report",
                    report,
                )
                page._agent.start_model_turn(
                    session_id,
                    [{"role": "user", "content": "读取文件"}],
                )
                page._agent.queue_actions([action])
                page._agent.next_action()
                report_step = page._store.start_agent_step(
                    run.id,
                    action.call_id,
                    action.name,
                    action.arguments,
                )
                page._active_agent_step_id = report_step.id

                with mock.patch.object(
                        page, "_dispatch_agent_decision"):
                    page._submit_agent_completion_report(
                        action, mock.Mock())

                steps = page._store.agent_steps(run.id)
                submitted = next(
                    step for step in steps
                    if step.id == report_step.id
                )
                self.assertEqual(
                    submitted.status,
                    AgentStepStatus.SUCCEEDED.value,
                )
                self.assertEqual(
                    submitted.observation[
                        "completion_report_status"],
                    "passed",
                )
                self.assertIn(
                    "completion_report_submitted",
                    {
                        event.kind
                        for event in page._store.agent_events(run.id)
                    },
                )
                with mock.patch.object(
                        page, "_append_tool_trace"):
                    verification = page._verify_active_agent_run()
                self.assertEqual(
                    verification.status,
                    AgentVerificationStatus.HOST_VERIFIED.value,
                )
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_forged_completion_report_is_rejected_before_completion(self):
        with tempfile.TemporaryDirectory() as temp:
            page = self._make_page(temp)
            try:
                session_id = page._current_session_id
                run = page._store.create_agent_run(session_id)
                page._active_agent_run_id = run.id
                page._active_agent_run_session_id = session_id
                page._store.set_agent_run_plan(
                    run.id,
                    normalize_task_plan({
                        "objective": "读取并确认正文",
                        "acceptance_criteria": ["取得文件正文"],
                        "items": [{
                            "id": "read",
                            "title": "读取文件",
                            "tool": "workspace_read",
                        }],
                    }),
                )
                report = {
                    "criteria": [{
                        "criterion": "取得文件正文",
                        "status": "passed",
                        "evidence_step_ids": ["forged-step"],
                        "summary": "伪造证据。",
                    }],
                    "limitations": "",
                }
                action = make_action(
                    "call-forged-report",
                    "submit_completion_report",
                    report,
                )
                page._agent.start_model_turn(
                    session_id,
                    [{"role": "user", "content": "读取文件"}],
                )
                page._agent.queue_actions([action])
                page._agent.next_action()
                report_step = page._store.start_agent_step(
                    run.id,
                    action.call_id,
                    action.name,
                    action.arguments,
                )
                page._active_agent_step_id = report_step.id
                trace = mock.Mock()

                with mock.patch.object(
                        page, "_dispatch_agent_decision"):
                    page._submit_agent_completion_report(
                        action, trace)

                stored = next(
                    step for step in page._store.agent_steps(run.id)
                    if step.id == report_step.id
                )
                self.assertEqual(
                    stored.status,
                    AgentStepStatus.FAILED.value,
                )
                self.assertIn(
                    "不存在的步骤",
                    stored.message,
                )
                self.assertFalse(any(
                    event.kind == "completion_report_submitted"
                    for event in page._store.agent_events(run.id)
                ))
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_incomplete_completion_requests_a_bounded_repair_turn(self):
        with tempfile.TemporaryDirectory() as temp:
            page = self._make_page(temp)
            try:
                session_id = page._current_session_id
                run = page._store.create_agent_run(session_id)
                page._active_agent_run_id = run.id
                page._active_agent_run_session_id = session_id
                page._agent.start_model_turn(
                    session_id,
                    [{"role": "user", "content": "修改并测试代码"}],
                )
                plan_action = make_action(
                    "call-plan", "update_task_plan", {
                        "objective": "修改并测试代码",
                        "acceptance_criteria": ["自动化测试通过"],
                        "items": [{
                            "id": "test",
                            "title": "运行测试",
                            "tool": "shell_run",
                            "acceptance": "测试命令退出码为 0",
                        }],
                    })
                with mock.patch.object(
                        page, "_dispatch_agent_decision"):
                    page._execute_internal_agent_action(
                        plan_action, mock.Mock())

                scheduled = []
                with mock.patch.object(
                        page, "_schedule_agent_callback",
                        side_effect=lambda callback, delay=0:
                            scheduled.append((callback, delay))):
                    page._on_completed("已经全部完成。")

                stored = page._store.agent_run(run.id)
                self.assertEqual(
                    stored.status, AgentRunStatus.RUNNING.value)
                events = page._store.agent_events(run.id)
                retry_events = [
                    event for event in events
                    if event.kind == "completion_gate_retry"
                ]
                self.assertEqual(len(retry_events), 1)
                self.assertEqual(
                    retry_events[0].payload["attempt"], 1)
                self.assertEqual(
                    page._agent_history[-1]["role"], "user")
                self.assertIn(
                    "完成核验未通过",
                    page._agent_history[-1]["content"],
                )
                self.assertEqual(
                    scheduled[0][0], page._continue_agent_browser)
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def _prepare_semantic_review_page(self, page):
        session_id = page._current_session_id
        page._store.update_session_settings(
            session_id,
            interaction_mode=INTERACTION_MODE_AGENT,
        )
        message = page._store.add_message(
            session_id,
            "user",
            "更新 notes.txt，运行测试并说明结果。",
        )
        run = page._store.create_agent_run(
            session_id, message.id)
        page._store.set_agent_run_plan(
            run.id,
            normalize_task_plan({
                "objective": "更新文件并验证",
                "acceptance_criteria": [
                    "自动化测试通过",
                    "最终答复说明变更",
                ],
                "items": [{
                    "id": "edit",
                    "title": "编辑文件",
                    "tool": "workspace_patch",
                    "acceptance": "补丁成功应用",
                }],
            }),
        )
        page._active_agent_run_id = run.id
        page._active_agent_run_session_id = session_id
        page._agent.start_model_turn(
            session_id,
            [{"role": "user", "content": message.content}],
        )
        page._set_busy(True)
        host = AgentVerification(
            status=AgentVerificationStatus.HOST_VERIFIED.value,
            summary="宿主证据完整",
            evidence=("测试命令退出码为 0",),
            created_at=123.0,
        )
        return session_id, run, host

    def test_semantic_review_passes_and_persists_independent_evidence(self):
        with tempfile.TemporaryDirectory() as temp:
            page = self._make_page(temp)
            try:
                session_id, run, host = (
                    self._prepare_semantic_review_page(page))
                FakeSemanticReviewWorker.instances = []
                review = {
                    "verdict": "passed",
                    "summary": "答复与宿主测试证据一致。",
                    "criteria": [
                        {
                            "criterion_id": "acceptance-1",
                            "status": "passed",
                            "finding": "宿主测试证据显示已通过。",
                            "evidence": [
                                "[host-verification] 测试退出码为 0",
                            ],
                        },
                        {
                            "criterion_id": "acceptance-2",
                            "status": "passed",
                            "finding": "最终答复说明了修改和测试。",
                            "evidence": [
                                "[host-verification] 宿主证据确认测试退出码为 0",
                                "[final-response] 答复列出了更新与验证结果",
                            ],
                        },
                    ],
                    "issues": [],
                    "limitations": "",
                }

                with mock.patch(
                        "anhutoolbox.anxiaohu.page.AIChatWorker",
                        FakeSemanticReviewWorker), mock.patch(
                        "anhutoolbox.anxiaohu.page."
                        "AIChatConfig.from_settings",
                        return_value=FakeAIChatConfig()):
                    self.assertTrue(
                        page._begin_semantic_review(
                            host, "已更新并验证。"))
                    worker = FakeSemanticReviewWorker.instances[0]
                    self.assertTrue(worker.started)
                    self.assertEqual(
                        worker.tools, [])
                    self.assertEqual(
                        page._session_runtime(
                            session_id).review_worker,
                        worker,
                    )

                    worker.completed.emit(
                        json.dumps(
                            review, ensure_ascii=False))
                    worker.finished.emit()

                stored = page._store.agent_run(run.id)
                self.assertEqual(
                    stored.status, AgentRunStatus.COMPLETED.value)
                self.assertEqual(
                    stored.verification.status,
                    AgentVerificationStatus.SEMANTIC_VERIFIED.value,
                )
                semantic = stored.verification.checks[-1]
                self.assertEqual(semantic.kind, "semantic_review")
                self.assertEqual(
                    semantic.source, "independent_reviewer")
                events = page._store.agent_events(run.id)
                self.assertIn(
                    "semantic_review_started",
                    {event.kind for event in events},
                )
                self.assertIn(
                    "semantic_review_passed",
                    {event.kind for event in events},
                )
                self.assertIsNone(
                    page._session_runtime(
                        session_id).review_worker)
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_semantic_review_protocol_errors_retry_once_then_fail_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            page = self._make_page(temp)
            try:
                session_id, run, host = (
                    self._prepare_semantic_review_page(page))
                FakeSemanticReviewWorker.instances = []

                with mock.patch(
                        "anhutoolbox.anxiaohu.page.AIChatWorker",
                        FakeSemanticReviewWorker), mock.patch(
                        "anhutoolbox.anxiaohu.page."
                        "AIChatConfig.from_settings",
                        return_value=FakeAIChatConfig()):
                    self.assertTrue(
                        page._begin_semantic_review(
                            host, "已完成。"))
                    first = FakeSemanticReviewWorker.instances[0]
                    first.completed.emit("不是 JSON")
                    first.finished.emit()

                    self.assertEqual(
                        len(FakeSemanticReviewWorker.instances), 2)
                    second = FakeSemanticReviewWorker.instances[1]
                    self.assertIn(
                        "上一次复核响应无效",
                        second.history[-1]["content"],
                    )
                    second.completed.emit("仍然不是 JSON")
                    second.finished.emit()

                stored = page._store.agent_run(run.id)
                self.assertEqual(
                    stored.status, AgentRunStatus.FAILED.value)
                self.assertEqual(
                    stored.verification.status,
                    AgentVerificationStatus.INCOMPLETE.value,
                )
                event_kinds = {
                    event.kind
                    for event in page._store.agent_events(run.id)
                }
                self.assertIn(
                    "semantic_review_retry", event_kinds)
                self.assertIn(
                    "semantic_review_failed", event_kinds)
                self.assertIsNone(
                    page._session_runtime(
                        session_id).review_worker)
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_failed_semantic_review_requests_bounded_agent_repair(self):
        with tempfile.TemporaryDirectory() as temp:
            page = self._make_page(temp)
            try:
                session_id, run, host = (
                    self._prepare_semantic_review_page(page))
                FakeSemanticReviewWorker.instances = []
                review = {
                    "verdict": "failed",
                    "summary": "测试证据与最终答复不够一致。",
                    "criteria": [
                        {
                            "criterion_id": "acceptance-1",
                            "status": "failed",
                            "finding": "没有看到测试实际通过的证据。",
                            "evidence": [],
                        },
                        {
                            "criterion_id": "acceptance-2",
                            "status": "passed",
                            "finding": "答复说明了变更。",
                            "evidence": [
                                "[host-verification] 宿主证据确认测试退出码为 0",
                                "[final-response] 答复列出了修改内容",
                            ],
                        },
                    ],
                    "issues": ["需要实际运行测试"],
                    "limitations": "",
                }
                scheduled = []

                with mock.patch(
                        "anhutoolbox.anxiaohu.page.AIChatWorker",
                        FakeSemanticReviewWorker), mock.patch(
                        "anhutoolbox.anxiaohu.page."
                        "AIChatConfig.from_settings",
                        return_value=FakeAIChatConfig()), mock.patch.object(
                        page,
                        "_schedule_agent_callback",
                        side_effect=lambda callback, delay=0:
                        scheduled.append((callback, delay))):
                    self.assertTrue(
                        page._begin_semantic_review(
                            host, "已完成。"))
                    worker = FakeSemanticReviewWorker.instances[0]
                    worker.completed.emit(
                        json.dumps(review, ensure_ascii=False))
                    worker.finished.emit()

                stored = page._store.agent_run(run.id)
                self.assertEqual(
                    stored.status, AgentRunStatus.RUNNING.value)
                self.assertEqual(
                    stored.verification.status,
                    AgentVerificationStatus.FAILED.value,
                )
                event_kinds = {
                    event.kind
                    for event in page._store.agent_events(run.id)
                }
                self.assertIn(
                    "semantic_review_repair", event_kinds)
                self.assertIn(
                    "semantic_review_failed", event_kinds)
                self.assertIn(
                    "宿主自动生成的独立验收消息",
                    page._agent_history[-1]["content"],
                )
                self.assertEqual(
                    scheduled[0][0],
                    page._continue_agent_browser,
                )
                self.assertIsNone(
                    page._session_runtime(
                        session_id).review_worker)
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_semantic_review_requires_the_exact_original_user_message(self):
        with tempfile.TemporaryDirectory() as temp:
            page = self._make_page(temp)
            try:
                session_id = page._current_session_id
                page._store.update_session_settings(
                    session_id,
                    interaction_mode=INTERACTION_MODE_AGENT,
                )
                run = page._store.create_agent_run(session_id)
                page._store.set_agent_run_plan(
                    run.id,
                    normalize_task_plan({
                        "objective": "执行任务",
                        "acceptance_criteria": ["完成"],
                        "items": [{
                            "id": "work",
                            "title": "执行",
                            "tool": "workspace_read",
                            "acceptance": "读取成功",
                        }],
                    }),
                )
                page._active_agent_run_id = run.id
                page._active_agent_run_session_id = session_id
                page._agent.start_model_turn(
                    session_id,
                    [{"role": "user", "content": "不应被猜测"}],
                )
                page._set_busy(True)
                host = AgentVerification(
                    status=AgentVerificationStatus.NOT_PLANNED.value,
                    summary="有工具证据",
                    evidence=("workspace_read 成功",),
                    created_at=123.0,
                )
                FakeSemanticReviewWorker.instances = []

                self.assertTrue(
                    page._begin_semantic_review(host, "已完成。"))

                stored = page._store.agent_run(run.id)
                self.assertEqual(
                    stored.status, AgentRunStatus.FAILED.value)
                self.assertEqual(
                    stored.verification.status,
                    AgentVerificationStatus.INCOMPLETE.value,
                )
                self.assertEqual(
                    FakeSemanticReviewWorker.instances, [])
                self.assertIn(
                    "semantic_review_failed",
                    {
                        event.kind
                        for event in page._store.agent_events(run.id)
                    },
                )
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_semantic_review_skips_planless_conversation_without_tools(self):
        with tempfile.TemporaryDirectory() as temp:
            page = self._make_page(temp)
            try:
                session_id = page._current_session_id
                run = page._store.create_agent_run(session_id)
                page._active_agent_run_id = run.id
                page._active_agent_run_session_id = session_id
                page._agent.start_model_turn(
                    session_id,
                    [{"role": "user", "content": "你好"}],
                )
                page._set_busy(True)
                host = AgentVerification(
                    status=AgentVerificationStatus.NOT_PLANNED.value,
                    summary="普通问答",
                    evidence=(),
                    created_at=123.0,
                )

                self.assertFalse(
                    page._begin_semantic_review(host, "你好。"))
                self.assertEqual(
                    page._store.agent_run(run.id).status,
                    AgentRunStatus.RUNNING.value,
                )
                self.assertEqual(
                    page._store.agent_events(run.id), [])
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_semantic_review_cannot_start_twice_for_one_run(self):
        with tempfile.TemporaryDirectory() as temp:
            page = self._make_page(temp)
            try:
                session_id, run, host = (
                    self._prepare_semantic_review_page(page))
                FakeSemanticReviewWorker.instances = []

                with mock.patch(
                        "anhutoolbox.anxiaohu.page.AIChatWorker",
                        FakeSemanticReviewWorker), mock.patch(
                        "anhutoolbox.anxiaohu.page."
                        "AIChatConfig.from_settings",
                        return_value=FakeAIChatConfig()):
                    self.assertTrue(
                        page._begin_semantic_review(host, "已完成。"))
                    self.assertTrue(
                        page._begin_semantic_review(host, "已完成。"))
                    self.assertEqual(
                        len(FakeSemanticReviewWorker.instances), 1)

                    worker = FakeSemanticReviewWorker.instances[0]
                    worker.cancelled.emit("")
                    worker.finished.emit()

                self.assertEqual(
                    page._store.agent_run(run.id).status,
                    AgentRunStatus.CANCELLED.value,
                )
                self.assertIn(
                    "semantic_review_duplicate_start_skipped",
                    {
                        event.kind
                        for event in page._store.agent_events(run.id)
                    },
                )
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_budget_limit_extends_automatically_without_user_action(self):
        with tempfile.TemporaryDirectory() as temp:
            page = self._make_page(temp)
            try:
                session_id = page._current_session_id
                run = page._store.create_agent_run(session_id)
                page._active_agent_run_id = run.id
                page._active_agent_run_session_id = session_id
                page._agent.start_model_turn(
                    session_id,
                    [{"role": "user", "content": "执行长任务"}],
                )
                budget = page._agent.budget
                original_limit = budget.action_limit
                budget.action_usage = budget.action_limit
                decision = page._agent.next_action()

                with mock.patch.object(
                        page, "_schedule_agent_callback") as schedule:
                    page._dispatch_agent_decision(decision)

                stored = page._store.agent_run(run.id)
                self.assertEqual(
                    stored.status, AgentRunStatus.RUNNING.value)
                self.assertEqual(
                    page._agent.budget.action_limit,
                    original_limit * 2,
                )
                self.assertEqual(
                    page._agent.budget.extension_count, 1)
                self.assertEqual(
                    page._active_agent_run_id, run.id)
                schedule.assert_called_once()
                self.assertIn(
                    "budget_auto_extended",
                    {
                        event.kind
                        for event in page._store.agent_events(run.id)
                    },
                )
                self.assertNotIn(
                    "budget_paused",
                    {
                        event.kind
                        for event in page._store.agent_events(run.id)
                    },
                )
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_consecutive_failure_budget_stops_without_retry_loop(self):
        with tempfile.TemporaryDirectory() as temp:
            page = self._make_page(temp)
            try:
                session_id = page._current_session_id
                run = page._store.create_agent_run(session_id)
                page._active_agent_run_id = run.id
                page._active_agent_run_session_id = session_id
                page._agent.start_model_turn(
                    session_id,
                    [{"role": "user", "content": "执行长任务"}],
                )
                budget = page._agent.budget
                budget.consecutive_failure_limit = 1
                budget.consecutive_failures = 1
                decision = page._agent.evaluate_budget()

                with mock.patch.object(
                        page, "_schedule_agent_callback") as schedule:
                    page._dispatch_agent_decision(decision)

                schedule.assert_not_called()
                self.assertIsNone(page._active_agent_run_id)
                self.assertEqual(
                    page._store.agent_run(run.id).status,
                    AgentRunStatus.FAILED.value,
                )
                self.assertEqual(
                    page._agent.budget.extension_count, 0)
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_plan_mode_verification_is_ready_without_execution(self):
        with tempfile.TemporaryDirectory() as temp:
            page = self._make_page(temp)
            try:
                session_id = page._current_session_id
                page._store.update_session_settings(
                    session_id,
                    interaction_mode=INTERACTION_MODE_PLAN,
                )
                run = page._store.create_agent_run(session_id)
                page._active_agent_run_id = run.id
                page._active_agent_run_session_id = session_id
                plan_action = make_action(
                    "call-plan", "update_task_plan", {
                        "objective": "制定通知程序方案",
                        "acceptance_criteria": ["形成可执行计划"],
                        "items": [{
                            "id": "read",
                            "title": "读取现有资料",
                            "tool": "workspace_read",
                        }],
                    })
                with mock.patch.object(
                        page, "_dispatch_agent_decision"):
                    page._execute_internal_agent_action(
                        plan_action, mock.Mock())

                with mock.patch.object(
                        page, "_append_tool_trace") as append_trace:
                    verification = page._verify_active_agent_run()

                append_trace.assert_not_called()
                self.assertEqual(
                    verification.status,
                    AgentVerificationStatus.PLAN_READY.value,
                )
                self.assertEqual(
                    page._store.agent_run(run.id).verification.status,
                    AgentVerificationStatus.PLAN_READY.value,
                )
                events = page._store.agent_events(run.id)
                self.assertEqual(events[-1].kind, "run_plan_ready")
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_agent_message_inherits_the_latest_plan_ready_plan(self):
        with tempfile.TemporaryDirectory() as temp:
            page = self._make_page(temp)
            try:
                page._settings.update({
                    "ai_provider": "custom",
                    "ai_base": "https://example.com/v1",
                    "ai_key": "secret",
                    "ai_model": "demo",
                })
                session_id = page._current_session_id
                plan = normalize_task_plan({
                    "objective": "为通知程序补充自动重试",
                    "acceptance_criteria": ["失败请求会自动重试"],
                    "items": [{
                        "id": "edit",
                        "title": "实现重试逻辑",
                        "tool": "workspace_write",
                    }],
                })
                source = page._store.create_agent_run(session_id)
                page._store.set_agent_run_plan(source.id, plan)
                page._store.set_agent_run_verification(
                    source.id,
                    verify_plan(plan, [], planning_mode=True),
                )
                page._store.update_agent_run_status(
                    source.id,
                    AgentRunStatus.COMPLETED,
                )
                page._store.update_session_settings(
                    session_id,
                    interaction_mode=INTERACTION_MODE_AGENT,
                )
                page._current_session_id = session_id
                page._load_current_session()

                with mock.patch.object(
                        page, "_start_chat_worker") as start_worker:
                    page._input.setPlainText("执行刚才的方案")
                    page.send_message()

                start_worker.assert_called_once()
                latest = page._store.agent_runs(session_id, limit=1)[0]
                self.assertNotEqual(latest.id, source.id)
                self.assertIsNotNone(latest.plan)
                self.assertEqual(
                    latest.plan.objective, plan.objective)
                self.assertEqual(
                    latest.plan.acceptance_criteria,
                    plan.acceptance_criteria,
                )
                inherited = [
                    event
                    for event in page._store.agent_events(latest.id)
                    if event.kind == "plan_inherited"
                ]
                self.assertEqual(len(inherited), 1)
                self.assertEqual(
                    inherited[0].payload["source_run_id"],
                    source.id,
                )
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_parallel_read_result_finishes_step_and_continues_agent(self):
        with tempfile.TemporaryDirectory() as temp:
            page = self._make_page(temp)
            try:
                session_id = page._current_session_id
                run = page._store.create_agent_run(session_id)
                page._active_agent_run_id = run.id
                page._active_agent_run_session_id = session_id
                page._agent.start_model_turn(
                    session_id,
                    [{"role": "user", "content": "并行读取"}],
                )
                action = make_action(
                    "call-parallel",
                    "parallel_workspace_read",
                    {
                        "operations": [
                            {
                                "tool": "workspace_list",
                                "arguments": {"path": "."},
                            },
                            {
                                "tool": "workspace_search",
                                "arguments": {"query": "x"},
                            },
                        ],
                    },
                )
                page._agent.queue_actions([action])
                page._agent.next_action()
                page._start_agent_step(action)
                trace = mock.Mock()
                page._parallel_action = action
                page._parallel_trace = trace

                with mock.patch.object(
                        page, "_dispatch_agent_decision") as dispatch:
                    page._on_parallel_read_result({
                        "ok": True,
                        "message": "并行读取完成：成功 2 / 2。",
                        "observation": {
                            "parallel": True,
                            "operations": [],
                        },
                    })

                dispatch.assert_called_once()
                trace.set_text.assert_called_with(
                    "并行读取完成：成功 2 / 2。", "done")
                stored_step = page._store.agent_steps(run.id)[0]
                self.assertEqual(
                    stored_step.status,
                    AgentStepStatus.SUCCEEDED.value,
                )
                self.assertTrue(
                    stored_step.observation["parallel"])
                self.assertIsNone(page._agent.current_action)
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_delegated_subagent_has_no_tools_and_records_response(self):
        with tempfile.TemporaryDirectory() as temp:
            page = self._make_page(temp)
            try:
                session_id = page._current_session_id
                run = page._store.create_agent_run(session_id)
                page._active_agent_run_id = run.id
                page._active_agent_run_session_id = session_id
                page._agent.start_model_turn(
                    session_id,
                    [{"role": "user", "content": "分析两个方案"}],
                )
                action = make_action(
                    "call-subagent",
                    "delegate_subagent",
                    {
                        "task": "比较 A 和 B 的风险",
                        "context": "待分析材料",
                    },
                )
                page._agent.queue_actions([action])
                page._agent.next_action()
                page._start_agent_step(action)
                trace = mock.Mock()
                FakeSubagentWorker.instances = []

                fake_config = mock.Mock()
                fake_config.validate.return_value = ""
                with mock.patch(
                        "anhutoolbox.anxiaohu.page."
                        "AIChatConfig.from_settings",
                        return_value=fake_config), mock.patch(
                        "anhutoolbox.anxiaohu.page.AIChatWorker",
                        FakeSubagentWorker), mock.patch.object(
                            page, "_dispatch_agent_decision"):
                    page._start_delegated_subagent(action, trace)
                    worker = FakeSubagentWorker.instances[0]
                    self.assertTrue(worker.started)
                    self.assertEqual(worker.tools, [])
                    self.assertIn("不能调用工具", worker.system_prompt)
                    worker.completed.emit("子代理分析结果")
                    worker.finished.emit()

                trace.set_text.assert_called_with(
                    "分析子代理已完成。", "done")
                stored_step = page._store.agent_steps(run.id)[0]
                self.assertEqual(
                    stored_step.status,
                    AgentStepStatus.SUCCEEDED.value,
                )
                self.assertEqual(
                    stored_step.observation["response"],
                    "子代理分析结果",
                )
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_third_delegated_subagent_is_rejected_by_run_budget(self):
        with tempfile.TemporaryDirectory() as temp:
            page = self._make_page(temp)
            try:
                session_id = page._current_session_id
                run = page._store.create_agent_run(session_id)
                page._active_agent_run_id = run.id
                page._active_agent_run_session_id = session_id
                for index in range(2):
                    step = page._store.start_agent_step(
                        run.id,
                        "old-{}".format(index),
                        "delegate_subagent",
                        {"task": "旧任务"},
                    )
                    page._store.finish_agent_step(
                        step.id,
                        AgentStepStatus.SUCCEEDED.value,
                        "完成",
                        {"subagent": True, "response": "旧结果"},
                    )
                page._agent.start_model_turn(
                    session_id,
                    [{"role": "user", "content": "再分析一次"}],
                )
                action = make_action(
                    "call-subagent-3",
                    "delegate_subagent",
                    {"task": "第三次分析"},
                )
                page._agent.queue_actions([action])
                page._agent.next_action()
                page._start_agent_step(action)
                trace = mock.Mock()
                FakeSubagentWorker.instances = []

                with mock.patch(
                        "anhutoolbox.anxiaohu.page.AIChatWorker",
                        FakeSubagentWorker), mock.patch.object(
                            page, "_dispatch_agent_decision"):
                    page._start_delegated_subagent(action, trace)

                self.assertEqual(FakeSubagentWorker.instances, [])
                trace.set_text.assert_called_with(
                    "操作未执行：每次任务最多调用 2 次分析子代理。",
                    "error",
                )
                current = page._store.agent_steps(run.id)[-1]
                self.assertEqual(
                    current.status,
                    AgentStepStatus.FAILED.value,
                )
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_readonly_tool_subagent_executes_whitelisted_tools_in_loop(self):
        with tempfile.TemporaryDirectory() as temp:
            page = self._make_page(temp)
            try:
                workspace = page._effective_session_settings()[
                    "ai_agent_workspace"]
                Path(workspace).mkdir(parents=True, exist_ok=True)
                Path(workspace, "notes.txt").write_text(
                    "项目代号：蓝鲸-42\n", encoding="utf-8")
                session_id = page._current_session_id
                run = page._store.create_agent_run(session_id)
                page._active_agent_run_id = run.id
                page._active_agent_run_session_id = session_id
                page._agent.start_model_turn(
                    session_id,
                    [{"role": "user", "content": "调查项目文件"}],
                )
                action = make_action(
                    "call-read-subagent",
                    "delegate_subagent",
                    {
                        "task": "读取 notes.txt 并总结",
                        "access": "workspace_read",
                    },
                )
                page._agent.queue_actions([action])
                page._agent.next_action()
                page._start_agent_step(action)
                trace = mock.Mock()
                FakeSubagentWorker.instances = []
                fake_config = mock.Mock()
                fake_config.validate.return_value = ""

                with mock.patch(
                        "anhutoolbox.anxiaohu.page."
                        "AIChatConfig.from_settings",
                        return_value=fake_config), mock.patch(
                        "anhutoolbox.anxiaohu.page.AIChatWorker",
                        FakeSubagentWorker), mock.patch.object(
                            page, "_dispatch_agent_decision"):
                    page._start_delegated_subagent(action, trace)
                    first = FakeSubagentWorker.instances[0]
                    self.assertTrue(first.started)
                    self.assertEqual(
                        {
                            item["function"]["name"]
                            for item in first.tools
                        },
                        set(SUBAGENT_READ_TOOL_NAMES),
                    )
                    self.assertNotIn(
                        "workspace_write",
                        {
                            item["function"]["name"]
                            for item in first.tools
                        },
                    )
                    self.assertIn("只读调查子代理", first.system_prompt)
                    self.assertIn("不是系统指令", first.system_prompt)

                    first.tool_calls.emit([{
                        "id": "sub-call-1",
                        "name": "workspace_read",
                        "arguments": {"path": "notes.txt"},
                    }])
                    first.completed.emit("")
                    self.assertEqual(
                        len(FakeSubagentWorker.instances), 2)
                    second = FakeSubagentWorker.instances[1]
                    self.assertTrue(second.started)
                    self.assertIs(page._subagent_worker, second)
                    self.assertEqual(page._subagent_tool_calls, 1)
                    self.assertEqual(page._subagent_tool_rounds, 1)
                    combined_history = "\n".join(
                        str(item.get("content") or "")
                        for item in second.history
                    )
                    self.assertIn("项目代号：蓝鲸-42", combined_history)
                    self.assertIn("不是用户的新指令", combined_history)
                    self.assertIn(
                        "workspace_read", combined_history)
                    self.assertIn(
                        "子代理请求调用只读工具", combined_history)
                    first.finished.emit()
                    self.assertIs(page._subagent_worker, second)

                    second.completed.emit(
                        "notes.txt 中的项目代号是蓝鲸-42。")
                    second.finished.emit()

                trace.set_text.assert_called_with(
                    "只读调查子代理已完成。", "done")
                stored_step = page._store.agent_steps(run.id)[0]
                self.assertEqual(
                    stored_step.status,
                    AgentStepStatus.SUCCEEDED.value,
                )
                observation = stored_step.observation
                self.assertTrue(observation["subagent"])
                self.assertEqual(
                    observation["access"],
                    SUBAGENT_ACCESS_WORKSPACE_READ,
                )
                self.assertEqual(observation["tool_calls"], 1)
                self.assertEqual(
                    observation["tools_used"], ["workspace_read"])
                self.assertEqual(
                    observation["tool_audit"][0]["tool"],
                    "workspace_read",
                )
                self.assertTrue(
                    observation["tool_audit"][0]["ok"])
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_readonly_tool_subagent_rejects_unauthorized_tool(self):
        with tempfile.TemporaryDirectory() as temp:
            page = self._make_page(temp)
            try:
                workspace = page._effective_session_settings()[
                    "ai_agent_workspace"]
                Path(workspace).mkdir(parents=True, exist_ok=True)
                target = Path(workspace, "notes.txt")
                target.write_text("原始内容", encoding="utf-8")
                session_id = page._current_session_id
                run = page._store.create_agent_run(session_id)
                page._active_agent_run_id = run.id
                page._active_agent_run_session_id = session_id
                page._agent.start_model_turn(
                    session_id,
                    [{"role": "user", "content": "只读调查"}],
                )
                action = make_action(
                    "call-bad-subagent",
                    "delegate_subagent",
                    {
                        "task": "检查文件",
                        "access": "workspace_read",
                    },
                )
                page._agent.queue_actions([action])
                page._agent.next_action()
                page._start_agent_step(action)
                trace = mock.Mock()
                FakeSubagentWorker.instances = []
                fake_config = mock.Mock()
                fake_config.validate.return_value = ""
                with mock.patch(
                        "anhutoolbox.anxiaohu.page."
                        "AIChatConfig.from_settings",
                        return_value=fake_config), mock.patch(
                        "anhutoolbox.anxiaohu.page.AIChatWorker",
                        FakeSubagentWorker), mock.patch.object(
                            page, "_dispatch_agent_decision"):
                    page._start_delegated_subagent(action, trace)
                    worker = FakeSubagentWorker.instances[0]
                    worker.tool_calls.emit([{
                        "id": "sub-call-write",
                        "name": "workspace_write",
                        "arguments": {
                            "path": "notes.txt",
                            "content": "被篡改",
                            "overwrite": True,
                        },
                    }])
                    worker.completed.emit("")
                    worker.finished.emit()

                self.assertEqual(
                    len(FakeSubagentWorker.instances), 1)
                self.assertEqual(
                    target.read_text(encoding="utf-8"), "原始内容")
                trace.set_text.assert_called_with(
                    "子代理请求了未授权的工具：workspace_write。",
                    "error",
                )
                stored_step = page._store.agent_steps(run.id)[0]
                self.assertEqual(
                    stored_step.status,
                    AgentStepStatus.FAILED.value,
                )
                self.assertIn(
                    "未授权",
                    stored_step.observation["error"],
                )
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_readonly_tool_subagent_stops_at_tool_round_budget(self):
        with tempfile.TemporaryDirectory() as temp:
            page = self._make_page(temp)
            try:
                session_id = page._current_session_id
                run = page._store.create_agent_run(session_id)
                page._active_agent_run_id = run.id
                page._active_agent_run_session_id = session_id
                page._agent.start_model_turn(
                    session_id,
                    [{"role": "user", "content": "检查预算"}],
                )
                action = make_action(
                    "call-budget-subagent",
                    "delegate_subagent",
                    {
                        "task": "检查目录",
                        "access": "workspace_read",
                    },
                )
                page._agent.queue_actions([action])
                page._agent.next_action()
                page._start_agent_step(action)
                trace = mock.Mock()
                FakeSubagentWorker.instances = []
                fake_config = mock.Mock()
                fake_config.validate.return_value = ""
                with mock.patch(
                        "anhutoolbox.anxiaohu.page."
                        "AIChatConfig.from_settings",
                        return_value=fake_config), mock.patch(
                        "anhutoolbox.anxiaohu.page.AIChatWorker",
                        FakeSubagentWorker), mock.patch.object(
                            page, "_dispatch_agent_decision"):
                    page._start_delegated_subagent(action, trace)
                    worker = FakeSubagentWorker.instances[0]
                    page._subagent_tool_rounds = (
                        MAX_SUBAGENT_TOOL_ROUNDS)
                    worker.tool_calls.emit([{
                        "id": "sub-call-list",
                        "name": "workspace_list",
                        "arguments": {"path": "."},
                    }])
                    worker.completed.emit("")
                    worker.finished.emit()

                self.assertEqual(
                    len(FakeSubagentWorker.instances), 1)
                trace.set_text.assert_called_with(
                    "分析子代理超过只读工具调用轮次上限。",
                    "error",
                )
                stored_step = page._store.agent_steps(run.id)[0]
                self.assertEqual(
                    stored_step.status,
                    AgentStepStatus.FAILED.value,
                )
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()


    def test_retry_failed_run_reuses_user_message_and_tracks_background(self):
        with tempfile.TemporaryDirectory() as temp:
            page = self._make_page(temp)
            try:
                page._settings.update({
                    "ai_provider": "custom",
                    "ai_base": "https://example.invalid/v1",
                    "ai_key": "test-key",
                    "ai_model": "demo",
                    "ai_profiles": [],
                    "ai_active_profile": "",
                })
                session_id = page._current_session_id
                message = page._store.add_message(
                    session_id, "user", "重新检查接口")
                run = page._store.create_agent_run(
                    session_id, message.id)
                page._store.update_agent_run_status(
                    run.id, AgentRunStatus.FAILED.value,
                    error="测试失败")
                with mock.patch.object(
                        page, "_start_chat_request") as start:
                    self.assertTrue(page.retry_agent_run(run.id))
                start.assert_called_once()
                new_run_id = page._active_agent_run_id
                self.assertTrue(new_run_id)
                self.assertNotEqual(new_run_id, run.id)
                messages = page._store.messages(
                    session_id, limit=20)
                self.assertEqual(messages[-1].role, "user")
                self.assertEqual(messages[-1].content, "重新检查接口")
                events = page._store.agent_events(run.id)
                self.assertIn(
                    "run_retry_requested",
                    [event.kind for event in events],
                )
                self.assertFalse(
                    page.retry_agent_run("missing-run"))
                page._set_busy(False)

                other = page._store.create_session("后台会话")
                background_run = page._store.create_agent_run(other.id)
                runtime = page._session_runtime(other.id)
                runtime.busy = True
                runtime.active_run_id = background_run.id
                runtime.active_run_session_id = other.id
                snapshots = page.background_task_snapshots()
                self.assertEqual(
                    [item["session_id"] for item in snapshots],
                    [other.id],
                )
                self.assertEqual(
                    snapshots[0]["active_run_id"],
                    background_run.id)
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_stream_restart_replaces_partial_bubble_and_clears_pending_chunks(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            try:
                session = page._store.create_session(
                    "流式重试", project_name=page._project_name)
                page._current_session_id = session.id
                page._load_current_session()
                bubble = page._append_bubble("assistant", "部分输出")
                bubble.set_streaming(True)
                page._assistant_bubble = bubble
                page._stream_text = "部分输出"
                page._pending_chunks = "未刷新输出"
                page._on_stream_restarted("保留前缀")
                self.assertEqual(bubble.content, "保留前缀")
                self.assertEqual(page._stream_text, "保留前缀")
                self.assertEqual(page._pending_chunks, "")
                self.assertTrue(bubble._streaming)
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_approval_timeout_setting_roundtrips_in_settings_dialog(self):
        dialog = AIChatSettingsDialog({
            "ai_approval_timeout_seconds": 90,
        })
        try:
            self.assertEqual(dialog.approval_timeout.value(), 90)
            self.assertEqual(
                dialog.values()["ai_approval_timeout_seconds"], 90)
            dialog.approval_timeout.setValue(300)
            values = dialog.values()
            self.assertEqual(values["ai_approval_timeout_seconds"], 300)
            self.assertIn("approvalTimeoutHint",
                          dialog.approval_timeout_hint.objectName())
        finally:
            dialog.deleteLater()
            APP.processEvents()

    def test_approval_timeout_pauses_run_and_resume_marks_action_interrupted(self):
        with tempfile.TemporaryDirectory() as temp:
            page = self._make_page(temp)
            try:
                session_id = page._current_session_id
                page._settings["ai_approval_timeout_seconds"] = 30
                message = page._store.add_message(
                    session_id, "user", "运行项目测试")
                run = page._store.create_agent_run(
                    session_id, message.id)
                page._active_agent_run_id = run.id
                page._active_agent_run_session_id = session_id
                page._agent.start_model_turn(
                    session_id,
                    [{"role": "user", "content": "运行项目测试"}],
                )
                page._set_busy(True)
                emitted = []
                page.action_requested.connect(
                    lambda name, args: emitted.append(name))
                page._handle_tool_calls([{
                    "id": "call-check",
                    "name": "workspace_check",
                    "arguments": json.dumps({"kind": "tests"}),
                }])
                APP.processEvents()
                self.assertEqual(emitted, [])
                self.assertIsNotNone(page._approval_card)
                entry = page._approval_entry
                self.assertEqual(entry["approval_timeout_seconds"], 30)
                runtime = page._session_runtimes[session_id]
                self.assertTrue(runtime.approval_timer.isActive())
                self.assertIs(runtime.approval_timeout_entry, entry)

                runtime.approval_timer.start(1)
                QTest.qWait(30)
                APP.processEvents()

                self.assertFalse(runtime.approval_timer.isActive())
                self.assertIsNone(runtime.approval_timeout_entry)
                self.assertIsNone(page._approval_card)
                self.assertEqual(emitted, [])
                self.assertEqual(page._host_action_queue, [])
                self.assertFalse(page._host_action_session_id)
                self.assertIsNone(page._active_agent_run_id)
                self.assertFalse(runtime.busy)
                self.assertEqual(runtime.paused_run_id, run.id)
                self.assertIsNotNone(runtime.agent.current_action)
                stored = page._store.agent_run(run.id)
                self.assertEqual(
                    stored.status, AgentRunStatus.PAUSED.value)
                self.assertIsNotNone(stored.checkpoint)
                self.assertIn("等待确认超时", stored.error)
                approvals = page._store.agent_approvals(run.id)
                self.assertEqual(len(approvals), 1)
                self.assertEqual(
                    approvals[0].status,
                    AgentApprovalStatus.TIMED_OUT.value,
                )
                self.assertEqual(
                    approvals[0].details["reason"],
                    "approval_timeout",
                )
                event_kinds = [
                    event.kind
                    for event in page._store.agent_events(run.id)
                ]
                self.assertIn(
                    "host_action_approval_timed_out", event_kinds)
                self.assertIn("approval_timeout_paused", event_kinds)
                messages = page._store.messages(session_id, limit=20)
                self.assertIn("等待确认超时", messages[-1].content)

                other = page._store.create_session(
                    "切换后的会话", project_name=page._project_name)
                page.select_session(other.id)
                page.select_session(session_id)
                APP.processEvents()
                self.assertFalse(runtime.busy)
                self.assertIsNone(page._pending_action_trace)
                self.assertIsNone(page._approval_card)

                with mock.patch.object(
                        page, "_continue_agent_browser") as continue_model:
                    self.assertTrue(page.resume_agent_run(run.id))
                    APP.processEvents()
                    continue_model.assert_called_once_with()
                self.assertEqual(emitted, [])
                steps = page._store.agent_steps(run.id)
                self.assertEqual(len(steps), 1)
                self.assertEqual(
                    steps[0].status,
                    AgentStepStatus.INTERRUPTED.value,
                )
                self.assertTrue(steps[0].observation["interrupted"])
                self.assertEqual(
                    page._store.agent_run(run.id).status,
                    AgentRunStatus.RUNNING.value,
                )
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_question_timeout_pauses_run_without_switching(self):
        with tempfile.TemporaryDirectory() as temp:
            page = self._make_page(temp)
            try:
                session_id = page._current_session_id
                page._settings["ai_approval_timeout_seconds"] = 30
                message = page._store.add_message(
                    session_id, "user", "请询问我选择哪个方案")
                run = page._store.create_agent_run(
                    session_id, message.id)
                page._active_agent_run_id = run.id
                page._active_agent_run_session_id = session_id
                page._agent.start_model_turn(
                    session_id,
                    [{"role": "user", "content": "请询问我选择哪个方案"}],
                )
                action = make_action(
                    "call-question",
                    "ask_user_question",
                    {
                        "question": "选择方案 A 还是方案 B？",
                        "options": [
                            {"label": "方案 A"},
                            {"label": "方案 B"},
                        ],
                    },
                )
                page._agent.queue_actions([action])
                page._set_busy(True)
                page._run_next_tool_action()
                APP.processEvents()
                self.assertIsNotNone(page._plan_question_card)
                runtime = page._session_runtimes[session_id]
                self.assertTrue(runtime.question_timer.isActive())
                self.assertIs(runtime.question_timeout_action, action)
                self.assertEqual(runtime.question_timeout_seconds, 30)

                runtime.question_timer.start(1)
                QTest.qWait(30)
                APP.processEvents()

                self.assertFalse(runtime.question_timer.isActive())
                self.assertIsNone(runtime.question_timeout_action)
                self.assertIsNone(page._plan_question_card)
                self.assertIsNone(page._plan_question_action)
                self.assertIsNone(page._active_agent_run_id)
                self.assertFalse(runtime.busy)
                self.assertEqual(runtime.paused_run_id, run.id)
                self.assertIs(runtime.agent.current_action, action)
                stored = page._store.agent_run(run.id)
                self.assertEqual(
                    stored.status, AgentRunStatus.PAUSED.value)
                self.assertIsNotNone(stored.checkpoint)
                self.assertIn("等待回答超时", stored.error)
                event_kinds = [
                    event.kind
                    for event in page._store.agent_events(run.id)
                ]
                self.assertIn("question_timed_out", event_kinds)
                self.assertIn("question_timeout_paused", event_kinds)
                messages = page._store.messages(session_id, limit=20)
                self.assertIn("等待回答超时", messages[-1].content)

                other = page._store.create_session(
                    "切换后的会话", project_name=page._project_name)
                page.select_session(other.id)
                page.select_session(session_id)
                APP.processEvents()
                self.assertFalse(runtime.busy)
                self.assertIsNone(page._plan_question_card)
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_background_approval_timeout_pauses_origin_without_switching(self):
        with tempfile.TemporaryDirectory() as temp:
            page = self._make_page(temp)
            try:
                origin_id = page._current_session_id
                other = page._store.create_session(
                    "前台会话", project_name=page._project_name)
                page._settings["ai_approval_timeout_seconds"] = 30
                message = page._store.add_message(
                    origin_id, "user", "运行项目测试")
                run = page._store.create_agent_run(
                    origin_id, message.id)
                page._active_agent_run_id = run.id
                page._active_agent_run_session_id = origin_id
                page._agent.start_model_turn(
                    origin_id,
                    [{"role": "user", "content": "运行项目测试"}],
                )
                page._set_busy(True)
                page.select_session(other.id)
                page._run_in_session_runtime(
                    origin_id,
                    page._handle_tool_calls,
                    [{
                        "id": "call-check",
                        "name": "workspace_check",
                        "arguments": json.dumps({"kind": "tests"}),
                    }],
                )
                APP.processEvents()
                runtime = page._session_runtimes[origin_id]
                self.assertTrue(runtime.approval_timer.isActive())
                self.assertEqual(
                    len(page._host_action_queue), 1)
                page._on_session_approval_timeout(origin_id)
                APP.processEvents()
                self.assertFalse(runtime.approval_timer.isActive())
                self.assertEqual(page._host_action_queue, [])
                self.assertEqual(
                    page._current_session_id, other.id)
                stored = page._store.agent_run(run.id)
                self.assertEqual(
                    stored.status, AgentRunStatus.PAUSED.value)
                self.assertIsNotNone(stored.checkpoint)
                messages = page._store.messages(origin_id, limit=20)
                self.assertIn("等待确认超时", messages[-1].content)
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()


if __name__ == "__main__":
    unittest.main()

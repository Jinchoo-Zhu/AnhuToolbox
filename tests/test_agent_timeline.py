# -*- coding: utf-8 -*-
"""安小护任务时间线 UI 测试。"""

import os
import unittest
from dataclasses import replace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from anhutoolbox.anxiaohu.agent_models import (
    AgentApprovalRecord,
    AgentEvidenceCheck,
    AgentApprovalStatus,
    AgentArtifactRecord,
    AgentEventRecord,
    AgentRunRecord,
    AgentRunStatus,
    AgentStepRecord,
    AgentStepStatus,
    AgentVerification,
    AgentVerificationStatus,
)
from anhutoolbox.anxiaohu.agent_timeline import AgentTimelineDialog


APP = QApplication.instance() or QApplication([])


class FakeAgentStore:
    def __init__(self, runs, steps=None, approvals=None,
                 artifacts=None, events=None):
        self.runs = list(runs)
        self.steps = list(steps or [])
        self.approvals = list(approvals or [])
        self.artifacts = list(artifacts or [])
        self.events = list(events or [])

    def agent_runs(self, session_id, limit=50):
        return [run for run in self.runs
                if run.session_id == session_id][:limit]

    def agent_steps(self, run_id):
        return [item for item in self.steps if item.run_id == run_id]

    def agent_approvals(self, run_id):
        return [item for item in self.approvals if item.run_id == run_id]

    def agent_artifacts(self, run_id):
        return [item for item in self.artifacts if item.run_id == run_id]

    def agent_events(self, run_id, limit=500):
        return [item for item in self.events if item.run_id == run_id][:limit]


def make_run(status, checkpoint=True, run_id="run-12345678"):
    return AgentRunRecord(
        id=run_id,
        session_id="session-1",
        user_message_id=1,
        status=status,
        created_at=1_700_000_000,
        updated_at=1_700_000_100,
        checkpoint={
            "version": 1,
            "steps": 2,
            "pending_actions": [{}],
        } if checkpoint else None,
        error="应用关闭时已中断" if status == "interrupted" else "",
    )


class AgentTimelineDialogTests(unittest.TestCase):
    def test_groups_steps_approvals_artifacts_and_events(self):
        run = make_run(AgentRunStatus.PAUSED.value)
        store = FakeAgentStore(
            [run],
            steps=[AgentStepRecord(
                id="step-1",
                run_id=run.id,
                call_id="call-1",
                name="workspace_read",
                arguments={"path": "notes.txt"},
                status=AgentStepStatus.SUCCEEDED.value,
                created_at=1_700_000_010,
                updated_at=1_700_000_020,
                message="读取完成",
            )],
            approvals=[AgentApprovalRecord(
                id="approval-1",
                run_id=run.id,
                step_id="step-1",
                title="读取工作区",
                status=AgentApprovalStatus.APPROVED.value,
                created_at=1_700_000_010,
                decided_at=1_700_000_011,
            )],
            artifacts=[AgentArtifactRecord(
                id="artifact-1",
                run_id=run.id,
                step_id="step-1",
                kind="download",
                name="notes.txt",
                path="C:/workspace/notes.txt",
                mime="text/plain",
                size=5,
                created_at=1_700_000_030,
            )],
            events=[AgentEventRecord(
                id=1,
                run_id=run.id,
                step_id="step-1",
                kind="run_paused",
                message="任务已暂停",
                created_at=1_700_000_040,
            )],
        )
        dialog = AgentTimelineDialog(store, "session-1")
        try:
            titles = [
                dialog._tree.topLevelItem(index).text(0)
                for index in range(dialog._tree.topLevelItemCount())
            ]
            self.assertEqual(titles, [
                "任务概览", "运行预算", "任务计划", "结果核验",
                "工具步骤", "审批记录", "产物", "事件"])
            self.assertTrue(dialog._resume_button.isEnabled())
            self.assertIn("已暂停", dialog._run_combo.currentText())
            event_group = dialog._tree.topLevelItem(7)
            self.assertEqual(event_group.child(0).text(1), "run_paused")
        finally:
            dialog.deleteLater()
            APP.processEvents()

    def test_completed_run_without_checkpoint_cannot_resume(self):
        completed = make_run(
            AgentRunStatus.COMPLETED.value,
            checkpoint=False,
            run_id="completed-run",
        )
        dialog = AgentTimelineDialog(
            FakeAgentStore([completed]), "session-1")
        try:
            self.assertFalse(dialog._resume_button.isEnabled())
            dialog._request_resume()
            self.assertEqual(dialog.result(), 0)
        finally:
            dialog.deleteLater()
            APP.processEvents()

    def test_completion_report_evidence_lists_each_criterion(self):
        verification = AgentVerification(
            status=AgentVerificationStatus.HOST_VERIFIED.value,
            summary="逐条验收通过",
            evidence=(),
            created_at=1_700_000_050,
            checks=(AgentEvidenceCheck(
                kind="completion_report",
                status="passed",
                summary="逐条验收报告：全部通过。",
                source="submit_completion_report",
                step_id="step-report",
                observed_at=1_700_000_050,
                details={
                    "criteria": [{
                        "criterion": "测试通过",
                        "status": "passed",
                        "evidence_step_ids": ["step-test"],
                        "summary": "unittest 全部通过",
                    }],
                    "limitations": "",
                },
            ),),
        )
        run = replace(
            make_run(AgentRunStatus.COMPLETED.value),
            verification=verification,
        )
        dialog = AgentTimelineDialog(
            FakeAgentStore([run]), "session-1")
        try:
            verification_group = dialog._tree.topLevelItem(3)
            evidence_item = next(
                verification_group.child(index)
                for index in range(verification_group.childCount())
                if verification_group.child(index).text(1).startswith(
                    "结构化证据")
            )
            self.assertEqual(evidence_item.childCount(), 1)
            criterion_item = evidence_item.child(0)
            self.assertEqual(
                criterion_item.text(1), "验收 1 · passed")
            self.assertIn("step-test", criterion_item.text(2))
            self.assertIn("unittest", criterion_item.text(3))
        finally:
            dialog.deleteLater()
            APP.processEvents()

    def test_resume_button_emits_selected_run_id_and_accepts(self):
        run = make_run(AgentRunStatus.INTERRUPTED.value)
        dialog = AgentTimelineDialog(
            FakeAgentStore([run]), "session-1")
        emitted = []
        dialog.resume_requested.connect(emitted.append)
        try:
            dialog._request_resume()
            self.assertEqual(emitted, [run.id])
            self.assertEqual(dialog.result(), 1)
        finally:
            dialog.deleteLater()
            APP.processEvents()

    def test_filter_summary_active_marker_and_retry_signal(self):
        paused = make_run(
            AgentRunStatus.PAUSED.value, run_id="paused-run")
        completed = make_run(
            AgentRunStatus.COMPLETED.value,
            checkpoint=False, run_id="completed-run")
        failed = make_run(
            AgentRunStatus.FAILED.value,
            checkpoint=False, run_id="failed-run")
        cancelled = make_run(
            AgentRunStatus.CANCELLED.value,
            checkpoint=False, run_id="cancelled-run")
        dialog = AgentTimelineDialog(
            FakeAgentStore([paused, completed, failed, cancelled]),
            "session-1",
            active_run_id=failed.id,
        )
        retried = []
        dialog.retry_requested.connect(retried.append)
        try:
            self.assertEqual(dialog._run_combo.count(), 4)
            self.assertIn("共 4 条", dialog._hint_label.text())
            self.assertIn("可恢复 1", dialog._hint_label.text())
            self.assertIn("已完成 1", dialog._hint_label.text())
            self.assertIn("失败/取消 2", dialog._hint_label.text())

            dialog._filter_combo.setCurrentIndex(
                dialog._filter_combo.findData("resumable"))
            self.assertEqual(dialog._run_combo.count(), 1)
            self.assertEqual(dialog._current_run().id, paused.id)
            self.assertTrue(dialog._resume_button.isEnabled())
            self.assertFalse(dialog._retry_button.isEnabled())

            dialog._filter_combo.setCurrentIndex(
                dialog._filter_combo.findData("failed"))
            self.assertEqual(dialog._run_combo.count(), 2)
            self.assertIn("当前运行中", dialog._run_combo.currentText())
            self.assertTrue(dialog._retry_button.isEnabled())
            self.assertFalse(dialog._resume_button.isEnabled())
            dialog._request_retry()
            self.assertEqual(retried, [failed.id])
            self.assertEqual(dialog.result(), 1)

            dialog2 = AgentTimelineDialog(
                FakeAgentStore([completed]), "session-1")
            try:
                self.assertFalse(dialog2._retry_button.isEnabled())
                dialog2._request_retry()
                self.assertEqual(dialog2.result(), 0)
            finally:
                dialog2.deleteLater()
                APP.processEvents()
        finally:
            dialog.deleteLater()
            APP.processEvents()

    def test_no_runs_shows_empty_state(self):
        dialog = AgentTimelineDialog(
            FakeAgentStore([]), "session-1")
        try:
            self.assertFalse(dialog._resume_button.isEnabled())
            self.assertEqual(
                dialog._tree.topLevelItem(0).text(0),
                "暂无任务记录",
            )
            self.assertIn("没有", dialog._summary.text())
        finally:
            dialog.deleteLater()
            APP.processEvents()

    def test_dialog_uses_warm_card_palette(self):
        dialog = AgentTimelineDialog(
            FakeAgentStore([make_run(
                AgentRunStatus.PAUSED.value)]), "session-1")
        try:
            self.assertEqual(
                dialog.objectName(), "agentTimelineDialog")
            self.assertIn("#FAF9F6", dialog.styleSheet())
            self.assertIn(
                "agentTimelineToolbar", dialog.styleSheet())
            self.assertEqual(
                dialog._tree.objectName(), "agentTimelineTree")
            self.assertGreaterEqual(
                dialog._tree.columnWidth(0), 176)
            self.assertTrue(
                dialog._tree.topLevelItem(0).isExpanded())
        finally:
            dialog.deleteLater()
            APP.processEvents()


if __name__ == "__main__":
    unittest.main()

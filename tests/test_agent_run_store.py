# -*- coding: utf-8 -*-
"""Agent Run 持久化回归测试。"""

import os
import tempfile
import unittest

from anhutoolbox.anxiaohu.agent_models import (
    AgentApprovalStatus,
    AgentPlanItemStatus,
    AgentRunStatus,
    AgentStepStatus,
    AgentVerification,
    AgentVerificationStatus,
)
from anhutoolbox.anxiaohu.agent_planning import (
    finish_plan_item, normalize_task_plan,
)
from anhutoolbox.anxiaohu.store import AIChatStore


class AgentRunStoreTests(unittest.TestCase):
    def test_run_step_approval_artifact_and_event_round_trip(self):
        with tempfile.TemporaryDirectory() as temp:
            path = os.path.join(temp, "chat.db")
            store = AIChatStore(path)
            project = store.create_project("测试项目")
            session = store.create_session("测试会话", project)
            message = store.add_message(session.id, "user", "读取文件")
            checkpoint = {
                "version": 1,
                "session_id": session.id,
                "history": [{"role": "user", "content": "读取文件"}],
            }
            run = store.create_agent_run(
                session.id, message.id, checkpoint=checkpoint)
            step = store.start_agent_step(
                run.id,
                "call-1",
                "workspace_read",
                {"path": "notes.txt"},
            )
            self.assertTrue(store.finish_agent_step(
                step.id,
                AgentStepStatus.SUCCEEDED.value,
                "读取完成",
                {"text": "hello"},
            ))
            approval = store.record_agent_approval(
                run.id,
                step.id,
                "读取工作区文件",
                AgentApprovalStatus.APPROVED,
                details={"workspace": temp},
            )
            artifact = store.record_agent_artifact(
                run.id,
                step.id,
                "download",
                "notes.txt",
                os.path.join(temp, "notes.txt"),
                "text/plain",
                5,
                metadata={"url": "https://example.com/notes.txt"},
            )
            event = store.add_agent_event(
                run.id,
                "step_succeeded",
                "读取完成",
                payload={"bytes": 5},
                step_id=step.id,
            )
            store.set_agent_run_checkpoint(run.id, {
                **checkpoint,
                "steps": 1,
            })
            plan = normalize_task_plan({
                "objective": "读取并汇报",
                "acceptance_criteria": ["取得正文"],
                "items": [{
                    "id": "read",
                    "title": "读取文件",
                    "tool": "workspace_read",
                }],
            })
            plan = finish_plan_item(
                plan, "read",
                AgentPlanItemStatus.SUCCEEDED.value,
                "已读取",
            )
            store.set_agent_run_plan(run.id, plan)
            verification = AgentVerification(
                status=AgentVerificationStatus.HOST_VERIFIED.value,
                summary="宿主证据完整",
                evidence=("读取成功",),
                created_at=100,
            )
            store.set_agent_run_verification(run.id, verification)
            store.close()

            reopened = AIChatStore(path)
            try:
                loaded = reopened.agent_run(run.id)
                self.assertIsNotNone(loaded)
                self.assertEqual(loaded.checkpoint["steps"], 1)
                self.assertEqual(loaded.plan.objective, "读取并汇报")
                self.assertEqual(loaded.plan.items[0].id, "read")
                self.assertEqual(
                    loaded.verification.status,
                    AgentVerificationStatus.HOST_VERIFIED.value,
                )
                self.assertEqual(
                    reopened.agent_runs(session.id)[0].id, run.id)
                steps = reopened.agent_steps(run.id)
                self.assertEqual(len(steps), 1)
                self.assertEqual(steps[0].arguments, {"path": "notes.txt"})
                self.assertEqual(
                    steps[0].observation, {"text": "hello"})
                self.assertEqual(
                    steps[0].status,
                    AgentStepStatus.SUCCEEDED.value,
                )
                approvals = reopened.agent_approvals(run.id)
                self.assertEqual(approvals[0].id, approval.id)
                self.assertEqual(
                    approvals[0].status,
                    AgentApprovalStatus.APPROVED.value,
                )
                self.assertEqual(
                    approvals[0].details, {"workspace": temp})
                artifacts = reopened.agent_artifacts(run.id)
                self.assertEqual(artifacts[0].id, artifact.id)
                self.assertEqual(
                    artifacts[0].metadata["url"],
                    "https://example.com/notes.txt",
                )
                events = reopened.agent_events(run.id)
                self.assertEqual(events[-1].id, event.id)
                self.assertEqual(events[-1].payload, {"bytes": 5})
            finally:
                reopened.close()

    def test_latest_resumable_run_and_interrupt_running(self):
        with tempfile.TemporaryDirectory() as temp:
            store = AIChatStore(os.path.join(temp, "chat.db"))
            try:
                project = store.create_project("默认项目")
                session = store.create_session("会话", project)
                completed = store.create_agent_run(
                    session.id,
                    checkpoint={"version": 1, "session_id": session.id},
                )
                store.update_agent_run_status(
                    completed.id, AgentRunStatus.COMPLETED.value)
                self.assertIsNone(
                    store.agent_run(completed.id).checkpoint)
                resumable = store.create_agent_run(
                    session.id,
                    checkpoint={"version": 1, "session_id": session.id},
                )
                running_step = store.start_agent_step(
                    resumable.id,
                    "call-running",
                    "browser_open",
                    {"url": "https://example.com"},
                )
                approval_step = store.start_agent_step(
                    resumable.id,
                    "call-approval",
                    "workspace_write",
                    {"path": "result.txt", "content": "done"},
                    status=AgentStepStatus.WAITING_APPROVAL,
                )
                self.assertEqual(
                    store.interrupt_running_agent_runs(), 1)
                interrupted = store.agent_run(resumable.id)
                self.assertEqual(
                    interrupted.status,
                    AgentRunStatus.INTERRUPTED.value,
                )
                self.assertIsNone(interrupted.finished_at)
                for step in store.agent_steps(resumable.id):
                    self.assertEqual(
                        step.status,
                        AgentStepStatus.INTERRUPTED.value,
                    )
                    self.assertEqual(
                        step.observation,
                        {"interrupted": True},
                    )
                interrupted_events = store.agent_events(resumable.id)
                self.assertEqual(
                    {
                        event.step_id
                        for event in interrupted_events
                        if event.kind == "step_interrupted"
                    },
                    {running_step.id, approval_step.id},
                )
                latest = store.latest_resumable_agent_run(
                    session.id)
                self.assertEqual(latest.id, resumable.id)
                store.update_agent_run_status(
                    resumable.id, AgentRunStatus.PAUSED.value)
                self.assertEqual(
                    store.latest_resumable_agent_run(session.id).status,
                    AgentRunStatus.PAUSED.value,
                )
                no_checkpoint = store.create_agent_run(session.id)
                store.update_agent_run_status(
                    no_checkpoint.id, AgentRunStatus.INTERRUPTED.value)
                self.assertEqual(
                    store.latest_resumable_agent_run(session.id).id,
                    resumable.id,
                )
            finally:
                store.close()

    def test_deleting_session_cascades_agent_records(self):
        with tempfile.TemporaryDirectory() as temp:
            store = AIChatStore(os.path.join(temp, "chat.db"))
            try:
                session = store.create_session("会话", "项目")
                run = store.create_agent_run(session.id)
                step = store.start_agent_step(
                    run.id, "call", "workspace_read", {"path": "a.txt"})
                store.record_agent_approval(
                    run.id, step.id, "读取", "approved")
                store.record_agent_artifact(
                    run.id, step.id, "file", "a.txt", "a.txt")
                store.add_agent_event(
                    run.id, "test", "事件", step_id=step.id)
                self.assertTrue(store.delete_session(session.id))
                self.assertIsNone(store.agent_run(run.id))
                self.assertEqual(store.agent_steps(run.id), [])
                self.assertEqual(store.agent_approvals(run.id), [])
                self.assertEqual(store.agent_artifacts(run.id), [])
                self.assertEqual(store.agent_events(run.id), [])
            finally:
                store.close()

    def test_embedded_image_payloads_are_not_persisted(self):
        with tempfile.TemporaryDirectory() as temp:
            store = AIChatStore(os.path.join(temp, "chat.db"))
            try:
                session = store.create_session("会话", "项目")
                run = store.create_agent_run(session.id)
                step = store.start_agent_step(
                    run.id,
                    "call",
                    "browser_screenshot",
                    {},
                )
                store.finish_agent_step(
                    step.id,
                    AgentStepStatus.SUCCEEDED.value,
                    "截图完成",
                    {
                        "screenshot": {
                            "data_url": "data:image/png;base64,AAAA",
                        },
                    },
                )

                observation = store.agent_steps(run.id)[0].observation

                self.assertNotIn(
                    "data:image/",
                    str(observation),
                )
                self.assertIn(
                    "省略",
                    observation["screenshot"]["data_url"],
                )
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()

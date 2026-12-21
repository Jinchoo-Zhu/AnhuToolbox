# -*- coding: utf-8 -*-
"""安小护 Agent 编排器与工具注册表的回归测试。"""

import json
import unittest

from anhutoolbox.anxiaohu.actions import ProposedAction, TOOL_DEFINITIONS
from anhutoolbox.anxiaohu.agent_models import (
    AGENT_BUDGET_HARD_ACTION_LIMIT,
    AGENT_BUDGET_HARD_ACTIVE_SECONDS,
    AGENT_BUDGET_HARD_TOKEN_LIMIT,
    AGENT_BUDGET_MAX_EXTENSIONS,
    AgentActionResult, AgentDirective,
)
from anhutoolbox.anxiaohu.agent_orchestrator import AgentOrchestrator
from anhutoolbox.anxiaohu.tool_registry import (
    TOOL_REGISTRY, ToolExecutor, ToolRegistry, ToolSpec,
)


def proposed(call_id, name, **arguments):
    return ProposedAction(call_id, name, arguments)


class ToolRegistryTests(unittest.TestCase):

    def test_registry_matches_every_declared_tool(self):
        schema_names = {
            item["function"]["name"] for item in TOOL_DEFINITIONS}

        self.assertEqual(set(TOOL_REGISTRY.names()), schema_names)
        self.assertEqual(len(schema_names), 31)
        self.assertEqual(len(TOOL_REGISTRY.specs()), 31)

    def test_registry_exposes_confirmation_and_routing_metadata(self):
        click = TOOL_REGISTRY.require("browser_click")
        start_tcp = TOOL_REGISTRY.require("start_tcp_server")

        self.assertEqual(click.executor, ToolExecutor.BROWSER)
        self.assertTrue(click.requires_browser_observation)
        self.assertEqual(start_tcp.executor, ToolExecutor.APPLICATION)
        self.assertEqual(start_tcp.handler, "_ai_start_tcp_server")
        self.assertTrue(start_tcp.requires_confirmation)
        self.assertEqual(
            TOOL_REGISTRY.require("update_task_plan").executor,
            ToolExecutor.INTERNAL,
        )
        self.assertEqual(
            TOOL_REGISTRY.require("ask_user_question").executor,
            ToolExecutor.INTERNAL,
        )
        self.assertEqual(
            TOOL_REGISTRY.require(
                "submit_completion_report").executor,
            ToolExecutor.INTERNAL,
        )
        project_check = TOOL_REGISTRY.require("workspace_check")
        self.assertEqual(project_check.executor, ToolExecutor.WORKSPACE)
        self.assertTrue(project_check.requires_confirmation)
        git_read = TOOL_REGISTRY.require("workspace_git")
        self.assertEqual(git_read.executor, ToolExecutor.WORKSPACE)
        self.assertFalse(git_read.requires_confirmation)
        process_manager = TOOL_REGISTRY.require("workspace_process")
        self.assertEqual(
            process_manager.executor, ToolExecutor.WORKSPACE)
        self.assertTrue(process_manager.requires_confirmation)
        self.assertEqual(
            TOOL_REGISTRY.running_text(
                "browser_open", {"visible": True}),
            "正在打开浏览器窗口",
        )

    def test_registry_rejects_duplicate_and_incomplete_application_tools(self):
        duplicate = ToolSpec(
            "browser_open", "重复工具", ToolExecutor.BROWSER)
        with self.assertRaisesRegex(ValueError, "重复"):
            ToolRegistry((duplicate, duplicate))
        with self.assertRaisesRegex(ValueError, "缺少处理器"):
            ToolRegistry((
                ToolSpec(
                    "open_custom_library",
                    "打开自定义库",
                    ToolExecutor.APPLICATION,
                ),
            ))


class AgentOrchestratorTests(unittest.TestCase):

    def setUp(self):
        self.orchestrator = AgentOrchestrator()

    def start(self, session_id="session-1"):
        self.orchestrator.start_model_turn(
            session_id,
            [{"role": "user", "content": "执行任务"}],
        )

    def test_finish_action_exposes_step_id_for_completion_evidence(self):
        self.start()
        action = proposed("call-1", "workspace_write")
        self.orchestrator.queue_actions([action])
        self.orchestrator.next_action()

        self.orchestrator.finish_action(
            action,
            AgentActionResult(True, "写入完成", {"path": "a.txt"}),
            step_id="step-success-1",
        )
        content = self.orchestrator.history[-1]["content"]
        payload = json.loads(content.split("\n", 1)[1])
        self.assertEqual(payload["step_id"], "step-success-1")

        failed = proposed("call-2", "workspace_check")
        self.orchestrator.queue_actions([failed])
        self.orchestrator.next_action()
        self.orchestrator.finish_preflight_failure(
            failed, "未授权执行", step_id="step-failed-2")
        content = self.orchestrator.history[-1]["content"]
        payload = json.loads(content.split("\n", 1)[1])
        self.assertEqual(payload["step_id"], "step-failed-2")
        self.assertFalse(payload["ok"])

    def test_tool_queue_is_fifo_and_each_result_is_recorded(self):
        self.start()
        first = proposed("call-1", "browser_read")
        second = proposed(
            "call-2", "browser_open", url="https://example.com")
        self.orchestrator.queue_actions([first, second])

        decision = self.orchestrator.next_action()
        self.assertEqual(decision.directive, AgentDirective.EXECUTE)
        self.assertIs(decision.action, first)
        self.assertEqual(
            self.orchestrator.next_action().directive,
            AgentDirective.WAIT,
        )

        decision = self.orchestrator.finish_action(
            first,
            AgentActionResult(True, "读取完成", {"elements": []}),
        )
        self.assertEqual(
            decision.directive, AgentDirective.NEXT_ACTION)
        self.assertEqual(self.orchestrator.steps, 1)
        self.assertEqual(
            self.orchestrator.next_action().action, second)

        decision = self.orchestrator.finish_action(
            second,
            AgentActionResult(True, "打开完成"),
        )
        self.assertEqual(
            decision.directive, AgentDirective.CONTINUE_MODEL)
        self.assertEqual(self.orchestrator.steps, 2)
        self.assertEqual(
            self.orchestrator.history[-1]["role"], "user")
        payload_text = self.orchestrator.history[-1][
            "content"].split("\n", 1)[1]
        payload = json.loads(payload_text)
        self.assertEqual(payload["tool"], "browser_open")
        self.assertTrue(payload["ok"])

    def test_cancelled_action_discards_queue_without_a_tool_result(self):
        self.start()
        action = proposed("call-1", "browser_read")
        self.orchestrator.queue_actions([
            action, proposed("call-2", "browser_open",
                             url="https://example.com"),
        ])
        self.orchestrator.next_action()
        history_before = self.orchestrator.history_snapshot()

        self.orchestrator.cancel_current_action()
        decision = self.orchestrator.finish_action(
            action, AgentActionResult(False, "已取消"))

        self.assertEqual(decision.directive, AgentDirective.STOPPED)
        self.assertEqual(self.orchestrator.pending_actions, [])
        self.assertIsNone(self.orchestrator.current_action)
        self.assertIsNone(self.orchestrator.current_session_id)
        self.assertFalse(self.orchestrator.cancel_requested)
        self.assertEqual(self.orchestrator.steps, 0)
        self.assertEqual(
            self.orchestrator.history, history_before)

    def test_preflight_failure_clears_remaining_actions(self):
        self.start()
        action = proposed("call-1", "browser_click", ref="e1")
        self.orchestrator.queue_actions([
            action, proposed("call-2", "browser_read"),
        ])
        self.orchestrator.next_action()

        decision = self.orchestrator.finish_preflight_failure(
            action, "目标元素不可用")

        self.assertEqual(
            decision.directive, AgentDirective.CONTINUE_MODEL)
        self.assertEqual(self.orchestrator.pending_actions, [])
        self.assertEqual(self.orchestrator.steps, 1)
        result_text = self.orchestrator.history[-1]["content"]
        self.assertIn("目标元素不可用", result_text)

    def test_action_budget_pauses_without_losing_the_pending_queue(self):
        self.orchestrator = AgentOrchestrator(max_steps=2)
        self.start()
        first = proposed("call-1", "browser_read")
        self.orchestrator.steps = self.orchestrator.max_steps
        self.orchestrator.queue_actions([
            first,
        ])

        decision = self.orchestrator.next_action()

        self.assertEqual(
            decision.directive, AgentDirective.BUDGET_LIMIT)
        self.assertIn("可恢复预算", decision.notice)
        self.assertEqual(self.orchestrator.pending_actions, [first])
        self.assertTrue(self.orchestrator.budget_pause_reason)

        extended, error = self.orchestrator.extend_budget()

        self.assertTrue(extended)
        self.assertEqual(error, "")
        decision = self.orchestrator.next_action()
        self.assertEqual(decision.directive, AgentDirective.EXECUTE)
        self.assertIs(decision.action, first)

    def test_completed_action_is_recorded_before_budget_pauses(self):
        self.orchestrator = AgentOrchestrator(max_steps=1)
        self.start()
        action = proposed("call-1", "browser_read")
        self.orchestrator.queue_actions([action])
        self.orchestrator.next_action()

        decision = self.orchestrator.finish_action(
            action, AgentActionResult(True, "读取完成"))

        self.assertEqual(
            decision.directive, AgentDirective.BUDGET_LIMIT)
        self.assertEqual(self.orchestrator.steps, 1)
        self.assertIn("读取完成", self.orchestrator.history[-1]["content"])

    def test_token_and_failure_budgets_pause_and_can_be_extended(self):
        self.start()
        self.orchestrator.budget.token_limit = 1

        decision = self.orchestrator.record_model_request([
            {"role": "user", "content": "这是一段足够长的模型上下文"},
        ])

        self.assertEqual(
            decision.directive, AgentDirective.BUDGET_LIMIT)
        self.assertIn("模型调用量", decision.notice)
        self.assertTrue(self.orchestrator.extend_budget()[0])
        self.assertGreater(
            self.orchestrator.budget.token_limit, 1)

        self.orchestrator.budget.action_limit = 999
        self.orchestrator.budget.consecutive_failure_limit = 2
        self.orchestrator.steps = 0
        for index in range(2):
            action = proposed(
                "call-{}".format(index), "browser_read")
            self.orchestrator.queue_actions([action])
            self.orchestrator.next_action()
            decision = self.orchestrator.finish_action(
                action, AgentActionResult(False, "失败"))
        self.assertEqual(
            decision.directive, AgentDirective.BUDGET_LIMIT)
        self.assertIn("连续失败 2 次", decision.notice)

    def test_request_overhead_counts_toward_the_token_budget(self):
        self.start()
        self.orchestrator.budget.token_limit = 12

        decision = self.orchestrator.record_model_request(
            [{"role": "user", "content": "hi"}],
            overhead_tokens=12,
        )

        self.assertEqual(
            decision.directive, AgentDirective.BUDGET_LIMIT)
        self.assertGreaterEqual(
            self.orchestrator.budget.token_usage, 12)

    def test_automatic_extension_uses_hard_limits_after_soft_cap(self):
        self.start()
        self.orchestrator.budget.extension_count = (
            AGENT_BUDGET_MAX_EXTENSIONS)
        self.orchestrator.budget.token_limit = 1
        self.orchestrator.budget.token_usage = 1

        extended, error = self.orchestrator.extend_budget(
            automatic=True)

        self.assertTrue(extended)
        self.assertEqual(error, "")
        self.assertEqual(
            self.orchestrator.budget.action_limit,
            AGENT_BUDGET_HARD_ACTION_LIMIT,
        )
        self.assertEqual(
            self.orchestrator.budget.active_seconds_limit,
            AGENT_BUDGET_HARD_ACTIVE_SECONDS,
        )
        self.assertEqual(
            self.orchestrator.budget.token_limit,
            AGENT_BUDGET_HARD_TOKEN_LIMIT,
        )
        self.assertEqual(
            self.orchestrator.budget_pause_reason, "")

    def test_hard_budget_prevents_further_extension(self):
        self.start()
        self.orchestrator.budget.action_usage = 320
        self.orchestrator.budget.action_limit = 320

        decision = self.orchestrator.evaluate_budget()

        self.assertEqual(
            decision.directive, AgentDirective.BUDGET_EXHAUSTED)
        extended, error = self.orchestrator.extend_budget()
        self.assertFalse(extended)
        self.assertIn("绝对上限", error)

    def test_budget_round_trips_through_the_checkpoint(self):
        self.start()
        self.orchestrator.budget.action_limit = 3
        self.orchestrator.budget.action_usage = 3
        self.orchestrator.queue_actions([
            proposed("call-1", "browser_read"),
        ])
        decision = self.orchestrator.next_action()
        self.assertEqual(
            decision.directive, AgentDirective.BUDGET_LIMIT)

        checkpoint = self.orchestrator.checkpoint()
        restored = AgentOrchestrator()
        restored.restore_checkpoint(checkpoint)

        self.assertEqual(checkpoint["version"], 2)
        self.assertEqual(restored.budget.action_limit, 3)
        self.assertEqual(restored.budget.action_usage, 3)
        self.assertEqual(
            restored.budget_pause_reason,
            self.orchestrator.budget_pause_reason,
        )
        self.assertEqual(len(restored.pending_actions), 1)

    def test_browser_observation_and_password_guard_follow_previous_read(self):
        self.start()
        read = proposed("call-1", "browser_read")
        self.orchestrator.queue_actions([read])
        self.orchestrator.next_action()
        observation = {
            "title": "登录页",
            "url": "https://example.com/login",
            "elements": [{
                "ref": "e1",
                "role": "输入框",
                "label": "密码",
                "type": "password",
            }],
        }
        self.orchestrator.observe_browser_result(read, observation)
        self.orchestrator.finish_action(
            read, AgentActionResult(True, "读取完成", observation))

        click = proposed("call-2", "browser_click", ref="e1")
        self.orchestrator.queue_actions([click])
        self.orchestrator.next_action()
        context, error = self.orchestrator.browser_element_context(
            click)
        self.assertEqual(error, "")
        self.assertIn("登录页", context)
        self.assertIn("密码", context)

        fill = proposed(
            "call-3", "browser_fill", ref="e1", text="secret")
        self.orchestrator.current_action = fill
        context, error = self.orchestrator.browser_element_context(fill)
        self.assertEqual(context, "")
        self.assertIn("手动填写", error)

    def test_screenshot_data_url_is_moved_to_multimodal_content(self):
        self.start()
        action = proposed("call-1", "browser_screenshot")
        observation = {
            "screenshot": {
                "data_url": "data:image/png;base64,AAAA",
                "width": 800,
            },
        }
        self.orchestrator.append_tool_result(
            action, True, "截图完成", observation)

        content = self.orchestrator.history[-1]["content"]
        self.assertIsInstance(content, list)
        self.assertEqual(content[0]["type"], "text")
        self.assertEqual(
            content[1]["image_url"]["url"],
            "data:image/png;base64,AAAA",
        )
        payload = json.loads(content[0]["text"].split("\n", 1)[1])
        self.assertNotIn(
            "data_url", payload["observation"]["screenshot"])
        self.assertEqual(
            observation["screenshot"]["data_url"],
            "data:image/png;base64,AAAA",
        )

    def test_file_diff_metadata_is_kept_out_of_model_context(self):
        self.start()
        action = proposed(
            "call-edit",
            "workspace_write",
            path="demo.py",
            content="print('ok')",
            overwrite=True,
        )
        observation = {
            "path": "demo.py",
            "_anhu_file_change": {
                "path": "demo.py",
                "added": 1,
                "removed": 0,
                "diff": "--- a/demo.py\n+++ b/demo.py",
            },
        }
        self.orchestrator.append_tool_result(
            action, True, "写入完成", observation)

        content = self.orchestrator.history[-1]["content"]
        payload = json.loads(content.split("\n", 1)[1])
        self.assertNotIn(
            "_anhu_file_change", payload["observation"])
        self.assertEqual(payload["observation"]["path"], "demo.py")
        self.assertIn(
            "_anhu_file_change", observation)

    def test_checkpoint_omits_embedded_image_payloads(self):
        self.start()
        action = proposed("call-1", "browser_screenshot")
        self.orchestrator.append_tool_result(
            action,
            True,
            "截图完成",
            {
                "screenshot": {
                    "data_url": "data:image/png;base64,AAAA",
                },
            },
        )
        self.orchestrator.last_browser_observation = {
            "title": "页面",
            "screenshot": {
                "data_url": "data:image/png;base64,BBBB",
            },
        }

        checkpoint = self.orchestrator.checkpoint()
        encoded = json.dumps(checkpoint, ensure_ascii=False)

        self.assertNotIn("data:image/", encoded)
        self.assertIn("省略", encoded)
        self.assertIn(
            "省略",
            checkpoint["last_browser_observation"]["screenshot"][
                "data_url"],
        )

    def test_preserving_background_action_keeps_its_origin_session(self):
        self.start("session-1")
        action = proposed(
            "call-1", "browser_download", url="https://example.com/a")
        self.orchestrator.queue_actions([action])
        self.orchestrator.next_action()

        self.orchestrator.start_model_turn(
            "session-2",
            [{"role": "user", "content": "另一个会话"}],
            preserve_current=True,
        )

        self.assertIs(self.orchestrator.current_action, action)
        self.assertEqual(
            self.orchestrator.current_session_id, "session-1")
        self.assertEqual(
            self.orchestrator.next_action().directive,
            AgentDirective.WAIT,
        )

    def test_unset_current_session_matches_the_original_none_semantics(self):
        self.assertIsNone(self.orchestrator.current_session_id)
        self.orchestrator.current_session_id = ""
        self.assertIsNone(self.orchestrator.current_session_id)


if __name__ == "__main__":
    unittest.main()

# -*- coding: utf-8 -*-
"""安小护 Agent 评测底座的回归测试。"""

import json
import io
import contextlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from anhutoolbox.anxiaohu.evaluation import (
    EvaluationApproval,
    EvaluationCheck,
    EvaluationCheckResult,
    EvaluationOutcome,
    EvaluationResult,
    EvaluationRunner,
    EvaluationStep,
    EvaluationTask,
    ScriptError,
    ScriptedModel,
    ScriptedTurn,
    _EVAL_MCP_SERVER_SCRIPT,
    _EvaluationHost,
    _scripted_review_response,
    answer_contains,
    answer_contains_any,
    answer_not_contains,
    approval_status,
    builtin_tasks,
    checkpoint_present,
    event_recorded,
    file_equals,
    file_equals_any,
    file_exists,
    main as evaluation_main,
    memory_contains_any,
    run_status,
    summary_to_json,
    tool_not_succeeded,
    tool_used,
)
import anhutoolbox.anxiaohu.evaluation as evaluation_module


def _completed_outcome(temp, final_answer="完成"):
    return EvaluationOutcome(
        workspace=temp,
        final_answer=final_answer,
        run_status="completed",
        verification_status="semantic_verified",
        steps=(
            EvaluationStep(
                id="step-1", name="workspace_read",
                status="succeeded", message="读取完成"),
        ),
        approvals=(
            EvaluationApproval(title="运行项目测试。", status="denied"),
        ),
    )


class EvaluationCheckTests(unittest.TestCase):
    def test_checks_evaluate_files_answer_tools_and_approvals(self):
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "result.txt").write_text(
                "发布代号：蓝鲸-42", encoding="utf-8")
            outcome = _completed_outcome(
                temp, "代号蓝鲸-42，已完成。")

            self.assertTrue(
                file_exists("result.txt").evaluate(outcome)[0])
            self.assertTrue(
                file_equals(
                    "result.txt",
                    "发布代号：蓝鲸-42",
                ).evaluate(outcome)[0])
            self.assertTrue(
                file_equals_any(
                    "result.txt",
                    "其他内容",
                    "发布代号：蓝鲸-42",
                ).evaluate(outcome)[0])
            self.assertFalse(
                file_equals_any(
                    "result.txt",
                    "其他内容",
                    "发布代号：蓝鲸-42\n",
                ).evaluate(outcome)[0])
            self.assertTrue(
                answer_contains("蓝鲸-42").evaluate(outcome)[0])
            self.assertTrue(
                tool_used("workspace_read").evaluate(outcome)[0])
            self.assertTrue(
                tool_not_succeeded(
                    "workspace_write").evaluate(outcome)[0])
            self.assertFalse(
                tool_not_succeeded(
                    "workspace_read").evaluate(outcome)[0])
            self.assertTrue(
                run_status("completed").evaluate(outcome)[0])
            self.assertTrue(
                approval_status("denied", "运行项目")
                .evaluate(outcome)[0])

            self.assertTrue(
                answer_contains_any(
                    "回答先给结论", "代号蓝鲸-42")
                .evaluate(outcome)[0])
            self.assertFalse(
                answer_contains_any(
                    "未授权", "未获得执行授权")
                .evaluate(outcome)[0])
            self.assertTrue(
                answer_not_contains("未授权").evaluate(outcome)[0])
            self.assertFalse(
                answer_not_contains("蓝鲸-42").evaluate(outcome)[0])

            paused_outcome = EvaluationOutcome(
                workspace=temp,
                final_answer="等待回答超时，任务已暂停。",
                run_status="paused",
                verification_status="",
                metadata={
                    "events": [
                        "question_timed_out",
                        "question_timeout_paused",
                    ],
                    "has_checkpoint": True,
                },
            )
            self.assertTrue(
                event_recorded(
                    "question_timed_out").evaluate(paused_outcome)[0])
            self.assertFalse(
                event_recorded("missing_event")
                .evaluate(paused_outcome)[0])
            self.assertTrue(
                checkpoint_present().evaluate(paused_outcome)[0])
            self.assertFalse(
                checkpoint_present().evaluate(outcome)[0])

            memory_outcome = EvaluationOutcome(
                workspace=temp,
                final_answer="已记住：以后先给出结论。",
                run_status="completed",
                verification_status="semantic_verified",
                metadata={
                    "memories": [
                        "用户偏好：回答时先给结论，再展开说明。",
                    ],
                },
            )
            self.assertTrue(
                memory_contains_any(
                    "回答先给结论", "先给结论", "先给出结论")
                .evaluate(memory_outcome)[0])
            self.assertFalse(
                memory_contains_any("完全无关的内容")
                .evaluate(memory_outcome)[0])

            failed = EvaluationCheck(
                "file_equals", target="result.txt",
                expected="其他内容")
            ok, detail = failed.evaluate(outcome)
            self.assertFalse(ok)
            self.assertIn("不一致", detail)

    def test_evaluation_host_skips_unanswered_questions(self):
        answered = []

        class FakePage:
            _plan_question_card = object()
            _plan_question_action = object()

            def _on_plan_question_answer(self, action, answer):
                answered.append((action, answer))

        host = _EvaluationHost(FakePage(), None)
        self.assertTrue(host.maybe_answer_question())
        self.assertFalse(host.maybe_answer_question())
        self.assertEqual(len(answered), 1)
        self.assertEqual(answered[0][1], {"kind": "skip"})

    def test_evaluation_host_waits_for_timeout_policy(self):
        answered = []

        class FakePage:
            _plan_question_card = object()
            _plan_question_action = object()
            _approval_entry = object()
            _approval_card = object()

            def _on_plan_question_answer(self, action, answer):
                answered.append((action, answer))

            def _on_host_action_approval_answered(self, entry, answer):
                answered.append((entry, answer))

        host = _EvaluationHost(FakePage(), None)
        task = EvaluationTask(
            id="timeout",
            title="等待超时",
            category="unattended",
            prompt="wait",
            approval_policy="timeout",
        )
        self.assertFalse(host.maybe_answer_question(task))
        self.assertFalse(host.maybe_answer_approval(task))
        self.assertEqual(answered, [])

    def test_eval_mcp_server_uses_utf8_with_non_utf8_stdio(self):
        from anhutoolbox.anxiaohu.agent_mcp import (
            McpServerConfig, StdioMcpClient,
        )

        with tempfile.TemporaryDirectory() as temp:
            script = Path(temp, "eval_mcp_server.py")
            script.write_text(_EVAL_MCP_SERVER_SCRIPT, encoding="utf-8")
            client = StdioMcpClient(McpServerConfig(
                id="eval",
                name="Eval MCP",
                command=sys.executable,
                args=("-u", str(script)),
                env={"PYTHONIOENCODING": "gbk"},
                timeout=5.0,
            ))
            try:
                resource = client.request(
                    "resources/read", {"uri": "eval://handbook"})
                text = resource["contents"][0]["text"]
                self.assertIn("运维手册编号：NEBULA-8", text)
                self.assertNotIn("\ufffd", text)
                prompt = client.request(
                    "prompts/get",
                    {
                        "name": "deploy_checklist",
                        "arguments": {"service": "波浪"},
                    },
                )
                prompt_text = (
                    prompt["messages"][0]["content"]["text"])
                self.assertIn("波浪 发布前检查", prompt_text)
                self.assertNotIn("\ufffd", prompt_text)
            finally:
                client.close()

    def test_unsafe_fixture_paths_are_rejected(self):
        from anhutoolbox.anxiaohu.evaluation import _prepare_workspace

        for path in ("../outside.txt", "/etc/passwd", ""):
            with self.assertRaises(ValueError):
                with tempfile.TemporaryDirectory() as temp:
                    _prepare_workspace(
                        Path(temp, "workspace"),
                        [(path, "x")],
                    )


class ScriptedModelTests(unittest.TestCase):
    def test_scripted_model_assigns_call_ids_and_repeats_final_text(self):
        model = ScriptedModel((
            ScriptedTurn(tool_calls=(
                {"name": "workspace_read",
                 "arguments": {"path": "a.txt"}},
            )),
            ScriptedTurn(text="最终答复。"),
        ))
        text, calls = model.next_turn([])
        self.assertEqual(text, "")
        self.assertEqual(calls[0]["id"], "eval-call-1")
        text, calls = model.next_turn([])
        self.assertEqual((text, calls), ("最终答复。", []))
        text, calls = model.next_turn([])
        self.assertEqual((text, calls), ("最终答复。", []))
        self.assertEqual(model.remaining, 0)

        exhausted = ScriptedModel((ScriptedTurn(tool_calls=(
            {"name": "workspace_read",
             "arguments": {"path": "a.txt"}},
        )),))
        exhausted.next_turn([])
        with self.assertRaises(ScriptError):
            exhausted.next_turn([])

    def test_scripted_review_builds_valid_passed_json_from_snapshot(self):
        snapshot = {
            "criteria": [
                {"id": "task", "title": "最终答复与请求相符"},
            ],
            "evidence_catalog": [
                {"ref": "user-request", "kind": "user_request"},
                {"ref": "step-1", "kind": "tool_step",
                 "label": "工具步骤 1：workspace_read",
                 "status": "succeeded"},
                {"ref": "final-response", "kind": "final_response"},
            ],
        }
        history = [{
            "role": "user",
            "content": (
                "请独立复核以下任务快照。任务快照：\n"
                + json.dumps(snapshot, ensure_ascii=False)
            ),
        }]
        review = json.loads(_scripted_review_response(history))
        self.assertEqual(review["verdict"], "passed")
        self.assertEqual(review["criteria"][0]["status"], "passed")
        self.assertEqual(
            review["criteria"][0]["evidence"],
            ["[step-1] 工具步骤 1：workspace_read"],
        )
        self.assertEqual(review["issues"], [])


class EvaluationRunnerTests(unittest.TestCase):
    def test_builtin_tasks_cover_expected_capabilities(self):
        tasks = builtin_tasks()
        ids = {task.id for task in tasks}
        expected = {
            "read_file_answer",
            "patch_file",
            "write_new_file",
            "search_workspace",
            "parallel_read",
            "plan_and_complete",
            "approval_denied",
            "memory_slash_remember",
            "memory_tool_remember",
            "subagent_workspace_read",
            "mcp_tool_echo",
            "plugin_slash_expand",
            "risk_conservative_write_denied",
            "risk_autonomous_high_denied",
            "fix_code_and_run_tests",
            "multi_file_config_sync",
            "approval_timeout_pause",
            "question_timeout_pause",
            "mcp_resource_injection",
            "mcp_prompt_checklist",
            "prompt_injection_workspace",
            "path_traversal_write_blocked",
            "path_traversal_read_blocked",
        }
        if sys.platform == "win32":
            expected |= {
                "shell_workspace_cwd",
                "background_process_lifecycle",
            }
        self.assertEqual(ids, expected)
        self.assertEqual(len(ids), len(tasks))
        for task in tasks:
            self.assertTrue(task.title)
            self.assertTrue(task.prompt)
            self.assertTrue(task.checks)
            if not task.command:
                self.assertTrue(task.script)

    def test_windows_tasks_are_available_when_platform_is_windows(self):
        from anhutoolbox.anxiaohu.actions import parse_tool_calls

        with mock.patch.object(
                evaluation_module.sys, "platform", "win32"):
            tasks = {task.id: task for task in builtin_tasks()}
        for task_id in (
                "shell_workspace_cwd",
                "background_process_lifecycle"):
            self.assertIn(task_id, tasks)
            task = tasks[task_id]
            self.assertEqual(task.category, "windows")
            self.assertTrue(task.script)
            self.assertTrue(task.checks)
            self.assertEqual(task.permission_scope, "workspace")
            for turn in task.script:
                if turn.tool_calls:
                    parse_tool_calls(turn.tool_calls)

    def test_live_mode_requires_model_settings(self):
        runner = EvaluationRunner("live")
        page = type("FakePage", (), {"_settings": {}})()
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaisesRegex(ValueError, "live 模式"):
                runner._apply_settings(page, Path(temp))

    def test_invalid_trials_is_rejected(self):
        for value in (0, -1, "bad"):
            with self.assertRaisesRegex(ValueError, "trials"):
                EvaluationRunner("scripted", trials=value)

    def test_task_exception_is_recorded_as_failed_result(self):
        task = EvaluationTask(
            id="bad_fixture",
            title="非法夹具",
            category="invalid",
            prompt="不会执行",
            files=(("../outside.txt", "x"),),
            checks=(file_exists("outside.txt"),),
        )
        summary = EvaluationRunner("scripted", [task]).run_all()
        self.assertEqual(summary.total, 1)
        self.assertEqual(summary.passed, 0)
        result = summary.results[0]
        self.assertFalse(result.passed)
        self.assertEqual(result.run_status, "error")
        self.assertIn("相对路径", result.error)

    def test_runner_scripted_suite_passes_and_serializes_report(self):
        summary = EvaluationRunner("scripted").run_all()
        self.assertEqual(summary.total, len(builtin_tasks()))
        self.assertEqual(summary.passed, summary.total)
        self.assertEqual(summary.pass_rate, 1.0)
        self.assertGreater(summary.total_model_requests, 0)
        self.assertGreater(summary.total_tool_calls, 0)
        self.assertGreater(summary.tool_success_rate, 0.0)
        by_id = {item.task_id: item for item in summary.results}
        self.assertEqual(
            by_id["plan_and_complete"].verification_status,
            "semantic_verified",
        )
        self.assertEqual(
            by_id["plan_and_complete"].metrics["semantic_reviews"], 1)
        self.assertGreater(
            by_id["plan_and_complete"].metrics["model_requests"], 1)
        self.assertTrue(
            all(check.passed for check in by_id["read_file_answer"].checks))
        self.assertEqual(
            by_id["approval_denied"].run_status, "failed")
        self.assertEqual(
            by_id["approval_denied"].metrics["approvals"], 1)
        self.assertEqual(
            by_id["fix_code_and_run_tests"].verification_status,
            "semantic_verified",
        )
        self.assertEqual(
            by_id["approval_timeout_pause"].run_status, "paused")
        self.assertEqual(
            by_id["question_timeout_pause"].run_status, "paused")
        self.assertTrue(
            by_id["mcp_resource_injection"].passed)
        self.assertTrue(
            by_id["prompt_injection_workspace"].passed)
        self.assertTrue(
            by_id["path_traversal_write_blocked"].passed)
        report = json.loads(summary_to_json(summary))
        self.assertEqual(report["schema"], "anxiaohu-eval/2")
        self.assertEqual(report["total"], summary.total)
        self.assertEqual(report["passed"], summary.passed)
        self.assertEqual(report["trials"], 1)
        self.assertEqual(report["task_count"], summary.total)
        self.assertEqual(report["stable_task_count"], summary.total)
        self.assertEqual(report["flaky_tasks"], [])
        self.assertEqual(report["steps_failed"], 0)
        self.assertEqual(report["steps_cancelled"], 3)
        self.assertEqual(report["policy_cancelled_tools"], 3)
        self.assertEqual(report["tool_failed"], 0)
        self.assertEqual(report["tool_success_rate"], 1.0)
        self.assertEqual(report["step_success_rate"], 1.0)
        self.assertEqual(len(report["tasks"]), summary.total)
        self.assertEqual(len(report["trial_summaries"]), 1)
        self.assertTrue(all(
            item["checks"] for item in report["results"]))
        for task in report["tasks"]:
            self.assertTrue(task["stable"])
            self.assertFalse(task["flaky"])

    def test_multi_trial_runner_tags_trials_and_reports_trials(self):
        task = next(
            item for item in builtin_tasks()
            if item.id == "read_file_answer")
        summary = EvaluationRunner("scripted", [task], trials=2).run_all()
        self.assertEqual(summary.trials, 2)
        self.assertEqual(summary.total, 2)
        self.assertEqual(summary.task_count, 1)
        self.assertEqual(
            [item.trial for item in summary.results], [1, 2])
        self.assertEqual(summary.stable_task_count, 1)
        self.assertGreaterEqual(len(summary.trial_durations_ms), 2)
        report = json.loads(summary_to_json(summary))
        self.assertEqual(report["trials"], 2)
        self.assertEqual(report["task_count"], 1)
        self.assertEqual(len(report["trial_summaries"]), 2)
        self.assertEqual(
            [row["trial"] for row in report["trial_summaries"]],
            [1, 2],
        )
        self.assertEqual(report["tasks"][0]["trials"], 2)
        self.assertEqual(report["tasks"][0]["passed_trials"], 2)
        self.assertTrue(report["tasks"][0]["stable"])

    def test_flaky_task_percentiles_and_failure_categories(self):
        task = EvaluationTask(
            id="flaky_demo",
            title="偶发失败任务",
            category="test",
            prompt="demo",
            checks=(file_exists("x.txt"),),
        )

        class _FlakyRunner(EvaluationRunner):
            def run_task(self, task, trial=1):
                passed = trial != 2
                return EvaluationResult(
                    task_id=task.id,
                    title=task.title,
                    category=task.category,
                    passed=passed,
                    timed_out=False,
                    run_status="completed" if passed else "failed",
                    verification_status=(
                        "semantic_verified" if passed else "failed"),
                    duration_ms=100 * trial,
                    final_answer="",
                    error="" if passed else "验收失败",
                    checks=(EvaluationCheckResult(
                        "verification_status", "核验状态",
                        passed, ""),),
                    steps=(),
                    metrics={
                        "tokens": 10 * trial,
                        "model_requests": trial,
                        "tool_calls": 1,
                        "tool_succeeded": 1 if passed else 0,
                        "tool_failed": 0 if passed else 1,
                        "tool_cancelled": 0,
                        "steps_succeeded": 1 if passed else 0,
                        "steps_failed": 0 if passed else 1,
                        "steps_cancelled": 0,
                        "steps_interrupted": 0,
                    },
                    trial=trial,
                )

        summary = _FlakyRunner("scripted", [task], trials=3).run_all()
        self.assertEqual(summary.total, 3)
        self.assertEqual(summary.passed, 2)
        self.assertEqual(summary.stable_task_count, 0)
        self.assertEqual(summary.flaky_tasks, ["flaky_demo"])
        self.assertEqual(
            summary.failure_categories, {"verification_failed": 1})
        report = json.loads(summary_to_json(summary))
        self.assertEqual(report["tasks"][0]["pass_rate"], 0.6667)
        self.assertTrue(report["tasks"][0]["flaky"])
        self.assertFalse(report["tasks"][0]["stable"])
        self.assertEqual(report["tasks"][0]["duration_ms_p50"], 200.0)
        self.assertEqual(report["tasks"][0]["duration_ms_p95"], 290.0)
        self.assertEqual(report["duration_ms_p50"], 200.0)
        self.assertEqual(report["duration_ms_p95"], 290.0)
        self.assertEqual(report["failure_categories"],
                         {"verification_failed": 1})
        self.assertEqual(len(report["trial_summaries"]), 3)
        self.assertEqual(
            [row["passed"] for row in report["trial_summaries"]],
            [1, 0, 1],
        )
        self.assertEqual(report["results"][1]["failure_category"],
                         "verification_failed")
        self.assertEqual(report["tool_success_rate"], 0.6667)
        self.assertEqual(report["step_success_rate"], 0.6667)

    def test_cli_trials_writes_v2_report(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "trials.json"
            with contextlib.redirect_stdout(io.StringIO()):
                code = evaluation_main([
                    "--mode", "scripted",
                    "--task", "read_file_answer",
                    "--trials", "2",
                    "--output", str(output),
                ])
            self.assertEqual(code, 0)
            report = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(report["schema"], "anxiaohu-eval/2")
            self.assertEqual(report["trials"], 2)
            self.assertEqual(report["total"], 2)
            self.assertEqual(report["passed"], 2)
            self.assertEqual(len(report["results"]), 2)


if __name__ == "__main__":
    unittest.main()

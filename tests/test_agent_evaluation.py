# -*- coding: utf-8 -*-
"""安小护 Agent 评测底座的回归测试。"""

import json
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from anhutoolbox.anxiaohu.evaluation import (
    EvaluationApproval,
    EvaluationCheck,
    EvaluationOutcome,
    EvaluationRunner,
    EvaluationStep,
    EvaluationTask,
    ScriptError,
    ScriptedModel,
    ScriptedTurn,
    _scripted_review_response,
    answer_contains,
    approval_status,
    builtin_tasks,
    file_equals,
    file_exists,
    run_status,
    summary_to_json,
    tool_not_succeeded,
    tool_used,
)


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

            failed = EvaluationCheck(
                "file_equals", target="result.txt",
                expected="其他内容")
            ok, detail = failed.evaluate(outcome)
            self.assertFalse(ok)
            self.assertIn("不一致", detail)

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
        self.assertEqual(
            ids,
            {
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
            },
        )
        self.assertEqual(len(ids), len(tasks))
        for task in tasks:
            self.assertTrue(task.title)
            self.assertTrue(task.prompt)
            self.assertTrue(task.checks)
            if not task.command:
                self.assertTrue(task.script)

    def test_live_mode_requires_model_settings(self):
        runner = EvaluationRunner("live")
        page = type("FakePage", (), {"_settings": {}})()
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaisesRegex(ValueError, "live 模式"):
                runner._apply_settings(page, Path(temp))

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
        report = json.loads(summary_to_json(summary))
        self.assertEqual(report["schema"], "anxiaohu-eval/1")
        self.assertEqual(report["total"], summary.total)
        self.assertEqual(report["passed"], summary.passed)
        self.assertEqual(
            len(report["results"]), summary.total)
        self.assertTrue(all(
            item["checks"] for item in report["results"]))


if __name__ == "__main__":
    unittest.main()

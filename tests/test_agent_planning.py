# -*- coding: utf-8 -*-
"""显式任务计划、计划状态和宿主证据核验测试。"""

import json
import unittest
from types import SimpleNamespace

from anhutoolbox.anxiaohu.actions import (
    ActionValidationError, parse_tool_calls,
)
from anhutoolbox.anxiaohu.agent_models import (
    AgentPlanItemStatus, AgentStepStatus, AgentVerificationStatus,
)
from anhutoolbox.anxiaohu.agent_planning import (
    AgentPlanError, CompletionReportError, build_evidence_checks,
    completion_report_validation_error, finish_plan_item,
    normalize_completion_report, normalize_task_plan, plan_from_dict,
    plan_to_dict, start_plan_item, verification_from_dict,
    verification_to_dict, verify_plan,
)


def plan_arguments():
    return {
        "objective": "读取文件并核对内容",
        "acceptance_criteria": ["取得文件正文", "报告核对结论"],
        "items": [
            {
                "id": "read",
                "title": "读取文件",
                "tool": "workspace_read",
                "acceptance": "宿主返回文件正文",
            },
            {
                "id": "report",
                "title": "整理结论",
                "tool": "workspace_search",
                "acceptance": "回复引用文件证据",
            },
        ],
    }


def completion_report(plan, evidence_ids, *, failed=()):
    failed = set(failed)
    return {
        "criteria": [
            {
                "criterion": criterion,
                "status": "failed" if criterion in failed else "passed",
                "evidence_step_ids": (
                    [] if criterion in failed else list(evidence_ids)
                ),
                "summary": (
                    "尚未完成"
                    if criterion in failed
                    else "已由宿主步骤验证"
                ),
            }
            for criterion in plan.acceptance_criteria
        ],
        "limitations": "",
    }


def completion_step(report, step_id="step-report", status=None):
    return SimpleNamespace(
        id=step_id,
        name="submit_completion_report",
        status=status or AgentStepStatus.SUCCEEDED,
        arguments=report,
        observation={
            "completion_report": report,
            "completion_report_status": (
                "failed"
                if any(
                    item["status"] == "failed"
                    for item in report["criteria"]
                )
                else "passed"
            ),
        },
        updated_at=50,
    )


class TaskPlanTests(unittest.TestCase):

    def test_normalization_serialization_and_revision(self):
        plan = normalize_task_plan(plan_arguments(), now=10)
        restored = plan_from_dict(plan_to_dict(plan))

        self.assertEqual(plan.revision, 1)
        self.assertEqual(restored.objective, plan.objective)
        self.assertEqual(restored.items[0].status,
                         AgentPlanItemStatus.PENDING.value)

        revised = normalize_task_plan(
            plan_arguments(), previous=plan, now=20)
        self.assertEqual(revised.revision, 2)
        self.assertEqual(revised.items[0].status,
                         AgentPlanItemStatus.PENDING.value)

    def test_plan_item_status_survives_same_tool_revision(self):
        plan = normalize_task_plan(plan_arguments())
        plan, item_id = start_plan_item(plan, "workspace_read")
        self.assertEqual(item_id, "read")
        self.assertEqual(plan.items[0].status,
                         AgentPlanItemStatus.RUNNING.value)

        revised = normalize_task_plan(
            plan_arguments(), previous=plan)
        self.assertEqual(revised.items[0].status,
                         AgentPlanItemStatus.RUNNING.value)
        revised = finish_plan_item(
            revised, "read", AgentPlanItemStatus.SUCCEEDED,
            "已读取")
        self.assertEqual(revised.items[0].detail, "已读取")

    def test_changed_item_meaning_resets_host_status(self):
        plan = normalize_task_plan(plan_arguments())
        plan, _item_id = start_plan_item(plan, "workspace_read")
        changed = plan_arguments()
        changed["items"][0]["title"] = "执行另一个读取任务"

        revised = normalize_task_plan(changed, previous=plan)

        self.assertEqual(revised.items[0].status,
                         AgentPlanItemStatus.PENDING.value)
        self.assertEqual(revised.items[0].detail, "")

    def test_verification_uses_host_step_evidence(self):
        plan = normalize_task_plan(plan_arguments())
        plan = finish_plan_item(
            plan, "read", AgentPlanItemStatus.SUCCEEDED, "已读取")
        plan = finish_plan_item(
            plan, "report", AgentPlanItemStatus.SKIPPED,
            "结论由回复完成")
        success_steps = [
            SimpleNamespace(
                id="step-read",
                name="workspace_read",
                status=AgentStepStatus.SUCCEEDED,
                arguments={},
                observation={},
                updated_at=20,
            ),
        ]
        report = completion_report(plan, ["step-read"])
        success_steps.append(completion_step(report))

        verified = verify_plan(plan, success_steps, now=30)
        self.assertEqual(verified.status,
                         AgentVerificationStatus.HOST_VERIFIED.value)
        self.assertIn("逐条验收报告", verified.summary)

        failed_steps = [
            SimpleNamespace(status=AgentStepStatus.FAILED),
        ]
        failed = verify_plan(plan, failed_steps)
        self.assertEqual(failed.status,
                         AgentVerificationStatus.FAILED.value)

        pending_plan = normalize_task_plan(plan_arguments())
        planned = verify_plan(
            pending_plan, [], now=40, planning_mode=True)
        self.assertEqual(
            planned.status,
            AgentVerificationStatus.PLAN_READY.value,
        )
        self.assertIn("待确认方案", planned.summary)

    def test_parser_normalizes_internal_plan_action(self):
        raw = [{
            "id": "call-plan",
            "type": "function",
            "function": {
                "name": "update_task_plan",
                "arguments": json.dumps(
                    plan_arguments(), ensure_ascii=False),
            },
        }]

        action = parse_tool_calls(raw)[0]

        self.assertEqual(action.name, "update_task_plan")
        self.assertEqual(
            action.arguments["objective"],
            "读取文件并核对内容",
        )
        self.assertNotIn(
            "status", action.arguments["items"][0])

    def test_parser_rejects_unknown_plan_tool(self):
        data = plan_arguments()
        data["items"][0]["tool"] = "unknown_tool"
        raw = [{
            "id": "call-plan",
            "type": "function",
            "function": {
                "name": "update_task_plan",
                "arguments": json.dumps(
                    data, ensure_ascii=False),
            },
        }]

        with self.assertRaises(ActionValidationError):
            parse_tool_calls(raw)

    def test_plan_validation_rejects_duplicate_ids(self):
        data = plan_arguments()
        data["items"][1]["id"] = data["items"][0]["id"]

        with self.assertRaisesRegex(AgentPlanError, "不能重复"):
            normalize_task_plan(data)

    def test_plan_validation_rejects_duplicate_acceptance_criteria(self):
        data = plan_arguments()
        data["acceptance_criteria"] = ["测试通过", " 测试通过 "]

        with self.assertRaisesRegex(AgentPlanError, "验收标准不能重复"):
            normalize_task_plan(data)

    def test_structured_evidence_requires_passing_acceptance_commands(self):
        data = plan_arguments()
        data["acceptance_criteria"] = ["自动化测试通过", "报告核对结论"]
        plan = normalize_task_plan(data)
        plan = finish_plan_item(
            plan, "read", AgentPlanItemStatus.SUCCEEDED, "已读取")
        plan = finish_plan_item(
            plan, "report", AgentPlanItemStatus.SUCCEEDED, "已报告")
        file_step = SimpleNamespace(
            id="step-write",
            name="workspace_write",
            status=AgentStepStatus.SUCCEEDED,
            arguments={},
            observation={
                "_anhu_file_change": {
                    "display_path": "demo.py",
                    "added": 4,
                    "removed": 1,
                },
            },
            updated_at=10,
        )

        missing = verify_plan(plan, [file_step], now=20)
        self.assertEqual(
            missing.status,
            AgentVerificationStatus.INCOMPLETE.value)
        self.assertIn("自动化测试结果", missing.summary)
        self.assertEqual(
            missing.checks[0].kind, "file_change")

        test_step = SimpleNamespace(
            id="step-test",
            name="shell_run",
            status=AgentStepStatus.SUCCEEDED,
            arguments={"command": "python -m unittest discover -s tests"},
            observation={"exit_code": 0, "output": "OK"},
            updated_at=30,
        )
        report = completion_report(
            plan, ["step-write", "step-test"])
        report_step = completion_step(report)
        verified = verify_plan(
            plan, [file_step, test_step, report_step], now=40)
        self.assertEqual(
            verified.status,
            AgentVerificationStatus.HOST_VERIFIED.value)
        self.assertIn("test", {check.kind for check in verified.checks})

        restored = verification_from_dict(
            verification_to_dict(verified))
        self.assertEqual(restored.status, verified.status)
        self.assertEqual(
            [check.kind for check in restored.checks],
            [check.kind for check in verified.checks],
        )
        self.assertEqual(
            next(
                check.details["exit_code"]
                for check in restored.checks
                if check.kind == "test"
            ),
            0,
        )
        restored_report = next(
            check.details
            for check in restored.checks
            if check.kind == "completion_report"
        )
        self.assertEqual(
            restored_report["criteria"][0]["evidence_step_ids"],
            ["step-write", "step-test"],
        )

    def test_code_changes_without_a_quality_check_are_incomplete(self):
        file_step = SimpleNamespace(
            id="step-write",
            name="workspace_patch",
            status=AgentStepStatus.SUCCEEDED,
            arguments={},
            observation={
                "_anhu_file_change": {
                    "display_path": "src/app.py",
                    "added": 2,
                    "removed": 0,
                },
            },
            updated_at=10,
        )

        verification = verify_plan(None, [file_step], now=20)

        self.assertEqual(
            verification.status,
            AgentVerificationStatus.INCOMPLETE.value)
        self.assertIn("缺少自动化测试", verification.summary)

    def test_quality_evidence_must_follow_the_latest_code_change(self):
        file_step = SimpleNamespace(
            id="step-write",
            name="workspace_patch",
            status=AgentStepStatus.SUCCEEDED,
            arguments={},
            observation={
                "_anhu_file_change": {
                    "display_path": "src/app.py",
                    "added": 2,
                    "removed": 0,
                },
            },
            updated_at=20,
        )
        old_test_step = SimpleNamespace(
            id="step-old-test",
            name="shell_run",
            status=AgentStepStatus.SUCCEEDED,
            arguments={"command": "python -m unittest"},
            observation={"exit_code": 0, "output": "OK"},
            updated_at=10,
        )

        stale = verify_plan(
            None, [old_test_step, file_step], now=30)
        self.assertEqual(
            stale.status, AgentVerificationStatus.INCOMPLETE.value)
        self.assertIn("最近一次代码修改之后", stale.summary)

        current_test_step = SimpleNamespace(
            id="step-current-test",
            name="shell_run",
            status=AgentStepStatus.SUCCEEDED,
            arguments={"command": "python -m unittest"},
            observation={"exit_code": 0, "output": "OK"},
            updated_at=40,
        )
        fresh = verify_plan(
            None, [old_test_step, file_step, current_test_step],
            now=50,
        )
        self.assertEqual(
            fresh.status,
            AgentVerificationStatus.HOST_VERIFIED.value,
        )

    def test_a_later_successful_retry_resolves_an_earlier_failure(self):
        failed_read = SimpleNamespace(
            id="step-test-failed",
            name="shell_run",
            status=AgentStepStatus.FAILED,
            arguments={"command": "python -m unittest"},
            observation={"error": "temporary"},
            updated_at=10,
        )
        successful_retry = SimpleNamespace(
            id="step-test-retry",
            name="shell_run",
            status=AgentStepStatus.SUCCEEDED,
            arguments={"command": "python -m unittest"},
            observation={"exit_code": 0, "output": "OK"},
            updated_at=20,
        )
        unrelated_success = SimpleNamespace(
            id="step-other-test",
            name="shell_run",
            status=AgentStepStatus.SUCCEEDED,
            arguments={"command": "python -m unittest other_tests"},
            observation={"exit_code": 0, "output": "OK"},
            updated_at=30,
        )

        recovered = verify_plan(
            None, [failed_read, successful_retry], now=30)
        self.assertEqual(
            recovered.status,
            AgentVerificationStatus.HOST_VERIFIED.value,
        )

        unresolved = verify_plan(
            None, [failed_read, unrelated_success], now=30)
        self.assertEqual(
            unresolved.status,
            AgentVerificationStatus.FAILED.value,
        )

    def test_completion_report_requires_exact_coverage_and_real_steps(self):
        plan = normalize_task_plan(plan_arguments())
        step = SimpleNamespace(
            id="step-read",
            name="workspace_read",
            status=AgentStepStatus.SUCCEEDED,
            arguments={},
            observation={},
            updated_at=10,
        )
        report = completion_report(plan, ["step-read"])

        missing_criterion = dict(report)
        missing_criterion["criteria"] = report["criteria"][:1]
        self.assertIn(
            "未准确覆盖全部验收标准",
            completion_report_validation_error(
                plan, missing_criterion, [step]),
        )

        forged = completion_report(plan, ["step-does-not-exist"])
        self.assertIn(
            "不存在的步骤",
            completion_report_validation_error(plan, forged, [step]),
        )

        plan_step = SimpleNamespace(
            id="step-plan",
            name="update_task_plan",
            status=AgentStepStatus.SUCCEEDED,
            arguments={},
            observation={},
            updated_at=20,
        )
        meta_evidence = completion_report(plan, ["step-plan"])
        self.assertIn(
            "不能引用计划或提问等元工具步骤",
            completion_report_validation_error(
                plan, meta_evidence, [step, plan_step]),
        )

        duplicate = {
            "criteria": [
                dict(report["criteria"][0]),
                dict(report["criteria"][0]),
            ],
        }
        with self.assertRaisesRegex(
                CompletionReportError, "不能重复"):
            normalize_completion_report(duplicate)

    def test_acceptance_report_must_cite_matching_quality_evidence(self):
        data = plan_arguments()
        data["acceptance_criteria"] = ["自动化测试通过"]
        plan = normalize_task_plan(data)
        read_step = SimpleNamespace(
            id="step-read",
            name="workspace_read",
            status=AgentStepStatus.SUCCEEDED,
            arguments={},
            observation={"content": "source"},
            updated_at=10,
        )
        test_step = SimpleNamespace(
            id="step-test",
            name="shell_run",
            status=AgentStepStatus.SUCCEEDED,
            arguments={"command": "python -m unittest"},
            observation={"exit_code": 0, "output": "OK"},
            updated_at=20,
        )
        report = completion_report(plan, ["step-read"])
        self.assertIn(
            "对应类型的成功步骤",
            completion_report_validation_error(
                plan, report, [read_step, test_step]),
        )

        report["criteria"][0]["evidence_step_ids"] = ["step-test"]
        self.assertEqual(
            completion_report_validation_error(
                plan, report, [read_step, test_step]),
            "",
        )

    def test_missing_or_failed_completion_report_blocks_verification(self):
        plan = normalize_task_plan(plan_arguments())
        plan = finish_plan_item(
            plan, "read", AgentPlanItemStatus.SUCCEEDED, "已读取")
        plan = finish_plan_item(
            plan, "report", AgentPlanItemStatus.SUCCEEDED, "已报告")
        read_step = SimpleNamespace(
            id="step-read",
            name="workspace_read",
            status=AgentStepStatus.SUCCEEDED,
            arguments={},
            observation={},
            updated_at=10,
        )

        missing = verify_plan(plan, [read_step], now=20)
        self.assertEqual(
            missing.status,
            AgentVerificationStatus.INCOMPLETE.value,
        )
        self.assertIn("缺少逐条验收报告", missing.summary)

        failed_report = completion_report(
            plan,
            ["step-read"],
            failed=(plan.acceptance_criteria[1],),
        )
        failed = verify_plan(
            plan,
            [read_step, completion_step(failed_report)],
            now=30,
        )
        self.assertEqual(
            failed.status,
            AgentVerificationStatus.FAILED.value,
        )
        self.assertIn("逐条验收报告未通过", failed.summary)

        valid_report = completion_report(plan, ["step-read"])
        verified = verify_plan(
            plan,
            [read_step, completion_step(valid_report)],
            now=40,
        )
        self.assertEqual(
            verified.status,
            AgentVerificationStatus.HOST_VERIFIED.value,
        )

    def test_no_plan_report_error_directs_direct_final_answer(self):
        error = completion_report_validation_error(
            None, {"criteria": []}, [])
        self.assertIn("没有可核对的显式计划", error)
        self.assertIn("不要为提交报告临时补建计划", error)

    def test_failed_meta_tool_attempt_is_resolved_by_later_valid_report(self):
        plan = normalize_task_plan(plan_arguments())
        plan = finish_plan_item(
            plan, "read", AgentPlanItemStatus.SUCCEEDED, "已读取")
        plan = finish_plan_item(
            plan, "report", AgentPlanItemStatus.SUCCEEDED, "已报告")
        read_step = SimpleNamespace(
            id="step-read",
            name="workspace_read",
            status=AgentStepStatus.SUCCEEDED,
            arguments={},
            observation={},
            updated_at=10,
        )
        rejected_report = SimpleNamespace(
            id="step-report-rejected",
            name="submit_completion_report",
            status=AgentStepStatus.FAILED,
            arguments={"criteria": [{"criterion": "错误引用"}]},
            observation={"error": "验收证据不能引用计划步骤"},
            updated_at=20,
        )
        valid_report = completion_report(plan, ["step-read"])
        valid = verify_plan(
            plan,
            [read_step, rejected_report, completion_step(valid_report)],
            now=30,
        )
        self.assertEqual(
            valid.status, AgentVerificationStatus.HOST_VERIFIED.value)

        trailing_rejected = verify_plan(
            plan,
            [read_step, completion_step(valid_report), rejected_report],
            now=40,
        )
        self.assertEqual(
            trailing_rejected.status,
            AgentVerificationStatus.FAILED.value,
        )

        failed_acceptance = completion_report(
            plan, ["step-read"], failed=(plan.acceptance_criteria[1],))
        unresolved = verify_plan(
            plan,
            [
                read_step,
                rejected_report,
                completion_step(failed_acceptance),
            ],
            now=50,
        )
        self.assertEqual(
            unresolved.status, AgentVerificationStatus.FAILED.value)
        self.assertIn("逐条验收报告未通过", unresolved.summary)

    def test_failed_plan_update_is_resolved_by_later_plan_revision(self):
        failed_plan = SimpleNamespace(
            id="step-plan-failed",
            name="update_task_plan",
            status=AgentStepStatus.FAILED,
            arguments={"items": []},
            observation={"error": "计划无效"},
            updated_at=10,
        )
        plan = normalize_task_plan(plan_arguments())
        plan = finish_plan_item(
            plan, "read", AgentPlanItemStatus.SUCCEEDED, "已读取")
        plan = finish_plan_item(
            plan, "report", AgentPlanItemStatus.SKIPPED, "结论由回复完成")
        read_step = SimpleNamespace(
            id="step-read",
            name="workspace_read",
            status=AgentStepStatus.SUCCEEDED,
            arguments={},
            observation={},
            updated_at=20,
        )
        report = completion_report(plan, ["step-read"])
        resolved = verify_plan(
            plan,
            [
                failed_plan,
                read_step,
                SimpleNamespace(
                    id="step-plan-ok",
                    name="update_task_plan",
                    status=AgentStepStatus.SUCCEEDED,
                    arguments={"objective": "修订后的计划"},
                    observation={},
                    updated_at=25,
                ),
                completion_step(report),
            ],
            now=30,
        )
        self.assertEqual(
            resolved.status, AgentVerificationStatus.HOST_VERIFIED.value)

        still_failed = verify_plan(
            plan,
            [failed_plan, read_step, completion_step(report)],
            now=40,
        )
        self.assertEqual(
            still_failed.status, AgentVerificationStatus.FAILED.value)

    def test_completion_report_parser_is_strict(self):
        plan = normalize_task_plan(plan_arguments())
        report = completion_report(plan, ["step-read"])
        raw = [{
            "id": "call-report",
            "type": "function",
            "function": {
                "name": "submit_completion_report",
                "arguments": json.dumps(
                    report, ensure_ascii=False),
            },
        }]
        action = parse_tool_calls(raw)[0]
        self.assertEqual(
            action.arguments["criteria"][0]["criterion"],
            plan.acceptance_criteria[0],
        )

        unknown = dict(report)
        unknown["claimed_success"] = True
        with self.assertRaisesRegex(
                ActionValidationError, "未知参数"):
            parse_tool_calls([{
                "type": "function",
                "function": {
                    "name": "submit_completion_report",
                    "arguments": json.dumps(
                        unknown, ensure_ascii=False),
                },
            }])

        no_evidence = completion_report(plan, [])
        with self.assertRaisesRegex(
                ActionValidationError, "至少一个成功步骤"):
            parse_tool_calls([{
                "type": "function",
                "function": {
                    "name": "submit_completion_report",
                    "arguments": json.dumps(
                        no_evidence, ensure_ascii=False),
                },
            }])

    def test_failed_command_blocks_completion_without_an_explicit_plan(self):
        step = SimpleNamespace(
            id="step-test",
            name="shell_run",
            status=AgentStepStatus.SUCCEEDED,
            arguments={"command": "ruff check ."},
            observation={"exit_code": 1, "output": "F401"},
            updated_at=10,
        )

        checks = build_evidence_checks([step], now=20)
        self.assertEqual(checks[0].kind, "lint")
        self.assertEqual(checks[0].status, "failed")

        verification = verify_plan(None, [step], now=30)
        self.assertEqual(
            verification.status,
            AgentVerificationStatus.FAILED.value)
        self.assertIn("失败步骤", verification.summary)

    def test_fixed_project_checks_provide_acceptance_evidence(self):
        plan = normalize_task_plan({
            "objective": "完成代码修改并验证",
            "acceptance_criteria": [
                "自动化测试通过",
                "Ruff 静态检查通过",
            ],
            "items": [
                {
                    "id": "read",
                    "title": "读取项目",
                    "tool": "workspace_read",
                    "acceptance": "读取配置文件",
                },
                {
                    "id": "test",
                    "title": "运行测试",
                    "tool": "workspace_check",
                    "acceptance": "测试通过",
                },
            ],
        })
        plan = finish_plan_item(
            plan, "read", AgentPlanItemStatus.SUCCEEDED, "已读取")
        plan = finish_plan_item(
            plan, "test", AgentPlanItemStatus.SUCCEEDED, "测试通过")
        test_step = SimpleNamespace(
            id="step-test",
            name="workspace_check",
            status=AgentStepStatus.SUCCEEDED,
            arguments={"kind": "tests", "timeout": 300},
            observation={
                "check_kind": "tests",
                "command": "Python unittest",
                "exit_code": 0,
            },
            updated_at=10,
        )
        lint_step = SimpleNamespace(
            id="step-lint",
            name="workspace_check",
            status=AgentStepStatus.SUCCEEDED,
            arguments={"kind": "lint", "timeout": 300},
            observation={
                "check_kind": "lint",
                "command": "Python Ruff",
                "exit_code": 0,
            },
            updated_at=20,
        )

        checks = build_evidence_checks(
            [test_step, lint_step], now=30)

        self.assertEqual(
            [check.kind for check in checks], ["test", "lint"])
        self.assertEqual(
            [check.status for check in checks],
            ["passed", "passed"],
        )
        report = completion_report(
            plan, ["step-test", "step-lint"])
        report_step = completion_step(report)
        verification = verify_plan(
            plan, [test_step, lint_step, report_step], now=40)
        self.assertEqual(
            verification.status,
            AgentVerificationStatus.HOST_VERIFIED.value,
        )

    def test_git_status_becomes_structured_host_evidence(self):
        step = SimpleNamespace(
            id="step-git",
            name="workspace_git",
            status=AgentStepStatus.SUCCEEDED,
            arguments={"action": "status", "max_lines": 200},
            observation={
                "git_action": "status",
                "exit_code": 0,
                "output": "",
            },
            updated_at=12,
        )

        checks = build_evidence_checks([step], now=20)

        self.assertEqual(len(checks), 1)
        self.assertEqual(checks[0].kind, "git")
        self.assertEqual(checks[0].status, "passed")
        self.assertTrue(checks[0].details["clean"])
        self.assertEqual(checks[0].step_id, "step-git")


if __name__ == "__main__":
    unittest.main()

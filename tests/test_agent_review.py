# -*- coding: utf-8 -*-
"""独立语义复核协议测试。"""

import json
import unittest
from types import SimpleNamespace

from anhutoolbox.anxiaohu.agent_models import (
    AgentEvidenceCheck,
    AgentPlan,
    AgentPlanItem,
    AgentVerification,
    AgentVerificationStatus,
)
from anhutoolbox.anxiaohu.agent_review import (
    _MAX_REVIEW_INPUT_BYTES,
    SEMANTIC_REVIEW_KIND,
    SEMANTIC_REVIEW_SOURCE,
    apply_semantic_review,
    build_review_input,
    criteria_for_run,
    make_unavailable_review,
    normalize_semantic_review,
)


def make_plan():
    return AgentPlan(
        objective="修改文件并验证",
        acceptance_criteria=("测试通过", "最终答复说明变更"),
        items=(
            AgentPlanItem(
                id="edit",
                title="修改文件",
                tool="workspace_patch",
                acceptance="补丁成功应用",
                status="succeeded",
            ),
        ),
        revision=1,
        updated_at=100.0,
    )


def make_host_verification():
    return AgentVerification(
        status=AgentVerificationStatus.HOST_VERIFIED.value,
        summary="宿主证据完整",
        evidence=("测试命令退出码为 0",),
        created_at=101.0,
        checks=(
            AgentEvidenceCheck(
                kind="test",
                status="passed",
                summary="12 tests passed",
                source="workspace_check",
                step_id="step-test",
                observed_at=101.0,
            ),
        ),
    )


def review_value(*, verdict="passed", statuses=None, evidence=None):
    statuses = statuses or ["passed", "passed"]
    evidence = evidence or [
        ["[step-1] 记录了退出码 0"],
        ["[check-1] 宿主检查确认测试通过"],
    ]
    return {
        "verdict": verdict,
        "summary": "所有验收标准均有可核对证据。",
        "criteria": [
            {
                "criterion_id": "acceptance-{}".format(index),
                "status": status,
                "finding": "依据宿主步骤和最终答复完成检查。",
                "evidence": evidence[index - 1],
            }
            for index, status in enumerate(statuses, start=1)
        ],
        "issues": [],
        "limitations": "",
    }


def review_refs():
    return (
        {"ref": "step-1", "kind": "tool_step"},
        {"ref": "final-response", "kind": "final_response"},
        {"ref": "host-verification", "kind": "host_verification"},
        {"ref": "check-1", "kind": "host_check"},
    )


class AgentReviewTests(unittest.TestCase):
    def test_criteria_are_host_controlled_and_planless_tasks_are_reviewable(self):
        plan = make_plan()
        criteria = criteria_for_run(plan)
        self.assertEqual(
            [item.id for item in criteria],
            ["acceptance-1", "acceptance-2"],
        )
        self.assertEqual(
            [item.title for item in criteria],
            list(plan.acceptance_criteria),
        )
        self.assertEqual(criteria_for_run(None)[0].id, "task")

    def test_review_input_redacts_secrets_images_and_keeps_real_steps(self):
        step = SimpleNamespace(
            id="step-1",
            tool_name="workspace_write",
            status="succeeded",
            arguments={"path": "notes.txt"},
            observation={
                "message": "写入成功",
                "api_key": "do-not-leak",
                "image_url": "data:image/png;base64,QUJD",
            },
            error="",
            created_at=10.0,
            finished_at=11.0,
        )
        artifact = SimpleNamespace(
            id="artifact-1",
            kind="edited_file",
            name="notes.txt",
            path="F:/workspace/notes.txt",
            mime="text/plain",
            size=12,
            metadata={"password": "also-secret"},
            created_at=12.0,
        )

        payload, criteria = build_review_input(
            run_id="run-1",
            user_request="更新 notes.txt",
            final_response="已更新并验证。",
            verification=make_host_verification(),
            plan=make_plan(),
            steps=[step],
            artifacts=[artifact],
            session_mode="agent",
            permission_scope="workspace",
        )

        encoded = json.dumps(payload, ensure_ascii=False)
        self.assertNotIn("do-not-leak", encoded)
        self.assertNotIn("also-secret", encoded)
        self.assertNotIn("QUJD", encoded)
        self.assertEqual(payload["steps"][0]["step_id"], "step-1")
        catalog_refs = {
            item["ref"] for item in payload["evidence_catalog"]
        }
        self.assertIn("step-1", catalog_refs)
        self.assertIn("check-1", catalog_refs)
        self.assertIn("artifact-1", catalog_refs)
        self.assertEqual(
            [item.id for item in criteria],
            ["acceptance-1", "acceptance-2"],
        )

    def test_oversized_unicode_review_snapshot_is_utf8_bounded(self):
        steps = [
            SimpleNamespace(
                id="step-{}".format(index),
                name="workspace_read",
                status="succeeded",
                arguments={"path": "large.txt"},
                observation={"message": "汉" * 20_000},
                message="",
                created_at=float(index),
                finished_at=float(index) + 1,
            )
            for index in range(12)
        ]
        payload, criteria = build_review_input(
            run_id="run-large",
            user_request="汉" * 40_000,
            final_response="字" * 60_000,
            verification=make_host_verification(),
            plan=make_plan(),
            steps=steps,
            session_mode="agent",
            permission_scope="workspace",
        )

        encoded = json.dumps(
            payload, ensure_ascii=False).encode("utf-8")
        self.assertLessEqual(
            len(encoded), _MAX_REVIEW_INPUT_BYTES)
        self.assertIn("truncated_snapshot", payload)
        self.assertEqual(
            [item.id for item in criteria],
            ["acceptance-1", "acceptance-2"],
        )

    def test_strict_review_parsing_and_evidence_rules(self):
        criteria = criteria_for_run(make_plan())
        review = normalize_semantic_review(
            json.dumps(review_value(), ensure_ascii=False),
            criteria,
            allowed_evidence_refs=review_refs(),
            now=200.0,
        )
        self.assertEqual(review.verdict, "passed")
        self.assertEqual(review.reviewed_at, 200.0)
        self.assertEqual(
            [item.criterion_id for item in review.criteria],
            ["acceptance-1", "acceptance-2"],
        )

        unknown_criterion = review_value()
        unknown_criterion["criteria"][0]["criterion_id"] = "invented"
        with self.assertRaisesRegex(ValueError, "未知验收标准"):
            normalize_semantic_review(
                json.dumps(unknown_criterion, ensure_ascii=False),
                criteria,
                allowed_evidence_refs=review_refs(),
            )

        no_evidence = review_value(
            evidence=[["[step-1] 记录了退出码 0"], []])
        with self.assertRaisesRegex(ValueError, "没有任何证据"):
            normalize_semantic_review(
                json.dumps(no_evidence, ensure_ascii=False),
                criteria,
                allowed_evidence_refs=review_refs(),
            )

        inconsistent = review_value(
            statuses=["failed", "passed"],
            evidence=[
                ["[step-1] 测试失败"],
                ["[check-1] 宿主检查确认测试通过"],
            ],
        )
        inconsistent["verdict"] = "passed"
        with self.assertRaisesRegex(ValueError, "verdict 与逐条"):
            normalize_semantic_review(
                json.dumps(inconsistent, ensure_ascii=False),
                criteria,
                allowed_evidence_refs=review_refs(),
            )

        unknown_field = review_value()
        unknown_field["hidden_reasoning"] = "不应被接受"
        with self.assertRaisesRegex(ValueError, "未知字段"):
            normalize_semantic_review(
                json.dumps(unknown_field, ensure_ascii=False),
                criteria,
                allowed_evidence_refs=review_refs(),
            )

        fabricated = review_value(
            evidence=[
                ["[step-99] 伪造的宿主步骤"],
                ["[final-response] 列出了修改点和测试结果"],
            ])
        with self.assertRaisesRegex(ValueError, "未知宿主证据"):
            normalize_semantic_review(
                json.dumps(fabricated, ensure_ascii=False),
                criteria,
                allowed_evidence_refs=review_refs(),
            )

        self_reported_only = review_value(
            evidence=[
                ["[step-1] 记录了退出码 0"],
                ["[final-response] 声称任务已经全部完成"],
            ])
        with self.assertRaisesRegex(ValueError, "没有引用真实工具步骤"):
            normalize_semantic_review(
                json.dumps(self_reported_only, ensure_ascii=False),
                criteria,
                allowed_evidence_refs=review_refs(),
            )

    def test_failed_criteria_may_omit_evidence_but_passed_may_not(self):
        criteria = criteria_for_run(make_plan())
        failed_value = review_value(
            verdict="failed",
            statuses=["failed", "passed"],
            evidence=[
                ["[step-1] 测试日志显示 1 个失败"],
                ["[check-1] 宿主检查确认测试通过"],
            ],
        )
        failed_value["issues"] = ["测试未通过"]
        del failed_value["criteria"][0]["evidence"]
        failed = normalize_semantic_review(
            json.dumps(failed_value, ensure_ascii=False),
            criteria,
            allowed_evidence_refs=review_refs(),
        )
        self.assertEqual(failed.verdict, "failed")
        self.assertEqual(failed.criteria[0].status, "failed")
        self.assertEqual(failed.criteria[0].evidence, ())

        missing_passed_evidence = review_value()
        del missing_passed_evidence["criteria"][0]["evidence"]
        with self.assertRaisesRegex(ValueError, "没有任何证据"):
            normalize_semantic_review(
                json.dumps(missing_passed_evidence, ensure_ascii=False),
                criteria,
                allowed_evidence_refs=review_refs(),
            )

    def test_criterion_aliases_and_extra_fields_are_tolerated(self):
        criteria = criteria_for_run(make_plan())
        aliased = review_value()
        first = aliased["criteria"][0]
        first["id"] = first.pop("criterion_id")
        first["title"] = "模型额外回显的标题"
        first["reason"] = "理由：" + first.pop("finding")
        review = normalize_semantic_review(
            json.dumps(aliased, ensure_ascii=False),
            criteria,
            allowed_evidence_refs=review_refs(),
        )
        self.assertEqual(review.verdict, "passed")
        self.assertEqual(review.criteria[0].criterion_id, "acceptance-1")
        self.assertIn("理由：", review.criteria[0].finding)

        missing_id = review_value()
        del missing_id["criteria"][0]["criterion_id"]
        with self.assertRaisesRegex(ValueError, "缺少字段.*criterion_id"):
            normalize_semantic_review(
                json.dumps(missing_id, ensure_ascii=False),
                criteria,
                allowed_evidence_refs=review_refs(),
            )

        null_passed_evidence = review_value()
        null_passed_evidence["criteria"][0]["evidence"] = None
        with self.assertRaisesRegex(ValueError, "没有任何证据"):
            normalize_semantic_review(
                json.dumps(null_passed_evidence, ensure_ascii=False),
                criteria,
                allowed_evidence_refs=review_refs(),
            )

        invalid_evidence = review_value()
        invalid_evidence["criteria"][0]["evidence"] = "不是数组"
        with self.assertRaisesRegex(ValueError, "evidence 必须是数组"):
            normalize_semantic_review(
                json.dumps(invalid_evidence, ensure_ascii=False),
                criteria,
                allowed_evidence_refs=review_refs(),
            )

    def test_passed_review_preserves_host_evidence_and_sets_semantic_status(self):
        criteria = criteria_for_run(make_plan())
        host = make_host_verification()
        review = normalize_semantic_review(
            json.dumps(review_value(), ensure_ascii=False),
            criteria,
            allowed_evidence_refs=review_refs(),
            now=300.0,
        )

        verification = apply_semantic_review(host, review)

        self.assertEqual(
            verification.status,
            AgentVerificationStatus.SEMANTIC_VERIFIED.value,
        )
        self.assertIn("测试命令退出码为 0", verification.evidence)
        self.assertEqual(verification.checks[0].kind, "test")
        semantic = verification.checks[-1]
        self.assertEqual(semantic.kind, SEMANTIC_REVIEW_KIND)
        self.assertEqual(semantic.source, SEMANTIC_REVIEW_SOURCE)
        self.assertEqual(semantic.status, "passed")
        self.assertEqual(semantic.observed_at, 300.0)
        self.assertEqual(
            semantic.details["criteria"][0]["criterion_id"],
            "acceptance-1",
        )

    def test_failed_or_unavailable_review_fails_closed(self):
        criteria = criteria_for_run(make_plan())
        failed_value = review_value(
            verdict="failed",
            statuses=["failed", "passed"],
            evidence=[
                ["[step-1] 测试日志显示 1 个失败"],
                ["[check-1] 宿主检查确认测试通过"],
            ],
        )
        failed_value["issues"] = ["测试未通过"]
        failed = normalize_semantic_review(
            json.dumps(failed_value, ensure_ascii=False),
            criteria,
            allowed_evidence_refs=review_refs(),
        )
        failed_verification = apply_semantic_review(
            make_host_verification(), failed)
        self.assertEqual(
            failed_verification.status,
            AgentVerificationStatus.FAILED.value,
        )

        unavailable = make_unavailable_review(
            criteria,
            "复核服务没有返回有效结论。",
            now=400.0,
        )
        unavailable_verification = apply_semantic_review(
            make_host_verification(), unavailable)
        self.assertEqual(
            unavailable_verification.status,
            AgentVerificationStatus.INCOMPLETE.value,
        )
        self.assertEqual(
            unavailable_verification.checks[-1].status,
            "unverified",
        )


if __name__ == "__main__":
    unittest.main()

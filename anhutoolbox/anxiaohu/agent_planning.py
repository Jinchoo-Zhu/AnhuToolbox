# -*- coding: utf-8 -*-
"""安小护任务计划、步骤关联与宿主结果核验。"""

import json
import re
import time
from pathlib import Path

from .agent_models import (
    AgentEvidenceCheck,
    AgentPlan,
    AgentPlanItem,
    AgentPlanItemStatus,
    AgentStepStatus,
    AgentVerification,
    AgentVerificationStatus,
)
from .tool_registry import TOOL_REGISTRY


MAX_PLAN_ITEMS = 12
MAX_ACCEPTANCE_CRITERIA = 8
_PLAN_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_TEST_COMMAND_RE = re.compile(
    r"(?:"
    r"unittest|"
    r"pytest|"
    r"(?:npm|pnpm|yarn|bun)\s+(?:run\s+)?test|"
    r"cargo\s+test|dotnet\s+test|go\s+test|ctest"
    r")",
    re.IGNORECASE,
)
_LINT_COMMAND_RE = re.compile(
    r"(?:"
    r"ruff(?:\s+check)?|eslint|flake8|pylint|mypy|clippy"
    r")",
    re.IGNORECASE,
)
_BUILD_COMMAND_RE = re.compile(
    r"(?:^|[\s&|])(?:"
    r"pyinstaller|compileall|"
    r"(?:npm|pnpm|yarn|bun)\s+(?:run\s+)?build|"
    r"cargo\s+build|dotnet\s+build|msbuild|tsc(?:\s|$)"
    r")",
    re.IGNORECASE,
)
_GIT_COMMAND_RE = re.compile(
    r"(?:^|[\s&|])git(?:\.exe)?\s+", re.IGNORECASE)
_CRITERION_REQUIREMENTS = (
    (
        "test",
        re.compile(
            r"测试|单测|回归|pytest|unittest|(?:^|[^A-Za-z])test(?:[^A-Za-z]|$)",
            re.IGNORECASE,
        ),
        "自动化测试结果",
    ),
    (
        "lint",
        re.compile(
            r"lint|ruff|静态检查|代码检查", re.IGNORECASE),
        "静态检查结果",
    ),
    (
        "build",
        re.compile(
            r"编译(?:通过|成功|无错误)|构建(?:通过|成功)|打包成功|"
            r"\bbuild\b",
            re.IGNORECASE,
        ),
        "构建或编译结果",
    ),
)
_CODE_FILE_SUFFIXES = frozenset({
    ".c", ".cc", ".cpp", ".cs", ".css", ".go", ".h", ".hpp",
    ".html", ".java", ".js", ".jsx", ".kt", ".php", ".py", ".pyw",
    ".rb", ".rs", ".svelte", ".swift", ".ts", ".tsx", ".vue",
})
_QUALITY_EVIDENCE_KINDS = frozenset({"test", "lint", "build"})
EVIDENCE_STATUS_PASSED = "passed"
EVIDENCE_STATUS_FAILED = "failed"
EVIDENCE_STATUS_UNVERIFIED = "unverified"


class AgentPlanError(ValueError):
    pass


class CompletionReportError(ValueError):
    pass


def _required_text(value, label, limit):
    text = str(value or "").strip()
    if not text:
        raise AgentPlanError("{}不能为空。".format(label))
    if len(text) > limit:
        raise AgentPlanError(
            "{}不能超过 {} 个字符。".format(label, limit))
    return text


def _optional_text(value, label, limit):
    text = str(value or "").strip()
    if len(text) > limit:
        raise AgentPlanError(
            "{}不能超过 {} 个字符。".format(label, limit))
    return text


def _string_list(value, label, limit, item_limit):
    if not isinstance(value, (list, tuple)):
        raise AgentPlanError("{}必须是数组。".format(label))
    if not 1 <= len(value) <= limit:
        raise AgentPlanError(
            "{}必须包含 1 到 {} 项。".format(label, limit))
    return tuple(
        _required_text(item, "{}第 {} 项".format(label, index), item_limit)
        for index, item in enumerate(value, start=1)
    )


def plan_tool_names():
    """Plan items must map to a real host tool, not a reasoning claim."""

    return frozenset(
        set(TOOL_REGISTRY.names()) - {
            "ask_user_question",
            "forget_user_memory",
            "propose_user_memory",
            "remember_user_memory",
            "submit_completion_report",
            "update_task_plan",
        })


def _normalized_criterion(value):
    return re.sub(r"\s+", " ", str(value or "")).strip().casefold()


def normalize_completion_report(arguments):
    """严格校验模型提交的逐条验收报告结构。"""

    if not isinstance(arguments, dict):
        raise CompletionReportError("完成报告参数必须是对象。")
    unknown = set(arguments) - {"criteria", "limitations"}
    if unknown:
        raise CompletionReportError(
            "完成报告包含未知参数：{}".format(
                "、".join(sorted(unknown))))
    raw_criteria = arguments.get("criteria")
    if (
        not isinstance(raw_criteria, list)
        or not 1 <= len(raw_criteria) <= MAX_ACCEPTANCE_CRITERIA
    ):
        raise CompletionReportError(
            "完成报告必须包含 1 到 {} 条验收结果。".format(
                MAX_ACCEPTANCE_CRITERIA))
    criteria = []
    seen = set()
    for index, raw in enumerate(raw_criteria, start=1):
        if not isinstance(raw, dict):
            raise CompletionReportError(
                "第 {} 条验收结果格式无效。".format(index))
        unknown = set(raw) - {
            "criterion", "status", "evidence_step_ids", "summary",
        }
        if unknown:
            raise CompletionReportError(
                "第 {} 条验收结果包含未知字段：{}。".format(
                    index, "、".join(sorted(unknown))))
        criterion = _required_text(
            raw.get("criterion"),
            "第 {} 条验收标准".format(index),
            500,
        )
        criterion_key = _normalized_criterion(criterion)
        if criterion_key in seen:
            raise CompletionReportError(
                "完成报告不能重复报告同一条验收标准。")
        seen.add(criterion_key)
        status = str(raw.get("status") or "").strip().lower()
        if status not in {"passed", "failed"}:
            raise CompletionReportError(
                "第 {} 条验收结果的状态必须是 passed 或 failed。"
                .format(index))
        raw_step_ids = raw.get("evidence_step_ids")
        if not isinstance(raw_step_ids, list) or len(raw_step_ids) > 12:
            raise CompletionReportError(
                "第 {} 条验收结果的证据步骤必须是数组，且最多 12 项。"
                .format(index))
        evidence_step_ids = []
        for step_id in raw_step_ids:
            value = str(step_id or "").strip()
            if (
                not value
                or len(value) > 80
                or any(character.isspace() for character in value)
            ):
                raise CompletionReportError(
                    "第 {} 条验收结果包含无效的步骤 ID。".format(index))
            if value not in evidence_step_ids:
                evidence_step_ids.append(value)
        if status == "passed" and not evidence_step_ids:
            raise CompletionReportError(
                "第 {} 条验收结果标记为 passed 时必须引用至少一个"
                "成功步骤。".format(index))
        summary = _required_text(
            raw.get("summary"),
            "第 {} 条验收结论".format(index),
            1000,
        )
        criteria.append({
            "criterion": criterion,
            "status": status,
            "evidence_step_ids": evidence_step_ids,
            "summary": summary,
        })
    limitations = _optional_text(
        arguments.get("limitations"),
        "完成限制说明",
        2000,
    )
    return {
        "criteria": criteria,
        "limitations": limitations,
    }


def completion_report_validation_error(plan, report, execution_steps):
    """核对报告是否覆盖计划，并确认引用的是真实成功步骤。"""

    if plan is None:
        return (
            "当前任务没有可核对的显式计划，不能提交完成报告；"
            "请直接依据已有工具证据给出最终答复，"
            "不要为提交报告临时补建计划。"
        )
    expected = {
        _normalized_criterion(value): str(value)
        for value in plan.acceptance_criteria
    }
    try:
        normalized = normalize_completion_report(report)
    except CompletionReportError as exc:
        return str(exc)
    provided = {
        _normalized_criterion(item["criterion"]): item
        for item in normalized["criteria"]
    }
    if set(provided) != set(expected):
        missing = [
            value for key, value in expected.items()
            if key not in provided
        ]
        extra = [
            item["criterion"] for key, item in provided.items()
            if key not in expected
        ]
        details = []
        if missing:
            details.append("缺少：{}".format("、".join(missing)))
        if extra:
            details.append("不属于计划：{}".format("、".join(extra)))
        return "完成报告未准确覆盖全部验收标准；{}。".format(
            "；".join(details))
    steps_by_id = {
        str(getattr(step, "id", "") or ""): step
        for step in execution_steps or ()
        if getattr(step, "id", None)
    }
    evidence_kinds_by_step = {}
    for check in build_evidence_checks(execution_steps):
        if check.status != EVIDENCE_STATUS_PASSED:
            continue
        evidence_kinds_by_step.setdefault(
            check.step_id, set()).add(check.kind)
    for item in normalized["criteria"]:
        if item["status"] != "passed":
            continue
        for step_id in item["evidence_step_ids"]:
            step = steps_by_id.get(step_id)
            if step is None:
                return "验收证据引用了不存在的步骤：{}。".format(step_id)
            if (
                _record_status(getattr(step, "status", ""))
                != AgentStepStatus.SUCCEEDED.value
            ):
                return "验收证据引用的步骤尚未成功：{}。".format(step_id)
            if str(getattr(step, "name", "") or "") in {
                    "ask_user_question",
                    "forget_user_memory",
                    "remember_user_memory",
                    "submit_completion_report",
                    "update_task_plan",
            }:
                return (
                    "验收证据不能引用计划或提问等元工具步骤：{}。"
                    .format(step_id)
                )
        for kind, pattern, label in _CRITERION_REQUIREMENTS:
            if not pattern.search(item["criterion"]):
                continue
            if not any(
                kind in evidence_kinds_by_step.get(step_id, set())
                for step_id in item["evidence_step_ids"]
            ):
                return (
                    "验收标准“{}”要求{}，但通过项没有引用"
                    "对应类型的成功步骤。"
                ).format(item["criterion"], label)
    return ""


def completion_report_has_failures(report):
    try:
        normalized = normalize_completion_report(report)
    except CompletionReportError:
        return True
    return any(
        item["status"] != "passed"
        for item in normalized["criteria"]
    )


def normalize_task_plan(arguments, previous=None, now=None):
    """把模型提交的计划规范化为不可变快照。"""

    if not isinstance(arguments, dict):
        raise AgentPlanError("任务计划参数必须是对象。")
    unknown = set(arguments) - {
        "objective", "acceptance_criteria", "items",
    }
    if unknown:
        raise AgentPlanError(
            "任务计划包含未知参数：{}".format(
                "、".join(sorted(unknown))))
    objective = _required_text(
        arguments.get("objective"), "任务目标", 500)
    criteria = _string_list(
        arguments.get("acceptance_criteria"),
        "验收标准",
        MAX_ACCEPTANCE_CRITERIA,
        500,
    )
    normalized_criteria = [_normalized_criterion(value)
                           for value in criteria]
    if len(set(normalized_criteria)) != len(normalized_criteria):
        raise AgentPlanError("验收标准不能重复。")
    raw_items = arguments.get("items")
    if not isinstance(raw_items, list):
        raise AgentPlanError("计划步骤必须是数组。")
    if not 1 <= len(raw_items) <= MAX_PLAN_ITEMS:
        raise AgentPlanError(
            "计划步骤必须包含 1 到 {} 项。".format(MAX_PLAN_ITEMS))
    allowed_tools = plan_tool_names()
    previous_items = {
        item.id: item
        for item in (previous.items if previous is not None else ())
    }
    items = []
    seen = set()
    for index, raw in enumerate(raw_items, start=1):
        if not isinstance(raw, dict):
            raise AgentPlanError(
                "计划步骤第 {} 项格式无效。".format(index))
        unknown = set(raw) - {
            "id", "title", "tool", "acceptance",
        }
        if unknown:
            raise AgentPlanError(
                "计划步骤第 {} 项包含未知字段。".format(index))
        item_id = str(raw.get("id") or "").strip()
        if not _PLAN_ID_PATTERN.fullmatch(item_id):
            raise AgentPlanError(
                "计划步骤 ID 只能包含字母、数字、下划线或短横线。")
        if item_id in seen:
            raise AgentPlanError(
                "计划步骤 ID 不能重复：{}。".format(item_id))
        seen.add(item_id)
        title = _required_text(
            raw.get("title"),
            "计划步骤第 {} 项标题".format(index),
            200,
        )
        tool_name = str(raw.get("tool") or "").strip()
        if tool_name not in allowed_tools:
            raise AgentPlanError(
                "计划步骤第 {} 项使用了不可用工具：{}。".format(
                    index, tool_name or "未指定"))
        acceptance = _optional_text(
            raw.get("acceptance"),
            "计划步骤第 {} 项验收说明".format(index),
            300,
        )
        old = previous_items.get(item_id)
        if (
            old is not None
            and old.tool == tool_name
            and old.title == title
            and old.acceptance == acceptance
        ):
            status = old.status
            detail = old.detail
        else:
            status = AgentPlanItemStatus.PENDING.value
            detail = ""
        items.append(AgentPlanItem(
            id=item_id,
            title=title,
            tool=tool_name,
            acceptance=acceptance,
            status=status,
            detail=detail,
        ))
    revision = (
        max(1, int(previous.revision)) + 1
        if previous is not None else 1
    )
    return AgentPlan(
        objective=objective,
        acceptance_criteria=tuple(criteria),
        items=tuple(items),
        revision=revision,
        updated_at=time.time() if now is None else float(now),
    )


def plan_to_dict(plan):
    if plan is None:
        return None
    return {
        "objective": plan.objective,
        "acceptance_criteria": list(plan.acceptance_criteria),
        "items": [
            {
                "id": item.id,
                "title": item.title,
                "tool": item.tool,
                "acceptance": item.acceptance,
                "status": item.status,
                "detail": item.detail,
            }
            for item in plan.items
        ],
        "revision": int(plan.revision),
        "updated_at": float(plan.updated_at),
    }


def plan_arguments(plan):
    """返回可直接作为工具参数再次校验的计划参数。"""

    if plan is None:
        return {}
    return {
        "objective": plan.objective,
        "acceptance_criteria": list(plan.acceptance_criteria),
        "items": [
            {
                "id": item.id,
                "title": item.title,
                "tool": item.tool,
                **(
                    {"acceptance": item.acceptance}
                    if item.acceptance else {}
                ),
            }
            for item in plan.items
        ],
    }


def plan_from_dict(payload):
    if not isinstance(payload, dict):
        return None
    try:
        raw_items = payload.get("items")
        items = []
        for raw in raw_items if isinstance(raw_items, list) else ():
            if not isinstance(raw, dict):
                continue
            item_id = str(raw.get("id") or "").strip()
            title = str(raw.get("title") or "").strip()
            tool_name = str(raw.get("tool") or "").strip()
            if not item_id or not title or not tool_name:
                continue
            status = str(
                raw.get("status")
                or AgentPlanItemStatus.PENDING.value)
            if status not in {
                item.value for item in AgentPlanItemStatus
            }:
                status = AgentPlanItemStatus.PENDING.value
            items.append(AgentPlanItem(
                id=item_id,
                title=title,
                tool=tool_name,
                acceptance=str(raw.get("acceptance") or ""),
                status=status,
                detail=str(raw.get("detail") or ""),
            ))
        criteria = payload.get("acceptance_criteria")
        criteria = tuple(
            str(value).strip()
            for value in (
                criteria if isinstance(criteria, list) else ())
            if str(value).strip()
        )
        return AgentPlan(
            objective=str(payload.get("objective") or "").strip(),
            acceptance_criteria=criteria,
            items=tuple(items),
            revision=max(1, int(payload.get("revision") or 1)),
            updated_at=float(payload.get("updated_at") or 0.0),
        )
    except (TypeError, ValueError, OverflowError):
        return None


def plan_context(plan):
    if plan is None:
        return ""
    lines = [
        "当前任务计划（宿主持久化，恢复后继续使用）：",
        "- 目标：{}".format(plan.objective),
        "- 验收标准：",
    ]
    lines.extend(
        "  {}. {}".format(index, criterion)
        for index, criterion in enumerate(
            plan.acceptance_criteria, start=1)
    )
    lines.append("- 计划步骤与宿主状态：")
    for index, item in enumerate(plan.items, start=1):
        lines.append(
            "  {}. [{}] {}（工具：{}）{}".format(
                index,
                item.status,
                item.title,
                item.tool,
                "；验收：{}".format(item.acceptance)
                if item.acceptance else "",
            )
        )
    lines.append(
        "执行工具后应依据宿主结果继续未完成步骤；不要在缺少宿主证据时"
        "宣称验收标准已经满足。")
    return "\n".join(lines)


def start_plan_item(plan, tool_name):
    """按计划顺序把首个匹配工具标记为运行中；无匹配时返回原计划。"""

    if plan is None:
        return plan, None
    for item in plan.items:
        if (
            item.tool == tool_name
            and item.status == AgentPlanItemStatus.PENDING.value
        ):
            updated = _replace_plan_item(
                plan,
                item.id,
                status=AgentPlanItemStatus.RUNNING.value,
                detail="工具已开始执行。",
            )
            return updated, item.id
    return plan, None


def finish_plan_item(plan, item_id, status, detail=""):
    if plan is None or not item_id:
        return plan
    status = (
        status.value if hasattr(status, "value") else str(status)
    )
    if status not in {
        item.value for item in AgentPlanItemStatus
    }:
        return plan
    return _replace_plan_item(
        plan,
        str(item_id),
        status=status,
        detail=str(detail or "")[:1000],
    )


def _replace_plan_item(plan, item_id, *, status, detail):
    updated = tuple(
        AgentPlanItem(
            id=item.id,
            title=item.title,
            tool=item.tool,
            acceptance=item.acceptance,
            status=status,
            detail=detail,
        )
        if item.id == item_id else item
        for item in plan.items
    )
    return AgentPlan(
        objective=plan.objective,
        acceptance_criteria=plan.acceptance_criteria,
        items=updated,
        revision=plan.revision,
        updated_at=time.time(),
    )


def _record_status(value):
    return value.value if hasattr(value, "value") else str(value or "")


def _evidence_status(value):
    status = _record_status(value)
    if status == AgentStepStatus.SUCCEEDED.value:
        return EVIDENCE_STATUS_PASSED
    if status in {
        AgentStepStatus.FAILED.value,
        AgentStepStatus.CANCELLED.value,
        AgentStepStatus.INTERRUPTED.value,
    }:
        return EVIDENCE_STATUS_FAILED
    return EVIDENCE_STATUS_UNVERIFIED


def _short_command(command):
    line = str(command or "").strip().splitlines()
    text = line[0] if line else ""
    text = re.sub(r"\s+", " ", text)
    return text if len(text) <= 180 else text[:177] + "..."


def _command_evidence_kinds(command):
    kinds = []
    if _TEST_COMMAND_RE.search(command):
        kinds.append(("test", "自动化测试"))
    if _LINT_COMMAND_RE.search(command):
        kinds.append(("lint", "静态检查"))
    if _BUILD_COMMAND_RE.search(command):
        kinds.append(("build", "构建"))
    if _GIT_COMMAND_RE.search(command):
        kinds.append(("git", "Git 检查"))
    return kinds or [("command", "命令执行")]


def _step_observation(step):
    value = getattr(step, "observation", None)
    return value if isinstance(value, dict) else {}


def _step_recovery_key(step):
    name = str(getattr(step, "name", "") or "")
    arguments = getattr(step, "arguments", None)
    arguments = arguments if isinstance(arguments, dict) else {}
    path_tools = {
        "workspace_list", "workspace_patch", "workspace_read",
        "workspace_write",
    }
    if name in path_tools:
        path = str(arguments.get("path") or "").replace("/", "\\")
        return name, path.casefold()
    if name == "shell_run":
        return name, str(arguments.get("command") or "").strip()
    if name == "workspace_check":
        return name, str(arguments.get("kind") or "").strip().lower()
    if name == "workspace_process":
        return name, (
            str(arguments.get("action") or "").strip().lower(),
            str(arguments.get("process_id") or "").strip(),
            str(arguments.get("command") or "").strip(),
        )
    if name in {"submit_completion_report", "update_task_plan"}:
        return (name,)
    try:
        serialized = json.dumps(
            arguments, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), default=str,
        )
    except (TypeError, ValueError):
        serialized = repr(arguments)
    return name, serialized


def _failed_step_recovery(execution_steps):
    steps = list(execution_steps or ())
    failed_statuses = {
        AgentStepStatus.FAILED.value,
        AgentStepStatus.CANCELLED.value,
        AgentStepStatus.INTERRUPTED.value,
    }
    unresolved_count = 0
    recovered_ids = set()
    for index, step in enumerate(steps):
        if _record_status(getattr(step, "status", "")) not in failed_statuses:
            continue
        key = _step_recovery_key(step)
        recovered = any(
            _record_status(getattr(later, "status", ""))
            == AgentStepStatus.SUCCEEDED.value
            and _step_recovery_key(later) == key
            for later in steps[index + 1:]
        )
        if recovered:
            step_id = str(getattr(step, "id", "") or "")
            if step_id:
                recovered_ids.add(step_id)
        else:
            unresolved_count += 1
    return unresolved_count, recovered_ids


def _artifact_value(artifact, name, default=None):
    if isinstance(artifact, dict):
        return artifact.get(name, default)
    return getattr(artifact, name, default)


def build_evidence_checks(execution_steps, artifacts=(), now=None):
    """把步骤和产物转换为可持久化、可展示的宿主证据。"""

    observed_at = time.time() if now is None else float(now)
    checks = []
    for step in execution_steps or ():
        name = str(getattr(step, "name", "") or "")
        step_id = str(getattr(step, "id", "") or "")
        status = _evidence_status(getattr(step, "status", ""))
        observation = _step_observation(step)
        finished_at = float(
            getattr(step, "finished_at", None)
            or getattr(step, "updated_at", None)
            or observed_at
        )
        if name == "submit_completion_report":
            report = observation.get("completion_report")
            if isinstance(report, dict):
                report_status = str(
                    observation.get("completion_report_status")
                    or "failed"
                ).strip().lower()
                if report_status != "passed":
                    status = EVIDENCE_STATUS_FAILED
                checks.append(AgentEvidenceCheck(
                    kind="completion_report",
                    status=status,
                    summary="逐条验收报告：{}。".format(
                        "全部通过"
                        if report_status == "passed"
                        else "存在未完成验收项"
                    ),
                    source=name,
                    step_id=step_id,
                    observed_at=finished_at,
                    details=report,
                ))
            continue
        if name == "workspace_check":
            arguments = getattr(step, "arguments", {})
            if not isinstance(arguments, dict):
                arguments = {}
            check_kind = str(
                observation.get("check_kind")
                or arguments.get("kind")
                or ""
            ).strip().lower()
            evidence_kind, label = {
                "tests": ("test", "自动化测试"),
                "lint": ("lint", "静态检查"),
                "compile": ("build", "编译检查"),
            }.get(check_kind, ("command", "项目检查"))
            command = _short_command(
                observation.get("command")
                or "workspace_check:{}".format(check_kind))
            exit_code = observation.get("exit_code")
            try:
                normalized_exit_code = (
                    int(exit_code) if exit_code is not None else None)
            except (TypeError, ValueError, OverflowError):
                normalized_exit_code = None
                status = EVIDENCE_STATUS_FAILED
            if any(
                observation.get(key)
                for key in ("cancelled", "timed_out", "error")
            ):
                status = EVIDENCE_STATUS_FAILED
            elif (
                normalized_exit_code is not None
                and normalized_exit_code != 0
            ):
                status = EVIDENCE_STATUS_FAILED
            checks.append(AgentEvidenceCheck(
                kind=evidence_kind,
                status=status,
                summary="{}：{}（退出码 {}）".format(
                    label,
                    command,
                    normalized_exit_code
                    if normalized_exit_code is not None else "未知",
                ),
                source=name,
                step_id=step_id,
                observed_at=finished_at,
                details={
                    "check_kind": check_kind,
                    "command": command,
                    "exit_code": normalized_exit_code,
                },
            ))
            continue
        if name == "workspace_git":
            action = str(
                observation.get("git_action")
                or "status"
            ).strip().lower()
            output = str(observation.get("output") or "").strip()
            clean_status = action == "status" and not output
            checks.append(AgentEvidenceCheck(
                kind="git",
                status=status,
                summary="Git {}：{}".format(
                    action,
                    "工作树无未提交变更"
                    if clean_status
                    else "{} 行输出".format(len(output.splitlines())),
                ),
                source=name,
                step_id=step_id,
                observed_at=finished_at,
                details={
                    "action": action,
                    "clean": clean_status,
                },
            ))
            continue
        if name == "shell_run":
            arguments = getattr(step, "arguments", {})
            if not isinstance(arguments, dict):
                arguments = {}
            command = _short_command(arguments.get("command"))
            exit_code = observation.get("exit_code")
            try:
                normalized_exit_code = (
                    int(exit_code) if exit_code is not None else None)
            except (TypeError, ValueError, OverflowError):
                normalized_exit_code = None
                status = EVIDENCE_STATUS_FAILED
            if any(
                observation.get(key)
                for key in ("cancelled", "timed_out", "error")
            ):
                status = EVIDENCE_STATUS_FAILED
            elif (
                normalized_exit_code is not None
                and normalized_exit_code != 0
            ):
                status = EVIDENCE_STATUS_FAILED
            for kind, label in _command_evidence_kinds(command):
                checks.append(AgentEvidenceCheck(
                    kind=kind,
                    status=status,
                    summary="{}：{}（退出码 {}）".format(
                        label, command, normalized_exit_code
                        if normalized_exit_code is not None else "未知"),
                    source=name,
                    step_id=step_id,
                    observed_at=finished_at,
                    details={
                        "command": command,
                        "exit_code": normalized_exit_code,
                    },
                ))
            continue
        if name in {"workspace_write", "workspace_patch"}:
            change = observation.get("_anhu_file_change")
            if not isinstance(change, dict):
                change = {}
            path = str(
                change.get("display_path")
                or change.get("path")
                or observation.get("path")
                or ""
            )
            checks.append(AgentEvidenceCheck(
                kind="file_change",
                status=status,
                summary="文件变更：{}（+{} / -{}）".format(
                    path or "未知路径",
                    int(change.get("added") or 0),
                    int(change.get("removed") or 0),
                ),
                source=name,
                step_id=step_id,
                observed_at=finished_at,
                details={
                    "path": path,
                    "added": int(change.get("added") or 0),
                    "removed": int(change.get("removed") or 0),
                },
            ))
            continue
        if name.startswith("browser_"):
            checks.append(AgentEvidenceCheck(
                kind="web",
                status=status,
                summary="浏览器操作 {}：{}".format(
                    name,
                    str(
                        observation.get("url")
                        or getattr(step, "message", "")
                        or "已记录操作结果"
                    )[:220],
                ),
                source=name,
                step_id=step_id,
                observed_at=finished_at,
                details={
                    "url": str(observation.get("url") or ""),
                },
            ))
    for artifact in artifacts or ():
        artifact_id = str(_artifact_value(artifact, "id", "") or "")
        path = str(_artifact_value(artifact, "path", "") or "")
        kind = str(_artifact_value(artifact, "kind", "") or "artifact")
        checks.append(AgentEvidenceCheck(
            kind="artifact",
            status=EVIDENCE_STATUS_PASSED,
            summary="产物 {}：{}".format(kind, path or artifact_id),
            source="artifact",
            observed_at=float(
                _artifact_value(artifact, "created_at", observed_at)
                or observed_at),
            details={
                "artifact_id": artifact_id,
                "kind": kind,
                "path": path,
            },
        ))
    return tuple(checks)


def _completion_criteria_gaps(plan, checks):
    if plan is None:
        return ()
    criteria = list(plan.acceptance_criteria)
    criteria.extend(
        item.acceptance
        for item in plan.items
        if item.acceptance
    )
    passed_kinds = {
        check.kind
        for check in checks
        if check.status == EVIDENCE_STATUS_PASSED
    }
    gaps = []
    for kind, pattern, label in _CRITERION_REQUIREMENTS:
        if (
            any(pattern.search(value) for value in criteria)
            and kind not in passed_kinds
        ):
            gaps.append(label)
    return tuple(gaps)


def _code_change_quality_gap(checks):
    code_changes = [
        check
        for check in checks
        if (
            check.kind == "file_change"
            and check.status == EVIDENCE_STATUS_PASSED
            and Path(
                str(check.details.get("path") or "")
            ).suffix.casefold() in _CODE_FILE_SUFFIXES
        )
    ]
    if not code_changes:
        return ""
    latest_change_at = max(
        float(check.observed_at or 0.0)
        for check in code_changes
    )
    if any(
        check.status == EVIDENCE_STATUS_PASSED
        and check.kind in _QUALITY_EVIDENCE_KINDS
        and float(check.observed_at or 0.0) >= latest_change_at
        for check in checks
    ):
        return ""
    return (
        "最近一次代码修改之后缺少自动化测试、静态检查或编译通过证据"
    )


def verify_plan(
        plan, execution_steps, now=None, *, planning_mode=False,
        artifacts=()):
    """核验宿主是否拥有完整成功证据，不代替语义验收。"""

    created_at = time.time() if now is None else float(now)
    checks = build_evidence_checks(
        execution_steps, artifacts, now=created_at)
    step_statuses = [
        _record_status(getattr(step, "status", ""))
        for step in execution_steps or ()
    ]
    succeeded = step_statuses.count(AgentStepStatus.SUCCEEDED.value)
    failed = sum(
        step_statuses.count(status)
        for status in (
            AgentStepStatus.FAILED.value,
            AgentStepStatus.CANCELLED.value,
            AgentStepStatus.INTERRUPTED.value,
        )
    )
    unresolved_failed, recovered_failed_step_ids = (
        _failed_step_recovery(execution_steps)
    )
    failed_checks = [
        check for check in checks
        if (
            check.status == EVIDENCE_STATUS_FAILED
            and check.step_id not in recovered_failed_step_ids
        )
    ]
    evidence = [
        "宿主工具步骤：成功 {} 项，失败/取消/中断 {} 项。".format(
            succeeded, failed),
        "结构化证据：{} 项，其中通过 {} 项、失败 {} 项。".format(
            len(checks),
            sum(
                check.status == EVIDENCE_STATUS_PASSED
                for check in checks),
            sum(
                check.status == EVIDENCE_STATUS_FAILED
                for check in checks),
        ),
    ]
    if plan is None and planning_mode:
        return AgentVerification(
            status=AgentVerificationStatus.PLAN_READY.value,
            summary=(
                "Plan 模式已形成待确认方案；方案中的实施步骤尚未执行。"
            ),
            evidence=tuple(evidence),
            created_at=created_at,
            checks=checks,
        )
    if plan is None:
        if failed_checks or unresolved_failed:
            return AgentVerification(
                status=AgentVerificationStatus.FAILED.value,
                summary=(
                    "宿主工具结果中存在失败步骤，不能宣称任务已验证完成。"
                ),
                evidence=tuple(evidence),
                created_at=created_at,
                checks=checks,
            )
        quality_gap = _code_change_quality_gap(checks)
        if quality_gap:
            return AgentVerification(
                status=AgentVerificationStatus.INCOMPLETE.value,
                summary=(
                    "宿主已记录代码变更，但完成证据不足：{}。"
                ).format(quality_gap),
                evidence=tuple(evidence),
                created_at=created_at,
                checks=checks,
            )
        if checks:
            return AgentVerification(
                status=AgentVerificationStatus.HOST_VERIFIED.value,
                summary=(
                    "本次任务未建立显式计划，但宿主已记录结构化工具证据；"
                    "回复中的语义结论仍需与这些证据一致。"
                ),
                evidence=tuple(evidence),
                created_at=created_at,
                checks=checks,
            )
        return AgentVerification(
            status=AgentVerificationStatus.NOT_PLANNED.value,
            summary="本次任务未建立显式计划，仅记录宿主工具证据。",
            evidence=tuple(evidence),
            created_at=created_at,
            checks=checks,
        )
    statuses = [item.status for item in plan.items]
    evidence.append(
        "计划步骤：成功 {} 项，失败 {} 项，待完成 {} 项。".format(
            statuses.count(AgentPlanItemStatus.SUCCEEDED.value),
            statuses.count(AgentPlanItemStatus.FAILED.value),
            sum(
                status in {
                    AgentPlanItemStatus.PENDING.value,
                    AgentPlanItemStatus.RUNNING.value,
                }
                for status in statuses
            ),
        )
    )
    if any(
        status == AgentPlanItemStatus.FAILED.value
        for status in statuses
    ) or unresolved_failed:
        return AgentVerification(
            status=AgentVerificationStatus.FAILED.value,
            summary=(
                "宿主证据显示存在失败或被取消的步骤，不能宣称任务已验证完成。"
            ),
            evidence=tuple(evidence),
            created_at=created_at,
            checks=checks,
        )
    if planning_mode:
        pending = sum(
            status in {
                AgentPlanItemStatus.PENDING.value,
                AgentPlanItemStatus.RUNNING.value,
            }
            for status in statuses
        )
        return AgentVerification(
            status=AgentVerificationStatus.PLAN_READY.value,
            summary=(
                "Plan 模式已形成第 {} 版待确认方案，{} 个实施步骤留待切换"
                "到可执行模式后处理。"
            ).format(plan.revision, pending),
            evidence=tuple(evidence),
            created_at=created_at,
            checks=checks,
        )
    complete = all(
        status in {
            AgentPlanItemStatus.SUCCEEDED.value,
            AgentPlanItemStatus.SKIPPED.value,
        }
        for status in statuses
    )
    if complete:
        gaps = list(_completion_criteria_gaps(plan, checks))
        quality_gap = _code_change_quality_gap(checks)
        if quality_gap:
            gaps.append(quality_gap)
        if gaps:
            return AgentVerification(
                status=AgentVerificationStatus.INCOMPLETE.value,
                summary=(
                    "计划步骤已有结果，但缺少结构化验收证据：{}。"
                ).format("、".join(gaps)),
                evidence=tuple(evidence),
                created_at=created_at,
                checks=checks,
            )
        report_checks = [
            check for check in checks
            if check.kind == "completion_report"
        ]
        if not report_checks:
            return AgentVerification(
                status=AgentVerificationStatus.INCOMPLETE.value,
                summary=(
                    "计划步骤已有结果，但缺少逐条验收报告；"
                    "模型必须提交覆盖全部验收标准的完成报告。"
                ),
                evidence=tuple(evidence),
                created_at=created_at,
                checks=checks,
            )
        report_check = max(
            report_checks,
            key=lambda check: float(
                getattr(check, "observed_at", 0.0) or 0.0),
        )
        report = (
            report_check.details
            if isinstance(report_check.details, dict) else None
        )
        report_error = completion_report_validation_error(
            plan, report, execution_steps)
        if report_error or report_check.status != EVIDENCE_STATUS_PASSED:
            detail = report_error or "验收报告包含未完成项"
            return AgentVerification(
                status=AgentVerificationStatus.FAILED.value,
                summary="逐条验收报告未通过：{}。".format(detail),
                evidence=tuple(evidence),
                created_at=created_at,
                checks=checks,
            )
        return AgentVerification(
            status=AgentVerificationStatus.HOST_VERIFIED.value,
            summary=(
                "计划中的宿主步骤均已有成功结果或明确跳过，"
                "逐条验收报告引用的步骤真实成功且覆盖全部验收标准。"
            ),
            evidence=tuple(evidence),
            created_at=created_at,
            checks=checks,
        )
    return AgentVerification(
        status=AgentVerificationStatus.INCOMPLETE.value,
        summary=(
            "计划仍有未完成步骤，不能宣称任务已经完整执行。"
        ),
        evidence=tuple(evidence),
        created_at=created_at,
        checks=checks,
    )


def verification_to_dict(verification):
    if verification is None:
        return None
    return {
        "status": verification.status,
        "summary": verification.summary,
        "evidence": list(verification.evidence),
        "created_at": float(verification.created_at),
        "checks": [
            {
                "kind": check.kind,
                "status": check.status,
                "summary": check.summary,
                "source": check.source,
                "step_id": check.step_id,
                "observed_at": float(check.observed_at),
                "details": check.details,
            }
            for check in verification.checks
        ],
    }


def verification_from_dict(payload):
    if not isinstance(payload, dict):
        return None
    status = str(payload.get("status") or "")
    if status not in {
        item.value for item in AgentVerificationStatus
    }:
        return None
    try:
        evidence = payload.get("evidence")
        raw_checks = payload.get("checks")
        checks = []
        for raw in raw_checks if isinstance(raw_checks, list) else ():
            if not isinstance(raw, dict):
                continue
            kind = str(raw.get("kind") or "").strip()
            status_value = str(raw.get("status") or "").strip()
            source = str(raw.get("source") or "").strip()
            if (
                not kind
                or not source
                or status_value not in {
                    EVIDENCE_STATUS_PASSED,
                    EVIDENCE_STATUS_FAILED,
                    EVIDENCE_STATUS_UNVERIFIED,
                }
            ):
                continue
            checks.append(AgentEvidenceCheck(
                kind=kind,
                status=status_value,
                summary=str(raw.get("summary") or ""),
                source=source,
                step_id=str(raw.get("step_id") or ""),
                observed_at=float(raw.get("observed_at") or 0.0),
                details=(
                    raw.get("details")
                    if isinstance(raw.get("details"), dict) else None
                ),
            ))
        return AgentVerification(
            status=status,
            summary=str(payload.get("summary") or ""),
            evidence=tuple(
                str(value)
                for value in (
                    evidence if isinstance(evidence, list) else ())
            ),
            created_at=float(payload.get("created_at") or 0.0),
            checks=tuple(checks),
        )
    except (TypeError, ValueError, OverflowError):
        return None

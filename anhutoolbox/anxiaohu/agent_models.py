# -*- coding: utf-8 -*-
"""安小护 Agent 执行模型的纯数据定义。"""

import copy
from dataclasses import dataclass, field
from enum import Enum


# 保留旧常量名供既有插件和测试导入；新运行使用可恢复的多维预算。
MAX_AGENT_STEPS = 40
AGENT_BUDGET_ACTION_LIMIT = 40
AGENT_BUDGET_ACTIVE_SECONDS = 15 * 60.0
AGENT_BUDGET_TOKEN_LIMIT = 180_000
AGENT_BUDGET_FAILURE_LIMIT = 6
AGENT_BUDGET_MAX_EXTENSIONS = 7
AGENT_BUDGET_HARD_ACTION_LIMIT = 320
AGENT_BUDGET_HARD_ACTIVE_SECONDS = 2 * 60 * 60.0
AGENT_BUDGET_HARD_TOKEN_LIMIT = 1_800_000
AGENT_IMAGE_PAYLOAD_MARKER = "[截图数据已从任务记录中省略]"


def sanitize_agent_payload(value):
    """返回可安全写入任务库的副本，省略内嵌图片的 base64 数据。"""

    if isinstance(value, dict):
        if value.get("type") == "image_url":
            return {
                "type": "text",
                "text": AGENT_IMAGE_PAYLOAD_MARKER,
            }
        return {
            key: sanitize_agent_payload(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [sanitize_agent_payload(item) for item in value]
    if (
        isinstance(value, str)
        and value.startswith(("data:image/", "data:img/"))
    ):
        return AGENT_IMAGE_PAYLOAD_MARKER
    return copy.deepcopy(value)


class AgentRunStatus(str, Enum):
    """一次用户任务在整个生命周期中的状态。"""

    RUNNING = "running"
    PAUSED = "paused"
    INTERRUPTED = "interrupted"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class AgentStepStatus(str, Enum):
    """单次工具调用在宿主中的执行状态。"""

    WAITING_APPROVAL = "waiting_approval"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"


class AgentApprovalStatus(str, Enum):
    """敏感工具调用的人工审批结果。"""

    PENDING = "pending"
    APPROVED = "approved"
    DENIED = "denied"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"


class AgentPlanItemStatus(str, Enum):
    """宿主计划项的完成状态。"""

    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"


class AgentVerificationStatus(str, Enum):
    """宿主根据工具证据给出的结果核验状态。"""

    NOT_PLANNED = "not_planned"
    PLAN_READY = "plan_ready"
    HOST_VERIFIED = "host_verified"
    SEMANTIC_VERIFIED = "semantic_verified"
    INCOMPLETE = "incomplete"
    FAILED = "failed"


class AgentDirective(str, Enum):
    """编排器要求宿主页面执行的下一步动作。"""

    WAIT = "wait"
    EXECUTE = "execute"
    NEXT_ACTION = "next_action"
    CONTINUE_MODEL = "continue_model"
    STOPPED = "stopped"
    STEP_LIMIT = "step_limit"
    BUDGET_LIMIT = "budget_limit"
    BUDGET_EXHAUSTED = "budget_exhausted"


@dataclass(frozen=True)
class AgentDecision:
    directive: AgentDirective
    action: object = None
    notice: str = ""


@dataclass(frozen=True)
class AgentActionResult:
    ok: bool
    message: str
    observation: object = None
    cancelled: bool = False


@dataclass
class AgentRunState:
    """单个用户请求内的易失 Agent 状态。"""

    session_id: str = ""
    pending_actions: list = field(default_factory=list)
    current_action: object = None
    current_session_id: object = None
    steps: int = 0
    cancel_requested: bool = False
    history: list = field(default_factory=list)
    last_browser_observation: object = None
    budget: object = None
    budget_pause_reason: str = ""


@dataclass
class AgentRunBudget:
    """单次 Run 的可恢复预算与用量。

    软阈值到达后暂停并保留队列和检查点，用户继续时可显式扩展一个区间。
    绝对硬阈值用于阻止无人值守循环无限消耗资源。
    """

    action_limit: int = AGENT_BUDGET_ACTION_LIMIT
    active_seconds_limit: float = AGENT_BUDGET_ACTIVE_SECONDS
    token_limit: int = AGENT_BUDGET_TOKEN_LIMIT
    consecutive_failure_limit: int = AGENT_BUDGET_FAILURE_LIMIT
    action_usage: int = 0
    active_seconds: float = 0.0
    token_usage: int = 0
    consecutive_failures: int = 0
    extension_count: int = 0
    last_accounted_at: float = 0.0


@dataclass(frozen=True)
class AgentRunRecord:
    id: str
    session_id: str
    user_message_id: object
    status: str
    created_at: float
    updated_at: float
    finished_at: object = None
    error: str = ""
    checkpoint: object = None
    plan: object = None
    verification: object = None


@dataclass(frozen=True)
class AgentStepRecord:
    id: str
    run_id: str
    call_id: str
    name: str
    arguments: object
    status: str
    created_at: float
    updated_at: float
    started_at: object = None
    finished_at: object = None
    message: str = ""
    observation: object = None


@dataclass(frozen=True)
class AgentApprovalRecord:
    id: str
    run_id: str
    step_id: object
    title: str
    status: str
    created_at: float
    decided_at: object = None
    details: object = None


@dataclass(frozen=True)
class AgentArtifactRecord:
    id: str
    run_id: str
    step_id: object
    kind: str
    name: str
    path: str
    mime: str
    size: int
    created_at: float
    metadata: object = None


@dataclass(frozen=True)
class AgentEventRecord:
    id: int
    run_id: str
    step_id: object
    kind: str
    message: str
    created_at: float
    payload: object = None


@dataclass(frozen=True)
class AgentPlanItem:
    id: str
    title: str
    tool: str
    acceptance: str = ""
    status: str = AgentPlanItemStatus.PENDING.value
    detail: str = ""


@dataclass(frozen=True)
class AgentPlan:
    objective: str
    acceptance_criteria: tuple
    items: tuple
    revision: int
    updated_at: float


@dataclass(frozen=True)
class AgentVerification:
    status: str
    summary: str
    evidence: tuple
    created_at: float
    checks: tuple = ()


@dataclass(frozen=True)
class AgentEvidenceCheck:
    """一项由宿主工具结果直接支持的完成证据。"""

    kind: str
    status: str
    summary: str
    source: str
    step_id: str = ""
    observed_at: float = 0.0
    details: object = None

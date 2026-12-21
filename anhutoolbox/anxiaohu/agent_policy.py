# -*- coding: utf-8 -*-
"""安小护会话级权限范围与交互模式策略。"""


PERMISSION_SCOPE_READONLY = "readonly"
PERMISSION_SCOPE_WORKSPACE = "workspace"
PERMISSION_SCOPE_FULL = "full"
PERMISSION_SCOPES = (
    PERMISSION_SCOPE_READONLY,
    PERMISSION_SCOPE_WORKSPACE,
    PERMISSION_SCOPE_FULL,
)
PERMISSION_SCOPE_LABELS = {
    PERMISSION_SCOPE_READONLY: "仅可查看",
    PERMISSION_SCOPE_WORKSPACE: "工作区",
    PERMISSION_SCOPE_FULL: "完全权限",
}

INTERACTION_MODE_ASK = "ask"
INTERACTION_MODE_PLAN = "plan"
INTERACTION_MODE_AGENT = "agent"
INTERACTION_MODES = (
    INTERACTION_MODE_ASK,
    INTERACTION_MODE_PLAN,
    INTERACTION_MODE_AGENT,
)
INTERACTION_MODE_LABELS = {
    INTERACTION_MODE_ASK: "Ask",
    INTERACTION_MODE_PLAN: "Plan",
    INTERACTION_MODE_AGENT: "Agent",
}
INTERACTION_MODE_DESCRIPTIONS = {
    INTERACTION_MODE_ASK: "只调查和回答问题，不执行有副作用的操作。",
    INTERACTION_MODE_PLAN: "只调查并制定计划，不执行有副作用的操作。",
    INTERACTION_MODE_AGENT: "在所选权限范围内执行已授权的工具操作。",
}

READ_ONLY_TOOL_NAMES = frozenset({
    "browser_open",
    "browser_read",
    "browser_screenshot",
    "delegate_subagent",
    "parallel_workspace_read",
    "workspace_list",
    "workspace_read",
    "workspace_search",
    "workspace_git",
})
PLAN_TOOL_NAMES = READ_ONLY_TOOL_NAMES | {
    "ask_user_question",
    "update_task_plan",
}
ALL_TOOL_NAMES = frozenset({
    "ask_user_question",
    "browser_click",
    "browser_download",
    "browser_fill",
    "browser_open",
    "browser_read",
    "browser_screenshot",
    "browser_upload",
    "delegate_subagent",
    "forget_user_memory",
    "open_communication_mode",
    "open_custom_library",
    "open_library_tool",
    "open_toolbox_category",
    "open_toolbox_tool",
    "parallel_workspace_read",
    "propose_user_memory",
    "remember_user_memory",
    "shell_run",
    "start_tcp_server",
    "stop_tcp_server",
    "submit_completion_report",
    "update_task_plan",
    "workspace_list",
    "workspace_patch",
    "workspace_process",
    "workspace_read",
    "workspace_search",
    "workspace_check",
    "workspace_git",
    "workspace_write",
})


MCP_TOOL_PREFIX = "mcp__"

TOOL_RISK_READ = "read"
TOOL_RISK_LOW = "low"
TOOL_RISK_MEDIUM = "medium"
TOOL_RISK_HIGH = "high"
TOOL_RISKS = (
    TOOL_RISK_READ,
    TOOL_RISK_LOW,
    TOOL_RISK_MEDIUM,
    TOOL_RISK_HIGH,
)
TOOL_RISK_ORDER = {
    TOOL_RISK_READ: 0,
    TOOL_RISK_LOW: 1,
    TOOL_RISK_MEDIUM: 2,
    TOOL_RISK_HIGH: 3,
}
TOOL_RISK_LABELS = {
    TOOL_RISK_READ: "只读",
    TOOL_RISK_LOW: "低风险",
    TOOL_RISK_MEDIUM: "中风险",
    TOOL_RISK_HIGH: "高风险",
}
TOOL_RISK_DESCRIPTIONS = {
    TOOL_RISK_READ: "只读取信息，不改变本地数据或外部状态。",
    TOOL_RISK_LOW: "轻度写入或打开应用页面，影响通常限于当前工作区或设置。",
    TOOL_RISK_MEDIUM: "会修改文件、操作网页或启动本地进程等有副作用的操作。",
    TOOL_RISK_HIGH: "执行命令、启动网络服务、上传文件或调用外部工具，"
                    "可能产生较大或难以撤销的影响。",
}
TOOL_RISK_MAP = {
    "ask_user_question": TOOL_RISK_READ,
    "browser_open": TOOL_RISK_READ,
    "browser_read": TOOL_RISK_READ,
    "browser_screenshot": TOOL_RISK_READ,
    "delegate_subagent": TOOL_RISK_READ,
    "parallel_workspace_read": TOOL_RISK_READ,
    "submit_completion_report": TOOL_RISK_READ,
    "update_task_plan": TOOL_RISK_READ,
    "workspace_git": TOOL_RISK_READ,
    "workspace_list": TOOL_RISK_READ,
    "workspace_read": TOOL_RISK_READ,
    "workspace_search": TOOL_RISK_READ,
    "open_communication_mode": TOOL_RISK_LOW,
    "open_custom_library": TOOL_RISK_LOW,
    "open_library_tool": TOOL_RISK_LOW,
    "open_toolbox_category": TOOL_RISK_LOW,
    "propose_user_memory": TOOL_RISK_LOW,
    "remember_user_memory": TOOL_RISK_LOW,
    "workspace_patch": TOOL_RISK_LOW,
    "workspace_write": TOOL_RISK_LOW,
    "browser_click": TOOL_RISK_MEDIUM,
    "browser_download": TOOL_RISK_MEDIUM,
    "browser_fill": TOOL_RISK_MEDIUM,
    "forget_user_memory": TOOL_RISK_MEDIUM,
    "open_toolbox_tool": TOOL_RISK_MEDIUM,
    "workspace_check": TOOL_RISK_MEDIUM,
    "workspace_process": TOOL_RISK_MEDIUM,
    "browser_upload": TOOL_RISK_HIGH,
    "shell_run": TOOL_RISK_HIGH,
    "start_tcp_server": TOOL_RISK_HIGH,
    "stop_tcp_server": TOOL_RISK_HIGH,
}
MCP_TOOL_RISK = TOOL_RISK_HIGH

AUTONOMY_CONSERVATIVE = "conservative"
AUTONOMY_STANDARD = "standard"
AUTONOMY_AUTONOMOUS = "autonomous"
AUTONOMY_LEVELS = (
    AUTONOMY_CONSERVATIVE,
    AUTONOMY_STANDARD,
    AUTONOMY_AUTONOMOUS,
)
AUTONOMY_LABELS = {
    AUTONOMY_CONSERVATIVE: "谨慎",
    AUTONOMY_STANDARD: "标准",
    AUTONOMY_AUTONOMOUS: "放开",
}
AUTONOMY_DESCRIPTIONS = {
    AUTONOMY_CONSERVATIVE: "除只读外，所有写入或操作都需要确认，完全权限下也一样。",
    AUTONOMY_STANDARD: "沿用工具自身确认规则：工作区确认高风险工具，完全权限自动执行。",
    AUTONOMY_AUTONOMOUS: "工作区仅保留高风险工具确认，完全权限自动执行；只应在可信任务中使用。",
}


class AgentPolicyError(ValueError):
    pass


def is_mcp_tool_name(name):
    return str(name or "").strip().startswith(MCP_TOOL_PREFIX)


def normalize_autonomy(value):
    level = str(value or AUTONOMY_STANDARD).strip().lower()
    if level not in AUTONOMY_LEVELS:
        return AUTONOMY_STANDARD
    return level


def autonomy(settings):
    settings = settings if isinstance(settings, dict) else {}
    return normalize_autonomy(
        settings.get("ai_agent_autonomy")
        or settings.get("autonomy"))


def tool_risk(name, arguments=None):
    name = str(name or "").strip()
    if is_mcp_tool_name(name):
        return MCP_TOOL_RISK
    return TOOL_RISK_MAP.get(name, TOOL_RISK_HIGH)


def tool_risk_label(name, arguments=None):
    return TOOL_RISK_LABELS[tool_risk(name, arguments)]


def _default_requires_confirmation(name, arguments=None):
    if is_mcp_tool_name(name):
        return True
    name = str(name or "").strip()
    arguments = arguments if isinstance(arguments, dict) else {}
    if name == "workspace_process":
        return arguments.get("action") in {"start", "stop"}
    from .tool_registry import TOOL_REGISTRY
    spec = TOOL_REGISTRY.get(name)
    return bool(spec and spec.requires_confirmation)


def approval_required(
        name, *, permission_scope=PERMISSION_SCOPE_WORKSPACE,
        autonomy=AUTONOMY_STANDARD, arguments=None,
        requires_confirmation=None, risk_level=None):
    """综合风险级别、权限范围和自主等级判断是否需要用户确认。"""
    scope = normalize_permission_scope(permission_scope)
    level = normalize_autonomy(autonomy)
    risk = (
        risk_level if risk_level in TOOL_RISKS
        else tool_risk(name, arguments)
    )
    if risk == TOOL_RISK_READ:
        return False
    if requires_confirmation is None:
        requires_confirmation = _default_requires_confirmation(
            name, arguments)
    requires_confirmation = bool(requires_confirmation)
    if level == AUTONOMY_CONSERVATIVE:
        return True
    if level == AUTONOMY_AUTONOMOUS:
        if scope == PERMISSION_SCOPE_FULL:
            return False
        return requires_confirmation and risk == TOOL_RISK_HIGH
    if scope == PERMISSION_SCOPE_FULL:
        return False
    return requires_confirmation


def autonomy_prompt(mode, scope, autonomy=AUTONOMY_STANDARD):
    mode = normalize_interaction_mode(mode)
    level = normalize_autonomy(autonomy)
    description = AUTONOMY_DESCRIPTIONS[level]
    if mode != INTERACTION_MODE_AGENT:
        return "当前会话自主等级：{}（{}；Ask/Plan 模式下仍只允许只读工具）。".format(
            AUTONOMY_LABELS[level], description)
    return (
        "当前会话自主等级：{}（{}）。最终是否需要用户确认由宿主审批流程决定，"
        "不得假设操作已获自动授权，也不得尝试绕过确认。".format(
            AUTONOMY_LABELS[level], description)
    )


def normalize_permission_scope(value):
    scope = str(value or PERMISSION_SCOPE_WORKSPACE).strip().lower()
    if scope not in PERMISSION_SCOPES:
        return PERMISSION_SCOPE_WORKSPACE
    return scope

def normalize_interaction_mode(value):
    mode = str(value or "").strip().lower()
    if not mode:
        return INTERACTION_MODE_AGENT
    if mode not in INTERACTION_MODES:
        # 显式写入的未知模式应降级为只读，避免配置损坏后静默扩大权限。
        return INTERACTION_MODE_ASK
    return mode


def permission_scope(settings):
    settings = settings if isinstance(settings, dict) else {}
    return normalize_permission_scope(
        settings.get("ai_agent_permission_scope")
        or settings.get("permission_scope"))


def interaction_mode(settings):
    settings = settings if isinstance(settings, dict) else {}
    return normalize_interaction_mode(
        settings.get("ai_agent_interaction_mode")
        or settings.get("interaction_mode"))


def allowed_tool_names(mode, scope):
    mode = normalize_interaction_mode(mode)
    scope = normalize_permission_scope(scope)
    if mode == INTERACTION_MODE_ASK:
        names = set(READ_ONLY_TOOL_NAMES)
    elif mode == INTERACTION_MODE_PLAN:
        names = set(PLAN_TOOL_NAMES)
    elif scope == PERMISSION_SCOPE_READONLY:
        names = set(READ_ONLY_TOOL_NAMES)
    else:
        names = set(ALL_TOOL_NAMES)
    return frozenset(names)


def tool_allowed(name, mode, scope):
    return str(name or "") in allowed_tool_names(mode, scope)


def policy_rejection(name, mode, scope):
    name = str(name or "").strip()
    mode = normalize_interaction_mode(mode)
    scope = normalize_permission_scope(scope)
    if mode == INTERACTION_MODE_ASK:
        return "当前对话处于 Ask 模式，只能使用只读工具。"
    if mode == INTERACTION_MODE_PLAN:
        return "当前对话处于 Plan 模式，只能调查并维护计划，不能执行副作用操作。"
    if scope == PERMISSION_SCOPE_READONLY:
        return "当前对话权限为仅可查看，只能使用只读工具。"
    return "该工具不在当前对话允许的工具范围内。"


def ensure_tool_allowed(name, mode, scope):
    if not tool_allowed(name, mode, scope):
        raise AgentPolicyError(policy_rejection(name, mode, scope))


def filter_tool_definitions(
        definitions, *, mode, permission_scope):
    names = allowed_tool_names(mode, permission_scope)
    filtered = []
    for item in definitions or []:
        function = item.get("function") if isinstance(item, dict) else None
        if (
            isinstance(function, dict)
            and str(function.get("name") or "") in names
        ):
            filtered.append(item)
    return filtered


def mode_prompt(mode, scope):
    mode = normalize_interaction_mode(mode)
    scope = normalize_permission_scope(scope)
    if mode == INTERACTION_MODE_ASK:
        behavior = (
            "本轮是 Ask 模式。你可以调查、读取用户允许的资料并回答，"
            "但不得写入或修改文件、点击、填写、上传或下载网页、"
            "启动或停止应用功能，"
            "也不要调用 update_task_plan。")
    elif mode == INTERACTION_MODE_PLAN:
        behavior = (
            "本轮是 Plan 模式。你可以只读调查，使用 update_task_plan 维护计划，"
            "并在关键目标、范围或取舍无法从上下文推断时调用 "
            "ask_user_question 向用户提出一个决定性问题；"
            "每个问题提供 2 到 4 个互斥选项，最多推荐一个，"
            "可从上下文确定时不要重复询问。"
            "但不得写入或修改文件、点击、填写、上传或下载网页、"
            "启动或停止应用功能。"
            "最终应向用户说明计划、假设和待确认事项。")
    else:
        behavior = (
            "本轮是 Agent 模式。你可以在当前权限范围内连续使用工具完成任务，"
            "当关键目标、范围或取舍无法从上下文推断且继续执行可能造成"
            "错误修改时，先用 ask_user_question 提出一个决定性问题；"
            "执行后必须核对宿主返回的真实结果。若计划包含验收标准，"
            "在宣称任务完成前必须调用 submit_completion_report，逐条覆盖全部"
            "验收标准，并只为真实成功的步骤引用宿主工具结果返回的 step_id；"
            "无法证明的项目应"
            "如实标记 failed，不得用文字声明代替宿主证据。")
    if scope == PERMISSION_SCOPE_READONLY:
        boundary = (
            "当前是仅可查看权限：只能读取和分析当前项目内容，"
            "不得写入或修改文件、执行命令、启动进程或调用有副作用的工具。")
    elif scope == PERMISSION_SCOPE_WORKSPACE:
        boundary = (
            "当前是工作区权限：文件工具只能访问当前对话项目文件夹及其中路径；"
            "如果用户没有单独选择文件夹，宿主会自动使用并显示默认工作区；"
            "shell_run、workspace_check 和 workspace_process 会在"
            "Windows AppContainer 低完整性进程中运行，只能读写该工作区，"
            "临时文件使用隔离目录，且没有网络能力。依赖网络的项目检查会失败，"
            "不要把网络失败误判为代码错误。")
    elif mode == INTERACTION_MODE_AGENT:
        boundary = (
            "当前是完全权限：文件路径可以超出当前项目文件夹，"
            "PowerShell 也可以访问工作区外路径；"
            "未单独选择项目文件夹时，命令仍从应用默认工作区启动；"
            "仍须遵守本次会话模式和高风险确认。")
    else:
        boundary = (
            "当前是完全权限只解除路径和命令边界；"
            "本轮 Ask 或 Plan 模式仍不提供写入、命令或应用副作用工具。")
    return behavior + boundary

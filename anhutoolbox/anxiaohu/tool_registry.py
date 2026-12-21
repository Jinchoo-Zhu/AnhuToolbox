# -*- coding: utf-8 -*-
"""安小护工具元数据与宿主执行路由。"""

from dataclasses import dataclass
from enum import Enum


class ToolExecutor(str, Enum):
    INTERNAL = "internal"
    BROWSER = "browser"
    WORKSPACE = "workspace"
    APPLICATION = "application"


@dataclass(frozen=True)
class ToolSpec:
    """一个可执行工具的安全与展示元数据。"""

    name: str
    title: str
    executor: ToolExecutor
    handler: str = ""
    requires_confirmation: bool = False
    requires_browser_observation: bool = False
    running_text: str = ""


_BROWSER_TOOLS = (
    ToolSpec(
        "browser_open", "打开网页", ToolExecutor.BROWSER,
        running_text="正在后台打开网页"),
    ToolSpec(
        "browser_download", "直接下载文件", ToolExecutor.BROWSER,
        running_text="正在直接下载文件"),
    ToolSpec(
        "browser_read", "读取当前网页", ToolExecutor.BROWSER,
        running_text="正在读取网页内容"),
    ToolSpec(
        "browser_click", "点击网页元素", ToolExecutor.BROWSER,
        requires_browser_observation=True,
        running_text="正在点击网页元素"),
    ToolSpec(
        "browser_fill", "填写网页表单", ToolExecutor.BROWSER,
        requires_browser_observation=True,
        running_text="正在填写网页表单"),
    ToolSpec(
        "browser_screenshot", "查看网页截图", ToolExecutor.BROWSER,
        running_text="正在截取网页画面"),
    ToolSpec(
        "browser_upload", "上传工作区文件", ToolExecutor.BROWSER,
        requires_browser_observation=True,
        running_text="正在上传工作区文件"),
)

_WORKSPACE_TOOLS = (
    ToolSpec(
        "workspace_list", "查看工作区目录", ToolExecutor.WORKSPACE,
        running_text="正在查看工作区目录"),
    ToolSpec(
        "workspace_read", "读取工作区文件", ToolExecutor.WORKSPACE,
        running_text="正在读取工作区文件"),
    ToolSpec(
        "workspace_search", "搜索工作区", ToolExecutor.WORKSPACE,
        running_text="正在搜索工作区"),
    ToolSpec(
        "workspace_git", "读取 Git 信息", ToolExecutor.WORKSPACE,
        running_text="正在读取 Git 信息"),
    ToolSpec(
        "workspace_write", "写入工作区文件", ToolExecutor.WORKSPACE,
        running_text="正在写入工作区文件"),
    ToolSpec(
        "workspace_patch", "修改工作区文件", ToolExecutor.WORKSPACE,
        running_text="正在修改工作区文件"),
    ToolSpec(
        "workspace_check", "运行项目检查", ToolExecutor.WORKSPACE,
        requires_confirmation=True,
        running_text="正在运行项目检查"),
    ToolSpec(
        "workspace_process", "管理后台进程", ToolExecutor.WORKSPACE,
        requires_confirmation=True,
        running_text="正在管理后台进程"),
    ToolSpec(
        "shell_run", "执行 PowerShell 命令", ToolExecutor.WORKSPACE,
        requires_confirmation=True,
        running_text="正在执行 PowerShell 命令"),
)

_APPLICATION_TOOLS = (
    ToolSpec(
        "start_tcp_server", "启动 TCP 服务端",
        ToolExecutor.APPLICATION, "_ai_start_tcp_server",
        requires_confirmation=True,
        running_text="正在启动 TCP 服务"),
    ToolSpec(
        "stop_tcp_server", "停止 TCP 服务端",
        ToolExecutor.APPLICATION, "_ai_stop_tcp_server",
        requires_confirmation=True,
        running_text="正在停止 TCP 服务"),
    ToolSpec(
        "open_communication_mode", "打开通讯调试模式",
        ToolExecutor.APPLICATION, "_ai_open_communication_mode"),
    ToolSpec(
        "open_library_tool", "打开工具库页面",
        ToolExecutor.APPLICATION, "_ai_open_library_tool"),
    ToolSpec(
        "open_toolbox_category", "打开工具箱分类",
        ToolExecutor.APPLICATION, "_ai_open_toolbox_category"),
    ToolSpec(
        "open_toolbox_tool", "启动外部工具",
        ToolExecutor.APPLICATION, "_ai_open_toolbox_tool",
        requires_confirmation=True,
        running_text="正在打开百宝箱工具"),
    ToolSpec(
        "open_custom_library", "打开自定义库",
        ToolExecutor.APPLICATION, "_ai_open_custom_library"),
)

_INTERNAL_TOOLS = (
    ToolSpec(
        "update_task_plan", "更新任务计划", ToolExecutor.INTERNAL,
        running_text="正在更新任务计划"),
    ToolSpec(
        "ask_user_question", "向用户确认关键选择",
        ToolExecutor.INTERNAL,
        running_text="等待用户回答"),
    ToolSpec(
        "submit_completion_report", "提交完成验收报告",
        ToolExecutor.INTERNAL,
        running_text="正在提交完成验收报告"),
    ToolSpec(
        "parallel_workspace_read", "并行读取工作区",
        ToolExecutor.INTERNAL,
        running_text="正在并行读取工作区"),
    ToolSpec(
        "delegate_subagent", "调用分析子代理",
        ToolExecutor.INTERNAL,
        running_text="正在调用分析子代理"),
    ToolSpec(
        "remember_user_memory", "保存长期记忆",
        ToolExecutor.INTERNAL,
        running_text="正在保存长期记忆"),
    ToolSpec(
        "propose_user_memory", "提议长期记忆",
        ToolExecutor.INTERNAL,
        running_text="正在提交记忆建议"),
    ToolSpec(
        "forget_user_memory", "删除长期记忆",
        ToolExecutor.INTERNAL,
        running_text="正在删除长期记忆"),
)


class ToolRegistry:
    """不可变工具规格的只读索引。"""

    def __init__(self, specs):
        by_name = {}
        for spec in specs:
            if spec.name in by_name:
                raise ValueError(
                    "重复的安小护工具名称：{}".format(spec.name))
            if (
                spec.executor == ToolExecutor.APPLICATION
                and not spec.handler
            ):
                raise ValueError(
                    "应用工具缺少处理器：{}".format(spec.name))
            by_name[spec.name] = spec
        self._by_name = by_name
        self._specs = tuple(specs)

    def get(self, name):
        return self._by_name.get(str(name or ""))

    def require(self, name):
        spec = self.get(name)
        if spec is None:
            raise KeyError(str(name or ""))
        return spec

    def names(self):
        return tuple(spec.name for spec in self._specs)

    def specs(self):
        return self._specs

    def title(self, name):
        spec = self.get(name)
        return spec.title if spec is not None else str(name or "")

    def requires_confirmation(self, name):
        spec = self.get(name)
        return bool(spec and spec.requires_confirmation)

    def running_text(self, name, arguments=None):
        spec = self.get(name)
        arguments = arguments if isinstance(arguments, dict) else {}
        if (
            spec is not None
            and spec.name == "browser_open"
            and arguments.get("visible") is True
        ):
            return "正在打开浏览器窗口"
        if (
            spec is not None
            and spec.name == "delegate_subagent"
            and arguments.get("access") == "workspace_read"
        ):
            return "正在调用只读调查子代理"
        if spec is not None and spec.running_text:
            return spec.running_text
        return "正在执行：{}".format(
            spec.title if spec is not None else (name or "未知操作"))


TOOL_REGISTRY = ToolRegistry(
    _INTERNAL_TOOLS + _BROWSER_TOOLS
    + _WORKSPACE_TOOLS + _APPLICATION_TOOLS)

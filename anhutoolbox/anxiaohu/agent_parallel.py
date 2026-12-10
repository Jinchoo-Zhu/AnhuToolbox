# -*- coding: utf-8 -*-
"""安小护受限的只读工作区并行执行。"""

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event

from PySide6.QtCore import QThread, Signal

from .agent_policy import (
    PERMISSION_SCOPE_FULL,
    PERMISSION_SCOPE_WORKSPACE,
    normalize_permission_scope,
)
from .agent_runtime import (
    AgentRuntimeError, execute_readonly_workspace,
    normalize_workspace_root,
)


PARALLEL_READ_TOOLS = (
    "workspace_list",
    "workspace_read",
    "workspace_search",
)
MIN_PARALLEL_READS = 2
MAX_PARALLEL_READS = 4
MAX_PARALLEL_WORKERS = 3
MAX_PARALLEL_OBSERVATION_CHARS = 40_000


class ParallelReadError(ValueError):
    pass


def _text(value, label, *, maximum, required=False):
    text = str(value or "").strip()
    if (
        (required and not text)
        or "\x00" in text
        or len(text) > maximum
    ):
        raise ParallelReadError("{}无效。".format(label))
    return text


def _line_number(value, label, minimum, maximum):
    if isinstance(value, bool):
        raise ParallelReadError("{}必须是整数。".format(label))
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ParallelReadError(
            "{}必须是整数。".format(label)) from exc
    if number < minimum or number > maximum:
        raise ParallelReadError(
            "{}必须在 {} 到 {} 之间。".format(
                label, minimum, maximum))
    return number


def _normalize_operation(raw, index):
    if not isinstance(raw, dict):
        raise ParallelReadError(
            "第 {} 个并行读取操作格式无效。".format(index + 1))
    unknown = set(raw) - {"tool", "arguments"}
    if unknown or "tool" not in raw or "arguments" not in raw:
        raise ParallelReadError(
            "第 {} 个并行读取操作字段无效。".format(index + 1))
    tool = str(raw.get("tool") or "").strip()
    arguments = raw.get("arguments")
    if tool not in PARALLEL_READ_TOOLS:
        raise ParallelReadError(
            "并行读取只允许目录、读取文件和搜索工作区。")
    if not isinstance(arguments, dict):
        raise ParallelReadError(
            "第 {} 个并行读取参数必须是对象。".format(index + 1))
    if tool == "workspace_list":
        unknown = set(arguments) - {"path"}
        if unknown:
            raise ParallelReadError("并行查看目录包含未知参数。")
        checked = {
            "path": _text(
                arguments.get("path") or ".", "工作区路径",
                maximum=4096, required=True),
        }
    elif tool == "workspace_read":
        unknown = set(arguments) - {
            "path", "start_line", "end_line"}
        if unknown:
            raise ParallelReadError("并行读取文件包含未知参数。")
        path = _text(
            arguments.get("path"), "工作区文件路径",
            maximum=4096, required=True)
        start = _line_number(
            arguments.get("start_line", 1),
            "起始行", 1, 10_000_000)
        checked = {"path": path, "start_line": start}
        end = arguments.get("end_line")
        if end is not None:
            end = _line_number(end, "结束行", start, 10_000_000)
            if end - start > 2000:
                raise ParallelReadError("单次最多读取 2000 行。")
            checked["end_line"] = end
    else:
        unknown = set(arguments) - {"query", "path", "glob"}
        if unknown:
            raise ParallelReadError("并行搜索包含未知参数。")
        checked = {
            "query": _text(
                arguments.get("query"), "搜索内容",
                maximum=300, required=True),
            "path": _text(
                arguments.get("path") or ".", "搜索路径",
                maximum=4096, required=True),
            "glob": _text(
                arguments.get("glob") or "*", "搜索 glob",
                maximum=200, required=True),
        }
        if any(char in checked["glob"] for char in ("..", "/", "\\")):
            raise ParallelReadError("搜索 glob 无效。")
    return {"tool": tool, "arguments": checked}


def normalize_parallel_read(arguments):
    if not isinstance(arguments, dict):
        raise ParallelReadError("并行读取参数必须是对象。")
    unknown = set(arguments) - {"operations"}
    if unknown:
        raise ParallelReadError("并行读取包含未知参数。")
    operations = arguments.get("operations")
    if (
        not isinstance(operations, list)
        or not MIN_PARALLEL_READS <= len(operations) <= MAX_PARALLEL_READS
    ):
        raise ParallelReadError(
            "并行读取必须包含 {} 到 {} 个操作。".format(
                MIN_PARALLEL_READS, MAX_PARALLEL_READS))
    return {
        "operations": [
            _normalize_operation(raw, index)
            for index, raw in enumerate(operations)
        ],
    }


def _limit_observation(observation):
    """限制单次并行读取回传量，避免批次挤爆模型上下文。"""

    if isinstance(observation, dict):
        for key in ("text", "content"):
            content = observation.get(key)
            if (
                isinstance(content, str)
                and len(content) > MAX_PARALLEL_OBSERVATION_CHARS
            ):
                limited = dict(observation)
                limited[key] = content[:MAX_PARALLEL_OBSERVATION_CHARS]
                limited["truncated"] = True
                return limited, True
    encoded = json.dumps(
        observation, ensure_ascii=False, default=str)
    if len(encoded) <= MAX_PARALLEL_OBSERVATION_CHARS:
        return observation, False
    return {
        "truncated": True,
        "preview": encoded[:MAX_PARALLEL_OBSERVATION_CHARS],
    }, True


def run_parallel_read(
        workspace, operations, cancel_event=None,
        permission_scope=PERMISSION_SCOPE_WORKSPACE):
    root = normalize_workspace_root(workspace)
    permission_scope = normalize_permission_scope(permission_scope)
    if not root and permission_scope != PERMISSION_SCOPE_FULL:
        raise AgentRuntimeError(
            "请先在当前对话下方选择有效的项目文件夹。")
    normalized = normalize_parallel_read(
        {"operations": operations})["operations"]
    cancel_event = cancel_event or Event()

    def execute(index, operation):
        tool = operation["tool"]
        try:
            ok, message, observation = execute_readonly_workspace(
                root,
                tool,
                operation["arguments"],
                cancel_event.is_set,
                permission_scope=permission_scope,
            )
        except (AgentRuntimeError, OSError, ValueError) as exc:
            return index, {
                "tool": tool,
                "ok": False,
                "message": str(exc),
                "observation": {"error": str(exc)},
                "truncated": False,
            }
        limited, truncated = _limit_observation(observation)
        if truncated:
            message = (
                "{} 结果已截断，可单独读取更多内容。".format(
                    str(message or "").rstrip())
            ).strip()
        return index, {
            "tool": tool,
            "ok": bool(ok),
            "message": str(message or ""),
            "observation": limited,
            "truncated": truncated,
        }

    workers = min(MAX_PARALLEL_WORKERS, len(normalized))
    with ThreadPoolExecutor(
            max_workers=workers,
            thread_name_prefix="anhu-read") as executor:
        futures = [
            executor.submit(execute, index, operation)
            for index, operation in enumerate(normalized)
        ]
        completed = [future.result() for future in futures]
    completed.sort(key=lambda item: item[0])
    results = [item for _index, item in completed]
    succeeded = sum(1 for item in results if item["ok"])
    all_ok = succeeded == len(results) and not cancel_event.is_set()
    message = (
        "并行读取已取消。"
        if cancel_event.is_set()
        else "并行读取完成：成功 {} / {}。".format(
            succeeded, len(results))
    )
    return {
        "ok": all_ok,
        "message": message,
        "observation": {
            "parallel": True,
            "max_workers": workers,
            "cancelled": cancel_event.is_set(),
            "operations": results,
        },
    }


class ParallelReadWorker(QThread):
    result_ready = Signal(object)
    failed = Signal(str)

    def __init__(
            self, workspace, operations, parent=None,
            permission_scope=PERMISSION_SCOPE_WORKSPACE):
        super().__init__(parent)
        self._workspace = workspace
        self._operations = operations
        self._permission_scope = permission_scope
        self._cancel_event = Event()

    @property
    def cancelled(self):
        return self._cancel_event.is_set()

    def cancel(self):
        self._cancel_event.set()
        self.requestInterruption()

    def run(self):
        try:
            result = run_parallel_read(
                self._workspace,
                self._operations,
                self._cancel_event,
                permission_scope=self._permission_scope,
            )
        except Exception as exc:
            if not self._cancel_event.is_set():
                self.failed.emit(str(exc))
            return
        self.result_ready.emit(result)

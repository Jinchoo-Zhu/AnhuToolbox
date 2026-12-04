# -*- coding: utf-8 -*-
"""安小护受限工作区与命令执行运行时。"""

import os
from pathlib import Path
import shutil
import tempfile

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, QTimer, Signal


PERMISSION_READ_ONLY = "read_only"
PERMISSION_ASK = "ask"
PERMISSION_AUTO = "auto"
PERMISSION_MODES = (
    PERMISSION_READ_ONLY,
    PERMISSION_ASK,
    PERMISSION_AUTO,
)
PERMISSION_LABELS = {
    PERMISSION_READ_ONLY: "只读",
    PERMISSION_ASK: "写入和命令需确认",
    PERMISSION_AUTO: "工作区内自动执行",
}

_MAX_READ_BYTES = 2 * 1024 * 1024
_MAX_READ_CHARS = 240_000
_MAX_OUTPUT_CHARS = 40_000
_MAX_WRITE_CHARS = 2_000_000
_MAX_SEARCH_FILES = 400
_MAX_SEARCH_RESULTS = 100
_COMMAND_TIMEOUT_MS = 120_000
_POWERSHELL = (
    r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
)


class AgentRuntimeError(ValueError):
    pass


def normalize_permission_mode(value):
    mode = str(value or PERMISSION_ASK).strip().lower()
    if mode not in PERMISSION_MODES:
        return PERMISSION_ASK
    return mode


def normalize_workspace_root(value):
    """返回规范化后的工作区根目录；无效目录返回空字符串。"""
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        path = Path(text).expanduser().resolve(strict=True)
    except (OSError, RuntimeError):
        return ""
    if not path.is_dir():
        return ""
    return str(path)


def resolve_workspace_path(
        workspace, value, *, must_exist=False, allow_root=False):
    root_text = normalize_workspace_root(workspace)
    if not root_text:
        raise AgentRuntimeError("请先在模型设置中选择安小护工作区。")
    root = Path(root_text)
    requested = str(value or ".").strip()
    if "\x00" in requested:
        raise AgentRuntimeError("路径包含无效字符。")
    candidate = Path(requested)
    if not candidate.is_absolute():
        candidate = root / candidate
    try:
        resolved = candidate.resolve(strict=False)
    except (OSError, RuntimeError) as exc:
        raise AgentRuntimeError("无法解析工作区路径：{}".format(exc)) from exc
    try:
        inside = os.path.commonpath((str(root), str(resolved))) == str(root)
    except ValueError:
        inside = False
    if not inside:
        raise AgentRuntimeError("路径超出安小护工作区，操作已拒绝。")
    if not allow_root and resolved == root:
        raise AgentRuntimeError("该操作不能直接作用于工作区根目录。")
    if must_exist and not resolved.exists():
        raise AgentRuntimeError("工作区中不存在该路径。")
    return resolved


def permission_mode(settings):
    settings = settings if isinstance(settings, dict) else {}
    return normalize_permission_mode(
        settings.get("ai_agent_permission_mode"))


def needs_permission_confirmation(name, settings):
    mode = permission_mode(settings)
    if mode in (PERMISSION_AUTO, PERMISSION_READ_ONLY):
        return False
    return name in {
        "workspace_write",
        "workspace_patch",
        "shell_run",
        "browser_upload",
    }


def _truncate(text, limit=_MAX_OUTPUT_CHARS):
    text = str(text or "")
    if len(text) <= limit:
        return text
    return text[:limit] + "\n…（输出已截断）"


def _decode_text(data):
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise AgentRuntimeError("文件不是可读取的 UTF-8 或 GB18030 文本。")


class AgentWorkspaceController(QObject):
    """在受限工作区内执行文件、搜索和 PowerShell 命令。"""

    command_finished = Signal(str, bool, str, object)

    def __init__(self, settings_provider=None, parent=None):
        super().__init__(parent)
        self._settings_provider = settings_provider
        self._process = None
        self._process_name = ""
        self._process_timeout = None
        self._cancelled = False

    @property
    def settings(self):
        provider = self._settings_provider
        try:
            value = provider() if callable(provider) else provider
        except Exception:
            value = {}
        return value if isinstance(value, dict) else {}

    @property
    def workspace(self):
        return normalize_workspace_root(
            self.settings.get("ai_agent_workspace"))

    def execute(self, name, arguments):
        arguments = arguments if isinstance(arguments, dict) else {}
        self._cancelled = False
        try:
            if name == "shell_run":
                self._start_shell(arguments)
                return
            if name == "workspace_list":
                result = self._list(arguments)
            elif name == "workspace_read":
                result = self._read(arguments)
            elif name == "workspace_search":
                result = self._search(arguments)
            elif name == "workspace_write":
                result = self._write(arguments)
            elif name == "workspace_patch":
                result = self._patch(arguments)
            else:
                raise AgentRuntimeError("未知的工作区操作。")
        except Exception as exc:
            self.command_finished.emit(
                name, False, str(exc), {"error": str(exc)})
            return
        ok, message, observation = result
        self.command_finished.emit(
            name, ok, message, observation)

    def cancel(self):
        self._cancelled = True
        process = self._process
        if process is not None:
            try:
                process.terminate()
            except RuntimeError:
                pass

    def shutdown(self):
        self.cancel()
        process = self._process
        if process is not None:
            try:
                process.kill()
                process.waitForFinished(1500)
            except RuntimeError:
                pass
        self._process = None

    def _root(self):
        workspace = self.workspace
        if not workspace:
            raise AgentRuntimeError(
                "请先在安小护模型设置中选择有效的代理工作区。")
        return workspace

    def _list(self, arguments):
        root = self._root()
        path = resolve_workspace_path(
            root, arguments.get("path", "."), must_exist=True,
            allow_root=True)
        if not path.is_dir():
            raise AgentRuntimeError("目标不是文件夹。")
        items = []
        for entry in sorted(
                path.iterdir(), key=lambda item: (
                    not item.is_dir(), item.name.casefold())):
            try:
                stat = entry.stat()
            except OSError:
                continue
            items.append({
                "name": entry.name,
                "path": str(entry),
                "kind": "folder" if entry.is_dir() else "file",
                "size": 0 if entry.is_dir() else stat.st_size,
            })
            if len(items) >= 500:
                break
        observation = {
            "workspace": root,
            "path": str(path),
            "items": items,
            "truncated": len(items) >= 500,
        }
        return (
            True,
            "已列出 {} 中的 {} 项。".format(path, len(items)),
            observation,
        )

    def _read(self, arguments):
        root = self._root()
        path = resolve_workspace_path(
            root, arguments.get("path"), must_exist=True)
        if not path.is_file():
            raise AgentRuntimeError("目标不是文件。")
        size = path.stat().st_size
        if size > _MAX_READ_BYTES:
            raise AgentRuntimeError(
                "文件超过 2 MB，请使用命令或搜索定位需要的部分。")
        text = _decode_text(path.read_bytes())
        lines = text.splitlines()
        try:
            start = max(1, int(arguments.get("start_line", 1)))
            end = max(start, int(arguments.get("end_line", start + 399)))
        except (TypeError, ValueError, OverflowError) as exc:
            raise AgentRuntimeError("行号参数无效。") from exc
        selected = lines[start - 1:min(end, start - 1 + 2000)]
        numbered = "\n".join(
            "{:>6}  {}".format(index, line)
            for index, line in enumerate(selected, start=start))
        numbered = _truncate(numbered, _MAX_READ_CHARS)
        return (
            True,
            "已读取 {} 第 {}–{} 行。".format(
                path.name, start, start + max(0, len(selected) - 1)),
            {
                "path": str(path),
                "start_line": start,
                "end_line": start + max(0, len(selected) - 1),
                "total_lines": len(lines),
                "text": numbered,
                "truncated": len(numbered) >= _MAX_READ_CHARS,
            },
        )

    def _search(self, arguments):
        root = self._root()
        query = str(arguments.get("query") or "")
        if not query or len(query) > 300 or "\x00" in query:
            raise AgentRuntimeError("搜索内容无效。")
        base = resolve_workspace_path(
            root, arguments.get("path", "."), must_exist=True,
            allow_root=True)
        pattern = str(arguments.get("glob") or "*").strip() or "*"
        if any(char in pattern for char in ("\x00", "..", "\\", "/")):
            raise AgentRuntimeError("搜索 glob 无效。")
        files = [base] if base.is_file() else [
            item for item in base.rglob(pattern)
            if item.is_file()
        ]
        results = []
        for path in files[:_MAX_SEARCH_FILES]:
            if self._cancelled:
                break
            try:
                if path.stat().st_size > _MAX_READ_BYTES:
                    continue
                text = _decode_text(path.read_bytes())
            except (OSError, AgentRuntimeError):
                continue
            for line_number, line in enumerate(text.splitlines(), start=1):
                if query.casefold() not in line.casefold():
                    continue
                results.append({
                    "path": str(path),
                    "line": line_number,
                    "text": line[:500],
                })
                if len(results) >= _MAX_SEARCH_RESULTS:
                    break
            if len(results) >= _MAX_SEARCH_RESULTS:
                break
        return (
            True,
            "找到 {} 处匹配。".format(len(results)),
            {
                "query": query,
                "path": str(base),
                "results": results,
                "truncated": (
                    len(results) >= _MAX_SEARCH_RESULTS
                    or len(files) > _MAX_SEARCH_FILES
                ),
            },
        )

    def _write(self, arguments):
        root = self._root()
        if permission_mode(self.settings) == PERMISSION_READ_ONLY:
            raise AgentRuntimeError("当前权限模式为只读，不能写入文件。")
        path = resolve_workspace_path(
            root, arguments.get("path"), allow_root=False)
        content = str(arguments.get("content") or "")
        if len(content) > _MAX_WRITE_CHARS:
            raise AgentRuntimeError("写入内容超过限制。")
        overwrite = bool(arguments.get("overwrite", False))
        if path.exists() and not path.is_file():
            raise AgentRuntimeError("目标不是普通文件。")
        if path.exists() and not overwrite:
            raise AgentRuntimeError(
                "文件已存在；如需覆盖请显式传入 overwrite=true。")
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(
            prefix=".anhu-write-", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_name, path)
        except Exception:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
            raise
        return (
            True,
            "已{}文件：{}".format("覆盖" if overwrite else "写入", path),
            {"path": str(path), "bytes": len(content.encode("utf-8"))},
        )

    def _patch(self, arguments):
        root = self._root()
        if permission_mode(self.settings) == PERMISSION_READ_ONLY:
            raise AgentRuntimeError("当前权限模式为只读，不能修改文件。")
        path = resolve_workspace_path(
            root, arguments.get("path"), must_exist=True)
        if not path.is_file():
            raise AgentRuntimeError("目标不是文件。")
        old_text = str(arguments.get("old_text") or "")
        new_text = str(arguments.get("new_text") or "")
        if not old_text or "\x00" in old_text or "\x00" in new_text:
            raise AgentRuntimeError("补丁参数无效。")
        text = path.read_text(encoding="utf-8")
        count = text.count(old_text)
        if count != 1:
            raise AgentRuntimeError(
                "待替换文本必须恰好出现一次，当前出现 {} 次。".format(count))
        updated = text.replace(old_text, new_text, 1)
        if len(updated) > _MAX_WRITE_CHARS:
            raise AgentRuntimeError("修改后的文件超过大小限制。")
        descriptor, temp_name = tempfile.mkstemp(
            prefix=".anhu-patch-", dir=str(path.parent))
        try:
            with os.fdopen(
                    descriptor, "w", encoding="utf-8", newline="") as handle:
                handle.write(updated)
                handle.flush()
                os.fsync(handle.fileno())
            shutil.copymode(path, temp_name)
            os.replace(temp_name, path)
        except Exception:
            try:
                os.close(descriptor)
            except OSError:
                pass
            raise
        finally:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
        return (
            True,
            "已修改文件：{}".format(path),
            {"path": str(path), "changed": True},
        )

    def _start_shell(self, arguments):
        root = self._root()
        if permission_mode(self.settings) == PERMISSION_READ_ONLY:
            raise AgentRuntimeError("当前权限模式为只读，不能执行命令。")
        command = str(arguments.get("command") or "")
        if not command.strip() or "\x00" in command:
            raise AgentRuntimeError("命令不能为空。")
        if len(command) > 8000:
            raise AgentRuntimeError("命令长度超过限制。")
        try:
            timeout = int(arguments.get("timeout", 120))
        except (TypeError, ValueError, OverflowError) as exc:
            raise AgentRuntimeError("命令超时参数无效。") from exc
        timeout = max(1, min(300, timeout)) * 1000
        if self._process is not None:
            raise AgentRuntimeError("已有命令正在执行。")
        process = QProcess(self)
        environment = QProcessEnvironment.systemEnvironment()
        environment.insert("ANHU_AGENT_WORKSPACE", root)
        process.setProcessEnvironment(environment)
        process.setWorkingDirectory(root)
        process.setProcessChannelMode(
            QProcess.ProcessChannelMode.MergedChannels)
        process.finished.connect(self._on_shell_finished)
        process.errorOccurred.connect(self._on_shell_error)
        self._process = process
        self._process_name = "shell_run"
        self._cancelled = False
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(self._on_shell_timeout)
        timer.start(timeout)
        self._process_timeout = timer
        process.start(
            _POWERSHELL,
            [
                "-NoLogo",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                command,
            ],
        )

    def _finish_shell(self, exit_code, extra_error=""):
        process = self._process
        if process is None:
            return
        output = _truncate(
            bytes(process.readAllStandardOutput()).decode(
                "utf-8", errors="replace"))
        if extra_error:
            output = (output + "\n" + extra_error).strip()
        ok = exit_code == 0 and not self._cancelled and not extra_error
        if self._cancelled:
            message = "命令已取消。"
        elif extra_error:
            message = extra_error
        elif exit_code == 0:
            message = "命令执行完成。"
        else:
            message = "命令执行失败，退出码 {}。".format(exit_code)
        observation = {
            "workspace": self.workspace,
            "exit_code": exit_code,
            "output": output,
            "cancelled": self._cancelled,
        }
        if self._process_timeout is not None:
            self._process_timeout.stop()
            self._process_timeout.deleteLater()
        self._process = None
        self._process_name = ""
        self._process_timeout = None
        process.deleteLater()
        self.command_finished.emit(
            "shell_run", ok, message, observation)

    def _on_shell_finished(self, exit_code, _status):
        self._finish_shell(int(exit_code))

    def _on_shell_error(self, _error):
        process = self._process
        if process is None:
            return
        if process.state() == QProcess.ProcessState.NotRunning:
            self._finish_shell(
                int(process.exitCode()),
                "命令进程启动或运行失败。")

    def _on_shell_timeout(self):
        process = self._process
        if process is None:
            return
        self._cancelled = True
        process.kill()
        self._finish_shell(-1, "命令执行超时，已终止进程。")

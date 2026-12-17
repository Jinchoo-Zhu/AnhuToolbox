# -*- coding: utf-8 -*-
"""安小护受限工作区与命令执行运行时。"""

import difflib
import hashlib
import json
import locale
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile
import time
import zlib

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, QTimer, Signal

from .agent_policy import (
    PERMISSION_SCOPE_FULL,
    PERMISSION_SCOPE_WORKSPACE,
    normalize_permission_scope,
    permission_scope as settings_permission_scope,
)
from .sandbox_runtime import AppContainerSandbox, SandboxError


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
_MAX_DIFF_CHARS = 120_000
_MAX_SEARCH_FILES = 1200
_MAX_SEARCH_RESULTS = 100
_MAX_BACKGROUND_PROCESSES = 4
_MAX_TOTAL_BACKGROUND_PROCESSES = 12
_MAX_BACKGROUND_OUTPUT_CHARS = 120_000
_MAX_BACKGROUND_OUTPUT_BYTES = 240_000
_SEARCH_IGNORED_DIRECTORIES = frozenset({
    ".git",
    ".hg",
    ".idea",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".svn",
    ".tox",
    ".venv",
    "__pycache__",
    "build",
    "dist",
    "node_modules",
    "venv",
})


def _sandbox_profile_name(root):
    """Use a separate AppContainer SID for every project workspace."""

    normalized = os.path.normcase(str(Path(root).resolve()))
    digest = hashlib.sha256(
        normalized.encode("utf-8", "surrogatepass")).hexdigest()[:20]
    return "AnhuToolbox.AgentSandbox.{}".format(digest)


_FILE_ATTRIBUTE_REPARSE_POINT = getattr(
    stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
_COMMAND_TIMEOUT_MS = 120_000
_WRITE_GUARD_KEY = "_anhu_expected_file_sha256"
_MISSING_FILE_DIGEST = "__missing__"
_POWERSHELL = (
    r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
)


class AgentRuntimeError(ValueError):
    pass


_EMPTY_GIT_TREE_SHA1 = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
_MAX_GIT_INDEX_BYTES = 256 * 1024 * 1024
_MAX_GIT_REF_BYTES = 64 * 1024 * 1024
_MAX_GIT_REF_FILES = 20_000
_SAFE_GIT_ENVIRONMENT_KEYS = (
    "ALLUSERSPROFILE",
    "APPDATA",
    "COMSPEC",
    "HOMEDRIVE",
    "HOMEPATH",
    "LOCALAPPDATA",
    "NUMBER_OF_PROCESSORS",
    "OS",
    "PATHEXT",
    "PROCESSOR_ARCHITECTURE",
    "PROCESSOR_ARCHITEW6432",
    "PROGRAMDATA",
    "SYSTEMDRIVE",
    "SYSTEMROOT",
    "TEMP",
    "TMP",
    "USERPROFILE",
    "WINDIR",
)


def _is_link_or_reparse(path):
    path = Path(path)
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        return False
    return bool(
        path.is_symlink()
        or getattr(metadata, "st_file_attributes", 0)
        & _FILE_ATTRIBUTE_REPARSE_POINT
    )


class _SanitizedGitView:
    """Build read-only Git metadata without loading repository config or hooks."""

    def __init__(self, root, git_install_root=""):
        self.root = Path(root).resolve(strict=True)
        self._temporary = tempfile.TemporaryDirectory(
            prefix="anhu-agent-git-")
        try:
            self.temp_root = Path(self._temporary.name)
            self.git_dir = self.temp_root / "git"
            self.object_dir = self.temp_root / "objects"
            self.home_dir = self.temp_root / "home"
            for directory in (
                    self.git_dir, self.object_dir, self.home_dir):
                directory.mkdir(parents=True, exist_ok=True)
            self._prepare(git_install_root)
        except Exception:
            self._temporary.cleanup()
            raise

    def _prepare(self, git_install_root):
        real_git_dir = self.root / ".git"
        if not real_git_dir.is_dir():
            raise AgentRuntimeError(
                "工作区 Git 工具只支持项目根目录下的普通 .git 文件夹；"
                "gitfile、子模块和 linked worktree 已拒绝。")
        if _is_link_or_reparse(real_git_dir):
            raise AgentRuntimeError(
                "项目 .git 是链接或重解析点，"
                "为避免读取工作区外数据，Git 工具已拒绝执行。")
        objects = real_git_dir / "objects"
        if not objects.is_dir() or _is_link_or_reparse(objects):
            raise AgentRuntimeError("项目 Git 对象库无效或不是普通目录。")
        for alternates in (
                objects / "info" / "alternates",
                objects / "info" / "http-alternates"):
            if not alternates.exists():
                continue
            if _is_link_or_reparse(alternates) or not alternates.is_file():
                raise AgentRuntimeError(
                    "项目 Git 使用了链接形式的对象库替代文件，已拒绝。")
            try:
                content = alternates.read_text(
                    encoding="utf-8", errors="replace").strip()
            except OSError as exc:
                raise AgentRuntimeError(
                    "无法检查 Git 对象库替代文件：{}".format(exc)) from exc
            if content:
                raise AgentRuntimeError(
                    "项目 Git 使用了对象库 alternates，"
                    "为避免读取工作区外对象，已拒绝。")

        head = real_git_dir / "HEAD"
        self._copy_plain_file(head, self.git_dir / "HEAD", 4096, "HEAD")
        for name, limit in (
                ("packed-refs", _MAX_GIT_REF_BYTES),
                ("shallow", _MAX_GIT_REF_BYTES)):
            source = real_git_dir / name
            if source.exists():
                self._copy_plain_file(
                    source, self.git_dir / name, limit, name)
        refs = real_git_dir / "refs"
        if refs.exists():
            self._copy_ref_tree(refs, self.git_dir / "refs")
        index = real_git_dir / "index"
        if index.exists():
            self._copy_plain_file(
                index, self.git_dir / "index",
                _MAX_GIT_INDEX_BYTES, "index")
        (self.git_dir / "config").write_text(
            "[core]\n"
            "\trepositoryformatversion = 0\n"
            "\tbare = false\n"
            "\tfilemode = false\n"
            "\tlogallrefupdates = false\n",
            encoding="ascii",
        )

        empty_tree = b"tree 0\x00"
        digest = hashlib.sha1(empty_tree).hexdigest()
        if digest != _EMPTY_GIT_TREE_SHA1:
            raise AgentRuntimeError("无法生成安全的空 Git 属性树。")
        object_path = self.object_dir / digest[:2] / digest[2:]
        object_path.parent.mkdir(parents=True, exist_ok=True)
        object_path.write_bytes(zlib.compress(empty_tree))

        self.environment = self._environment(git_install_root)

    @staticmethod
    def _copy_plain_file(source, destination, limit, label):
        if _is_link_or_reparse(source) or not source.is_file():
            raise AgentRuntimeError(
                "Git {} 不是普通文件，已拒绝。".format(label))
        try:
            size = source.stat().st_size
        except OSError as exc:
            raise AgentRuntimeError(
                "无法读取 Git {}：{}".format(label, exc)) from exc
        if size > limit:
            raise AgentRuntimeError(
                "Git {} 超过安全读取上限，已拒绝。".format(label))
        destination.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copyfile(source, destination)
        except OSError as exc:
            raise AgentRuntimeError(
                "无法复制 Git {} 到安全临时目录：{}".format(
                    label, exc)) from exc

    def _copy_ref_tree(self, source, destination):
        if _is_link_or_reparse(source) or not source.is_dir():
            raise AgentRuntimeError("Git refs 不是普通目录，已拒绝。")
        destination.mkdir(parents=True, exist_ok=True)
        file_count = 0
        total_bytes = 0
        pending = [(source, destination)]
        while pending:
            current, target = pending.pop()
            try:
                entries = list(current.iterdir())
            except OSError as exc:
                raise AgentRuntimeError(
                    "无法读取 Git refs：{}".format(exc)) from exc
            for entry in entries:
                if _is_link_or_reparse(entry):
                    raise AgentRuntimeError(
                        "Git refs 中包含链接或重解析点，已拒绝。")
                child = target / entry.name
                if entry.is_dir():
                    child.mkdir(parents=True, exist_ok=True)
                    pending.append((entry, child))
                    continue
                if not entry.is_file():
                    raise AgentRuntimeError(
                        "Git refs 中包含非普通文件，已拒绝。")
                file_count += 1
                if file_count > _MAX_GIT_REF_FILES:
                    raise AgentRuntimeError(
                        "Git refs 数量超过安全上限，已拒绝。")
                try:
                    total_bytes += entry.stat().st_size
                except OSError as exc:
                    raise AgentRuntimeError(
                        "无法读取 Git refs：{}".format(exc)) from exc
                if total_bytes > _MAX_GIT_REF_BYTES:
                    raise AgentRuntimeError(
                        "Git refs 总量超过安全上限，已拒绝。")
                self._copy_plain_file(
                    entry, child, _MAX_GIT_REF_BYTES, "ref")

    def _environment(self, git_install_root):
        environment = {
            key: os.environ[key]
            for key in _SAFE_GIT_ENVIRONMENT_KEYS
            if os.environ.get(key)
        }
        system_root = environment.get(
            "SYSTEMROOT", os.environ.get("WINDIR", r"C:\Windows"))
        path_parts = []
        install_root = Path(git_install_root) if git_install_root else None
        if install_root is not None:
            path_parts.extend((
                str(install_root / "cmd"),
                str(install_root / "mingw64" / "bin"),
            ))
        path_parts.extend((
            str(Path(system_root) / "System32"),
            system_root,
        ))
        environment.update({
            "PATH": os.pathsep.join(path_parts),
            "HOME": str(self.home_dir),
            "USERPROFILE": str(self.home_dir),
            "GIT_DIR": str(self.git_dir),
            "GIT_WORK_TREE": str(self.root),
            "GIT_INDEX_FILE": str(self.git_dir / "index"),
            "GIT_OBJECT_DIRECTORY": str(self.object_dir),
            "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(
                self.root / ".git" / "objects"),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_SYSTEM": os.devnull,
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_ATTR_NOSYSTEM": "1",
            "GIT_ATTR_SOURCE": _EMPTY_GIT_TREE_SHA1,
            "GIT_OPTIONAL_LOCKS": "0",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_PAGER": "cat",
        })
        return environment

    def cleanup(self):
        self._temporary.cleanup()

    @staticmethod
    def metadata():
        return {
            "backend": "host_sanitized_git",
            "status": "sanitized",
            "isolated": False,
            "network_capabilities": [],
            "filesystem_scope": "copied-repository-metadata",
            "repository_config_loaded": False,
            "repository_attributes_loaded": False,
        }


def _display_workspace_path(path, root):
    """尽量用工作区相对路径展示文件，完全权限绝对路径仍可读。"""

    try:
        return str(Path(path).resolve().relative_to(Path(root).resolve()))
    except (OSError, ValueError):
        return str(path)


def _file_change_metadata(path, before, after, root=""):
    """生成会话内文件编辑卡片使用的可靠行统计和受限统一差异。"""

    before_lines = str(before or "").splitlines()
    after_lines = str(after or "").splitlines()
    matcher = difflib.SequenceMatcher(None, before_lines, after_lines)
    added = 0
    removed = 0
    for tag, old_start, old_end, new_start, new_end in matcher.get_opcodes():
        if tag in ("replace", "delete"):
            removed += old_end - old_start
        if tag in ("replace", "insert"):
            added += new_end - new_start
    display_path = (
        _display_workspace_path(path, root)
        if str(root or "").strip() else str(path)
    )
    diff_text = "\n".join(difflib.unified_diff(
        before_lines,
        after_lines,
        fromfile="a/{}".format(display_path),
        tofile="b/{}".format(display_path),
        lineterm="",
    ))
    truncated = len(diff_text) > _MAX_DIFF_CHARS
    if truncated:
        diff_text = (
            diff_text[:_MAX_DIFF_CHARS].rstrip()
            + "\n… 差异过长，后续内容已截断。"
        )
    return {
        "path": str(path),
        "display_path": display_path,
        "added": added,
        "removed": removed,
        "diff": diff_text,
        "truncated": truncated,
    }


def _read_text_for_diff(path):
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def file_revision(path):
    """返回用于乐观并发校验的文件内容摘要。"""

    path = Path(path)
    if not path.exists():
        return _MISSING_FILE_DIGEST
    if not path.is_file():
        raise AgentRuntimeError("目标不是普通文件。")
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError as exc:
        raise AgentRuntimeError(
            "无法读取文件当前版本：{}".format(exc)) from exc
    return digest.hexdigest()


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
        workspace, value, *, must_exist=False, allow_root=False,
        permission_scope=PERMISSION_SCOPE_WORKSPACE):
    root_text = normalize_workspace_root(workspace)
    scope = normalize_permission_scope(permission_scope)
    if not root_text:
        if scope == PERMISSION_SCOPE_FULL:
            candidate = Path(
                str(value or "").strip()).expanduser()
            if candidate.is_absolute():
                resolved = candidate.resolve(strict=False)
                if must_exist and not resolved.exists():
                    raise AgentRuntimeError("目标路径不存在。")
                return resolved
            raise AgentRuntimeError(
                "完全权限下未选择项目文件夹时，请提供绝对路径。")
        raise AgentRuntimeError("请先在当前对话下方选择项目文件夹。")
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
    if not inside and scope != PERMISSION_SCOPE_FULL:
        raise AgentRuntimeError("路径超出安小护工作区，操作已拒绝。")
    if not allow_root and resolved == root:
        raise AgentRuntimeError("该操作不能直接作用于工作区根目录。")
    if must_exist and not resolved.exists():
        raise AgentRuntimeError("目标路径不存在。")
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


def list_workspace(
        root, arguments,
        permission_scope=PERMISSION_SCOPE_WORKSPACE):
    """列出受限工作区目录，不执行任何写操作。"""
    arguments = arguments if isinstance(arguments, dict) else {}
    root = normalize_workspace_root(root)
    scope = normalize_permission_scope(permission_scope)
    if not root and scope != PERMISSION_SCOPE_FULL:
        raise AgentRuntimeError(
            "请先在当前对话下方选择有效的项目文件夹。")
    path = resolve_workspace_path(
        root, arguments.get("path", "."), must_exist=True,
        allow_root=True, permission_scope=scope)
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


def read_workspace_file(
        root, arguments,
        permission_scope=PERMISSION_SCOPE_WORKSPACE):
    """读取受限工作区中的文本文件，不执行任何写操作。"""
    arguments = arguments if isinstance(arguments, dict) else {}
    root = normalize_workspace_root(root)
    scope = normalize_permission_scope(permission_scope)
    if not root and scope != PERMISSION_SCOPE_FULL:
        raise AgentRuntimeError(
            "请先在当前对话下方选择有效的项目文件夹。")
    path = resolve_workspace_path(
        root, arguments.get("path"), must_exist=True,
        permission_scope=scope)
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


def search_workspace(
        root, arguments, cancelled=None,
        permission_scope=PERMISSION_SCOPE_WORKSPACE):
    """搜索受限工作区中的文本文件，不执行任何写操作。"""
    arguments = arguments if isinstance(arguments, dict) else {}
    root = normalize_workspace_root(root)
    scope = normalize_permission_scope(permission_scope)
    if not root and scope != PERMISSION_SCOPE_FULL:
        raise AgentRuntimeError(
            "请先在当前对话下方选择有效的项目文件夹。")
    query = str(arguments.get("query") or "")
    if not query or len(query) > 300 or "\x00" in query:
        raise AgentRuntimeError("搜索内容无效。")
    base = resolve_workspace_path(
        root, arguments.get("path", "."), must_exist=True,
        allow_root=True, permission_scope=scope)
    pattern = str(arguments.get("glob") or "*").strip() or "*"
    if any(char in pattern for char in ("\x00", "..", "\\", "/")):
        raise AgentRuntimeError("搜索 glob 无效。")
    if base.is_file():
        files = [base]
    else:
        files = []
        scanned_directories = 0
        visited_directories = set()
        for directory, directories, names in os.walk(
                base, topdown=True,
                followlinks=scope == PERMISSION_SCOPE_FULL):
            scanned_directories += 1
            if scanned_directories > 4000:
                break
            try:
                resolved_directory = str(Path(directory).resolve())
            except OSError:
                directories[:] = []
                continue
            if resolved_directory.casefold() in visited_directories:
                directories[:] = []
                continue
            visited_directories.add(resolved_directory.casefold())
            kept_directories = []
            for name in sorted(directories):
                item = Path(directory, name)
                if name.casefold() in _SEARCH_IGNORED_DIRECTORIES:
                    continue
                try:
                    attributes = item.lstat().st_file_attributes
                except (AttributeError, OSError):
                    attributes = 0
                if scope != PERMISSION_SCOPE_FULL and (
                    item.is_symlink()
                    or attributes & _FILE_ATTRIBUTE_REPARSE_POINT
                ):
                    continue
                kept_directories.append(name)
            directories[:] = kept_directories
            for name in sorted(names):
                item = Path(directory, name)
                if not item.is_file():
                    continue
                try:
                    if not item.match(pattern):
                        continue
                except ValueError as exc:
                    raise AgentRuntimeError("搜索 glob 无效。") from exc
                if scope != PERMISSION_SCOPE_FULL:
                    try:
                        item = resolve_workspace_path(
                            root, item, must_exist=True,
                            permission_scope=scope)
                    except AgentRuntimeError:
                        continue
                files.append(item)
                if len(files) >= _MAX_SEARCH_FILES:
                    break
            if len(files) >= _MAX_SEARCH_FILES:
                break
    is_cancelled = cancelled if callable(cancelled) else lambda: False
    results = []
    query_terms = [
        term.casefold() for term in query.split()
        if term
    ]
    for path in files:
        if is_cancelled():
            break
        try:
            if path.stat().st_size > _MAX_READ_BYTES:
                continue
            text = _decode_text(path.read_bytes())
        except (OSError, AgentRuntimeError):
            continue
        for line_number, line in enumerate(text.splitlines(), start=1):
            lowered = line.casefold()
            exact = query.casefold() in lowered
            matched_terms = sum(
                term in lowered for term in query_terms)
            if not exact and (
                len(query_terms) < 2
                or matched_terms < len(query_terms)
            ):
                continue
            results.append({
                "path": str(path),
                "line": line_number,
                "text": line[:500],
                "score": (
                    len(query_terms) + 20
                    if exact else matched_terms
                ),
            })
            if len(results) >= _MAX_SEARCH_RESULTS * 4:
                break
        if len(results) >= _MAX_SEARCH_RESULTS * 4:
            break
    results.sort(key=lambda item: (
        -item["score"],
        item["path"].casefold(),
        item["line"],
    ))
    results = results[:_MAX_SEARCH_RESULTS]
    for item in results:
        item.pop("score", None)
    return (
        True,
        "找到 {} 处匹配。".format(len(results)),
        {
            "query": query,
            "path": str(base),
            "results": results,
            "truncated": (
                len(results) >= _MAX_SEARCH_RESULTS
                or len(files) >= _MAX_SEARCH_FILES
            ),
        },
    )


def execute_readonly_workspace(
        root, name, arguments, cancelled=None,
        permission_scope=PERMISSION_SCOPE_WORKSPACE):
    if name == "workspace_list":
        return list_workspace(
            root, arguments, permission_scope=permission_scope)
    if name == "workspace_read":
        return read_workspace_file(
            root, arguments, permission_scope=permission_scope)
    if name == "workspace_search":
        return search_workspace(
            root, arguments, cancelled,
            permission_scope=permission_scope)
    raise AgentRuntimeError("该操作不属于只读工作区工具。")


class AgentWorkspaceController(QObject):
    """在受限工作区内执行文件、搜索和 PowerShell 命令。"""

    command_finished = Signal(str, bool, str, object)

    def __init__(
            self, settings_provider=None, parent=None,
            session_id_provider=None, sandbox_factory=None):
        super().__init__(parent)
        self._settings_provider = settings_provider
        self._session_id_provider = session_id_provider
        self._sandbox_factory = sandbox_factory
        self._sandbox = None
        self._sandboxes = {}
        self._sandbox_by_root = {}
        self._sandboxed_roots = {}
        self._process = None
        self._process_name = ""
        self._process_workspace = ""
        self._process_check_kind = ""
        self._process_git_action = ""
        self._process_max_lines = 0
        self._process_display_command = ""
        self._process_sandbox_metadata = {}
        self._process_cleanup = None
        self._process_timeout = None
        self._cancelled = False
        self._background_processes = {}
        self._background_process_order = []
        self._background_process_counter = 0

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

    @property
    def permission_scope(self):
        return settings_permission_scope(self.settings)

    @property
    def session_id(self):
        provider = self._session_id_provider
        try:
            value = provider() if callable(provider) else provider
        except Exception:
            value = ""
        return str(value or "")

    def execute(self, name, arguments):
        arguments = arguments if isinstance(arguments, dict) else {}
        self._cancelled = False
        try:
            if name == "shell_run":
                self._start_shell(arguments)
                return
            if name == "workspace_check":
                self._start_check(arguments)
                return
            if name == "workspace_git":
                self._start_git(arguments)
                return
            if name == "workspace_process":
                result = self._manage_background_process(arguments)
                self.command_finished.emit(
                    name, result[0], result[1], result[2])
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
        process_cleanup = self._process_cleanup
        if process is not None:
            try:
                process.kill()
                process.waitForFinished(1500)
            except RuntimeError:
                pass
            close_sandbox = getattr(process, "close_sandbox", None)
            if callable(close_sandbox):
                try:
                    close_sandbox()
                except Exception:
                    pass
        self._process = None
        self._process_cleanup = None
        if callable(process_cleanup):
            try:
                process_cleanup()
            except OSError:
                pass
        for process_id in list(self._background_processes):
            entry = self._background_processes[process_id]
            timer = entry.get("kill_timer")
            if timer is not None:
                timer.stop()
                timer.deleteLater()
            process = entry.get("process")
            if process is None:
                continue
            try:
                process.kill()
                process.waitForFinished(1000)
            except RuntimeError:
                pass
            close_sandbox = getattr(process, "close_sandbox", None)
            if callable(close_sandbox):
                try:
                    close_sandbox()
                except Exception:
                    pass
        self._background_processes.clear()
        self._background_process_order.clear()
        sandboxes = list(self._sandboxes.values())
        if self._sandbox is not None:
            sandboxes.append(self._sandbox)
        self._sandbox = None
        self._sandboxes.clear()
        self._sandbox_by_root.clear()
        self._sandboxed_roots.clear()
        for sandbox in dict.fromkeys(sandboxes):
            try:
                sandbox.close()
            except (OSError, SandboxError):
                pass

    def stop_session_processes(self, session_id):
        """停止指定对话启动的后台进程，保留其他对话的进程。"""

        session_id = str(session_id or "")
        removed = []
        for entry in list(self._background_processes.values()):
            if str(entry.get("session_id") or "") != session_id:
                continue
            timer = entry.get("kill_timer")
            if timer is not None:
                timer.stop()
                timer.deleteLater()
                entry["kill_timer"] = None
            process = entry.get("process")
            if process is None:
                continue
            try:
                process.kill()
                process.waitForFinished(1000)
            except RuntimeError:
                pass
            # waitForFinished 可能同步派发 finished 信号，
            # _on_background_process_finished 已完成沙箱释放与计数扣减。
            # 只有进程仍登记在条目中时才由这里清理，避免重复释放。
            if entry.get("process") is process:
                if not self._sandbox_metadata(process):
                    close_sandbox = getattr(process, "close_sandbox", None)
                    if callable(close_sandbox):
                        try:
                            close_sandbox()
                        except Exception:
                            pass
                self._release_sandbox_process(
                    str(entry.get("workspace") or ""), process)
                self._dispose_process(process)
                entry["process"] = None
            removed.append(str(entry.get("id") or ""))
        for process_id in removed:
            self._background_processes.pop(process_id, None)
            try:
                self._background_process_order.remove(process_id)
            except ValueError:
                pass

    def _list(self, arguments):
        self._assert_host_file_operation_allowed()
        return list_workspace(
            self.workspace, arguments,
            permission_scope=self.permission_scope)

    def _read(self, arguments):
        self._assert_host_file_operation_allowed()
        return read_workspace_file(
            self.workspace, arguments,
            permission_scope=self.permission_scope)

    def _search(self, arguments):
        self._assert_host_file_operation_allowed()
        return search_workspace(
            self.workspace, arguments, lambda: self._cancelled,
            permission_scope=self.permission_scope)

    def _write(self, arguments):
        if permission_mode(self.settings) == PERMISSION_READ_ONLY:
            raise AgentRuntimeError("当前权限模式为只读，不能写入文件。")
        self._assert_host_file_operation_allowed()
        path = resolve_workspace_path(
            self.workspace, arguments.get("path"), allow_root=False,
            permission_scope=self.permission_scope)
        content = str(arguments.get("content") or "")
        if len(content) > _MAX_WRITE_CHARS:
            raise AgentRuntimeError("写入内容超过限制。")
        overwrite = bool(arguments.get("overwrite", False))
        self._assert_file_revision(path, arguments)
        if path.exists() and not path.is_file():
            raise AgentRuntimeError("目标不是普通文件。")
        if path.exists() and not overwrite:
            raise AgentRuntimeError(
                "文件已存在；如需覆盖请显式传入 overwrite=true。")
        before = (
            _read_text_for_diff(path)
            if path.exists() else ""
        )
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
            {
                "path": str(path),
                "bytes": len(content.encode("utf-8")),
                "_anhu_file_change": _file_change_metadata(
                    path, before, content, self.workspace),
            },
        )

    def _patch(self, arguments):
        if permission_mode(self.settings) == PERMISSION_READ_ONLY:
            raise AgentRuntimeError("当前权限模式为只读，不能修改文件。")
        self._assert_host_file_operation_allowed()
        path = resolve_workspace_path(
            self.workspace, arguments.get("path"), must_exist=True,
            permission_scope=self.permission_scope)
        if not path.is_file():
            raise AgentRuntimeError("目标不是文件。")
        self._assert_file_revision(path, arguments)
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
            {
                "path": str(path),
                "changed": True,
                "_anhu_file_change": _file_change_metadata(
                    path, text, updated, self.workspace),
            },
        )

    @staticmethod
    def _assert_file_revision(path, arguments):
        expected = str(
            arguments.get(_WRITE_GUARD_KEY) or "").strip()
        if not expected:
            return
        actual = file_revision(path)
        if actual != expected:
            raise AgentRuntimeError(
                "文件自任务准备修改后已发生变化，已拒绝覆盖；"
                "请重新读取文件并基于当前内容重试。")

    def _start_shell(self, arguments):
        if permission_mode(self.settings) == PERMISSION_READ_ONLY:
            raise AgentRuntimeError("当前权限模式为只读，不能执行命令。")
        if self.permission_scope == PERMISSION_SCOPE_WORKSPACE:
            root = self.workspace
            if not root or not Path(root).is_dir():
                raise AgentRuntimeError(
                    "工作区隔离命令需要先选择有效的项目文件夹。")
        else:
            # 完全权限下允许无项目文件夹的临时对话执行命令。此时使用
            # 用户主目录作为稳定的默认工作目录，绝对路径仍不受限制。
            root = self.workspace or str(Path.home().resolve())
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
        self._start_process(
            "shell_run",
            root,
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
            timeout,
            display_command="PowerShell 命令",
            sandboxed=self.permission_scope == PERMISSION_SCOPE_WORKSPACE,
        )

    def _start_check(self, arguments):
        if permission_mode(self.settings) == PERMISSION_READ_ONLY:
            raise AgentRuntimeError("当前权限模式为只读，不能运行项目检查。")
        root = self.workspace
        if not root or not Path(root).is_dir():
            raise AgentRuntimeError("项目检查需要先选择有效的项目文件夹。")
        kind = str(arguments.get("kind") or "").strip().lower()
        if kind not in {"tests", "lint", "compile"}:
            raise AgentRuntimeError("项目检查类型无效。")
        try:
            timeout_seconds = int(arguments.get("timeout", 300))
        except (TypeError, ValueError, OverflowError) as exc:
            raise AgentRuntimeError("项目检查超时参数无效。") from exc
        timeout_seconds = max(10, min(1800, timeout_seconds))
        program, process_arguments, display = self._check_invocation(
            Path(root), kind)
        self._start_process(
            "workspace_check",
            root,
            program,
            process_arguments,
            timeout_seconds * 1000,
            check_kind=kind,
            display_command=display,
            sandboxed=self.permission_scope == PERMISSION_SCOPE_WORKSPACE,
        )

    def _start_git(self, arguments):
        root = self.workspace
        if not root or not Path(root).is_dir():
            raise AgentRuntimeError("读取 Git 信息需要先选择项目文件夹。")
        self._assert_host_file_operation_allowed()
        action = str(arguments.get("action") or "").strip().lower()
        if action not in {"status", "diff", "log"}:
            raise AgentRuntimeError("Git 读取类型无效。")
        try:
            max_lines = int(arguments.get("max_lines", 200))
        except (TypeError, ValueError, OverflowError) as exc:
            raise AgentRuntimeError("Git 输出行数无效。") from exc
        max_lines = max(20, min(500, max_lines))
        git = shutil.which("git")
        if not git:
            raise AgentRuntimeError("未找到 Git，不能读取仓库信息。")
        git_root = self._git_install_root(git) or ""
        view = _SanitizedGitView(root, git_root)
        args = {
            "status": [
                "--no-pager",
                "-c", "attr.tree={}".format(_EMPTY_GIT_TREE_SHA1),
                "-c", "core.quotepath=false",
                "-c", "core.fsmonitor=false",
                "status", "--short", "--untracked-files=all",
            ],
            "log": [
                "--no-pager",
                "-c", "attr.tree={}".format(_EMPTY_GIT_TREE_SHA1),
                "-c", "core.quotepath=false",
                "-c", "core.fsmonitor=false",
                "log", "--no-color", "--date=short",
                "--pretty=format:%h %ad %s", "-n", "20",
            ],
            "diff": [
                "--no-pager",
                "-c", "attr.tree={}".format(_EMPTY_GIT_TREE_SHA1),
                "-c", "core.quotepath=false",
                "-c", "core.fsmonitor=false",
                "diff", "--no-ext-diff", "--no-textconv",
                "--no-color", "--unified=3",
            ],
        }[action]
        self._start_process(
            "workspace_git",
            root,
            git,
            args,
            30_000,
            git_action=action,
            max_lines=max_lines,
            display_command="git {}".format(action),
            environment_overrides=view.environment,
            inherit_environment=False,
            cleanup=view.cleanup,
            observation_metadata=view.metadata(),
        )

    def _manage_background_process(self, arguments):
        action = str(arguments.get("action") or "").strip().lower()
        if action == "start":
            return self._start_background_process(arguments)
        if action == "list":
            return self._list_background_processes(arguments)
        process_id = str(arguments.get("process_id") or "").strip()
        entry = self._background_processes.get(process_id)
        if (
                entry is None
                or str(entry.get("session_id") or "") != self.session_id):
            raise AgentRuntimeError("未找到指定后台进程。")
        if action == "read":
            max_chars = int(arguments.get("max_chars", 6000))
            return self._read_background_process(entry, max_chars)
        if action == "stop":
            return self._stop_background_process(entry)
        raise AgentRuntimeError("后台进程操作类型无效。")

    def _start_background_process(self, arguments):
        if permission_mode(self.settings) == PERMISSION_READ_ONLY:
            raise AgentRuntimeError(
                "当前权限模式为只读，不能启动后台进程。")
        sandboxed = self.permission_scope == PERMISSION_SCOPE_WORKSPACE
        session_id = self.session_id
        running = [
            entry for entry in self._background_processes.values()
            if (
                str(entry.get("session_id") or "") == session_id
                and self._background_process_running(entry)
            )
        ]
        if len(running) >= _MAX_BACKGROUND_PROCESSES:
            raise AgentRuntimeError(
                "当前对话最多同时运行 {} 个后台进程。".format(
                    _MAX_BACKGROUND_PROCESSES))
        total_running = sum(
            1 for entry in self._background_processes.values()
            if self._background_process_running(entry)
        )
        if total_running >= _MAX_TOTAL_BACKGROUND_PROCESSES:
            raise AgentRuntimeError(
                "应用内后台进程总数已达到安全上限 {}。"
                "请先停止不再需要的进程。".format(
                    _MAX_TOTAL_BACKGROUND_PROCESSES))
        root = self.workspace
        if sandboxed and (not root or not Path(root).is_dir()):
            raise AgentRuntimeError(
                "工作区隔离后台进程需要先选择有效的项目文件夹。")
        if not sandboxed:
            root = root or str(Path.home().resolve())
        command = str(arguments.get("command") or "")
        if not command.strip() or "\x00" in command:
            raise AgentRuntimeError("后台命令不能为空。")
        if len(command) > 8000:
            raise AgentRuntimeError("后台命令长度超过限制。")

        self._background_process_counter += 1
        process_id = "p{}".format(self._background_process_counter)
        process = self._create_process(
            root,
            {"ANHU_AGENT_WORKSPACE": root},
            sandboxed=sandboxed,
        )
        entry = {
            "id": process_id,
            "session_id": session_id,
            "process": process,
            "command": command,
            "workspace": root,
            "started_at": time.monotonic(),
            "finished_at": 0.0,
            "exit_code": None,
            "error": "",
            "output_bytes": bytearray(),
            "output_truncated": False,
            "kill_timer": None,
            "sandboxed": sandboxed,
            "sandbox_metadata": self._sandbox_metadata(process),
        }
        self._background_processes[process_id] = entry
        self._background_process_order.append(process_id)
        process.readyReadStandardOutput.connect(
            lambda pid=process_id:
            self._collect_background_output(pid))
        process.readyReadStandardError.connect(
            lambda pid=process_id:
            self._collect_background_output(pid))
        process.finished.connect(
            lambda exit_code, _status, pid=process_id:
            self._on_background_process_finished(pid, int(exit_code)))
        process.errorOccurred.connect(
            lambda error, pid=process_id:
            self._on_background_process_error(pid, error))
        try:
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
        except Exception as exc:
            entry["error"] = str(exc)
            self._background_processes.pop(process_id, None)
            try:
                self._background_process_order.remove(process_id)
            except ValueError:
                pass
            self._release_sandbox_process(root, process)
            self._dispose_process(process)
            raise AgentRuntimeError(
                "后台进程启动失败：{}".format(exc)) from exc
        if not process.waitForStarted(3000):
            error = process.errorString() or "进程未能启动。"
            entry["error"] = error
            self._background_processes.pop(process_id, None)
            try:
                self._background_process_order.remove(process_id)
            except ValueError:
                pass
            self._release_sandbox_process(root, process)
            self._dispose_process(process)
            raise AgentRuntimeError(
                "后台进程启动失败：{}".format(error))
        entry["sandbox_metadata"] = self._sandbox_metadata(process)
        self._trim_background_history()
        return (
            True,
            "后台进程已启动：{}。".format(process_id),
            {
                "action": "start",
                "process_id": process_id,
                "command": command,
                "status": "running",
                "pid": int(process.processId()),
                "workspace": root,
                "sandbox": entry["sandbox_metadata"],
            },
        )

    def _background_process_running(self, entry):
        process = entry.get("process")
        return bool(
            process is not None
            and process.state() != QProcess.ProcessState.NotRunning
        )

    def _collect_background_output(self, process_id):
        entry = self._background_processes.get(process_id)
        if entry is None:
            return
        process = entry.get("process")
        if process is None:
            return
        try:
            chunk = bytes(process.readAllStandardOutput())
        except RuntimeError:
            return
        output = entry["output_bytes"]
        output.extend(chunk)
        if len(output) > _MAX_BACKGROUND_OUTPUT_BYTES:
            del output[:-_MAX_BACKGROUND_OUTPUT_BYTES]
            entry["output_truncated"] = True

    def _on_background_process_finished(self, process_id, exit_code):
        entry = self._background_processes.get(process_id)
        if entry is None:
            return
        if entry.get("process") is not None:
            self._collect_background_output(process_id)
        entry["finished_at"] = time.monotonic()
        entry["exit_code"] = exit_code
        timer = entry.get("kill_timer")
        if timer is not None:
            timer.stop()
            timer.deleteLater()
            entry["kill_timer"] = None
        process = entry.get("process")
        entry["process"] = None
        if process is not None:
            self._release_sandbox_process(
                str(entry.get("workspace") or ""), process)
            self._dispose_process(process)

    def _on_background_process_error(self, process_id, _error):
        entry = self._background_processes.get(process_id)
        if entry is None:
            return
        process = entry.get("process")
        if process is not None:
            entry["error"] = process.errorString()

    def _background_process_payload(
            self, entry, max_chars, include_output=True):
        running = self._background_process_running(entry)
        process = entry.get("process")
        finished_at = entry.get("finished_at") or 0.0
        end = finished_at or time.monotonic()
        payload = {
            "process_id": entry["id"],
            "command": entry["command"],
            "workspace": entry["workspace"],
            "status": "running" if running else "finished",
            "pid": int(process.processId()) if process is not None else 0,
            "exit_code": entry.get("exit_code"),
            "error": entry.get("error", ""),
            "elapsed_seconds": round(
                max(0.0, end - entry["started_at"]), 3),
            "sandbox": dict(entry.get("sandbox_metadata") or {}),
        }
        if include_output:
            output = self._decode_process_output(
                bytes(entry.get("output_bytes", b"")))
            if entry.get("output_truncated"):
                output = "… 更早输出已截断。\n" + output
            if len(output) > max_chars:
                output = "… 输出已截断。\n" + output[-max_chars:]
            payload["output"] = output
        return payload

    @staticmethod
    def _decode_process_output(output):
        if not output:
            return ""
        if output.startswith((b"\xff\xfe", b"\xfe\xff")):
            return output.decode("utf-16", errors="replace")
        for encoding in (
                "utf-8-sig",
                locale.getpreferredencoding(False),
                "mbcs"):
            try:
                return output.decode(encoding)
            except (LookupError, UnicodeDecodeError):
                continue
        return output.decode("utf-8", errors="replace")

    def _list_background_processes(self, arguments):
        max_chars = int(arguments.get("max_chars", 6000))
        session_id = self.session_id
        processes = [
            self._background_process_payload(
                self._background_processes[process_id], max_chars)
            for process_id in reversed(self._background_process_order)
            if process_id in self._background_processes
            and str(
                self._background_processes[process_id].get(
                    "session_id") or "") == session_id
        ]
        return (
            True,
            "当前记录中有 {} 个后台进程。".format(len(processes)),
            {
                "action": "list",
                "count": len(processes),
                "processes": processes,
            },
        )

    def _read_background_process(self, entry, max_chars):
        payload = self._background_process_payload(entry, max_chars)
        return (
            True,
            "后台进程 {} 当前{}。".format(
                entry["id"],
                "正在运行"
                if payload["status"] == "running" else "已结束",
            ),
            {"action": "read", **payload},
        )

    def _stop_background_process(self, entry):
        process = entry.get("process")
        if process is None or not self._background_process_running(entry):
            return (
                True,
                "后台进程 {} 已结束。".format(entry["id"]),
                {
                    "action": "stop",
                    **self._background_process_payload(
                        entry, 2000, include_output=False),
                },
            )
        process.terminate()
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(
            lambda pid=entry["id"]: self._kill_background_process(pid))
        timer.start(1500)
        entry["kill_timer"] = timer
        return (
            True,
            "已请求停止后台进程 {}。".format(entry["id"]),
            {
                "action": "stop",
                **self._background_process_payload(
                    entry, 2000, include_output=False),
            },
        )

    def _kill_background_process(self, process_id):
        entry = self._background_processes.get(process_id)
        if entry is None:
            return
        process = entry.get("process")
        if process is not None and self._background_process_running(entry):
            process.kill()

    def _trim_background_history(self):
        finished = [
            process_id for process_id in self._background_process_order
            if process_id in self._background_processes
            and not self._background_process_running(
                self._background_processes[process_id])
        ]
        while len(finished) > 8:
            process_id = finished.pop(0)
            entry = self._background_processes.pop(process_id, None)
            if entry is not None:
                process = entry.get("process")
                if process is not None:
                    self._release_sandbox_process(
                        str(entry.get("workspace") or ""), process)
                    self._dispose_process(process)
            try:
                self._background_process_order.remove(process_id)
            except ValueError:
                pass

    @staticmethod
    def _check_invocation(root, kind):
        """只按项目类型选择固定命令，绝不接受模型提供的命令行。"""

        package_json = root / "package.json"
        python_project = any(
            (root / name).exists()
            for name in ("pyproject.toml", "setup.py", "tests", "main.py")
        )
        if python_project or any(root.glob("*.py")):
            python = AgentWorkspaceController._python_executable(root)
            if kind == "tests":
                if (root / "tests").is_dir():
                    args = [
                        "-B", "-m", "unittest",
                        "discover", "-s", "tests", "-q",
                    ]
                    return python, args, "Python unittest"
                if any(
                    (root / name).exists()
                    for name in ("pytest.ini", "pyproject.toml")
                ):
                    return (
                        python, ["-m", "pytest", "-q"],
                        "Python pytest")
                raise AgentRuntimeError(
                    "未找到可识别的 Python 测试配置。")
            if kind == "lint":
                return (
                    python,
                    ["-m", "ruff", "check", "--select", "F,E9", "."],
                    "Python Ruff",
                )
            targets = [
                name for name in ("anhutoolbox", "tests", "main.py")
                if (root / name).exists()
            ]
            return (
                python,
                ["-m", "compileall", "-q"] + (targets or ["."]),
                "Python compileall",
            )
        if package_json.is_file():
            try:
                data = json.loads(package_json.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise AgentRuntimeError(
                    "package.json 无法解析，不能运行项目检查。") from exc
            scripts = (
                data.get("scripts")
                if isinstance(data, dict) else None
            )
            script = {
                "tests": "test",
                "lint": "lint",
                "compile": "build",
            }[kind]
            if not isinstance(scripts, dict) or script not in scripts:
                raise AgentRuntimeError(
                    "package.json 未定义固定的 {} 脚本。".format(script))
            npm = shutil.which("npm.cmd") or shutil.which("npm")
            if not npm:
                raise AgentRuntimeError("未找到 npm，不能运行项目检查。")
            cmd = shutil.which("cmd.exe") or os.environ.get("COMSPEC")
            if not cmd:
                raise AgentRuntimeError("未找到 Windows 命令解释器。")
            return (
                cmd,
                ["/d", "/s", "/c", npm, "run", script],
                "npm run {}".format(script),
            )
        if (root / "Cargo.toml").is_file():
            cargo = shutil.which("cargo")
            if not cargo:
                raise AgentRuntimeError("未找到 Cargo，不能运行项目检查。")
            args = {
                "tests": ["test"],
                "lint": ["clippy", "--", "-D", "warnings"],
                "compile": ["check"],
            }[kind]
            return cargo, args, "Cargo {}".format(args[0])
        raise AgentRuntimeError(
            "未识别到可检查的 Python、Node.js 或 Rust 项目。")

    @staticmethod
    def _python_executable(root):
        candidates = (
            root / ".venv" / "Scripts" / "python.exe",
            root / ".venv" / "bin" / "python",
            root / "venv" / "Scripts" / "python.exe",
        )
        for candidate in candidates:
            if candidate.is_file():
                return str(candidate)
        if not getattr(sys, "frozen", False):
            return sys.executable
        launcher = shutil.which("py") or shutil.which("python")
        if not launcher:
            raise AgentRuntimeError(
                "未找到可运行项目检查的 Python 解释器。")
        return launcher

    def _start_process(
            self, name, root, program, arguments, timeout_ms,
            *, check_kind="", git_action="", max_lines=0,
            display_command="", sandboxed=False,
            environment_overrides=None, inherit_environment=True,
            cleanup=None, observation_metadata=None):
        if self._process is not None:
            if callable(cleanup):
                try:
                    cleanup()
                except OSError:
                    pass
            raise AgentRuntimeError("已有命令正在执行。")
        environment = {"ANHU_AGENT_WORKSPACE": root}
        if isinstance(environment_overrides, dict):
            environment.update(environment_overrides)
        if name == "workspace_git" and inherit_environment:
            # 防止 Git 自动向上发现所选项目文件夹之外的仓库。
            environment.setdefault(
                "GIT_CEILING_DIRECTORIES",
                str(Path(root).resolve().parent))
            environment.setdefault("GIT_CONFIG_NOSYSTEM", "1")
            environment.setdefault("GIT_OPTIONAL_LOCKS", "0")
            environment.setdefault("GIT_TERMINAL_PROMPT", "0")
            environment.setdefault("GIT_PAGER", "cat")
        try:
            process = self._create_process(
                root,
                environment,
                sandboxed=sandboxed,
                inherit_environment=inherit_environment,
            )
        except Exception:
            if callable(cleanup):
                try:
                    cleanup()
                except OSError:
                    pass
            raise
        process.finished.connect(self._on_shell_finished)
        process.errorOccurred.connect(self._on_shell_error)
        self._process = process
        self._process_name = name
        self._process_workspace = root
        self._process_check_kind = check_kind
        self._process_git_action = git_action
        self._process_max_lines = max_lines
        self._process_display_command = display_command
        self._process_sandbox_metadata = (
            dict(observation_metadata)
            if isinstance(observation_metadata, dict)
            else self._sandbox_metadata(process)
        )
        self._process_cleanup = cleanup
        self._cancelled = False
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(self._on_shell_timeout)
        timer.start(timeout_ms)
        self._process_timeout = timer
        try:
            process.start(program, list(arguments))
        except Exception as exc:
            timer.stop()
            timer.deleteLater()
            self._process = None
            self._process_name = ""
            self._process_workspace = ""
            self._process_check_kind = ""
            self._process_git_action = ""
            self._process_max_lines = 0
            self._process_display_command = ""
            self._process_sandbox_metadata = {}
            self._process_cleanup = None
            self._process_timeout = None
            self._release_sandbox_process(root, process)
            self._dispose_process(process)
            if callable(cleanup):
                try:
                    cleanup()
                except OSError:
                    pass
            raise AgentRuntimeError(
                "命令启动失败：{}".format(exc)) from exc

    def _finish_shell(self, exit_code, extra_error=""):
        process = self._process
        if process is None:
            return
        process_name = self._process_name or "shell_run"
        check_kind = self._process_check_kind
        git_action = self._process_git_action
        max_lines = self._process_max_lines
        display_command = self._process_display_command
        process_workspace = self._process_workspace
        process_cleanup = self._process_cleanup
        output = _truncate(self._decode_process_output(
            bytes(process.readAllStandardOutput())))
        if extra_error:
            output = (output + "\n" + extra_error).strip()
        if max_lines and output:
            lines = output.splitlines()
            if len(lines) > max_lines:
                output = "\n".join(lines[:max_lines])
                output += "\n… 输出过长，后续内容已截断。"
        ok = exit_code == 0 and not self._cancelled and not extra_error
        if self._cancelled:
            message = {
                "workspace_check": "项目检查已取消。",
                "workspace_git": "Git 信息读取已取消。",
            }.get(process_name, "命令已取消。")
        elif extra_error:
            message = extra_error
        elif exit_code == 0:
            message = {
                "workspace_check": "项目检查通过。",
                "workspace_git": "Git 信息读取完成。",
            }.get(process_name, "命令执行完成。")
        else:
            label = {
                "workspace_check": "项目检查",
                "workspace_git": "Git 信息读取",
            }.get(process_name, "命令执行")
            message = "{}失败，退出码 {}。".format(label, exit_code)
        observation = {
            "workspace": process_workspace or self.workspace,
            "exit_code": exit_code,
            "output": output,
            "cancelled": self._cancelled,
            "sandbox": dict(
                getattr(self, "_process_sandbox_metadata", {}) or {}),
        }
        if process_name == "workspace_check":
            observation.update({
                "check_kind": check_kind,
                "command": display_command,
            })
        elif process_name == "workspace_git":
            observation.update({
                "git_action": git_action,
                "command": display_command,
            })
        if self._process_timeout is not None:
            self._process_timeout.stop()
            self._process_timeout.deleteLater()
        self._process = None
        self._process_name = ""
        self._process_workspace = ""
        self._process_check_kind = ""
        self._process_git_action = ""
        self._process_max_lines = 0
        self._process_display_command = ""
        self._process_sandbox_metadata = {}
        self._process_cleanup = None
        self._process_timeout = None
        self._release_sandbox_process(process_workspace, process)
        self._dispose_process(process)
        if callable(process_cleanup):
            try:
                process_cleanup()
            except OSError:
                pass
        self.command_finished.emit(
            process_name, ok, message, observation)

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

    def _create_process(
            self, root, environment, *, sandboxed,
            inherit_environment=True):
        if not sandboxed:
            process = QProcess(self)
            process_environment = (
                QProcessEnvironment.systemEnvironment()
                if inherit_environment else QProcessEnvironment()
            )
            for key, value in (environment or {}).items():
                process_environment.insert(str(key), str(value))
            process.setProcessEnvironment(process_environment)
            process.setWorkingDirectory(root)
            process.setProcessChannelMode(
                QProcess.ProcessChannelMode.MergedChannels)
            return process
        canonical = str(Path(root).resolve())
        sandbox = self._ensure_sandbox(canonical)
        try:
            process = sandbox.create_process(
                root, dict(environment or {}), parent=self)
        except Exception as exc:
            raise AgentRuntimeError(
                "无法建立 AppContainer 隔离进程：{}".format(exc)) from exc
        self._sandbox_by_root[canonical] = sandbox
        self._sandboxed_roots[canonical] = (
            self._sandboxed_roots.get(canonical, 0) + 1)
        return process

    def _ensure_sandbox(self, root):
        if self._sandbox_factory is not None:
            if self._sandbox is not None:
                return self._sandbox
            try:
                self._sandbox = self._sandbox_factory()
            except Exception as exc:
                raise AgentRuntimeError(
                    "当前系统无法启用 AppContainer 工作区隔离，"
                    "已拒绝执行命令：{}".format(exc)) from exc
            return self._sandbox
        canonical = str(Path(root).resolve())
        sandbox = self._sandboxes.get(canonical)
        if sandbox is not None:
            return sandbox
        try:
            sandbox = AppContainerSandbox(
                profile_name=_sandbox_profile_name(canonical))
        except Exception as exc:
            raise AgentRuntimeError(
                "当前系统无法启用 AppContainer 工作区隔离，"
                "已拒绝执行命令：{}".format(exc)) from exc
        self._sandboxes[canonical] = sandbox
        return sandbox

    @staticmethod
    def _git_install_root(git_path):
        """Return a verified Git for Windows installation root."""

        try:
            resolved = Path(git_path).resolve(strict=True)
        except (OSError, RuntimeError):
            return None
        candidates = (
            resolved.parent.parent,
            resolved.parent.parent.parent,
        )
        for candidate in candidates:
            if (
                    (candidate / "cmd" / "git.exe").is_file()
                    and (
                        candidate / "mingw64" / "bin" / "git.exe"
                    ).is_file()):
                return str(candidate)
        return None

    def _assert_host_file_operation_allowed(self):
        """避免宿主路径操作与可修改工作区的隔离进程并发执行。"""

        if self.permission_scope != PERMISSION_SCOPE_WORKSPACE:
            return
        root = self.workspace
        if not root:
            return
        canonical = str(Path(root).resolve())
        if self._sandboxed_roots.get(canonical, 0) <= 0:
            return
        raise AgentRuntimeError(
            "该项目仍有 AppContainer 隔离进程运行。"
            "为避免后台进程同时替换目录链接造成路径竞态，"
            "宿主文件操作已暂停；请先停止运行中的后台进程。")

    @staticmethod
    def _sandbox_metadata(process):
        metadata = getattr(process, "sandbox_metadata", None)
        return dict(metadata) if isinstance(metadata, dict) else {}

    def _release_sandbox_process(self, root, process):
        if not self._sandbox_metadata(process):
            return
        close_sandbox = getattr(process, "close_sandbox", None)
        if callable(close_sandbox):
            try:
                close_sandbox()
            except Exception:
                pass
        canonical = str(Path(root).resolve()) if root else ""
        remaining = self._sandboxed_roots.get(canonical, 0) - 1
        if remaining > 0:
            self._sandboxed_roots[canonical] = remaining
            return
        self._sandboxed_roots.pop(canonical, None)
        sandbox = self._sandbox_by_root.pop(canonical, None)
        if sandbox is None:
            sandbox = self._sandbox
        if sandbox is None or not canonical:
            return
        try:
            sandbox.restore_workspace(canonical)
        except (OSError, SandboxError):
            pass

    @staticmethod
    def _dispose_process(process):
        process.deleteLater()

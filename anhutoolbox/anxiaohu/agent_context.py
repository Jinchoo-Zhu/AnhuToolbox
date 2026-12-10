# -*- coding: utf-8 -*-
"""为安小护构建有界、只读的项目上下文。"""

from pathlib import Path
import os


_MAX_CONTEXT_CHARS = 24_000
_MAX_INSTRUCTION_CHARS = 14_000
_MAX_SINGLE_FILE_CHARS = 6_000
_MAX_ENTRIES = 140
_MAX_INSTRUCTION_FILES = 6
_IGNORED_DIRECTORIES = frozenset({
    ".git",
    ".hg",
    ".svn",
    ".venv",
    "venv",
    "node_modules",
    "build",
    "dist",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    ".tox",
    ".idea",
})
_INSTRUCTION_NAMES = frozenset({
    "agents.md",
    "claude.md",
    "copilot-instructions.md",
})
_MANIFEST_NAMES = (
    "pyproject.toml",
    "requirements.txt",
    "package.json",
    "Cargo.toml",
    "go.mod",
    "pom.xml",
    "build.gradle",
    "CMakeLists.txt",
)


def _inside_root(path, root):
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _resolved_project_file(root, path):
    try:
        resolved = path.resolve()
    except OSError:
        return None
    if not _inside_root(resolved, root) or not resolved.is_file():
        return None
    return resolved


def _read_limited(path, limit):
    try:
        data = path.read_bytes()
    except OSError:
        return ""
    text = data.decode("utf-8", errors="replace")
    text = text.replace("\x00", "")
    if len(text) > limit:
        return text[:limit].rstrip() + "\n… 内容过长，已截断。"
    return text.strip()


def _instruction_files(root):
    found = []
    scanned = 0
    for directory, directories, names in os.walk(root, topdown=True):
        scanned += 1
        if scanned > 300:
            break
        try:
            depth = len(Path(directory).resolve().relative_to(root).parts)
        except (OSError, ValueError):
            directories[:] = []
            continue
        if depth >= 3:
            directories[:] = []
        directories[:] = sorted(
            name for name in directories
            if name.casefold() not in _IGNORED_DIRECTORIES
        )
        for name in sorted(names):
            if name.casefold() not in _INSTRUCTION_NAMES:
                continue
            resolved = _resolved_project_file(root, Path(directory, name))
            if resolved is not None:
                found.append(resolved)
    found.sort(key=lambda item: (
        len(item.relative_to(root).parts),
        str(item.relative_to(root)).casefold(),
    ))
    return found[:_MAX_INSTRUCTION_FILES]


def _directory_overview(root):
    entries = []
    scanned_directories = 0
    for directory, directories, names in os.walk(root, topdown=True):
        scanned_directories += 1
        if scanned_directories > 250:
            break
        try:
            relative_dir = Path(directory).resolve().relative_to(root)
            depth = len(relative_dir.parts)
        except (OSError, ValueError):
            directories[:] = []
            continue
        if depth >= 2:
            directories[:] = []
        kept_directories = []
        for name in sorted(directories):
            if name.casefold() in _IGNORED_DIRECTORIES:
                continue
            item = Path(directory, name)
            try:
                if item.is_symlink():
                    continue
            except OSError:
                continue
            kept_directories.append(name)
            entries.append(
                str(item.relative_to(root)).replace("\\", "/") + "/")
            if len(entries) >= _MAX_ENTRIES:
                break
        directories[:] = kept_directories
        for name in sorted(names):
            if name.casefold() in _IGNORED_DIRECTORIES:
                continue
            item = Path(directory, name)
            try:
                if item.is_symlink():
                    continue
            except OSError:
                continue
            entries.append(
                str(item.relative_to(root)).replace("\\", "/"))
            if len(entries) >= _MAX_ENTRIES:
                break
        if len(entries) >= _MAX_ENTRIES:
            break
    if not entries:
        return ""
    suffix = (
        "\n… 目录项过多，已截断。"
        if len(entries) >= _MAX_ENTRIES else ""
    )
    return "\n".join(entries) + suffix


def build_workspace_context(root):
    """返回有界项目结构、说明文件和工程清单，不执行项目代码。"""

    text = str(root or "").strip()
    if not text:
        return ""
    try:
        resolved = Path(text).expanduser().resolve()
    except (OSError, RuntimeError):
        return ""
    if not resolved.is_dir():
        return ""

    lines = [
        "宿主读取到的项目上下文（只读，受大小限制）：",
        "- 项目根目录：{}".format(resolved),
    ]
    git_head = _resolved_project_file(
        resolved, resolved / ".git" / "HEAD")
    if git_head is not None:
        head = _read_limited(git_head, 300)
        if head.startswith("ref: "):
            lines.append("- Git 分支：{}".format(head[5:].strip()))

    manifests = [
        name for name in _MANIFEST_NAMES
        if (resolved / name).is_file()
    ]
    if manifests:
        lines.append(
            "- 识别到的工程清单：{}".format("、".join(manifests)))

    overview = _directory_overview(resolved)
    if overview:
        lines.extend((
            "",
            "项目目录概览：",
            overview,
        ))

    instruction_budget = _MAX_INSTRUCTION_CHARS
    for path in _instruction_files(resolved):
        if instruction_budget <= 0:
            break
        content = _read_limited(
            path, min(_MAX_SINGLE_FILE_CHARS, instruction_budget))
        if not content:
            continue
        instruction_budget -= len(content)
        relative = path.relative_to(resolved)
        lines.extend((
            "",
            "项目说明文件 `{}`：".format(
                str(relative).replace("\\", "/")),
            content,
        ))

    if len(lines) <= 2:
        return ""
    context = "\n".join(lines)
    if len(context) > _MAX_CONTEXT_CHARS:
        context = (
            context[:_MAX_CONTEXT_CHARS].rstrip()
            + "\n… 项目上下文过长，已截断。"
        )
    return context

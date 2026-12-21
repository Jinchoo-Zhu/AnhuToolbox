# -*- coding: utf-8 -*-
"""安小护本地声明式插件：指令模板与提示词补充，不执行插件代码。"""

from dataclasses import dataclass
import copy
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import time
import zipfile


PLUGIN_MANIFEST = "plugin.json"
PLUGIN_MANIFEST_SCHEMA = "anxiaohu-plugin/1"
PLUGIN_STATE_SCHEMA = "anxiaohu-plugin-state/1"
MAX_PLUGINS = 50
MAX_COMMANDS_PER_PLUGIN = 20
MAX_PLUGIN_PROMPT_CHARS = 8000
MAX_PLUGIN_INSTRUCTIONS_CHARS = 4000
MAX_TOTAL_INSTRUCTIONS_CHARS = 8000
MAX_PLUGIN_ARGUMENTS_CHARS = 8000
MAX_PLUGIN_EXPANDED_CHARS = 12_000
MAX_PLUGIN_ZIP_FILES = 200
MAX_PLUGIN_ZIP_BYTES = 10 * 1024 * 1024

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_SKIP_COPY_NAMES = frozenset({
    "__pycache__", ".git", ".idea", ".vscode", ".mypy_cache",
    ".pytest_cache", ".ruff_cache",
})


class PluginError(ValueError):
    pass


@dataclass(frozen=True)
class PluginCommand:
    name: str
    description: str
    prompt: str
    argument_hint: str = ""


EXAMPLE_PLUGIN_MANIFEST = {
    "schema": PLUGIN_MANIFEST_SCHEMA,
    "id": "anhu-example",
    "name": "示例插件",
    "version": "1.0.0",
    "author": "AnhuToolbox",
    "description": "演示声明式插件的提示词补充和斜杠指令模板。",
    "instructions": (
        "回答优先说明结论和依据；涉及操作步骤时保持简洁、可执行。"
    ),
    "commands": [{
        "name": "summary",
        "description": "按固定结构总结一段内容",
        "argument_hint": "要总结的内容",
        "prompt": (
            "请用“结论、依据、下一步”三个小节简要总结以下内容：\n"
            "{input}"
        ),
    }],
}


def example_plugin_manifest():
    return copy.deepcopy(EXAMPLE_PLUGIN_MANIFEST)


@dataclass(frozen=True)
class PluginPackage:
    id: str
    name: str
    version: str
    author: str
    description: str
    instructions: str
    commands: tuple
    path: str = ""

    def to_manifest(self):
        return {
            "schema": PLUGIN_MANIFEST_SCHEMA,
            "id": self.id,
            "name": self.name,
            "version": self.version,
            "author": self.author,
            "description": self.description,
            "instructions": self.instructions,
            "commands": [
                {
                    "name": command.name,
                    "description": command.description,
                    "prompt": command.prompt,
                    "argument_hint": command.argument_hint,
                }
                for command in self.commands
            ],
        }


@dataclass(frozen=True)
class PluginCommandBinding:
    slash_key: str
    plugin_id: str
    plugin_name: str
    command: PluginCommand


def _plugin_text(value, label, maximum, *, required=False,
                 allow_newline=True):
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise PluginError("{}必须是文本。".format(label))
    text = value.replace("\x00", "").strip()
    if required and not text:
        raise PluginError("{}不能为空。".format(label))
    if len(text) > maximum:
        raise PluginError(
            "{}不能超过 {} 个字符。".format(label, maximum))
    if not allow_newline and ("\r" in text or "\n" in text):
        raise PluginError("{}不能包含换行。".format(label))
    return text


def normalize_plugin_manifest(raw):
    if isinstance(raw, PluginPackage):
        raw = raw.to_manifest()
    if not isinstance(raw, dict):
        raise PluginError("插件清单必须是 JSON 对象。")
    allowed = {
        "schema", "id", "name", "version", "author", "description",
        "instructions", "commands",
    }
    unknown = set(raw) - allowed
    if unknown:
        raise PluginError(
            "插件清单包含未知字段：{}。".format(
                "、".join(sorted(unknown))))
    schema = str(raw.get("schema") or PLUGIN_MANIFEST_SCHEMA).strip()
    if schema != PLUGIN_MANIFEST_SCHEMA:
        raise PluginError(
            "插件清单版本不受支持：{}。".format(schema))
    plugin_id = str(raw.get("id") or "").strip()
    if not _ID_RE.match(plugin_id):
        raise PluginError(
            "插件 ID 只能包含小写字母、数字、下划线和连字符。")
    name = _plugin_text(
        raw.get("name"), "插件名称", 60,
        required=True, allow_newline=False)
    version = _plugin_text(
        raw.get("version"), "插件版本", 30, allow_newline=False)
    author = _plugin_text(
        raw.get("author"), "插件作者", 60, allow_newline=False)
    description = _plugin_text(
        raw.get("description"), "插件说明", 500, allow_newline=False)
    instructions = _plugin_text(
        raw.get("instructions"), "插件指令说明",
        MAX_PLUGIN_INSTRUCTIONS_CHARS)
    raw_commands = raw.get("commands")
    if raw_commands is None:
        raw_commands = []
    if not isinstance(raw_commands, list):
        raise PluginError("插件指令必须是数组。")
    if len(raw_commands) > MAX_COMMANDS_PER_PLUGIN:
        raise PluginError(
            "单个插件最多 {} 条指令。".format(MAX_COMMANDS_PER_PLUGIN))
    commands = []
    seen_names = set()
    for index, item in enumerate(raw_commands, start=1):
        if not isinstance(item, dict):
            raise PluginError(
                "第 {} 条插件指令格式无效。".format(index))
        unknown = set(item) - {
            "name", "description", "prompt", "argument_hint",
        }
        if unknown:
            raise PluginError(
                "第 {} 条插件指令包含未知字段：{}。".format(
                    index, "、".join(sorted(unknown))))
        command_name = str(item.get("name") or "").strip()
        if not _ID_RE.match(command_name):
            raise PluginError(
                "第 {} 条插件指令名称只能包含小写字母、数字、下划线和连字符。"
                .format(index))
        if command_name in seen_names:
            raise PluginError("插件指令名称不能重复：{}".format(command_name))
        seen_names.add(command_name)
        command_description = _plugin_text(
            item.get("description"),
            "第 {} 条插件指令说明".format(index),
            200, allow_newline=False)
        prompt = _plugin_text(
            item.get("prompt"),
            "第 {} 条插件指令模板".format(index),
            MAX_PLUGIN_PROMPT_CHARS, required=True)
        argument_hint = _plugin_text(
            item.get("argument_hint"),
            "第 {} 条插件指令参数提示".format(index),
            60, allow_newline=False)
        commands.append(PluginCommand(
            name=command_name,
            description=command_description,
            prompt=prompt,
            argument_hint=argument_hint,
        ))
    return PluginPackage(
        id=plugin_id,
        name=name,
        version=version,
        author=author,
        description=description,
        instructions=instructions,
        commands=tuple(commands),
    )


def _safe_extract_zip(archive_path, destination):
    import stat

    destination = Path(destination).resolve()
    file_count = 0
    total_bytes = 0
    with zipfile.ZipFile(archive_path) as archive:
        infos = archive.infolist()
        if len(infos) > MAX_PLUGIN_ZIP_FILES:
            raise PluginError(
                "插件包文件数量不能超过 {} 个。".format(
                    MAX_PLUGIN_ZIP_FILES))
        for info in infos:
            raw_name = str(info.filename or "")
            name = raw_name.replace("\\", "/")
            pure = Path(name)
            if (
                not name
                or pure.is_absolute()
                or ".." in pure.parts
                or ":" in name
            ):
                raise PluginError("插件包包含不安全的路径：{}".format(name))
            mode = (info.external_attr >> 16) & 0o170000
            if mode and stat.S_ISLNK(mode):
                raise PluginError("插件包不能包含符号链接。")
            target = (destination / pure).resolve()
            try:
                target.relative_to(destination)
            except ValueError as exc:
                raise PluginError(
                    "插件包包含不安全的路径：{}".format(name)) from exc
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            file_count += 1
            if file_count > MAX_PLUGIN_ZIP_FILES:
                raise PluginError("插件包文件数量超过限制。")
            target.parent.mkdir(parents=True, exist_ok=True)
            written = 0
            with archive.open(info) as source, target.open("wb") as output:
                while True:
                    chunk = source.read(64 * 1024)
                    if not chunk:
                        break
                    written += len(chunk)
                    total_bytes += len(chunk)
                    if (
                        written > MAX_PLUGIN_ZIP_BYTES
                        or total_bytes > MAX_PLUGIN_ZIP_BYTES
                    ):
                        raise PluginError("插件包解压体积超过限制。")
                    output.write(chunk)


def _find_manifest_root(base):
    base = Path(base)
    if (base / PLUGIN_MANIFEST).is_file():
        return base
    children = [
        item for item in base.iterdir()
        if item.is_dir() and (item / PLUGIN_MANIFEST).is_file()
    ] if base.is_dir() else []
    if len(children) == 1:
        return children[0]
    return base


def _ignore_copy(directory, names):
    return [
        name for name in names
        if name in _SKIP_COPY_NAMES or name.endswith((".pyc", ".pyo"))
    ]


class AnxiaohuPluginManager:
    """扫描、安装、启停本地声明式插件；插件不会被执行。"""

    def __init__(self, data_dir):
        root = Path(data_dir) / "anxiaohu"
        self.root = root / "plugins"
        self.state_path = root / "plugins_state.json"
        self._plugins = {}
        self._disabled = set()
        self._errors = {}
        self.reload()

    def reload(self):
        self._plugins = {}
        self._errors = {}
        self._disabled = self._load_disabled()
        if self.root.is_dir():
            for entry in sorted(self.root.iterdir(), key=lambda p: p.name):
                if not entry.is_dir():
                    continue
                manifest_path = entry / PLUGIN_MANIFEST
                if not manifest_path.is_file():
                    continue
                try:
                    raw = json.loads(
                        manifest_path.read_text(encoding="utf-8"))
                    package = normalize_plugin_manifest(raw)
                except (OSError, ValueError, PluginError) as exc:
                    self._errors[str(entry)] = str(exc)
                    continue
                if package.id in self._plugins:
                    self._errors[str(entry)] = "插件 ID 重复：{}".format(
                        package.id)
                    continue
                if len(self._plugins) >= MAX_PLUGINS:
                    self._errors[str(entry)] = "插件数量超过上限。"
                    break
                self._plugins[package.id] = PluginPackage(
                    id=package.id,
                    name=package.name,
                    version=package.version,
                    author=package.author,
                    description=package.description,
                    instructions=package.instructions,
                    commands=package.commands,
                    path=str(entry),
                )
        return self._plugins

    def _load_disabled(self):
        if not self.state_path.exists():
            return set()
        try:
            payload = json.loads(
                self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return set()
        if not isinstance(payload, dict):
            return set()
        raw = payload.get("disabled")
        if not isinstance(raw, list):
            return set()
        return {
            str(item) for item in raw
            if isinstance(item, str) and item
        }

    def _save_disabled(self):
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema": PLUGIN_STATE_SCHEMA,
            "disabled": sorted(self._disabled),
            "updated_at": time.time(),
        }
        temporary = ""
        try:
            with tempfile.NamedTemporaryFile(
                    "w", encoding="utf-8", newline="\n",
                    delete=False, dir=str(self.state_path.parent),
                    suffix=".tmp") as handle:
                temporary = handle.name
                json.dump(payload, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
            Path(temporary).replace(self.state_path)
            temporary = ""
        except OSError as exc:
            raise PluginError(
                "保存插件状态失败：{}".format(exc)) from exc
        finally:
            if temporary:
                try:
                    Path(temporary).unlink()
                except OSError:
                    pass

    def packages(self):
        return sorted(
            self._plugins.values(),
            key=lambda item: (item.name.casefold(), item.id),
        )

    def get(self, plugin_id):
        return self._plugins.get(str(plugin_id or ""))

    def errors(self):
        return dict(self._errors)

    def is_enabled(self, plugin_id):
        plugin_id = str(plugin_id or "")
        return (
            plugin_id in self._plugins
            and plugin_id not in self._disabled
        )

    def set_enabled(self, plugin_id, enabled):
        plugin_id = str(plugin_id or "")
        if plugin_id not in self._plugins:
            return False
        if enabled:
            self._disabled.discard(plugin_id)
        else:
            self._disabled.add(plugin_id)
        self._save_disabled()
        return True

    def catalog(self):
        entries = []
        for package in self.packages():
            entries.append({
                "id": package.id,
                "name": package.name,
                "version": package.version,
                "author": package.author,
                "description": package.description,
                "enabled": self.is_enabled(package.id),
                "command_count": len(package.commands),
                "path": package.path,
            })
        return entries

    def export_plugin(self, plugin_id, target):
        plugin_id = str(plugin_id or "")
        package = self._plugins.get(plugin_id)
        if package is None:
            raise PluginError("插件不存在或已卸载。")
        target = Path(target).expanduser()
        if not target.suffix:
            target = target.with_suffix(".zip")
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = ""
        try:
            with tempfile.NamedTemporaryFile(
                    "wb", delete=False, dir=str(target.parent),
                    suffix=".tmp") as handle:
                temporary = handle.name
                with zipfile.ZipFile(
                        handle, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                    archive.writestr(
                        "plugin.json",
                        json.dumps(
                            package.to_manifest(),
                            ensure_ascii=False,
                            indent=2,
                        ) + "\n",
                    )
                    archive.writestr(
                        "README.txt",
                        "{}\n{}\n".format(
                            package.name,
                            package.description or "安小护声明式插件"),
                    )
            os.replace(temporary, str(target))
            temporary = ""
            return str(target)
        except OSError as exc:
            raise PluginError(
                "导出插件失败：{}".format(exc)) from exc
        finally:
            if temporary:
                try:
                    Path(temporary).unlink()
                except OSError:
                    pass

    def install_example(self):
        temporary = tempfile.mkdtemp(prefix="anhu_plugin_example_")
        try:
            Path(temporary, PLUGIN_MANIFEST).write_text(
                json.dumps(
                    example_plugin_manifest(),
                    ensure_ascii=False,
                    indent=2,
                ) + "\n",
                encoding="utf-8",
            )
            return self.install_from_path(temporary)
        finally:
            shutil.rmtree(temporary, ignore_errors=True)

    def install_from_path(self, source):
        source = Path(source).expanduser()
        if not source.exists():
            raise PluginError("插件路径不存在。")
        temporary = ""
        staging_parent = ""
        backup_parent = ""
        old_moved = False
        try:
            if source.is_dir():
                base = _find_manifest_root(source)
            elif zipfile.is_zipfile(source):
                temporary = tempfile.mkdtemp(prefix="anhu_plugzip_")
                _safe_extract_zip(source, temporary)
                base = _find_manifest_root(temporary)
            else:
                raise PluginError("请选择插件 zip 包或已解压的插件文件夹。")
            manifest_path = base / PLUGIN_MANIFEST
            if not manifest_path.is_file():
                raise PluginError("插件包里找不到 plugin.json 清单。")
            try:
                raw = json.loads(
                    manifest_path.read_text(encoding="utf-8"))
                package = normalize_plugin_manifest(raw)
            except (OSError, ValueError) as exc:
                if isinstance(exc, PluginError):
                    raise
                raise PluginError(
                    "plugin.json 无法解析：{}".format(exc)) from exc
            self.root.mkdir(parents=True, exist_ok=True)
            staging_parent = tempfile.mkdtemp(
                prefix=".install_", dir=str(self.root))
            staging = Path(staging_parent) / package.id
            shutil.copytree(
                base, staging, ignore=_ignore_copy, symlinks=True)
            destination = self.root / package.id
            if destination.exists():
                backup_parent = tempfile.mkdtemp(
                    prefix=".backup_", dir=str(self.root))
                backup = Path(backup_parent) / package.id
                os.replace(destination, backup)
                old_moved = True
            try:
                os.replace(staging, destination)
            except OSError:
                if old_moved:
                    try:
                        os.replace(
                            Path(backup_parent) / package.id, destination)
                        old_moved = False
                    except OSError:
                        pass
                raise
            old_moved = False
            self._disabled.discard(package.id)
            self._save_disabled()
            self.reload()
            return self._plugins.get(package.id)
        finally:
            if temporary:
                shutil.rmtree(temporary, ignore_errors=True)
            if staging_parent:
                shutil.rmtree(staging_parent, ignore_errors=True)
            if backup_parent and not old_moved:
                shutil.rmtree(backup_parent, ignore_errors=True)

    def uninstall(self, plugin_id):
        plugin_id = str(plugin_id or "")
        package = self._plugins.get(plugin_id)
        if package is None:
            return False
        target = Path(package.path)
        if target.is_dir():
            try:
                shutil.rmtree(target)
            except OSError as exc:
                raise PluginError(
                    "卸载插件失败：{}".format(exc)) from exc
        if plugin_id in self._disabled:
            self._disabled.discard(plugin_id)
            self._save_disabled()
        self.reload()
        return True

    def command_bindings(self):
        bindings = []
        for package in self.packages():
            if not self.is_enabled(package.id):
                continue
            for command in package.commands:
                bindings.append(PluginCommandBinding(
                    slash_key="{}:{}".format(package.id, command.name),
                    plugin_id=package.id,
                    plugin_name=package.name,
                    command=command,
                ))
        return bindings

    def command(self, slash_key):
        slash_key = str(slash_key or "").strip().lower()
        for binding in self.command_bindings():
            if binding.slash_key == slash_key:
                return binding
        return None

    def expand_command(self, slash_key, arguments=""):
        binding = self.command(slash_key)
        if binding is None:
            raise PluginError("插件指令不存在或插件已停用。")
        arguments = str(arguments or "").replace("\x00", "").strip()
        if len(arguments) > MAX_PLUGIN_ARGUMENTS_CHARS:
            raise PluginError(
                "插件指令参数不能超过 {} 个字符。".format(
                    MAX_PLUGIN_ARGUMENTS_CHARS))
        prompt = binding.command.prompt
        if "{input}" in prompt:
            expanded = prompt.replace("{input}", arguments)
        elif arguments:
            expanded = prompt + "\n\n" + arguments
        else:
            expanded = prompt
        expanded = expanded.strip()
        if len(expanded) > MAX_PLUGIN_EXPANDED_CHARS:
            raise PluginError("展开后的插件指令超过长度限制。")
        return expanded

    def instructions_text(self):
        blocks = []
        used = 0
        for package in self.packages():
            if not self.is_enabled(package.id):
                continue
            text = package.instructions.strip()
            if not text:
                continue
            block = "### 插件：{}（{}）\n{}".format(
                package.name, package.id, text)
            separator = 2 if blocks else 0
            remaining = MAX_TOTAL_INSTRUCTIONS_CHARS - used - separator
            if len(block) > remaining:
                if remaining > 80:
                    blocks.append(block[:remaining - 1].rstrip() + "…")
                elif blocks:
                    blocks.append("…")
                break
            blocks.append(block)
            used += separator + len(block)
        return "\n\n".join(blocks)

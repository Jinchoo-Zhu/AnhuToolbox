# -*- coding: utf-8 -*-
"""安小护 MCP 客户端：配置、JSON-RPC 传输、工具目录与调用管理。"""

from collections import deque
from dataclasses import dataclass, field
import copy
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import subprocess
import tempfile
import threading
import time
from urllib.parse import urlsplit
import uuid

import httpx
from PySide6.QtCore import QThread, Signal

from .agent_policy import MCP_TOOL_PREFIX


MCP_CONFIG_SCHEMA = "anxiaohu-mcp/1"
MCP_TRANSPORT_STDIO = "stdio"
MCP_TRANSPORT_HTTP = "http"
MCP_TRANSPORTS = (MCP_TRANSPORT_STDIO, MCP_TRANSPORT_HTTP)
MCP_PROTOCOL_VERSION = "2024-11-05"
MCP_DEFAULT_TIMEOUT = 20.0
MCP_MIN_TIMEOUT = 3.0
MCP_MAX_TIMEOUT = 120.0
MCP_MAX_ARGS = 32
MCP_MAX_ARG_CHARS = 2000
MCP_MAX_ENV = 32
MCP_MAX_HEADERS = 20
MCP_MAX_TOOLS_PER_SERVER = 64
MCP_MAX_RESOURCES_PER_SERVER = 64
MCP_MAX_PROMPTS_PER_SERVER = 64
MCP_MAX_PROMPT_ARGUMENTS = 20
MCP_MAX_TOOL_PAGES = 4
MCP_MAX_TOOL_DESCRIPTION_CHARS = 4000
MCP_MAX_RESULT_CHARS = 30_000
MCP_MAX_ARGUMENT_JSON_CHARS = 100_000
MCP_MAX_SCHEMA_DEPTH = 20
MCP_MAX_STDERR_LINES = 40

_SERVER_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_HEADER_NAME_RE = re.compile(r"^[A-Za-z0-9-]{1,80}$")
_TOOL_NAME_SAFE_RE = re.compile(r"[^A-Za-z0-9_-]+")
_RESERVED_HEADERS = frozenset({
    "content-type", "accept", "mcp-session-id",
    "content-length", "host", "connection", "transfer-encoding",
})


class McpError(RuntimeError):
    pass


class McpCancelledError(McpError):
    pass


class McpConfigError(ValueError):
    pass


@dataclass
class McpServerConfig:
    id: str
    name: str
    transport: str = MCP_TRANSPORT_STDIO
    enabled: bool = True
    command: str = ""
    args: tuple = ()
    env: dict = field(default_factory=dict)
    url: str = ""
    headers: dict = field(default_factory=dict)
    timeout: float = MCP_DEFAULT_TIMEOUT

    def to_dict(self):
        return {
            "id": self.id,
            "name": self.name,
            "transport": self.transport,
            "enabled": bool(self.enabled),
            "command": self.command,
            "args": list(self.args),
            "env": dict(self.env),
            "url": self.url,
            "headers": dict(self.headers),
            "timeout": float(self.timeout),
        }


@dataclass(frozen=True)
class McpToolInfo:
    name: str
    description: str
    input_schema: dict


@dataclass(frozen=True)
class McpResourceInfo:
    uri: str
    name: str
    description: str = ""
    mime_type: str = ""


@dataclass(frozen=True)
class McpPromptArgument:
    name: str
    description: str = ""
    required: bool = False


@dataclass(frozen=True)
class McpPromptInfo:
    name: str
    description: str = ""
    arguments: tuple = ()


@dataclass(frozen=True)
class McpToolBinding:
    exposed_name: str
    server_id: str
    server_name: str
    tool: McpToolInfo
    kind: str = "tool"
    resource_uri: str = ""
    prompt_name: str = ""


def _required_text(value, label, maximum, *, allow_newline=False):
    if not isinstance(value, str):
        raise McpConfigError("{}必须是文本。".format(label))
    text = value.replace("\x00", "").strip()
    if not text:
        raise McpConfigError("{}不能为空。".format(label))
    if len(text) > maximum:
        raise McpConfigError(
            "{}不能超过 {} 个字符。".format(label, maximum))
    if not allow_newline and ("\r" in text or "\n" in text):
        raise McpConfigError("{}不能包含换行。".format(label))
    return text


def _string_map(value, label, *, key_pattern, maximum_items):
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise McpConfigError("{}必须是键值对象。".format(label))
    if len(value) > maximum_items:
        raise McpConfigError(
            "{}最多 {} 项。".format(label, maximum_items))
    result = {}
    for raw_key, raw_value in value.items():
        if not isinstance(raw_key, str) or not isinstance(raw_value, str):
            raise McpConfigError(
                "{}的键和值都必须是文本。".format(label))
        key = raw_key.strip()
        item = raw_value.replace("\x00", "").strip()
        if not key_pattern.match(key):
            raise McpConfigError(
                "{}包含无效名称：{}。".format(label, key))
        if "\r" in item or "\n" in item:
            raise McpConfigError(
                "{}的值不能包含换行。".format(label))
        if len(item) > MCP_MAX_ARG_CHARS:
            raise McpConfigError(
                "{}的值不能超过 {} 个字符。".format(
                    label, MCP_MAX_ARG_CHARS))
        result[key] = item
    return result


def generate_server_id(name, existing_ids=()):
    existing = {str(item or "") for item in (existing_ids or ())}
    base = _TOOL_NAME_SAFE_RE.sub(
        "-", str(name or "").strip().lower()).strip("-_")
    base = re.sub(r"-{2,}", "-", base)[:20].strip("-_")
    candidate = base or uuid.uuid4().hex[:8]
    if candidate not in existing:
        return candidate
    for _attempt in range(16):
        suffix = uuid.uuid4().hex[:4]
        trimmed = (base[:16] or "mcp").rstrip("-_")
        candidate = "{}-{}".format(trimmed, suffix)
        if candidate not in existing:
            return candidate
    return uuid.uuid4().hex[:12]


def normalize_mcp_server_config(data, *, existing_id=""):
    if isinstance(data, McpServerConfig):
        data = data.to_dict()
    if not isinstance(data, dict):
        raise McpConfigError("MCP 服务器配置必须是对象。")
    allowed = {
        "id", "name", "transport", "enabled", "command", "args",
        "env", "url", "headers", "timeout",
    }
    unknown = set(data) - allowed
    if unknown:
        raise McpConfigError(
            "MCP 服务器配置包含未知字段：{}。".format(
                "、".join(sorted(unknown))))
    name = _required_text(data.get("name"), "服务器名称", 60)
    raw_id = str(data.get("id") or existing_id or "").strip().lower()
    if raw_id:
        if not _SERVER_ID_RE.match(raw_id):
            raise McpConfigError(
                "服务器 ID 只能包含小写字母、数字、下划线和连字符。")
        server_id = raw_id
    else:
        server_id = uuid.uuid4().hex[:12]
    transport = str(
        data.get("transport") or MCP_TRANSPORT_STDIO).strip().lower()
    if transport not in MCP_TRANSPORTS:
        raise McpConfigError("MCP 传输方式只能是 stdio 或 http。")
    enabled = data.get("enabled", True)
    if not isinstance(enabled, bool):
        raise McpConfigError("enabled 必须是布尔值。")
    timeout_value = data.get("timeout", MCP_DEFAULT_TIMEOUT)
    if isinstance(timeout_value, bool):
        raise McpConfigError("服务器超时必须是数字。")
    try:
        timeout = float(timeout_value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise McpConfigError("服务器超时必须是数字。") from exc
    if not MCP_MIN_TIMEOUT <= timeout <= MCP_MAX_TIMEOUT:
        raise McpConfigError(
            "服务器超时必须在 {} 到 {} 秒之间。".format(
                int(MCP_MIN_TIMEOUT), int(MCP_MAX_TIMEOUT)))

    command = ""
    args = ()
    env = {}
    url = ""
    headers = {}
    if transport == MCP_TRANSPORT_STDIO:
        command = _required_text(
            data.get("command"), "启动命令", 512)
        raw_args = data.get("args") or []
        if not isinstance(raw_args, (list, tuple)):
            raise McpConfigError("启动参数必须是数组。")
        if len(raw_args) > MCP_MAX_ARGS:
            raise McpConfigError(
                "启动参数最多 {} 项。".format(MCP_MAX_ARGS))
        cleaned_args = []
        for index, item in enumerate(raw_args, start=1):
            if not isinstance(item, str):
                raise McpConfigError(
                    "第 {} 个启动参数必须是文本。".format(index))
            if "\x00" in item or "\r" in item or "\n" in item:
                raise McpConfigError(
                    "第 {} 个启动参数包含无效字符。".format(index))
            if len(item) > MCP_MAX_ARG_CHARS:
                raise McpConfigError(
                    "第 {} 个启动参数不能超过 {} 个字符。".format(
                        index, MCP_MAX_ARG_CHARS))
            cleaned_args.append(item)
        args = tuple(cleaned_args)
        env = _string_map(
            data.get("env"), "环境变量",
            key_pattern=_ENV_KEY_RE, maximum_items=MCP_MAX_ENV)
    else:
        url = _required_text(data.get("url"), "HTTP 地址", 2048)
        if any(char.isspace() for char in url):
            raise McpConfigError("HTTP 地址不能包含空白字符。")
        parsed = urlsplit(url)
        if parsed.scheme.lower() not in {"http", "https"}:
            raise McpConfigError("MCP HTTP 地址必须以 http:// 或 https:// 开头。")
        if not parsed.hostname:
            raise McpConfigError("MCP HTTP 地址缺少主机名。")
        if parsed.username or parsed.password:
            raise McpConfigError(
                "HTTP 地址中不要包含账号或密码，请使用请求头。")
        raw_headers = _string_map(
            data.get("headers"), "请求头",
            key_pattern=_HEADER_NAME_RE,
            maximum_items=MCP_MAX_HEADERS)
        headers = {
            key: value for key, value in raw_headers.items()
            if key.casefold() not in _RESERVED_HEADERS
        }
    return McpServerConfig(
        id=server_id,
        name=name,
        transport=transport,
        enabled=enabled,
        command=command,
        args=args,
        env=env,
        url=url,
        headers=headers,
        timeout=timeout,
    )


def normalize_mcp_tool_info(raw):
    if not isinstance(raw, dict):
        raise McpConfigError("MCP 工具信息必须是对象。")
    name = str(raw.get("name") or "").strip()
    if (
        not name
        or len(name) > 128
        or "\x00" in name
        or any(character.isspace() for character in name)
    ):
        raise McpConfigError("MCP 工具名称无效。")
    description = str(raw.get("description") or "").strip()
    if len(description) > MCP_MAX_TOOL_DESCRIPTION_CHARS:
        description = description[:MCP_MAX_TOOL_DESCRIPTION_CHARS]
    schema = raw.get("inputSchema")
    return McpToolInfo(
        name=name,
        description=description,
        input_schema=normalize_mcp_input_schema(schema),
    )


def normalize_mcp_resource_info(raw):
    if not isinstance(raw, dict):
        raise McpConfigError("MCP 资源信息必须是对象。")
    uri = str(raw.get("uri") or "").strip()
    if (
        not uri
        or len(uri) > 2048
        or "\x00" in uri
        or "\r" in uri
        or "\n" in uri
    ):
        raise McpConfigError("MCP 资源 URI 无效。")
    name = str(raw.get("name") or "").strip() or uri
    if len(name) > 128:
        name = name[:128]
    description = str(raw.get("description") or "").strip()
    if len(description) > 1000:
        description = description[:1000]
    mime_type = str(raw.get("mimeType") or "").strip()
    if "\r" in mime_type or "\n" in mime_type:
        mime_type = ""
    if len(mime_type) > 128:
        mime_type = mime_type[:128]
    return McpResourceInfo(
        uri=uri,
        name=name,
        description=description,
        mime_type=mime_type,
    )


def normalize_mcp_prompt_info(raw):
    if not isinstance(raw, dict):
        raise McpConfigError("MCP 提示词信息必须是对象。")
    name = str(raw.get("name") or "").strip()
    if (
        not name
        or len(name) > 128
        or "\x00" in name
        or any(character.isspace() for character in name)
    ):
        raise McpConfigError("MCP 提示词名称无效。")
    description = str(raw.get("description") or "").strip()
    if len(description) > MCP_MAX_TOOL_DESCRIPTION_CHARS:
        description = description[:MCP_MAX_TOOL_DESCRIPTION_CHARS]
    raw_arguments = raw.get("arguments")
    if not isinstance(raw_arguments, list):
        raw_arguments = []
    arguments = []
    seen = set()
    for item in raw_arguments[:MCP_MAX_PROMPT_ARGUMENTS]:
        if not isinstance(item, dict):
            continue
        argument_name = str(item.get("name") or "").strip()
        if (
            not argument_name
            or len(argument_name) > 64
            or argument_name in seen
            or "\x00" in argument_name
            or any(character.isspace() for character in argument_name)
        ):
            continue
        seen.add(argument_name)
        argument_description = str(
            item.get("description") or "").strip()
        if len(argument_description) > 500:
            argument_description = argument_description[:500]
        arguments.append(McpPromptArgument(
            name=argument_name,
            description=argument_description,
            required=bool(item.get("required")),
        ))
    return McpPromptInfo(
        name=name,
        description=description,
        arguments=tuple(arguments),
    )


def _resource_tool_info(resource):
    parts = [
        "MCP 资源：{}".format(resource.name),
        "URI：{}".format(resource.uri),
    ]
    if resource.mime_type:
        parts.append("类型：{}".format(resource.mime_type))
    if resource.description:
        parts.append(resource.description)
    description = "；".join(parts)
    if len(description) > MCP_MAX_TOOL_DESCRIPTION_CHARS:
        description = description[:MCP_MAX_TOOL_DESCRIPTION_CHARS]
    return McpToolInfo(
        name=resource.name,
        description=description,
        input_schema={
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    )


def _prompt_tool_info(prompt):
    properties = {}
    required = []
    for argument in prompt.arguments:
        properties[argument.name] = {
            "type": "string",
            "description": argument.description,
        }
        if argument.required:
            required.append(argument.name)
    description = (
        "MCP 提示词模板：{}。{}".format(
            prompt.name,
            prompt.description or "调用后返回模板消息。")
    )
    if len(description) > MCP_MAX_TOOL_DESCRIPTION_CHARS:
        description = description[:MCP_MAX_TOOL_DESCRIPTION_CHARS]
    schema = {
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
    }
    if required:
        schema["required"] = required
    return McpToolInfo(
        name=prompt.name,
        description=description,
        input_schema=schema,
    )


def _token_slug(value, fallback="item", maximum=40):
    raw = str(value or "")
    slug = _TOOL_NAME_SAFE_RE.sub("_", raw).strip("_")
    slug = re.sub(r"_+", "_", slug)[:maximum].strip("_")
    if not slug and raw.strip():
        slug = "h_{}".format(
            hashlib.sha1(raw.encode("utf-8")).hexdigest()[:8])
    return slug or fallback


def normalize_mcp_input_schema(schema):
    if not isinstance(schema, dict):
        return {"type": "object", "properties": {}}
    try:
        cleaned = json.loads(json.dumps(
            schema, ensure_ascii=False, default=str))
    except (TypeError, ValueError):
        return {"type": "object", "properties": {}}
    if not isinstance(cleaned, dict):
        return {"type": "object", "properties": {}}
    schema_type = cleaned.get("type")
    if schema_type not in (None, "object"):
        return {"type": "object", "properties": {}}
    cleaned["type"] = "object"
    return cleaned


def validate_mcp_arguments(schema, arguments):
    """校验 MCP 工具参数，覆盖常见 JSON Schema 子集并限制体积。"""

    if not isinstance(arguments, dict):
        return "参数必须是 JSON 对象。"
    try:
        encoded = json.dumps(
            arguments, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError):
        return "参数必须是可序列化的 JSON 对象。"
    if len(encoded) > MCP_MAX_ARGUMENT_JSON_CHARS:
        return "参数体积超过 {} 个字符限制。".format(
            MCP_MAX_ARGUMENT_JSON_CHARS)
    return _validate_schema_value(
        normalize_mcp_input_schema(schema), arguments, "$", 0)


def _type_matches(expected, value):
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
        )
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "null":
        return value is None
    return True


def _validate_schema_value(schema, value, path, depth):
    if depth > MCP_MAX_SCHEMA_DEPTH:
        return "参数嵌套层数超过限制。"
    if not isinstance(schema, dict):
        return ""
    expected = schema.get("type")
    expected_types = (
        list(expected) if isinstance(expected, list) else
        ([expected] if isinstance(expected, str) else [])
    )
    if expected_types and not any(
            _type_matches(item, value) for item in expected_types):
        return "{} 的类型应为 {}。".format(
            path, " 或 ".join(str(item) for item in expected_types))
    if isinstance(schema.get("enum"), list):
        enum_values = schema["enum"]
        if not any(
            type(value) is type(item) and value == item
            for item in enum_values
        ):
            return "{} 不在允许的枚举值中。".format(path)
    if isinstance(value, str):
        minimum = schema.get("minLength")
        maximum = schema.get("maxLength")
        if isinstance(minimum, int) and len(value) < minimum:
            return "{} 长度不能小于 {}。".format(path, minimum)
        if isinstance(maximum, int) and len(value) > maximum:
            return "{} 长度不能超过 {}。".format(path, maximum)
        pattern = schema.get("pattern")
        if isinstance(pattern, str) and len(pattern) <= 200:
            try:
                if re.search(pattern, value) is None:
                    return "{} 格式不匹配。".format(path)
            except re.error:
                pass
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        minimum = schema.get("minimum")
        maximum = schema.get("maximum")
        if isinstance(minimum, (int, float)) and value < minimum:
            return "{} 不能小于 {}。".format(path, minimum)
        if isinstance(maximum, (int, float)) and value > maximum:
            return "{} 不能大于 {}。".format(path, maximum)
    elif isinstance(value, dict):
        properties = schema.get("properties")
        properties = properties if isinstance(properties, dict) else {}
        required = schema.get("required")
        if isinstance(required, list):
            for key in required:
                if isinstance(key, str) and key not in value:
                    return "{} 缺少必填字段 {}。".format(path, key)
        if schema.get("additionalProperties") is False:
            unknown = [
                key for key in value
                if isinstance(properties, dict) and key not in properties
            ]
            if unknown:
                return "{} 包含未知字段 {}。".format(
                    path, "、".join(sorted(str(item) for item in unknown)))
        for key, item in value.items():
            child_schema = (
                properties.get(key) if isinstance(properties, dict)
                else None)
            if child_schema is not None:
                error = _validate_schema_value(
                    child_schema, item,
                    "{}.{}".format(path, key), depth + 1)
                if error:
                    return error
    elif isinstance(value, list):
        minimum = schema.get("minItems")
        maximum = schema.get("maxItems")
        if isinstance(minimum, int) and len(value) < minimum:
            return "{} 至少需要 {} 项。".format(path, minimum)
        if isinstance(maximum, int) and len(value) > maximum:
            return "{} 最多允许 {} 项。".format(path, maximum)
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for index, item in enumerate(value):
                error = _validate_schema_value(
                    item_schema, item,
                    "{}[{}]".format(path, index), depth + 1)
                if error:
                    return error
    return ""


class McpServerStore:
    """读取和原子写入本地 MCP 配置与工具目录缓存。"""

    def __init__(self, path):
        self.path = Path(path)

    def load(self):
        servers, catalog, _resources, _prompts = self.load_full()
        return servers, catalog

    def load_full(self):
        if not self.path.exists():
            return [], {}, {}, {}
        try:
            payload = json.loads(
                self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return [], {}, {}, {}
        if not isinstance(payload, dict):
            return [], {}, {}, {}
        servers = []
        seen = set()
        raw_servers = payload.get("servers")
        if isinstance(raw_servers, list):
            for item in raw_servers:
                try:
                    config = normalize_mcp_server_config(item)
                except McpConfigError:
                    continue
                if config.id in seen:
                    continue
                seen.add(config.id)
                servers.append(config)
        catalog = {}
        resources = {}
        prompts = {}
        raw_catalog = payload.get("catalog")
        if isinstance(raw_catalog, dict):
            for server_id in seen:
                entry = raw_catalog.get(server_id)
                if not isinstance(entry, dict):
                    continue
                raw_tools = entry.get("tools")
                if not isinstance(raw_tools, list):
                    raw_tools = []
                tools = []
                for raw_tool in raw_tools[:MCP_MAX_TOOLS_PER_SERVER]:
                    try:
                        tools.append(normalize_mcp_tool_info(raw_tool))
                    except McpConfigError:
                        continue
                catalog[server_id] = tools
                raw_resources = entry.get("resources")
                if not isinstance(raw_resources, list):
                    raw_resources = []
                resource_items = []
                for raw_resource in raw_resources[
                        :MCP_MAX_RESOURCES_PER_SERVER]:
                    try:
                        resource_items.append(
                            normalize_mcp_resource_info(raw_resource))
                    except McpConfigError:
                        continue
                resources[server_id] = resource_items
                raw_prompts = entry.get("prompts")
                if not isinstance(raw_prompts, list):
                    raw_prompts = []
                prompt_items = []
                for raw_prompt in raw_prompts[:MCP_MAX_PROMPTS_PER_SERVER]:
                    try:
                        prompt_items.append(
                            normalize_mcp_prompt_info(raw_prompt))
                    except McpConfigError:
                        continue
                prompts[server_id] = prompt_items
        return servers, catalog, resources, prompts

    def save(self, servers, catalog, resources=None, prompts=None):
        resources = resources or {}
        prompts = prompts or {}
        server_ids = {config.id for config in servers}
        cache_ids = (
            set(catalog) | set(resources) | set(prompts)
        ) & server_ids
        payload = {
            "schema": MCP_CONFIG_SCHEMA,
            "servers": [
                config.to_dict() for config in servers
            ],
            "catalog": {
                server_id: {
                    "updated_at": time.time(),
                    "tools": [
                        {
                            "name": tool.name,
                            "description": tool.description,
                            "inputSchema": tool.input_schema,
                        }
                        for tool in catalog.get(server_id, [])[
                            :MCP_MAX_TOOLS_PER_SERVER]
                    ],
                    "resources": [
                        {
                            "uri": resource.uri,
                            "name": resource.name,
                            "description": resource.description,
                            "mimeType": resource.mime_type,
                        }
                        for resource in resources.get(server_id, [])[
                            :MCP_MAX_RESOURCES_PER_SERVER]
                    ],
                    "prompts": [
                        {
                            "name": prompt.name,
                            "description": prompt.description,
                            "arguments": [
                                {
                                    "name": argument.name,
                                    "description": argument.description,
                                    "required": bool(argument.required),
                                }
                                for argument in prompt.arguments
                            ],
                        }
                        for prompt in prompts.get(server_id, [])[
                            :MCP_MAX_PROMPTS_PER_SERVER]
                    ],
                }
                for server_id in sorted(cache_ids)
            },
        }
        target = self.path
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = ""
        try:
            with tempfile.NamedTemporaryFile(
                    "w", encoding="utf-8", newline="\n",
                    delete=False, dir=str(target.parent),
                    suffix=".tmp") as handle:
                temporary = handle.name
                json.dump(payload, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
            Path(temporary).replace(target)
            temporary = ""
        except OSError as exc:
            raise McpError("保存 MCP 配置失败：{}".format(exc)) from exc
        finally:
            if temporary:
                try:
                    Path(temporary).unlink()
                except OSError:
                    pass


class StdioMcpClient:
    """运行本地 MCP 服务器子进程，使用换行分隔的 JSON-RPC 2.0。"""

    def __init__(self, config):
        self.config = config
        self._process = None
        self._start_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._pending_lock = threading.Lock()
        self._pending = {}
        self._next_id = 0
        self._closed = False
        self._stderr_lines = deque(maxlen=MCP_MAX_STDERR_LINES)
        self._reader = None
        self._stderr_reader = None

    def start(self):
        with self._start_lock:
            if self._process is not None and self._closed:
                raise McpError("MCP 服务器连接已关闭。")
            if self._process is not None:
                return
            environment = os.environ.copy()
            environment.update(dict(self.config.env))
            creationflags = (
                getattr(subprocess, "CREATE_NO_WINDOW", 0)
                if os.name == "nt" else 0
            )
            try:
                process = subprocess.Popen(
                    [self.config.command, *self.config.args],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    env=environment,
                    bufsize=0,
                    creationflags=creationflags,
                )
            except (OSError, ValueError) as exc:
                raise McpError(
                    "无法启动 MCP 服务器“{}”：{}".format(
                        self.config.name, exc)) from exc
            self._process = process
            self._closed = False
            self._reader = threading.Thread(
                target=self._read_stdout,
                name="anhu-mcp-stdout",
                daemon=True,
            )
            self._stderr_reader = threading.Thread(
                target=self._read_stderr,
                name="anhu-mcp-stderr",
                daemon=True,
            )
            self._reader.start()
            self._stderr_reader.start()

    def _stderr_tail(self):
        text = " | ".join(self._stderr_lines)
        return text[-800:]

    def _read_stderr(self):
        process = self._process
        stream = getattr(process, "stderr", None)
        if stream is None:
            return
        try:
            for raw_line in iter(stream.readline, b""):
                line = raw_line.decode("utf-8", errors="replace").strip()
                if line:
                    self._stderr_lines.append(line[:500])
        except (OSError, ValueError):
            return

    def _read_stdout(self):
        process = self._process
        stream = getattr(process, "stdout", None)
        if stream is None:
            self._fail_pending("MCP 服务器没有标准输出。")
            return
        try:
            for raw_line in iter(stream.readline, b""):
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                try:
                    payload = json.loads(line)
                except json.JSONDecodeError:
                    continue
                self._dispatch_message(payload)
        except (OSError, ValueError):
            pass
        finally:
            self._fail_pending("MCP 服务器已退出。")

    def _dispatch_message(self, payload):
        if isinstance(payload, list):
            for item in payload:
                self._dispatch_message(item)
            return
        if not isinstance(payload, dict):
            return
        if "method" in payload and "id" in payload:
            try:
                self._write_message({
                    "jsonrpc": "2.0",
                    "id": payload.get("id"),
                    "error": {
                        "code": -32601,
                        "message": "Method not supported by host",
                    },
                })
            except McpError:
                pass
            return
        if "id" in payload and (
                "result" in payload or "error" in payload):
            with self._pending_lock:
                waiter = self._pending.get(str(payload.get("id")))
            if waiter is not None:
                waiter.put(payload)

    def _fail_pending(self, message):
        with self._pending_lock:
            waiters = list(self._pending.values())
        for waiter in waiters:
            try:
                waiter.put_nowait({
                    "error": {"message": message},
                })
            except queue.Full:
                pass

    def _write_message(self, message):
        process = self._process
        if (
            self._closed
            or process is None
            or process.poll() is not None
            or process.stdin is None
        ):
            detail = self._stderr_tail()
            raise McpError(
                "MCP 服务器未运行{}。".format(
                    "：" + detail if detail else ""))
        data = (
            json.dumps(message, ensure_ascii=False,
                       separators=(",", ":")) + "\n"
        ).encode("utf-8")
        with self._write_lock:
            try:
                process.stdin.write(data)
                process.stdin.flush()
            except (OSError, ValueError) as exc:
                raise McpError(
                    "写入 MCP 服务器失败：{}".format(exc)) from exc

    def _request(self, method, params=None, *, timeout=None, cancel_event=None):
        self.start()
        with self._pending_lock:
            self._next_id += 1
            request_id = self._next_id
        message = {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": str(method),
        }
        if params is not None:
            message["params"] = params
        waiter = queue.Queue(maxsize=1)
        key = str(request_id)
        with self._pending_lock:
            self._pending[key] = waiter
        try:
            self._write_message(message)
            deadline = time.monotonic() + float(
                timeout if timeout is not None else self.config.timeout)
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    raise McpCancelledError("MCP 工具调用已取消。")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    detail = self._stderr_tail()
                    raise McpError(
                        "MCP 服务器响应超时{}。".format(
                            "：" + detail if detail else ""))
                try:
                    response = waiter.get(
                        timeout=min(0.05, remaining))
                except queue.Empty:
                    continue
                error = response.get("error")
                if error:
                    if isinstance(error, dict):
                        detail = str(
                            error.get("message")
                            or error.get("code") or "未知错误")
                    else:
                        detail = str(error)
                    raise McpError("MCP 服务器返回错误：{}".format(detail))
                return response.get("result")
        finally:
            with self._pending_lock:
                self._pending.pop(key, None)

    def _notify(self, method, params=None, *, cancel_event=None):
        if cancel_event is not None and cancel_event.is_set():
            raise McpCancelledError("MCP 工具调用已取消。")
        self.start()
        message = {
            "jsonrpc": "2.0",
            "method": str(method),
        }
        if params is not None:
            message["params"] = params
        self._write_message(message)

    def request(self, method, params=None, *, cancel_event=None):
        return self._request(
            method, params, cancel_event=cancel_event)

    def notify(self, method, params=None, *, cancel_event=None):
        self._notify(method, params, cancel_event=cancel_event)

    def cancel(self):
        self.close()

    def close(self):
        with self._start_lock:
            self._closed = True
            process = self._process
            self._process = None
        self._fail_pending("MCP 服务器连接已关闭。")
        if process is None:
            return
        try:
            if process.stdin is not None:
                process.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=1.0)
        except (OSError, subprocess.TimeoutExpired):
            pass
        for stream in (process.stdout, process.stderr):
            try:
                if stream is not None:
                    stream.close()
            except (OSError, ValueError):
                pass


class HttpMcpClient:
    """通过 Streamable HTTP JSON-RPC 连接远程或本地 MCP 服务。"""

    def __init__(self, config):
        self.config = config
        self._client = httpx.Client(
            timeout=httpx.Timeout(
                config.timeout, connect=min(10.0, config.timeout)),
            follow_redirects=False,
        )
        self._session_id = ""
        self._next_id = 0
        self._lock = threading.Lock()
        self._closed = False

    def _headers(self):
        headers = {
            key: value for key, value in dict(self.config.headers).items()
            if key.casefold() not in _RESERVED_HEADERS
        }
        headers["Content-Type"] = "application/json"
        headers["Accept"] = "application/json, text/event-stream"
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        return headers

    @staticmethod
    def _matching_response(payload, request_id):
        if isinstance(payload, list):
            for item in payload:
                if (
                    isinstance(item, dict)
                    and str(item.get("id")) == str(request_id)
                    and ("result" in item or "error" in item)
                ):
                    return item
            return None
        if (
            isinstance(payload, dict)
            and str(payload.get("id")) == str(request_id)
            and ("result" in payload or "error" in payload)
        ):
            return payload
        return None

    @staticmethod
    def _raise_rpc_error(response):
        error = response.get("error")
        if not error:
            return
        if isinstance(error, dict):
            detail = str(
                error.get("message") or error.get("code") or "未知错误")
        else:
            detail = str(error)
        raise McpError("MCP HTTP 服务器返回错误：{}".format(detail))

    def _send(self, message, *, expect_response,
              cancel_event=None):
        if cancel_event is not None and cancel_event.is_set():
            raise McpCancelledError("MCP 工具调用已取消。")
        request_id = message.get("id")
        timeout = self.config.timeout
        request_timeout = httpx.Timeout(
            timeout, connect=min(10.0, timeout))
        try:
            with self._client.stream(
                    "POST",
                    self.config.url,
                    headers=self._headers(),
                    json=message,
                    timeout=request_timeout) as response:
                session_id = response.headers.get("mcp-session-id")
                if session_id:
                    self._session_id = str(session_id).strip()
                if response.status_code >= 400:
                    raw_error = bytes(response.read()).decode(
                        "utf-8", errors="replace")[:1200]
                    raise McpError(
                        "MCP HTTP 服务器返回 {}：{}".format(
                            response.status_code,
                            raw_error.strip()
                            or response.reason_phrase or "请求失败"))
                if not expect_response:
                    return None
                if response.status_code in {202, 204}:
                    raise McpError("MCP HTTP 服务器没有返回响应内容。")
                content_type = response.headers.get(
                    "content-type", "").lower()
                if "text/event-stream" in content_type:
                    data_lines = []
                    for raw_line in response.iter_lines():
                        if (
                            cancel_event is not None
                            and cancel_event.is_set()
                        ):
                            raise McpCancelledError(
                                "MCP 工具调用已取消。")
                        line = (
                            raw_line.decode("utf-8", errors="replace")
                            if isinstance(raw_line, bytes) else raw_line
                        )
                        line = str(line or "").rstrip("\r\n")
                        if not line:
                            if not data_lines:
                                continue
                            data = "\n".join(data_lines)
                            data_lines = []
                            if data.strip() == "[DONE]":
                                continue
                            try:
                                payload = json.loads(data)
                            except json.JSONDecodeError:
                                continue
                            matched = self._matching_response(
                                payload, request_id)
                            if matched is not None:
                                self._raise_rpc_error(matched)
                                return matched.get("result")
                            continue
                        if line.startswith(":"):
                            continue
                        if line.startswith("data:"):
                            data_lines.append(line[5:].lstrip())
                    if data_lines:
                        data = "\n".join(data_lines)
                        try:
                            payload = json.loads(data)
                        except json.JSONDecodeError:
                            payload = None
                        matched = self._matching_response(
                            payload, request_id)
                        if matched is not None:
                            self._raise_rpc_error(matched)
                            return matched.get("result")
                    raise McpError("MCP HTTP 流没有返回对应响应。")
                raw = bytes(response.read())
                try:
                    payload = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise McpError(
                        "MCP HTTP 响应不是有效 JSON。") from exc
                matched = self._matching_response(payload, request_id)
                if matched is None:
                    raise McpError("MCP HTTP 响应缺少对应请求结果。")
                self._raise_rpc_error(matched)
                return matched.get("result")
        except McpError:
            raise
        except httpx.TimeoutException as exc:
            raise McpError(
                "MCP HTTP 请求超时（{} 秒）。".format(
                    int(timeout))) from exc
        except httpx.HTTPError as exc:
            raise McpError(
                "无法连接 MCP HTTP 服务器：{}".format(exc)) from exc

    def request(self, method, params=None, *, cancel_event=None):
        with self._lock:
            self._next_id += 1
            request_id = self._next_id
        message = {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": str(method),
        }
        if params is not None:
            message["params"] = params
        return self._send(
            message, expect_response=True, cancel_event=cancel_event)

    def notify(self, method, params=None, *, cancel_event=None):
        message = {
            "jsonrpc": "2.0",
            "method": str(method),
        }
        if params is not None:
            message["params"] = params
        return self._send(
            message, expect_response=False, cancel_event=cancel_event)

    def cancel(self):
        try:
            self._client.close()
        except Exception:
            pass

    def close(self):
        if self._closed:
            return
        self._closed = True
        if self._session_id:
            try:
                headers = self._headers()
                self._client.request(
                    "DELETE", self.config.url, headers=headers,
                    timeout=2.0)
            except Exception:
                pass
        try:
            self._client.close()
        except Exception:
            pass


def _default_client_factory(config):
    if config.transport == MCP_TRANSPORT_HTTP:
        return HttpMcpClient(config)
    return StdioMcpClient(config)


def exposed_tool_name(server_id, tool_name):
    safe_server = _TOOL_NAME_SAFE_RE.sub("_", str(server_id or ""))[:20]
    safe_tool = _TOOL_NAME_SAFE_RE.sub("_", str(tool_name or ""))
    raw = "{}__{}".format(str(server_id or ""), str(tool_name or ""))
    changed = (
        safe_tool != str(tool_name or "")
        or len(safe_server) != len(str(server_id or ""))
    )
    base = "{}{}__{}".format(
        MCP_TOOL_PREFIX, safe_server or "server", safe_tool or "tool")
    if changed or len(base) > 64:
        digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:8]
        available = max(8, 64 - len(MCP_TOOL_PREFIX) - len(digest) - 1)
        prefix = base[len(MCP_TOOL_PREFIX):]
        if len(prefix) > available:
            prefix = prefix[:available].rstrip("_")
        base = "{}{}_{}".format(
            MCP_TOOL_PREFIX, prefix, digest)
    return base


class McpManager:
    """管理 MCP 服务器配置、工具目录缓存和工具调用。"""

    def __init__(self, config_path, *, client_factory=None):
        self._store = McpServerStore(config_path)
        self._client_factory = (
            client_factory or _default_client_factory)
        self._lock = threading.RLock()
        self._servers = []
        self._catalog = {}
        self._resources = {}
        self._prompts = {}
        self._clients = {}
        self._server_locks = {}
        self._bindings = {}
        self._errors = {}
        self._warnings = {}
        self._health = {}
        self._closed = False
        self.reload()

    def reload(self):
        with self._lock:
            old_clients = list(self._clients.values())
            self._clients = {}
            (
                servers, catalog, resources, prompts,
            ) = self._store.load_full()
            self._servers = servers
            self._catalog = catalog
            self._resources = resources
            self._prompts = prompts
            self._bindings = {}
            self._errors = {}
            self._warnings = {}
            self._health = {}
            self._closed = False
            self._rebuild_bindings_locked()
        for client in old_clients:
            try:
                client.close()
            except Exception:
                pass

    def _persist_locked(self):
        self._store.save(
            self._servers,
            self._catalog,
            self._resources,
            self._prompts,
        )

    def _server_lock(self, server_id):
        with self._lock:
            lock = self._server_locks.get(server_id)
            if lock is None:
                lock = threading.Lock()
                self._server_locks[server_id] = lock
            return lock

    def _close_client_locked(self, server_id):
        client = self._clients.pop(server_id, None)
        if client is not None:
            try:
                client.close()
            except Exception:
                pass

    def _rebuild_bindings_locked(self):
        bindings = {}
        used = set()
        entries = []
        for server in self._servers:
            if not server.enabled:
                continue
            for tool in self._catalog.get(server.id, []):
                entries.append((
                    server, "tool", tool.name, tool, "", "",
                ))
            for resource in self._resources.get(server.id, []):
                entries.append((
                    server,
                    "resource",
                    "resource_{}".format(_token_slug(
                        resource.name or resource.uri,
                        "resource",
                    )),
                    _resource_tool_info(resource),
                    resource.uri,
                    "",
                ))
            for prompt in self._prompts.get(server.id, []):
                entries.append((
                    server,
                    "prompt",
                    "prompt_{}".format(_token_slug(
                        prompt.name, "prompt")),
                    _prompt_tool_info(prompt),
                    "",
                    prompt.name,
                ))
        kind_order = {"tool": 0, "resource": 1, "prompt": 2}
        entries.sort(
            key=lambda item: (
                item[0].id, kind_order.get(item[1], 9),
                item[2], item[4], item[5]))
        for server, kind, raw_name, tool, resource_uri, prompt_name in entries:
            base = exposed_tool_name(server.id, raw_name)
            exposed = base
            index = 2
            while exposed in used:
                suffix = "_{}".format(index)
                exposed = base[:64 - len(suffix)] + suffix
                index += 1
            used.add(exposed)
            bindings[exposed] = McpToolBinding(
                exposed_name=exposed,
                server_id=server.id,
                server_name=server.name,
                tool=tool,
                kind=kind,
                resource_uri=resource_uri,
                prompt_name=prompt_name,
            )
        self._bindings = bindings

    def _server_by_id_locked(self, server_id):
        for server in self._servers:
            if server.id == server_id:
                return server
        return None

    def servers(self):
        with self._lock:
            return list(self._servers)

    def server(self, server_id):
        with self._lock:
            return self._server_by_id_locked(str(server_id or ""))

    def catalog_tools(self, server_id):
        with self._lock:
            return list(self._catalog.get(str(server_id or ""), []))

    def catalog_resources(self, server_id):
        with self._lock:
            return list(self._resources.get(str(server_id or ""), []))

    def catalog_prompts(self, server_id):
        with self._lock:
            return list(self._prompts.get(str(server_id or ""), []))

    def last_error(self, server_id):
        with self._lock:
            return str(self._errors.get(str(server_id or ""), ""))

    def warnings(self, server_id):
        with self._lock:
            return list(self._warnings.get(str(server_id or ""), ()))

    def health(self, server_id):
        with self._lock:
            stored = self._health.get(str(server_id or ""))
            return dict(stored) if stored else {}

    def save_server(self, config, *, refresh=False):
        normalized = normalize_mcp_server_config(config)
        should_refresh = False
        with self._lock:
            existing = self._server_by_id_locked(normalized.id)
            if existing is None:
                existing_ids = {
                    item.id for item in self._servers
                }
                if normalized.id in existing_ids:
                    normalized.id = generate_server_id(
                        normalized.name, existing_ids)
            connection_changed = (
                existing is None
                or existing.transport != normalized.transport
                or existing.command != normalized.command
                or existing.args != normalized.args
                or existing.env != normalized.env
                or existing.url != normalized.url
                or existing.headers != normalized.headers
                or existing.timeout != normalized.timeout
            )
            if existing is None:
                self._servers.append(normalized)
            else:
                self._servers = [
                    normalized if item.id == normalized.id else item
                    for item in self._servers
                ]
            if connection_changed or not normalized.enabled:
                self._close_client_locked(normalized.id)
                self._catalog.pop(normalized.id, None)
                self._resources.pop(normalized.id, None)
                self._prompts.pop(normalized.id, None)
                self._warnings.pop(normalized.id, None)
                self._health.pop(normalized.id, None)
            self._errors.pop(normalized.id, None)
            self._rebuild_bindings_locked()
            self._persist_locked()
            should_refresh = bool(refresh and normalized.enabled)
        if should_refresh:
            self.refresh_server(normalized.id)
        return normalized

    def delete_server(self, server_id):
        server_id = str(server_id or "")
        with self._lock:
            before = len(self._servers)
            self._servers = [
                item for item in self._servers
                if item.id != server_id
            ]
            if len(self._servers) == before:
                return False
            self._close_client_locked(server_id)
            self._catalog.pop(server_id, None)
            self._resources.pop(server_id, None)
            self._prompts.pop(server_id, None)
            self._errors.pop(server_id, None)
            self._warnings.pop(server_id, None)
            self._health.pop(server_id, None)
            self._rebuild_bindings_locked()
            self._persist_locked()
            return True

    def _handshake(self, client, server):
        result = client.request(
            "initialize",
            {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {
                    "name": "AnhuToolbox",
                    "version": "1.0",
                },
            },
        )
        if not isinstance(result, dict):
            raise McpError("MCP 初始化响应格式无效。")
        client.notify("notifications/initialized", {})
        return result

    def _fetch_tools(self, client):
        tools = []
        cursor = ""
        seen_cursors = set()
        for _page in range(MCP_MAX_TOOL_PAGES):
            params = {"cursor": cursor} if cursor else {}
            result = client.request("tools/list", params)
            if not isinstance(result, dict):
                raise McpError("MCP tools/list 响应格式无效。")
            raw_tools = result.get("tools")
            if not isinstance(raw_tools, list):
                raw_tools = []
            for raw in raw_tools:
                try:
                    tools.append(normalize_mcp_tool_info(raw))
                except McpConfigError:
                    continue
                if len(tools) >= MCP_MAX_TOOLS_PER_SERVER:
                    break
            next_cursor = result.get("nextCursor")
            if (
                not isinstance(next_cursor, str)
                or not next_cursor
                or next_cursor in seen_cursors
                or len(tools) >= MCP_MAX_TOOLS_PER_SERVER
            ):
                break
            seen_cursors.add(next_cursor)
            cursor = next_cursor
        return tools

    def _fetch_paginated_items(
            self, client, method, result_key, normalizer, limit):
        items = []
        cursor = ""
        seen_cursors = set()
        for _page in range(MCP_MAX_TOOL_PAGES):
            params = {"cursor": cursor} if cursor else {}
            result = client.request(method, params)
            if not isinstance(result, dict):
                raise McpError(
                    "MCP {} 响应格式无效。".format(method))
            raw_items = result.get(result_key)
            if not isinstance(raw_items, list):
                raw_items = []
            for raw in raw_items:
                try:
                    items.append(normalizer(raw))
                except McpConfigError:
                    continue
                if len(items) >= limit:
                    break
            next_cursor = result.get("nextCursor")
            if (
                not isinstance(next_cursor, str)
                or not next_cursor
                or next_cursor in seen_cursors
                or len(items) >= limit
            ):
                break
            seen_cursors.add(next_cursor)
            cursor = next_cursor
        return items

    def _fetch_resources(self, client):
        return self._fetch_paginated_items(
            client,
            "resources/list",
            "resources",
            normalize_mcp_resource_info,
            MCP_MAX_RESOURCES_PER_SERVER,
        )

    def _fetch_prompts(self, client):
        return self._fetch_paginated_items(
            client,
            "prompts/list",
            "prompts",
            normalize_mcp_prompt_info,
            MCP_MAX_PROMPTS_PER_SERVER,
        )

    def refresh_server(self, server_id):
        server_id = str(server_id or "")
        with self._lock:
            server = self._server_by_id_locked(server_id)
            if server is None:
                raise McpError("MCP 服务器不存在。")
        started = time.monotonic()
        client = None
        tool_lock = self._server_lock(server_id)
        with tool_lock:
            try:
                client = self._client_factory(server)
                handshake = self._handshake(client, server)
                tools = self._fetch_tools(client)
                capabilities = (
                    handshake.get("capabilities")
                    if isinstance(handshake, dict) else {}
                )
                capabilities = (
                    capabilities
                    if isinstance(capabilities, dict) else {}
                )
                resources = []
                prompts = []
                warnings = []
                if isinstance(capabilities.get("resources"), dict):
                    try:
                        resources = self._fetch_resources(client)
                    except McpError as exc:
                        warnings.append(
                            "资源目录读取失败：{}".format(exc))
                if isinstance(capabilities.get("prompts"), dict):
                    try:
                        prompts = self._fetch_prompts(client)
                    except McpError as exc:
                        warnings.append(
                            "提示词目录读取失败：{}".format(exc))
            except Exception as exc:
                if client is not None:
                    try:
                        client.close()
                    except Exception:
                        pass
                message = str(exc).strip() or exc.__class__.__name__
                elapsed_ms = int(
                    (time.monotonic() - started) * 1000)
                with self._lock:
                    self._errors[server_id] = message
                    self._warnings.pop(server_id, None)
                    self._health[server_id] = {
                        "ok": False,
                        "elapsed_ms": elapsed_ms,
                        "tool_count": 0,
                        "resource_count": 0,
                        "prompt_count": 0,
                        "checked_at": time.time(),
                        "error": message,
                    }
                if isinstance(exc, McpError):
                    raise
                raise McpError(message) from exc
            elapsed_ms = int((time.monotonic() - started) * 1000)
            with self._lock:
                old_client = self._clients.get(server_id)
                self._clients[server_id] = client
                self._catalog[server_id] = tools
                self._resources[server_id] = resources
                self._prompts[server_id] = prompts
                self._warnings[server_id] = warnings
                self._errors.pop(server_id, None)
                self._health[server_id] = {
                    "ok": True,
                    "elapsed_ms": elapsed_ms,
                    "tool_count": len(tools),
                    "resource_count": len(resources),
                    "prompt_count": len(prompts),
                    "checked_at": time.time(),
                    "error": "",
                }
                self._rebuild_bindings_locked()
                try:
                    self._persist_locked()
                except McpError as exc:
                    self._errors[server_id] = str(exc)
        if old_client is not None and old_client is not client:
            try:
                old_client.close()
            except Exception:
                pass
        return list(tools)

    def test_connection(self, server_id):
        server_id = str(server_id or "")
        if self.server(server_id) is None:
            return {
                "ok": False,
                "elapsed_ms": 0,
                "tool_count": 0,
                "resource_count": 0,
                "prompt_count": 0,
                "checked_at": time.time(),
                "error": "MCP 服务器不存在。",
            }
        try:
            self.refresh_server(server_id)
        except Exception as exc:
            health = self.health(server_id)
            if health:
                return health
            return {
                "ok": False,
                "elapsed_ms": 0,
                "tool_count": 0,
                "resource_count": 0,
                "prompt_count": 0,
                "checked_at": time.time(),
                "error": str(exc),
            }
        return self.health(server_id)

    def diagnostics(self, server_id):
        server_id = str(server_id or "")
        with self._lock:
            server = self._server_by_id_locked(server_id)
            if server is None:
                return {}
            return {
                "id": server.id,
                "name": server.name,
                "transport": server.transport,
                "enabled": bool(server.enabled),
                "endpoint": (
                    server.url
                    if server.transport == MCP_TRANSPORT_HTTP
                    else " ".join(
                        (server.command, *server.args)).strip()
                ),
                "tool_count": len(self._catalog.get(server_id, ())),
                "resource_count": len(
                    self._resources.get(server_id, ())),
                "prompt_count": len(
                    self._prompts.get(server_id, ())),
                "last_error": str(self._errors.get(server_id, "")),
                "warnings": list(self._warnings.get(server_id, ())),
                "health": dict(self._health.get(server_id) or {}),
            }

    def refresh_all(self):
        with self._lock:
            servers = list(self._servers)
        results = {}
        for server in servers:
            if not server.enabled:
                results[server.id] = {
                    "ok": False, "skipped": True,
                    "tools": 0, "resources": 0, "prompts": 0,
                    "elapsed_ms": 0,
                    "error": "服务器已停用。",
                }
                continue
            try:
                tools = self.refresh_server(server.id)
            except Exception as exc:
                health = self.health(server.id)
                results[server.id] = {
                    "ok": False, "skipped": False,
                    "tools": 0, "resources": 0, "prompts": 0,
                    "elapsed_ms": int(health.get("elapsed_ms") or 0),
                    "error": str(exc),
                }
            else:
                health = self.health(server.id)
                results[server.id] = {
                    "ok": True, "skipped": False,
                    "tools": len(tools),
                    "resources": len(
                        self.catalog_resources(server.id)),
                    "prompts": len(
                        self.catalog_prompts(server.id)),
                    "elapsed_ms": int(health.get("elapsed_ms") or 0),
                    "error": "",
                }
        return results

    def tool_bindings(self):
        with self._lock:
            return list(self._bindings.values())

    def binding(self, exposed_name):
        with self._lock:
            return self._bindings.get(str(exposed_name or ""))

    def tool_schema_map(self):
        with self._lock:
            return {
                name: copy.deepcopy(binding.tool.input_schema)
                for name, binding in self._bindings.items()
            }

    def tool_definitions(self):
        definitions = []
        with self._lock:
            bindings = list(self._bindings.values())
        for binding in bindings:
            description = binding.tool.description or (
                "MCP 服务器 {} 提供的工具 {}。".format(
                    binding.server_name, binding.tool.name))
            if binding.kind == "resource":
                header = (
                    "MCP 资源读取（高风险外部数据；服务器：{}，"
                    "资源：{}）："
                ).format(
                    binding.server_name, binding.tool.name)
            elif binding.kind == "prompt":
                header = (
                    "MCP 提示词（高风险外部内容；服务器：{}，"
                    "模板：{}）："
                ).format(
                    binding.server_name, binding.tool.name)
            else:
                header = (
                    "MCP 工具（高风险外部工具；服务器：{}，工具：{}）："
                ).format(
                    binding.server_name, binding.tool.name)
            full_description = header + description
            if len(full_description) > 1200:
                full_description = full_description[:1200] + "…"
            definitions.append({
                "type": "function",
                "function": {
                    "name": binding.exposed_name,
                    "description": full_description,
                    "parameters": copy.deepcopy(
                        binding.tool.input_schema),
                },
            })
        return definitions

    def _ensure_client(self, server):
        with self._lock:
            if self._closed:
                raise McpError("MCP 管理器已关闭。")
            client = self._clients.get(server.id)
            if client is not None:
                return client
        client = self._client_factory(server)
        try:
            self._handshake(client, server)
        except Exception:
            try:
                client.close()
            except Exception:
                pass
            raise
        with self._lock:
            existing = self._clients.get(server.id)
            if existing is not None:
                try:
                    client.close()
                except Exception:
                    pass
                return existing
            self._clients[server.id] = client
        return client

    def _discard_client(self, server_id, client):
        with self._lock:
            if self._clients.get(server_id) is client:
                self._clients.pop(server_id, None)
        try:
            client.close()
        except Exception:
            pass

    @staticmethod
    def _normalize_call_result(result, server, binding):
        if not isinstance(result, dict):
            raise McpError("MCP tools/call 响应格式无效。")
        is_error = bool(result.get("isError"))
        content = []
        text_parts = []
        raw_content = result.get("content")
        if not isinstance(raw_content, list):
            raw_content = []
        total = 0
        truncated = False
        for item in raw_content[:50]:
            if not isinstance(item, dict):
                continue
            item_type = str(item.get("type") or "unknown")
            if item_type == "text":
                text = str(item.get("text") or "")
                remaining = MCP_MAX_RESULT_CHARS - total
                if remaining <= 0:
                    truncated = True
                    continue
                if len(text) > remaining:
                    text = text[:remaining]
                    truncated = True
                total += len(text)
                text_parts.append(text)
                content.append({"type": "text", "text": text})
            elif item_type in {"image", "audio"}:
                data = str(item.get("data") or "")
                content.append({
                    "type": item_type,
                    "mimeType": str(item.get("mimeType") or ""),
                    "data_chars": len(data),
                })
            elif item_type == "resource":
                resource = item.get("resource")
                if isinstance(resource, dict):
                    resource_text = str(resource.get("text") or "")
                    if len(resource_text) > 4000:
                        resource_text = resource_text[:4000]
                        truncated = True
                    content.append({
                        "type": "resource",
                        "uri": str(resource.get("uri") or ""),
                        "mimeType": str(resource.get("mimeType") or ""),
                        "text": resource_text,
                    })
            else:
                content.append({"type": item_type})
        observation = {
            "mcp": True,
            "mcp_kind": "tool",
            "server_id": server.id,
            "server_name": server.name,
            "tool_name": binding.tool.name,
            "is_error": is_error,
            "text": "\n".join(text_parts),
            "content": content,
            "truncated": truncated,
        }
        structured = result.get("structuredContent")
        if isinstance(structured, (dict, list)):
            encoded = json.dumps(
                structured, ensure_ascii=False, default=str)
            if len(encoded) <= 20_000:
                observation["structured"] = copy.deepcopy(structured)
            else:
                observation["structured_truncated"] = True
        return observation

    @staticmethod
    def _normalize_resource_result(result, server, binding):
        if not isinstance(result, dict):
            raise McpError("MCP resources/read 响应格式无效。")
        raw_contents = result.get("contents")
        if not isinstance(raw_contents, list):
            raw_contents = []
        content = []
        text_parts = []
        total = 0
        truncated = False
        for item in raw_contents[:20]:
            if not isinstance(item, dict):
                continue
            uri = str(item.get("uri") or binding.resource_uri)
            mime_type = str(item.get("mimeType") or "")
            raw_text = item.get("text")
            if isinstance(raw_text, str):
                remaining = MCP_MAX_RESULT_CHARS - total
                text = raw_text[:max(0, remaining)]
                if len(text) < len(raw_text) or remaining <= 0:
                    truncated = True
                total += len(text)
                text_parts.append(text)
                content.append({
                    "type": "resource_text",
                    "uri": uri,
                    "mimeType": mime_type,
                    "text": text,
                })
            elif "blob" in item:
                blob = str(item.get("blob") or "")
                content.append({
                    "type": "resource_blob",
                    "uri": uri,
                    "mimeType": mime_type,
                    "blob_chars": len(blob),
                })
        return {
            "mcp": True,
            "mcp_kind": "resource",
            "server_id": server.id,
            "server_name": server.name,
            "resource_name": binding.tool.name,
            "resource_uri": binding.resource_uri,
            "text": "\n".join(text_parts),
            "content": content,
            "truncated": truncated,
            "is_error": False,
        }

    @staticmethod
    def _normalize_prompt_result(result, server, binding):
        if not isinstance(result, dict):
            raise McpError("MCP prompts/get 响应格式无效。")
        raw_messages = result.get("messages")
        if not isinstance(raw_messages, list):
            raw_messages = []
        messages = []
        text_parts = []
        total = 0
        truncated = False
        for item in raw_messages[:50]:
            if not isinstance(item, dict):
                continue
            role = str(item.get("role") or "user")
            raw_content = item.get("content")
            parts = []
            if isinstance(raw_content, dict):
                if raw_content.get("type") == "text":
                    parts.append(str(raw_content.get("text") or ""))
                elif raw_content.get("type") == "resource":
                    resource = raw_content.get("resource")
                    if isinstance(resource, dict):
                        parts.append(str(resource.get("text") or ""))
            elif isinstance(raw_content, str):
                parts.append(raw_content)
            elif isinstance(raw_content, list):
                for part in raw_content:
                    if (
                        isinstance(part, dict)
                        and part.get("type") == "text"
                    ):
                        parts.append(str(part.get("text") or ""))
            message_text = "\n".join(part for part in parts if part)
            remaining = MCP_MAX_RESULT_CHARS - total
            if len(message_text) > max(0, remaining):
                message_text = message_text[:max(0, remaining)]
                truncated = True
            total += len(message_text)
            if message_text:
                text_parts.append("[{}] {}".format(role, message_text))
            messages.append({
                "role": role,
                "text": message_text,
            })
        return {
            "mcp": True,
            "mcp_kind": "prompt",
            "server_id": server.id,
            "server_name": server.name,
            "prompt_name": binding.prompt_name,
            "description": str(result.get("description") or ""),
            "messages": messages,
            "text": "\n\n".join(text_parts),
            "truncated": truncated,
            "is_error": False,
        }

    def call_tool(self, exposed_name, arguments, *, cancel_event=None):
        if cancel_event is not None and cancel_event.is_set():
            raise McpCancelledError("MCP 工具调用已取消。")
        with self._lock:
            binding = self._bindings.get(str(exposed_name or ""))
            if binding is None:
                raise McpError(
                    "MCP 工具不存在或服务器已停用：{}".format(
                        exposed_name))
            server = self._server_by_id_locked(binding.server_id)
        if server is None:
            raise McpError("MCP 服务器不存在。")
        if not isinstance(arguments, dict):
            raise McpError("MCP 工具参数必须是 JSON 对象。")
        schema_error = validate_mcp_arguments(
            binding.tool.input_schema, arguments)
        if schema_error:
            raise McpError("MCP 工具参数无效：{}".format(schema_error))
        server_lock = self._server_lock(server.id)
        with server_lock:
            client = self._ensure_client(server)
            try:
                if binding.kind == "resource":
                    result = client.request(
                        "resources/read",
                        {"uri": binding.resource_uri},
                        cancel_event=cancel_event,
                    )
                elif binding.kind == "prompt":
                    result = client.request(
                        "prompts/get",
                        {
                            "name": binding.prompt_name,
                            "arguments": copy.deepcopy(arguments),
                        },
                        cancel_event=cancel_event,
                    )
                else:
                    result = client.request(
                        "tools/call",
                        {
                            "name": binding.tool.name,
                            "arguments": copy.deepcopy(arguments),
                        },
                        cancel_event=cancel_event,
                    )
            except McpCancelledError:
                raise
            except Exception:
                self._discard_client(server.id, client)
                raise
        if cancel_event is not None and cancel_event.is_set():
            raise McpCancelledError("MCP 工具调用已取消。")
        if binding.kind == "resource":
            observation = self._normalize_resource_result(
                result, server, binding)
            return (
                True,
                "MCP 资源 {}/{} 读取完成。".format(
                    server.name, binding.tool.name),
                observation,
            )
        if binding.kind == "prompt":
            observation = self._normalize_prompt_result(
                result, server, binding)
            return (
                True,
                "MCP 提示词 {}/{} 获取完成。".format(
                    server.name, binding.prompt_name),
                observation,
            )
        observation = self._normalize_call_result(
            result, server, binding)
        ok = not observation["is_error"]
        message = (
            "MCP 工具 {}/{} 执行完成。".format(
                server.name, binding.tool.name)
            if ok else
            "MCP 工具 {}/{} 返回错误。".format(
                server.name, binding.tool.name)
        )
        return ok, message, observation

    def cancel_tool(self, exposed_name):
        with self._lock:
            binding = self._bindings.get(str(exposed_name or ""))
            if binding is None:
                return
            client = self._clients.get(binding.server_id)
        cancel = getattr(client, "cancel", None)
        if callable(cancel):
            try:
                cancel()
            except Exception:
                pass

    def close(self):
        with self._lock:
            self._closed = True
            clients = list(self._clients.values())
            self._clients = {}
        for client in clients:
            try:
                client.close()
            except Exception:
                pass


class McpToolCallWorker(QThread):
    completed = Signal(bool, str, object)

    def __init__(self, manager, exposed_name, arguments, parent=None):
        super().__init__(parent)
        self._manager = manager
        self._exposed_name = str(exposed_name or "")
        self._arguments = copy.deepcopy(
            arguments if isinstance(arguments, dict) else {})
        self._cancel_event = threading.Event()

    @property
    def cancelled(self):
        return self._cancel_event.is_set()

    def cancel(self):
        self._cancel_event.set()
        self.requestInterruption()
        self._manager.cancel_tool(self._exposed_name)

    def run(self):
        try:
            ok, message, observation = self._manager.call_tool(
                self._exposed_name,
                self._arguments,
                cancel_event=self._cancel_event,
            )
        except McpCancelledError:
            self.completed.emit(
                False,
                "MCP 工具调用已取消。",
                {
                    "mcp": True,
                    "tool": self._exposed_name,
                    "cancelled": True,
                },
            )
            return
        except Exception as exc:
            if self._cancel_event.is_set():
                self.completed.emit(
                    False,
                    "MCP 工具调用已取消。",
                    {
                        "mcp": True,
                        "tool": self._exposed_name,
                        "cancelled": True,
                    },
                )
                return
            message = str(exc).strip() or exc.__class__.__name__
            self.completed.emit(
                False,
                message,
                {
                    "mcp": True,
                    "tool": self._exposed_name,
                    "error": message,
                },
            )
            return
        if self._cancel_event.is_set():
            self.completed.emit(
                False,
                "MCP 工具调用已取消。",
                {
                    "mcp": True,
                    "tool": self._exposed_name,
                    "cancelled": True,
                },
            )
            return
        self.completed.emit(ok, message, observation)

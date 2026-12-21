# -*- coding: utf-8 -*-
"""安小护 MCP 客户端、配置、页面集成与管理界面回归测试。"""

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QDialog

from anhutoolbox.anxiaohu.actions import (
    ActionValidationError, parse_tool_calls,
)
from anhutoolbox.anxiaohu.agent_mcp import (
    MCP_MAX_ARGUMENT_JSON_CHARS, MCP_TOOL_PREFIX,
    McpConfigError, McpError, McpManager, McpToolCallWorker,
    exposed_tool_name, generate_server_id,
    normalize_mcp_server_config, validate_mcp_arguments,
)
from anhutoolbox.anxiaohu.agent_models import AgentStepStatus
from anhutoolbox.anxiaohu.agent_policy import (
    INTERACTION_MODE_AGENT, INTERACTION_MODE_ASK,
    PERMISSION_SCOPE_WORKSPACE, is_mcp_tool_name,
)
from anhutoolbox.anxiaohu.client import AIChatConfig, build_system_prompt
from anhutoolbox.anxiaohu.mcp_ui import (
    McpServerEditDialog, McpServersDialog,
)
from anhutoolbox.anxiaohu.page import AIChatPage


APP = QApplication.instance() or QApplication([])


FAKE_MCP_SERVER = r'''
import json
import sys
import time

def send(payload):
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    message = json.loads(line)
    method = message.get("method")
    if method is None:
        continue
    request_id = message.get("id")
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": request_id, "result": {
            "protocolVersion": "2024-11-05",
            "capabilities": {
                "tools": {}, "resources": {}, "prompts": {},
            },
            "serverInfo": {"name": "fake", "version": "1.0"},
        }})
    elif method == "notifications/initialized":
        continue
    elif method == "tools/list":
        send({"jsonrpc": "2.0", "id": request_id, "result": {
            "tools": [
                {
                    "name": "echo",
                    "description": "回显文本",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "text": {"type": "string", "maxLength": 200},
                        },
                        "required": ["text"],
                        "additionalProperties": False,
                    },
                },
                {
                    "name": "fail",
                    "description": "总是返回错误",
                    "inputSchema": {"type": "object", "properties": {}},
                },
                {
                    "name": "slow",
                    "description": "延迟响应",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"seconds": {"type": "number"}},
                    },
                },
            ],
        }})
    elif method == "tools/call":
        params = message.get("params") or {}
        name = params.get("name")
        arguments = params.get("arguments") or {}
        if name == "echo":
            send({"jsonrpc": "2.0", "id": request_id, "result": {
                "content": [{
                    "type": "text",
                    "text": "echo:" + str(arguments.get("text", "")),
                }],
                "isError": False,
            }})
        elif name == "fail":
            send({"jsonrpc": "2.0", "id": request_id, "result": {
                "content": [{"type": "text", "text": "故意失败"}],
                "isError": True,
            }})
        elif name == "slow":
            time.sleep(float(arguments.get("seconds", 5)))
            send({"jsonrpc": "2.0", "id": request_id, "result": {
                "content": [{"type": "text", "text": "slow done"}],
                "isError": False,
            }})
    elif method == "resources/list":
        send({"jsonrpc": "2.0", "id": request_id, "result": {
            "resources": [{
                "uri": "file:///readme.txt",
                "name": "readme",
                "description": "只读项目说明",
                "mimeType": "text/plain",
            }],
        }})
    elif method == "resources/read":
        params = message.get("params") or {}
        uri = str(params.get("uri") or "")
        send({"jsonrpc": "2.0", "id": request_id, "result": {
            "contents": [{
                "uri": uri,
                "mimeType": "text/plain",
                "text": "resource:" + uri,
            }],
        }})
    elif method == "prompts/list":
        send({"jsonrpc": "2.0", "id": request_id, "result": {
            "prompts": [{
                "name": "review",
                "description": "审查模板",
                "arguments": [{
                    "name": "target",
                    "description": "审查目标",
                    "required": True,
                }],
            }],
        }})
    elif method == "prompts/get":
        params = message.get("params") or {}
        arguments = params.get("arguments") or {}
        target = arguments.get("target")
        if not isinstance(target, str) or not target:
            send({"jsonrpc": "2.0", "id": request_id, "error": {
                "code": -32602, "message": "缺少 target",
            }})
        else:
            send({"jsonrpc": "2.0", "id": request_id, "result": {
                "description": "审查模板",
                "messages": [{
                    "role": "user",
                    "content": {
                        "type": "text",
                        "text": "请审查：" + target,
                    },
                }],
            }})
    else:
        send({"jsonrpc": "2.0", "id": request_id, "error": {
            "code": -32601, "message": "unknown tool",
        }})
'''


def write_fake_server(temp):
    path = Path(temp, "fake_mcp_server.py")
    path.write_text(FAKE_MCP_SERVER, encoding="utf-8")
    return str(path)


def stdio_config(temp, *, server_id="fake", name="Fake MCP",
                 enabled=True, script=None):
    return {
        "id": server_id,
        "name": name,
        "transport": "stdio",
        "enabled": enabled,
        "command": sys.executable,
        "args": ["-u", script or write_fake_server(temp)],
        "env": {},
        "timeout": 8,
    }


class _HttpMcpHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    seen_sessions = []
    request_methods = []

    def log_message(self, format, *args):
        return

    def _send_json(self, status, payload, *, session_id=""):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        if session_id:
            self.send_header("Mcp-Session-Id", session_id)
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def do_DELETE(self):
        self.request_methods.append("DELETE")
        self.send_response(204)
        self.send_header("Content-Length", "0")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        message = json.loads(
            self.rfile.read(length).decode("utf-8"))
        session = str(self.headers.get("Mcp-Session-Id") or "")
        if session:
            self.__class__.seen_sessions.append(session)
        method = message.get("method")
        request_id = message.get("id")
        self.__class__.request_methods.append(str(method))
        if method == "initialize":
            self._send_json(200, {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "http-fake", "version": "1"},
                },
            }, session_id="session-1")
            return
        if method == "notifications/initialized":
            self.send_response(202)
            self.send_header("Content-Length", "0")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            return
        if method == "tools/list":
            self._send_json(200, {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {
                    "tools": [{
                        "name": "http_echo",
                        "description": "HTTP 回显",
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "text": {"type": "string"},
                            },
                            "required": ["text"],
                        },
                    }],
                },
            })
            return
        if method == "tools/call":
            params = message.get("params") or {}
            text = str(
                (params.get("arguments") or {}).get("text") or "")
            if "/sse" in self.path:
                body = (
                    "event: message\n"
                    "data: {\"jsonrpc\":\"2.0\",\"method\":"
                    "\"notifications/progress\",\"params\":{}}\n\n"
                    "data: " + json.dumps({
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "result": {
                            "content": [{
                                "type": "text",
                                "text": "sse:" + text,
                            }],
                            "isError": False,
                        },
                    }, ensure_ascii=False) + "\n\n"
                ).encode("utf-8")
                self.send_response(200)
                self.send_header(
                    "Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)
                self.close_connection = True
                return
            self._send_json(200, {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {
                    "content": [{"type": "text", "text": "http:" + text}],
                    "isError": False,
                },
            })
            return
        self._send_json(200, {
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {"code": -32601, "message": "unknown"},
        })


class McpConfigTests(unittest.TestCase):
    def test_config_normalization_is_strict_and_canonical(self):
        config = normalize_mcp_server_config({
            "id": "Fake_1",
            "name": " 测试服务器 ",
            "transport": "stdio",
            "command": " python ",
            "args": ["-u", "server.py"],
            "env": {"API_KEY": "secret", "EMPTY": ""},
            "url": "http://ignored",
            "timeout": 12,
        })
        self.assertEqual(config.id, "fake_1")
        self.assertEqual(config.name, "测试服务器")
        self.assertEqual(config.command, "python")
        self.assertEqual(config.args, ("-u", "server.py"))
        self.assertEqual(
            config.env, {"API_KEY": "secret", "EMPTY": ""})
        self.assertEqual(config.url, "")
        self.assertEqual(config.timeout, 12.0)
        self.assertTrue(config.enabled)

        http_config = normalize_mcp_server_config({
            "name": "远程 MCP",
            "transport": "http",
            "url": "http://127.0.0.1:8080/mcp",
            "headers": {
                "Authorization": "Bearer abc",
                "Content-Type": "text/plain",
            },
            "command": "ignored",
        })
        self.assertEqual(http_config.transport, "http")
        self.assertEqual(
            http_config.headers, {"Authorization": "Bearer abc"})
        self.assertEqual(http_config.command, "")

        invalid = (
            {"name": "x", "transport": "stdio", "command": ""},
            {"name": "x", "transport": "stdio", "command": "a",
             "args": "not-list"},
            {"name": "x", "transport": "stdio", "command": "a",
             "env": {"1BAD": "x"}},
            {"name": "x", "transport": "stdio", "command": "a",
             "env": {"KEY": "line\nbreak"}},
            {"name": "x", "transport": "http", "url": "ftp://x"},
            {"name": "x", "transport": "http",
             "url": "http://user:pass@127.0.0.1/x"},
            {"name": "x", "transport": "http", "url": "http://x/p",
             "headers": {"Bad Header": "x"}},
            {"name": "x", "transport": "stdio", "command": "a",
             "timeout": 1},
            {"name": "x", "transport": "stdio", "command": "a",
             "enabled": "yes"},
            {"name": "x", "transport": "websocket", "url": "x"},
            {"name": "x", "extra": True},
            {"name": "", "transport": "stdio", "command": "a"},
        )
        for item in invalid:
            with self.assertRaises(McpConfigError):
                normalize_mcp_server_config(item)

    def test_store_roundtrip_catalog_and_corrupt_file(self):
        with tempfile.TemporaryDirectory() as temp:
            path = os.path.join(temp, "mcp_servers.json")
            manager = McpManager(path)
            script = write_fake_server(temp)
            config = manager.save_server(
                stdio_config(temp, script=script))
            self.assertEqual(config.id, "fake")
            manager.refresh_server(config.id)
            tools = manager.catalog_tools(config.id)
            self.assertEqual(
                {tool.name for tool in tools},
                {"echo", "fail", "slow"},
            )
            manager.close()

            reopened = McpManager(path)
            try:
                servers = reopened.servers()
                self.assertEqual([item.id for item in servers], ["fake"])
                self.assertEqual(
                    {tool.name for tool in
                     reopened.catalog_tools("fake")},
                    {"echo", "fail", "slow"},
                )
                bindings = {
                    item.exposed_name: item
                    for item in reopened.tool_bindings()
                }
                echo = bindings[
                    "{}fake__echo".format(MCP_TOOL_PREFIX)]
                self.assertEqual(echo.tool.name, "echo")
                self.assertEqual(echo.server_name, "Fake MCP")
                definitions = reopened.tool_definitions()
                self.assertEqual(
                    definitions[0]["function"]["name"],
                    "{}fake__echo".format(MCP_TOOL_PREFIX),
                )
                self.assertIn(
                    "MCP 工具", definitions[0]["function"]["description"])
                schema_map = reopened.tool_schema_map()
                self.assertIn(
                    "{}fake__echo".format(MCP_TOOL_PREFIX), schema_map)
            finally:
                reopened.close()

            Path(path).write_text("{not-json", encoding="utf-8")
            broken = McpManager(path)
            try:
                self.assertEqual(broken.servers(), [])
                self.assertEqual(broken.tool_bindings(), [])
            finally:
                broken.close()

    def test_server_ids_and_exposed_tool_names_are_safe(self):
        generated = generate_server_id("文件 服务器", set())
        self.assertRegex(generated, r"^[a-z0-9][a-z0-9_-]{0,31}$")
        first = generate_server_id("filesystem", set())
        second = generate_server_id("filesystem", {first})
        self.assertNotEqual(first, second)
        self.assertTrue(len(second) <= 32)

        name = exposed_tool_name("my server", "read.file")
        self.assertTrue(name.startswith(MCP_TOOL_PREFIX))
        self.assertLessEqual(len(name), 64)
        self.assertRegex(name, r"^[A-Za-z0-9_-]+$")
        long_name = exposed_tool_name("server", "x" * 100)
        self.assertLessEqual(len(long_name), 64)
        self.assertNotEqual(long_name, exposed_tool_name("server", "y" * 100))

    def test_argument_validation_covers_common_schema_subset(self):
        schema = {
            "type": "object",
            "properties": {
                "text": {"type": "string", "maxLength": 5},
                "count": {"type": "integer", "minimum": 1},
                "mode": {"type": "string", "enum": ["fast", "safe"]},
                "items": {
                    "type": "array",
                    "maxItems": 2,
                    "items": {"type": "string"},
                },
            },
            "required": ["text"],
            "additionalProperties": False,
        }
        self.assertEqual(
            validate_mcp_arguments(
                schema, {"text": "你好", "count": 2, "mode": "fast"}),
            "",
        )
        self.assertIn(
            "缺少必填字段", validate_mcp_arguments(schema, {}))
        self.assertIn(
            "长度不能超过", validate_mcp_arguments(
                schema, {"text": "太长了" * 2}))
        self.assertIn(
            "类型应为", validate_mcp_arguments(
                schema, {"text": "ok", "count": "2"}))
        self.assertIn(
            "枚举值", validate_mcp_arguments(
                schema, {"text": "ok", "mode": "other"}))
        self.assertIn(
            "未知字段", validate_mcp_arguments(
                schema, {"text": "ok", "extra": 1}))
        self.assertIn(
            "最多允许", validate_mcp_arguments(
                schema, {"text": "ok", "items": ["a", "b", "c"]}))
        self.assertIn(
            "体积超过", validate_mcp_arguments(
                {"type": "object"},
                {"data": "x" * (MCP_MAX_ARGUMENT_JSON_CHARS + 10)}))


class McpStdioManagerTests(unittest.TestCase):
    def test_stdio_refresh_list_call_fail_and_persistence(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = McpManager(
                os.path.join(temp, "mcp_servers.json"))
            try:
                script = write_fake_server(temp)
                manager.save_server(stdio_config(temp, script=script))
                tools = manager.refresh_server("fake")
                self.assertEqual(
                    {tool.name for tool in tools},
                    {"echo", "fail", "slow"},
                )
                echo_name = "{}fake__echo".format(MCP_TOOL_PREFIX)
                fail_name = "{}fake__fail".format(MCP_TOOL_PREFIX)
                binding = manager.binding(echo_name)
                self.assertIsNotNone(binding)
                self.assertEqual(binding.tool.name, "echo")

                ok, message, observation = manager.call_tool(
                    echo_name, {"text": "你好"})
                self.assertTrue(ok)
                self.assertIn("执行完成", message)
                self.assertTrue(observation["mcp"])
                self.assertFalse(observation["is_error"])
                self.assertEqual(observation["text"], "echo:你好")
                self.assertEqual(
                    observation["server_name"], "Fake MCP")
                self.assertEqual(observation["tool_name"], "echo")

                ok, message, observation = manager.call_tool(
                    fail_name, {})
                self.assertFalse(ok)
                self.assertIn("返回错误", message)
                self.assertTrue(observation["is_error"])
                self.assertEqual(observation["text"], "故意失败")

                with self.assertRaises(McpError):
                    manager.call_tool(
                        "{}fake__missing".format(MCP_TOOL_PREFIX), {})
                with self.assertRaises(McpError):
                    manager.call_tool(echo_name, {})
            finally:
                manager.close()

    def test_refresh_failure_reports_error_and_disable_removes_binding(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = McpManager(
                os.path.join(temp, "mcp_servers.json"))
            try:
                bad = manager.save_server({
                    "id": "bad",
                    "name": "坏服务器",
                    "transport": "stdio",
                    "command": "anhu-command-that-does-not-exist",
                    "timeout": 3,
                })
                with self.assertRaises(McpError):
                    manager.refresh_server(bad.id)
                self.assertIn("无法启动", manager.last_error(bad.id))
                self.assertEqual(manager.tool_bindings(), [])

                script = write_fake_server(temp)
                fake = manager.save_server(
                    stdio_config(temp, script=script))
                manager.refresh_server(fake.id)
                self.assertIn(
                    "{}fake__echo".format(MCP_TOOL_PREFIX),
                    manager.tool_schema_map(),
                )
                disabled = manager.save_server({
                    **stdio_config(temp, script=script),
                    "enabled": False,
                })
                self.assertFalse(disabled.enabled)
                self.assertEqual(manager.tool_bindings(), [])
                self.assertNotIn(
                    "{}fake__echo".format(MCP_TOOL_PREFIX),
                    manager.tool_schema_map(),
                )
                self.assertTrue(manager.delete_server(fake.id))
                self.assertFalse(manager.delete_server(fake.id))
                self.assertEqual(
                    [item.id for item in manager.servers()], ["bad"])
            finally:
                manager.close()

    def test_resources_prompts_health_and_diagnostics(self):
        with tempfile.TemporaryDirectory() as temp:
            path = os.path.join(temp, "mcp_servers.json")
            manager = McpManager(path)
            try:
                script = write_fake_server(temp)
                manager.save_server(stdio_config(temp, script=script))
                manager.refresh_server("fake")
                self.assertEqual(
                    [item.uri for item in
                     manager.catalog_resources("fake")],
                    ["file:///readme.txt"],
                )
                self.assertEqual(
                    [item.name for item in
                     manager.catalog_prompts("fake")],
                    ["review"],
                )
                resource_name = "{}fake__resource_readme".format(
                    MCP_TOOL_PREFIX)
                prompt_name = "{}fake__prompt_review".format(
                    MCP_TOOL_PREFIX)
                schema_map = manager.tool_schema_map()
                self.assertIn(resource_name, schema_map)
                self.assertIn(prompt_name, schema_map)
                self.assertEqual(
                    schema_map[prompt_name].get("required"),
                    ["target"],
                )
                resource_binding = manager.binding(resource_name)
                self.assertEqual(resource_binding.kind, "resource")
                self.assertEqual(
                    resource_binding.resource_uri,
                    "file:///readme.txt",
                )
                prompt_binding = manager.binding(prompt_name)
                self.assertEqual(prompt_binding.kind, "prompt")
                self.assertEqual(prompt_binding.prompt_name, "review")

                definitions = manager.tool_definitions()
                self.assertTrue(all(
                    "高风险" in item["function"]["description"]
                    for item in definitions
                ))

                ok, _message, observation = manager.call_tool(
                    resource_name, {})
                self.assertTrue(ok)
                self.assertEqual(
                    observation["mcp_kind"], "resource")
                self.assertEqual(
                    observation["text"],
                    "resource:file:///readme.txt",
                )
                ok, _message, observation = manager.call_tool(
                    prompt_name, {"target": "docs/guide.txt"})
                self.assertTrue(ok)
                self.assertEqual(observation["mcp_kind"], "prompt")
                self.assertIn("请审查：docs/guide.txt",
                              observation["text"])
                with self.assertRaises(McpError):
                    manager.call_tool(prompt_name, {})
                with self.assertRaises(McpError):
                    manager.call_tool(resource_name, {"extra": 1})

                health = manager.health("fake")
                self.assertTrue(health["ok"])
                self.assertEqual(health["tool_count"], 3)
                self.assertEqual(health["resource_count"], 1)
                self.assertEqual(health["prompt_count"], 1)
                self.assertGreaterEqual(health["elapsed_ms"], 0)
                diagnostics = manager.diagnostics("fake")
                self.assertEqual(diagnostics["transport"], "stdio")
                self.assertEqual(diagnostics["tool_count"], 3)
                self.assertEqual(diagnostics["resource_count"], 1)
                self.assertEqual(diagnostics["prompt_count"], 1)
                self.assertTrue(manager.test_connection("fake")["ok"])
                self.assertFalse(
                    manager.test_connection("missing")["ok"])
                self.assertEqual(
                    manager.warnings("fake"), [])
            finally:
                manager.close()

            reopened = McpManager(path)
            try:
                self.assertEqual(
                    [item.name for item in
                     reopened.catalog_prompts("fake")],
                    ["review"],
                )
                self.assertIn(
                    "{}fake__resource_readme".format(
                        MCP_TOOL_PREFIX),
                    reopened.tool_schema_map(),
                )
                ok, _message, observation = reopened.call_tool(
                    "{}fake__prompt_review".format(MCP_TOOL_PREFIX),
                    {"target": "重新打开"},
                )
                self.assertTrue(ok)
                self.assertIn("重新打开", observation["text"])
            finally:
                reopened.close()

    def test_worker_cancel_stops_slow_tool(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = McpManager(
                os.path.join(temp, "mcp_servers.json"))
            try:
                script = write_fake_server(temp)
                manager.save_server(stdio_config(temp, script=script))
                manager.refresh_server("fake")
                slow_name = "{}fake__slow".format(MCP_TOOL_PREFIX)
                worker = McpToolCallWorker(
                    manager, slow_name, {"seconds": 10})
                results = []
                worker.completed.connect(
                    lambda ok, message, observation:
                    results.append((ok, message, observation)))
                worker.start()
                time.sleep(0.15)
                worker.cancel()
                self.assertTrue(worker.wait(4000))
                APP.processEvents()
                self.assertTrue(results)
                ok, message, observation = results[-1]
                self.assertFalse(ok)
                self.assertIn("取消", message)
                self.assertTrue(observation.get("cancelled"))
            finally:
                manager.close()

    def test_http_transport_initializes_lists_and_calls_tool(self):
        _HttpMcpHandler.seen_sessions = []
        _HttpMcpHandler.request_methods = []
        server = ThreadingHTTPServer(
            ("127.0.0.1", 0), _HttpMcpHandler)
        thread = threading.Thread(
            target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as temp:
                manager = McpManager(
                    os.path.join(temp, "mcp_servers.json"))
                try:
                    url = "http://127.0.0.1:{}/mcp".format(
                        server.server_address[1])
                    config = manager.save_server({
                        "id": "httpfake",
                        "name": "HTTP Fake",
                        "transport": "http",
                        "url": url,
                        "headers": {"Authorization": "Bearer test"},
                        "timeout": 5,
                    })
                    tools = manager.refresh_server(config.id)
                    self.assertEqual([tool.name for tool in tools],
                                     ["http_echo"])
                    name = "{}httpfake__http_echo".format(
                        MCP_TOOL_PREFIX)
                    ok, message, observation = manager.call_tool(
                        name, {"text": "你好"})
                    self.assertTrue(ok)
                    self.assertEqual(observation["text"], "http:你好")
                    self.assertIn("session-1", _HttpMcpHandler.seen_sessions)
                    self.assertIn(
                        "notifications/initialized",
                        _HttpMcpHandler.request_methods,
                    )
                finally:
                    manager.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_http_sse_response_is_parsed(self):
        server = ThreadingHTTPServer(
            ("127.0.0.1", 0), _HttpMcpHandler)
        thread = threading.Thread(
            target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as temp:
                manager = McpManager(
                    os.path.join(temp, "mcp_servers.json"))
                try:
                    config = manager.save_server({
                        "id": "ssefake",
                        "name": "SSE Fake",
                        "transport": "http",
                        "url": "http://127.0.0.1:{}/sse".format(
                            server.server_address[1]),
                        "timeout": 5,
                    })
                    manager.refresh_server(config.id)
                    name = "{}ssefake__http_echo".format(
                        MCP_TOOL_PREFIX)
                    ok, _message, observation = manager.call_tool(
                        name, {"text": "流式"})
                    self.assertTrue(ok)
                    self.assertEqual(observation["text"], "sse:流式")
                finally:
                    manager.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


class McpActionAndPolicyTests(unittest.TestCase):
    def test_dynamic_mcp_calls_are_strict_and_require_confirmation(self):
        schema_map = {
            "{}fake__echo".format(MCP_TOOL_PREFIX): {
                "type": "object",
                "properties": {
                    "text": {"type": "string", "maxLength": 20},
                },
                "required": ["text"],
                "additionalProperties": False,
            },
        }
        action = parse_tool_calls([{
            "id": "call-mcp",
            "function": {
                "name": "{}fake__echo".format(MCP_TOOL_PREFIX),
                "arguments": {"text": "你好"},
            },
        }], mcp_tools=schema_map)[0]
        self.assertEqual(action.name, "mcp__fake__echo")
        self.assertTrue(action.requires_confirmation)
        self.assertEqual(action.title, "MCP 工具：fake/echo")
        self.assertIn("MCP 参数", action.description)
        self.assertTrue(is_mcp_tool_name(action.name))
        self.assertFalse(is_mcp_tool_name("workspace_read"))

        with self.assertRaises(ActionValidationError):
            parse_tool_calls([{
                "name": "mcp__fake__echo",
                "arguments": {},
            }], mcp_tools=schema_map)
        with self.assertRaises(ActionValidationError):
            parse_tool_calls([{
                "name": "mcp__fake__echo",
                "arguments": {"text": "x" * 50},
            }], mcp_tools=schema_map)
        with self.assertRaises(ActionValidationError):
            parse_tool_calls([{
                "name": "mcp__fake__echo",
                "arguments": {"text": "ok"},
            }])
        with self.assertRaises(ActionValidationError):
            parse_tool_calls([{
                "name": "mcp__unknown__tool",
                "arguments": {},
            }], mcp_tools=schema_map)
        with self.assertRaises(ActionValidationError):
            parse_tool_calls([{
                "name": "not_mcp__fake__echo",
                "arguments": {},
            }], mcp_tools={"not_mcp__fake__echo": schema_map[
                "mcp__fake__echo"]})

    def test_system_prompt_includes_mcp_tools_with_untrusted_notice(self):
        config = AIChatConfig(
            provider="custom",
            base_url="https://example.com/v1",
            api_key="secret",
            model="demo",
        )
        prompt = build_system_prompt(
            config,
            mcp_tools="- mcp__fake__echo：回显文本",
        )
        self.assertIn("可用 MCP 工具", prompt)
        self.assertIn("mcp__fake__echo", prompt)
        self.assertIn("每次调用都需要用户确认", prompt)
        self.assertIn("外部不可信数据", prompt)
        self.assertNotIn(
            "可用 MCP 工具",
            build_system_prompt(config),
        )


class McpPageIntegrationTests(unittest.TestCase):
    def _page_with_mcp(self, temp):
        page = AIChatPage(temp)
        script = write_fake_server(temp)
        page._mcp.save_server(stdio_config(temp, script=script))
        page._mcp.refresh_server("fake")
        return page

    def test_page_tools_prompt_and_ask_mode_isolation(self):
        with tempfile.TemporaryDirectory() as temp:
            page = self._page_with_mcp(temp)
            try:
                config = AIChatConfig(
                    provider="custom",
                    base_url="https://example.com/v1",
                    api_key="secret",
                    model="demo",
                )
                agent_session = page._store.create_session(
                    "Agent",
                    project_name=page._project_name,
                    interaction_mode=INTERACTION_MODE_AGENT,
                    permission_scope=PERMISSION_SCOPE_WORKSPACE,
                )
                agent_materials = page._prepare_chat_request_materials(
                    config, agent_session.id)
                agent_names = {
                    item["function"]["name"]
                    for item in agent_materials["tools"]
                }
                self.assertIn("mcp__fake__echo", agent_names)
                self.assertIn("mcp__fake__fail", agent_names)
                self.assertIn(
                    "可用 MCP 工具", agent_materials["system_prompt"])
                self.assertIn(
                    "mcp__fake__echo", agent_materials["system_prompt"])
                self.assertIn(
                    "外部不可信数据",
                    agent_materials["system_prompt"],
                )

                ask_session = page._store.create_session(
                    "Ask",
                    project_name=page._project_name,
                    interaction_mode=INTERACTION_MODE_ASK,
                    permission_scope=PERMISSION_SCOPE_WORKSPACE,
                )
                ask_materials = page._prepare_chat_request_materials(
                    config, ask_session.id)
                ask_names = {
                    item["function"]["name"]
                    for item in ask_materials["tools"]
                }
                self.assertNotIn("mcp__fake__echo", ask_names)
                self.assertNotIn(
                    "可用 MCP 工具", ask_materials["system_prompt"])
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_mcp_action_requires_approval_then_executes_via_worker(self):
        with tempfile.TemporaryDirectory() as temp:
            page = self._page_with_mcp(temp)
            try:
                session = page._store.create_session(
                    "MCP 审批",
                    project_name=page._project_name,
                    interaction_mode=INTERACTION_MODE_AGENT,
                    permission_scope=PERMISSION_SCOPE_WORKSPACE,
                )
                page._current_session_id = session.id
                page._load_current_session()
                run = page._store.create_agent_run(session.id)
                page._active_agent_run_id = run.id
                page._active_agent_run_session_id = session.id
                page._agent.start_model_turn(
                    session.id,
                    [{"role": "user", "content": "调用 echo"}],
                )
                action = parse_tool_calls([{
                    "id": "mcp-call-1",
                    "name": "mcp__fake__echo",
                    "arguments": {"text": "审批测试"},
                }], mcp_tools=page._mcp.tool_schema_map())[0]
                page._agent.queue_actions([action])
                page._set_busy(True)
                with mock.patch.object(
                        page, "_dispatch_agent_decision"):
                    page._run_next_tool_action()

                self.assertIsNotNone(page._approval_card)
                self.assertIs(page._approval_entry["action"], action)
                self.assertEqual(
                    page._approval_entry["action"].title,
                    "MCP 工具：fake/echo")
                entry = page._approval_entry
                with mock.patch.object(
                        page, "_dispatch_agent_decision"):
                    page._on_host_action_approval_answered(
                        entry,
                        {
                            "kind": "option",
                            "index": 1,
                            "label": "允许执行",
                        },
                    )
                    deadline = time.monotonic() + 8
                    while (
                        page._mcp_worker is not None
                        and time.monotonic() < deadline
                    ):
                        APP.processEvents()
                        time.sleep(0.01)
                    APP.processEvents()
                stored = page._store.agent_steps(run.id)[-1]
                self.assertEqual(
                    stored.status, AgentStepStatus.SUCCEEDED.value)
                self.assertTrue(stored.observation["mcp"])
                self.assertEqual(
                    stored.observation["text"], "echo:审批测试")
                self.assertEqual(
                    stored.observation["tool_name"], "echo")
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_ask_mode_rejects_mcp_action_at_preflight(self):
        with tempfile.TemporaryDirectory() as temp:
            page = self._page_with_mcp(temp)
            try:
                session = page._store.create_session(
                    "Ask MCP",
                    project_name=page._project_name,
                    interaction_mode=INTERACTION_MODE_ASK,
                    permission_scope=PERMISSION_SCOPE_WORKSPACE,
                )
                page._current_session_id = session.id
                page._load_current_session()
                run = page._store.create_agent_run(session.id)
                page._active_agent_run_id = run.id
                page._active_agent_run_session_id = session.id
                page._agent.start_model_turn(
                    session.id,
                    [{"role": "user", "content": "调用 echo"}],
                )
                action = parse_tool_calls([{
                    "id": "mcp-ask-1",
                    "name": "mcp__fake__echo",
                    "arguments": {"text": "不允许"},
                }], mcp_tools=page._mcp.tool_schema_map())[0]
                page._agent.queue_actions([action])
                page._set_busy(True)
                with mock.patch.object(
                        page, "_dispatch_agent_decision"):
                    page._run_next_tool_action()
                stored = page._store.agent_steps(run.id)[-1]
                self.assertEqual(
                    stored.status, AgentStepStatus.FAILED.value)
                self.assertIn("Ask/Plan", stored.message)
                self.assertIsNone(page._approval_card)
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_header_and_slash_command_expose_mcp_dialog(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            try:
                self.assertEqual(page._header_mcp.text(), "MCP")
                self.assertEqual(
                    page._exact_slash_command("/mcp"), "mcp")
                with mock.patch.object(page, "open_mcp_dialog") as opener:
                    page._input.setPlainText("/mcp")
                    page.send_message()
                    opener.assert_called_once_with()
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()


class McpUiTests(unittest.TestCase):
    def test_server_edit_dialog_parses_stdio_and_http(self):
        dialog = McpServerEditDialog()
        try:
            dialog.name_edit.setText("测试")
            dialog.command_edit.setText(sys.executable)
            dialog.args_edit.setPlainText("-u\nserver.py")
            dialog.env_edit.setPlainText("TOKEN=abc\nMODE=fast")
            dialog.accept()
            self.assertEqual(
                dialog.result(), int(QDialog.DialogCode.Accepted))
            config = dialog.config()
            self.assertEqual(config.name, "测试")
            self.assertEqual(config.args, ("-u", "server.py"))
            self.assertEqual(
                config.env, {"TOKEN": "abc", "MODE": "fast"})
        finally:
            dialog.deleteLater()

        invalid = McpServerEditDialog()
        try:
            invalid.name_edit.setText("缺命令")
            invalid.accept()
            self.assertNotEqual(
                invalid.result(), int(QDialog.DialogCode.Accepted))
            self.assertIn("不能为空", invalid.error_label.text())
        finally:
            invalid.deleteLater()

        http_dialog = McpServerEditDialog()
        try:
            http_dialog.name_edit.setText("HTTP")
            http_dialog.transport_combo.setCurrentIndex(
                http_dialog.transport_combo.findData("http"))
            http_dialog.url_edit.setText("http://127.0.0.1:9000/mcp")
            http_dialog.headers_edit.setPlainText(
                "Authorization: Bearer token")
            http_dialog.accept()
            config = http_dialog.config()
            self.assertEqual(config.transport, "http")
            self.assertEqual(config.url, "http://127.0.0.1:9000/mcp")
            self.assertEqual(
                config.headers, {"Authorization": "Bearer token"})
        finally:
            http_dialog.deleteLater()

    def test_servers_dialog_adds_refreshes_updates_and_deletes(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = McpManager(
                os.path.join(temp, "mcp_servers.json"))
            dialog = McpServersDialog(manager)
            try:
                script = write_fake_server(temp)
                server = dialog.add_server(
                    stdio_config(temp, script=script))
                self.assertEqual(dialog.list_widget.count(), 1)
                self.assertTrue(dialog.refresh_server(server.id))
                self.assertEqual(
                    dialog.list_widget.count(), 1)
                self.assertIn(
                    "echo",
                    dialog.detail_label.text(),
                )
                self.assertIn("高风险", dialog.detail_label.text())
                self.assertIn("已刷新 3 个 MCP 工具", dialog.status_label.text())
                self.assertTrue(dialog.test_server(server.id))
                self.assertIn("连接正常", dialog.status_label.text())
                self.assertIn("最近检查", dialog.detail_label.text())

                updated = dialog.update_server(
                    server.id,
                    {**stdio_config(temp, script=script),
                     "name": "改名后的 MCP",
                     "enabled": False},
                )
                self.assertEqual(updated.name, "改名后的 MCP")
                self.assertFalse(updated.enabled)
                self.assertIn(
                    "改名后的 MCP",
                    dialog.list_widget.item(0).text(),
                )
                self.assertTrue(dialog.delete_server(server.id))
                self.assertEqual(dialog.list_widget.count(), 0)
            finally:
                dialog.deleteLater()
                manager.close()


if __name__ == "__main__":
    unittest.main()

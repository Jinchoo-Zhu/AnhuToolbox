# -*- coding: utf-8 -*-
"""安小护通用 AI 聊天回归测试。"""

import json
import os
import socket
import tempfile
import threading
import time
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import (
    QEventLoop, QMimeData, QPoint, Qt, QTimer, QUrl, Signal,
)
from PySide6.QtGui import QImage
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QScrollArea

from anhutoolbox.anxiaohu.actions import (
    ActionValidationError, ProposedAction, parse_tool_calls,
)
from anhutoolbox.anxiaohu.agent_runtime import (
    AgentWorkspaceController, PERMISSION_ASK, PERMISSION_AUTO,
    PERMISSION_READ_ONLY, needs_permission_confirmation,
)
from anhutoolbox.anxiaohu.browser_policy import (
    BrowserPolicyError, normalize_agent_url, normalize_element_ref,
    normalize_fill_text,
)
from anhutoolbox.anxiaohu.attachments import (
    AttachmentError, _clean_ocr_text, attachment_display_items,
    attachment_summary, build_user_content, load_attachment,
)
from anhutoolbox.anxiaohu.client import (
    AIChatConfig, AIChatWorker, ModelListWorker, build_messages,
    build_system_prompt, endpoint_url, extract_model_ids,
    extract_response_text, models_url,
)
from anhutoolbox.anxiaohu.page import (
    _MAX_AGENT_BROWSER_STEPS, AIChatPage, AIChatSettingsDialog,
    AttachmentCard, AttachmentLoadWorker, DownloadResultCard,
    MessageBubble, ToggleSwitch, ToolTrace, model_display_name,
)
from anhutoolbox.anxiaohu.store import AIChatStore
from anhutoolbox.ai_profiles import (
    activate_profile, active_profile, new_profile, normalize_profiles,
)
from anhutoolbox.desktop_pet import config as pet_config
from anhutoolbox.main_window import MainWindow
from anhutoolbox.sidebar import Sidebar
from anhutoolbox.styles import GLOBAL_STYLE


APP = QApplication.instance() or QApplication([])
ROOT = Path(__file__).resolve().parents[1]


class ActionResultTests(unittest.TestCase):
    def test_tool_arguments_are_strictly_validated(self):
        actions = parse_tool_calls([{
            "id": "call-1",
            "function": {
                "name": "start_tcp_server",
                "arguments": '{"port":"8888","client_timeout":30}',
            },
        }])
        self.assertEqual(actions[0].name, "start_tcp_server")
        self.assertEqual(actions[0].arguments["port"], 8888)
        with self.assertRaises(ActionValidationError):
            parse_tool_calls([{
                "name": "start_tcp_server",
                "arguments": {"port": 70000},
            }])
        with self.assertRaises(ActionValidationError):
            parse_tool_calls([{
                "name": "run_shell",
                "arguments": {"command": "whoami"},
            }])
        navigation = parse_tool_calls([{
            "name": "open_communication_mode",
            "arguments": {"mode": "mqtt"},
        }])[0]
        self.assertFalse(navigation.requires_confirmation)
        external = parse_tool_calls([{
            "name": "open_toolbox_tool",
            "arguments": {"name": "高频网关工具"},
        }])[0]
        self.assertTrue(external.requires_confirmation)
        filled = parse_tool_calls([{
            "name": "open_library_tool",
            "arguments": {
                "tool": "base",
                "input": "10",
                "from_base": 10,
            },
        }])[0]
        self.assertEqual(
            filled.arguments,
            {"tool": "base", "input": "10", "from_base": 10},
        )
        with self.assertRaises(ActionValidationError):
            parse_tool_calls([{
                "name": "open_library_tool",
                "arguments": {
                    "tool": "base",
                    "input": "10",
                    "from_base": 3,
                },
            }])

    def test_browser_actions_are_strict_and_use_safe_defaults(self):
        opened = parse_tool_calls([{
            "name": "browser_open",
            "arguments": {"url": "example.com/docs"},
        }])[0]
        self.assertEqual(
            opened.arguments["url"],
            "https://example.com/docs",
        )
        self.assertFalse(opened.requires_confirmation)
        self.assertFalse(opened.arguments.get("visible", False))
        visible = parse_tool_calls([{
            "name": "browser_open",
            "arguments": {
                "url": "https://example.com/docs",
                "visible": True,
            },
        }])[0]
        self.assertTrue(visible.arguments["visible"])
        read = parse_tool_calls([{
            "name": "browser_read",
            "arguments": {},
        }])[0]
        self.assertFalse(read.requires_confirmation)
        clicked = parse_tool_calls([{
            "name": "browser_click",
            "arguments": {"ref": "E12"},
        }])[0]
        self.assertEqual(clicked.arguments["ref"], "e12")
        self.assertFalse(clicked.requires_confirmation)
        filled = parse_tool_calls([{
            "name": "browser_fill",
            "arguments": {"ref": "e2", "text": "设备端口 8888"},
        }])[0]
        self.assertFalse(filled.requires_confirmation)
        self.assertIn("设备端口 8888", filled.description)
        downloaded = parse_tool_calls([{
            "name": "browser_download",
            "arguments": {"url": "https://example.com/releases/tool.zip"},
        }])[0]
        self.assertEqual(
            downloaded.arguments["url"],
            "https://example.com/releases/tool.zip",
        )
        self.assertFalse(downloaded.requires_confirmation)
        self.assertIn(
            "https://example.com/releases/tool.zip",
            downloaded.description,
        )
        for call in (
            {"name": "browser_read", "arguments": {"url": "x"}},
            {
                "name": "browser_open",
                "arguments": {
                    "url": "https://example.com/",
                    "visible": "yes",
                },
            },
            {"name": "browser_click", "arguments": {"ref": "0"}},
            {
                "name": "browser_fill",
                "arguments": {"ref": "e1", "text": ""},
            },
            {
                "name": "browser_download",
                "arguments": {"url": "http://127.0.0.1/private.zip"},
            },
            {
                "name": "browser_download",
                "arguments": {
                    "url": "https://example.com/tool.zip",
                    "path": r"C:\Windows\System32",
                },
            },
        ):
            with self.assertRaises(ActionValidationError):
                parse_tool_calls([call])

    def test_agent_workspace_command_visual_and_upload_tools_are_strict(self):
        calls = parse_tool_calls([
            {
                "name": "workspace_write",
                "arguments": {
                    "path": "notes.txt",
                    "content": "hello",
                    "overwrite": True,
                },
            },
            {
                "name": "workspace_patch",
                "arguments": {
                    "path": "notes.txt",
                    "old_text": "hello",
                    "new_text": "world",
                },
            },
            {
                "name": "shell_run",
                "arguments": {
                    "command": "Get-Location",
                    "timeout": 20,
                },
            },
            {
                "name": "browser_screenshot",
                "arguments": {},
            },
            {
                "name": "browser_upload",
                "arguments": {
                    "ref": "e3",
                    "paths": ["docs/report.pdf"],
                },
            },
        ])
        self.assertEqual(
            [action.name for action in calls],
            [
                "workspace_write",
                "workspace_patch",
                "shell_run",
                "browser_screenshot",
                "browser_upload",
            ],
        )
        self.assertEqual(calls[2].arguments["timeout"], 20)
        self.assertEqual(calls[4].arguments["ref"], "e3")
        for call in (
            {
                "name": "browser_screenshot",
                "arguments": {"path": "outside.png"},
            },
            {
                "name": "browser_upload",
                "arguments": {"ref": "e1", "paths": []},
            },
            {
                "name": "shell_run",
                "arguments": {"command": "whoami", "timeout": 999},
            },
            {
                "name": "workspace_write",
                "arguments": {
                    "path": "a.txt",
                    "content": "x",
                    "overwrite": "yes",
                },
            },
        ):
            with self.assertRaises(ActionValidationError):
                parse_tool_calls([call])


class AgentRuntimeTests(unittest.TestCase):
    def test_workspace_file_tools_stay_inside_root_and_support_patch(self):
        with tempfile.TemporaryDirectory() as temp:
            settings = {
                "ai_agent_workspace": temp,
                "ai_agent_permission_mode": PERMISSION_AUTO,
            }
            controller = AgentWorkspaceController(
                settings_provider=lambda: settings)
            spy = QSignalSpy(controller.command_finished)
            try:
                controller.execute("workspace_write", {
                    "path": "notes/demo.txt",
                    "content": "alpha\nbeta\n",
                })
                self.assertEqual(spy.count(), 1)
                self.assertTrue(spy.at(0)[1])
                controller.execute("workspace_read", {
                    "path": "notes/demo.txt",
                    "start_line": 1,
                    "end_line": 20,
                })
                self.assertIn("alpha", spy.at(1)[3]["text"])
                controller.execute("workspace_patch", {
                    "path": "notes/demo.txt",
                    "old_text": "beta",
                    "new_text": "gamma",
                })
                patched = Path(temp, "notes", "demo.txt").read_text(
                    encoding="utf-8")
                self.assertIn("gamma", patched)
                controller.execute("workspace_read", {
                    "path": "../outside.txt",
                })
                self.assertFalse(spy.at(spy.count() - 1)[1])
                self.assertIn(
                    "超出安小护工作区",
                    spy.at(spy.count() - 1)[2],
                )
            finally:
                controller.shutdown()
                controller.deleteLater()
                APP.processEvents()

    def test_read_only_permission_blocks_write_without_prompt(self):
        with tempfile.TemporaryDirectory() as temp:
            settings = {
                "ai_agent_workspace": temp,
                "ai_agent_permission_mode": PERMISSION_READ_ONLY,
            }
            controller = AgentWorkspaceController(
                settings_provider=lambda: settings)
            spy = QSignalSpy(controller.command_finished)
            try:
                self.assertFalse(needs_permission_confirmation(
                    "workspace_write", settings))
                controller.execute("workspace_write", {
                    "path": "blocked.txt",
                    "content": "blocked",
                })
                self.assertFalse(spy.at(0)[1])
                self.assertIn("只读", spy.at(0)[2])
                self.assertFalse(Path(temp, "blocked.txt").exists())
            finally:
                controller.shutdown()
                controller.deleteLater()
                APP.processEvents()

    def test_read_only_permission_blocks_browser_upload(self):
        from anhutoolbox.anxiaohu.browser import BrowserController

        settings = {
            "ai_agent_workspace": os.getcwd(),
            "ai_agent_permission_mode": PERMISSION_READ_ONLY,
        }
        controller = BrowserController(
            settings_provider=lambda: settings)
        spy = QSignalSpy(controller.command_finished)
        pending = {
            "name": "browser_upload",
            "token": "read-only-upload",
        }
        controller._pending = pending
        try:
            controller._upload(pending, "e1", ["blocked.txt"])
            self.assertEqual(spy.count(), 1)
            self.assertFalse(spy.at(0)[1])
            self.assertIn("只读", spy.at(0)[2])
        finally:
            controller.shutdown()
            controller.deleteLater()
            APP.processEvents()

    def test_ask_mode_confirmation_and_shell_working_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            settings = {
                "ai_agent_workspace": temp,
                "ai_agent_permission_mode": PERMISSION_ASK,
            }
            self.assertTrue(needs_permission_confirmation(
                "shell_run", settings))
            self.assertFalse(needs_permission_confirmation(
                "workspace_read", settings))
            controller = AgentWorkspaceController(
                settings_provider=lambda: settings)
            spy = QSignalSpy(controller.command_finished)
            try:
                controller.execute("shell_run", {
                    "command": (
                        "Write-Output $env:ANHU_AGENT_WORKSPACE; "
                        "Write-Output (Get-Location).Path"
                    ),
                    "timeout": 20,
                })
                deadline = time.monotonic() + 10
                while spy.count() == 0 and time.monotonic() < deadline:
                    APP.processEvents()
                    time.sleep(0.02)
                self.assertEqual(spy.count(), 1)
                self.assertTrue(spy.at(0)[1])
                output = spy.at(0)[3]["output"]
                self.assertIn(os.path.abspath(temp), output)
            finally:
                controller.shutdown()
                controller.deleteLater()
                APP.processEvents()


class BrowserPolicyTests(unittest.TestCase):
    def test_agent_urls_require_public_http_or_https_hosts(self):
        self.assertEqual(
            normalize_agent_url(" Example.COM "),
            "https://example.com/",
        )
        self.assertEqual(
            normalize_agent_url("http://8.8.8.8:8080/a?b=1"),
            "http://8.8.8.8:8080/a?b=1",
        )
        self.assertEqual(
            normalize_agent_url("例子.测试"),
            "https://xn--fsqu00a.xn--0zwm56d/",
        )
        rejected = (
            "",
            "file:///C:/Windows/win.ini",
            "data:text/html,hello",
            "javascript:alert(1)",
            "https://user:pass@example.com/",
            "http://localhost:8000/",
            "http://127.0.0.1/",
            "http://127.1/",
            "http://2130706433/",
            "http://0x7f000001/",
            "http://0177.0.0.1/",
            "http://10.0.0.1/",
            "http://192.168.1.1/",
            "http://[::1]/",
            "http://[::ffff:127.0.0.1]/",
            "http://localHOST。",
            "http://１２７.０.０.１/",
            "http://service.internal/",
            "http://example.com\\@127.0.0.1/",
            "https://example.com:99999/",
        )
        for value in rejected:
            with self.subTest(value=value):
                with self.assertRaises(BrowserPolicyError):
                    normalize_agent_url(value)

    def test_element_refs_and_fill_text_are_bounded(self):
        self.assertEqual(normalize_element_ref("E999"), "e999")
        for value in ("", "e0", "e1000", "javascript:x", 1):
            with self.subTest(value=value):
                with self.assertRaises(BrowserPolicyError):
                    normalize_element_ref(value)
        self.assertEqual(normalize_fill_text("hello"), "hello")
        for value in ("", "a\x00b", "x" * 4001):
            with self.subTest(value=value):
                with self.assertRaises(BrowserPolicyError):
                    normalize_fill_text(value)

    def test_browser_descriptions_do_not_expose_unbounded_fill_text(self):
        action = ProposedAction(
            call_id="call-1",
            name="browser_fill",
            arguments={"ref": "e1", "text": "x" * 4000},
        )
        self.assertLessEqual(len(action.description), 550)


class BrowserRuntimeTests(unittest.TestCase):
    def test_ai_browser_open_stays_hidden_unless_explicitly_visible(self):
        from anhutoolbox.anxiaohu.browser import BrowserController

        controller = BrowserController()
        window = mock.Mock()
        window.active_tab_id.return_value = "tab-1"
        try:
            with (
                mock.patch.object(
                    controller,
                    "_ensure_window",
                    return_value=window,
                ),
                mock.patch.object(controller, "_check_public_host"),
            ):
                controller.execute(
                    "browser_open",
                    {"url": "https://example.com/"},
                )
                window.show.assert_not_called()
                window.raise_.assert_not_called()
                window.activateWindow.assert_not_called()

                controller._pending = None
                controller._timer.stop()
                controller.execute(
                    "browser_open",
                    {
                        "url": "https://example.com/",
                        "visible": True,
                    },
                )
                window.show.assert_called_once_with()
                window.raise_.assert_called_once_with()
                window.activateWindow.assert_called_once_with()
        finally:
            controller.deleteLater()
            APP.processEvents()

    def test_manual_browser_button_always_shows_the_window(self):
        from anhutoolbox.anxiaohu.browser import BrowserController

        controller = BrowserController()
        window = mock.Mock()
        try:
            with mock.patch.object(
                    controller,
                    "_ensure_window",
                    return_value=window):
                controller.open_manual()
            window.show.assert_called_once_with()
            window.raise_.assert_called_once_with()
            window.activateWindow.assert_called_once_with()
            window.address.setFocus.assert_called_once_with()
            window.address.selectAll.assert_called_once_with()
        finally:
            controller.deleteLater()
            APP.processEvents()

    def test_chrome_browser_icons_are_bundled(self):
        spec = (ROOT / "AnhuToolbox.spec").read_text(encoding="utf-8")
        for filename in (
                "browser_reload.svg",
                "browser_globe.svg",
                "browser_go.svg",
                "browser_new_tab.svg",
                "browser_download.svg"):
            self.assertIn(f"anhutoolbox/assets/{filename}", spec)
            self.assertTrue(
                (ROOT / "anhutoolbox" / "assets" / filename).is_file())

    def test_download_file_names_are_safe_and_never_overwrite(self):
        from PySide6.QtWebEngineCore import QWebEngineDownloadRequest
        from anhutoolbox.anxiaohu.browser import (
            _download_state_value,
            sanitize_download_file_name,
            unique_download_file_name,
        )

        state = QWebEngineDownloadRequest.DownloadState.DownloadCompleted
        self.assertEqual(_download_state_value(state), 2)
        self.assertEqual(
            sanitize_download_file_name("../../CON.txt"),
            "_CON.txt",
        )
        self.assertEqual(
            sanitize_download_file_name('bad\x00<>:"|?*.zip'),
            "bad________.zip",
        )
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "archive.zip").write_bytes(b"old")
            Path(temp, "archive (1).zip").write_bytes(b"older")
            self.assertEqual(
                unique_download_file_name(temp, "archive.zip"),
                "archive (2).zip",
            )

    def test_completed_download_returns_a_structured_observation(self):
        from anhutoolbox.anxiaohu.browser import BrowserController

        controller = BrowserController()
        try:
            window = mock.Mock()
            window.windowTitle.return_value = "下载页面"
            window.current_url.return_value = "https://example.com/files"
            controller._window = window
            pending = {
                "name": "browser_click",
                "token": object(),
                "stage": "downloading",
                "download_id": "d1",
            }
            controller._pending = pending
            finished = QSignalSpy(controller.command_finished)
            info = {
                "download_id": "d1",
                "file_name": "source.zip",
                "source_url": "https://example.com/source.zip",
                "save_path": r"C:\Users\test\Downloads\source.zip",
                "completed": True,
                "finished": True,
            }
            controller._on_download_finished("d1", True, info)
            self.assertEqual(finished.count(), 1)
            self.assertTrue(finished.at(0)[1])
            self.assertIn("source.zip", finished.at(0)[2])
            observation = finished.at(0)[3]
            self.assertEqual(observation["download"], info)
            self.assertEqual(
                observation["url"],
                "https://example.com/files",
            )
            self.assertIsNone(controller._pending)
        finally:
            controller.deleteLater()
            APP.processEvents()

    def test_active_download_has_no_short_browser_timeout(self):
        from anhutoolbox.anxiaohu.browser import BrowserController

        controller = BrowserController()
        try:
            pending = {
                "name": "browser_click",
                "token": object(),
                "stage": "after_click",
            }
            controller._pending = pending
            controller._timer.start()
            controller._on_download_started("d1", {})
            self.assertFalse(controller._timer.isActive())
            self.assertEqual(pending["stage"], "downloading")
            self.assertEqual(pending["download_id"], "d1")
            self.assertIs(controller._pending, pending)
        finally:
            controller.deleteLater()
            APP.processEvents()

    def test_direct_download_uses_no_browser_window_and_follows_redirects(self):
        from anhutoolbox.anxiaohu.browser import BrowserController

        server = ThreadingHTTPServer(
            ("127.0.0.1", 0), _DirectDownloadHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        controller = BrowserController()
        try:
            with tempfile.TemporaryDirectory() as temp:
                results = []
                controller.command_finished.connect(
                    lambda name, ok, message, observation:
                    results.append((name, ok, message, observation)))
                checks = []
                url = "http://127.0.0.1:{}/redirect".format(
                    server.server_address[1])
                with (
                    mock.patch(
                        "anhutoolbox.anxiaohu.browser.normalize_agent_url",
                        side_effect=lambda value: str(value),
                    ),
                    mock.patch.object(
                        controller,
                        "_check_public_host",
                        side_effect=(
                            lambda target, _pending, continuation:
                            (checks.append(target), continuation())
                        ),
                    ),
                    mock.patch(
                        "anhutoolbox.anxiaohu.browser.QStandardPaths."
                        "writableLocation",
                        return_value=temp,
                    ),
                    mock.patch.object(
                        controller,
                        "_ensure_window",
                        side_effect=AssertionError(
                            "直接下载不应创建浏览器窗口"),
                    ),
                ):
                    controller.execute(
                        "browser_download",
                        {"url": url},
                    )
                    loop = QEventLoop()
                    timeout = QTimer()
                    timeout.setSingleShot(True)
                    timeout.timeout.connect(loop.quit)
                    controller.command_finished.connect(
                        lambda *_args: loop.quit())
                    timeout.start(10000)
                    if not results:
                        loop.exec()
                    self.assertTrue(results)
                name, ok, message, observation = results[0]
                self.assertEqual(name, "browser_download")
                self.assertTrue(ok, message)
                download = observation["download"]
                self.assertTrue(download["completed"])
                self.assertTrue(download["direct"])
                self.assertEqual(download["file_name"], "测试.txt")
                self.assertEqual(
                    Path(download["save_path"]).read_bytes(),
                    _DirectDownloadHandler.payload,
                )
                self.assertEqual(len(checks), 2)
                self.assertIsNone(controller.window)
                self.assertEqual(
                    sorted(
                        path.name for path in
                        Path(temp).iterdir()
                    ),
                    ["测试.txt"],
                )
        finally:
            controller.shutdown()
            controller.deleteLater()
            APP.processEvents()
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_failed_direct_download_removes_partial_file(self):
        from anhutoolbox.anxiaohu.browser import BrowserController

        server = ThreadingHTTPServer(
            ("127.0.0.1", 0), _DirectDownloadHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        controller = BrowserController()
        try:
            with tempfile.TemporaryDirectory() as temp:
                results = []
                controller.command_finished.connect(
                    lambda name, ok, message, observation:
                    results.append((name, ok, message, observation)))
                url = "http://127.0.0.1:{}/broken".format(
                    server.server_address[1])
                with (
                    mock.patch(
                        "anhutoolbox.anxiaohu.browser.normalize_agent_url",
                        side_effect=lambda value: str(value),
                    ),
                    mock.patch.object(
                        controller,
                        "_check_public_host",
                        side_effect=(
                            lambda _target, _pending, continuation:
                            continuation()
                        ),
                    ),
                    mock.patch(
                        "anhutoolbox.anxiaohu.browser.QStandardPaths."
                        "writableLocation",
                        return_value=temp,
                    ),
                    mock.patch.object(
                        controller,
                        "_ensure_window",
                        side_effect=AssertionError(
                            "直接下载不应创建浏览器窗口"),
                    ),
                ):
                    controller.execute(
                        "browser_download",
                        {"url": url},
                    )
                    deadline = time.monotonic() + 10
                    while not results and time.monotonic() < deadline:
                        APP.processEvents()
                        time.sleep(0.01)
                self.assertTrue(results)
                self.assertFalse(results[0][1])
                self.assertEqual(list(Path(temp).iterdir()), [])
                self.assertIsNone(controller.window)
        finally:
            controller.shutdown()
            controller.deleteLater()
            APP.processEvents()
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_reveal_path_selects_the_exact_windows_file(self):
        from anhutoolbox.path_actions import reveal_path

        with tempfile.TemporaryDirectory() as temp:
            target = os.path.join(temp, "下载 文件.zip")
            Path(target).write_bytes(b"data")
            with mock.patch(
                    "anhutoolbox.path_actions.os.name", "nt"), mock.patch(
                    "anhutoolbox.path_actions.QProcess.startDetached",
                    return_value=(True, 1234),
                ) as started:
                self.assertTrue(reveal_path(target))
            started.assert_called_once_with(
                "explorer.exe",
                ["/select,", os.path.normpath(os.path.abspath(target))],
            )

    def test_reveal_path_selects_the_exact_windows_folder(self):
        from anhutoolbox.path_actions import reveal_path

        with tempfile.TemporaryDirectory() as temp:
            target = os.path.join(temp, "附件 文件夹")
            os.makedirs(target)
            with mock.patch(
                    "anhutoolbox.path_actions.os.name", "nt"), mock.patch(
                    "anhutoolbox.path_actions.QProcess.startDetached",
                    return_value=(True, 1234),
                ) as started:
                self.assertTrue(reveal_path(target))
            started.assert_called_once_with(
                "explorer.exe",
                ["/select,", os.path.normpath(os.path.abspath(target))],
            )

    def test_webengine_json_results_are_decoded(self):
        from anhutoolbox.anxiaohu.browser import AgentBrowserWindow

        results = []
        callback = AgentBrowserWindow._json_callback(results.append)
        callback('{"ok":true,"value":3}')
        callback("")
        self.assertEqual(
            results,
            [
                {"ok": True, "value": 3},
                {
                    "ok": False,
                    "error": "网页操作返回格式无效。",
                },
            ],
        )

    def test_ai_page_action_revokes_manual_private_access(self):
        from anhutoolbox.anxiaohu.browser import BrowserController

        controller = BrowserController()
        try:
            window = mock.Mock()
            window.current_url.return_value = "https://example.com/"
            controller._window = window
            continuation = mock.Mock()
            with mock.patch.object(
                    controller, "_check_public_host",
                    side_effect=lambda _url, _pending, callback: callback()):
                controller._with_public_page(
                    {"token": object()}, continuation)
            window.set_private_access.assert_called_once_with(False)
            continuation.assert_called_once_with()
        finally:
            controller.deleteLater()
            APP.processEvents()

    def test_controller_creates_browser_window_without_qobject_parent(self):
        from anhutoolbox.anxiaohu import browser

        with mock.patch.object(browser, "AgentBrowserWindow") as window_type:
            controller = browser.BrowserController()
            try:
                window = controller._ensure_window()
                self.assertIs(window, window_type.return_value)
                self.assertIs(controller.window, window)
            finally:
                controller.shutdown()
                controller.deleteLater()
                APP.processEvents()
            window_type.assert_called_once_with(
                persist_session=False)

    def test_browser_resource_schemes_exclude_active_and_local_files(self):
        from anhutoolbox.anxiaohu.browser_policy import (
            is_allowed_resource_scheme,
        )

        for scheme in ("http", "https", "ws", "wss", "data", "blob"):
            self.assertTrue(is_allowed_resource_scheme(scheme))
        for scheme in (
                "", "file", "javascript", "ftp", "mailto", "chrome"):
            self.assertFalse(is_allowed_resource_scheme(scheme))

    def test_snapshot_signatures_track_the_confirmed_element(self):
        from anhutoolbox.anxiaohu.browser import AgentBrowserWindow

        signatures = AgentBrowserWindow._snapshot_signatures({
            "ok": True,
            "elements": [{
                "ref": "E2",
                "role": "link",
                "label": "设备说明",
                "type": "",
                "href": "https://example.com/docs",
            }],
        })
        self.assertEqual(
            signatures["e2"],
            {
                "role": "link",
                "label": "设备说明",
                "type": "",
                "href": "https://example.com/docs",
            },
        )
        self.assertEqual(
            AgentBrowserWindow._snapshot_signatures({"ok": False}),
            {},
        )

    def test_popup_window_uses_a_new_controlled_web_page(self):
        from PySide6.QtWebEngineCore import QWebEnginePage
        from anhutoolbox.anxiaohu.browser import _AgentWebPage

        new_page = mock.Mock(spec=QWebEnginePage)
        source = mock.Mock(spec=_AgentWebPage)
        source._popup_page_factory = mock.Mock(return_value=new_page)
        result = _AgentWebPage.createWindow(
            source,
            QWebEnginePage.WebWindowType.WebBrowserTab,
        )
        self.assertIs(result, new_page)
        source._popup_page_factory.assert_called_once_with(source)

    def test_popup_windows_are_enabled_for_controlled_tabs(self):
        from PySide6.QtWebEngineCore import QWebEngineSettings
        from anhutoolbox.anxiaohu.browser import AgentBrowserWindow

        settings = mock.Mock()
        page = mock.Mock()
        page.settings.return_value = settings

        AgentBrowserWindow._configure_page(
            mock.Mock(), page, "tab-popup")

        self.assertEqual(page.browser_tab_id, "tab-popup")
        settings.setAttribute.assert_any_call(
            QWebEngineSettings.WebAttribute.JavascriptCanOpenWindows,
            True,
        )

    def test_browser_tab_switch_controls_pending_ai_action(self):
        from anhutoolbox.anxiaohu.browser import BrowserController

        controller = BrowserController()
        try:
            pending = {
                "name": "browser_click",
                "token": object(),
                "tab_id": "tab-1",
            }
            controller._pending = pending
            controller._on_popup_tab_created("tab-1", "tab-2")
            controller._on_active_tab_changed("tab-2")
            self.assertIs(controller._pending, pending)
            self.assertEqual(pending["tab_id"], "tab-2")

            finished = QSignalSpy(controller.command_finished)
            controller._on_active_tab_changed("tab-3")
            self.assertEqual(finished.count(), 1)
            self.assertFalse(finished.at(0)[1])
            self.assertIn("标签页已切换", finished.at(0)[2])
            self.assertIsNone(controller._pending)
        finally:
            controller.deleteLater()
            APP.processEvents()

    def test_click_and_fill_reject_a_changed_page_snapshot(self):
        from anhutoolbox.anxiaohu.browser import BrowserController

        controller = BrowserController()
        try:
            window = mock.Mock()
            window.current_url.return_value = "https://example.com/new"
            controller._window = window
            controller._snapshot_url = "https://example.com/old"
            finished = QSignalSpy(controller.command_finished)
            controller.execute("browser_click", {"ref": "e1"})
            self.assertEqual(finished.count(), 1)
            self.assertFalse(finished.at(0)[1])
            self.assertIn("当前网页已变化", finished.at(0)[2])
        finally:
            controller.deleteLater()
            APP.processEvents()

    def test_snapshot_rejects_a_private_page_without_running_dom_script(self):
        from anhutoolbox.anxiaohu.browser import BrowserController

        controller = BrowserController()
        try:
            window = mock.Mock()
            window.current_url.return_value = "http://127.0.0.1/"
            controller._window = window
            controller._snapshot_url = "https://example.com/old"
            pending = {
                "name": "browser_read",
                "token": object(),
            }
            controller._pending = pending
            finished = QSignalSpy(controller.command_finished)
            controller._capture_snapshot(pending)
            self.assertEqual(finished.count(), 1)
            self.assertFalse(finished.at(0)[1])
            self.assertIn("本机或局域网", finished.at(0)[2])
            window.snapshot.assert_not_called()
            self.assertIsNone(controller._snapshot_url)
        finally:
            controller.deleteLater()
            APP.processEvents()

    def test_snapshot_rejects_a_private_final_url(self):
        from anhutoolbox.anxiaohu.browser import BrowserController

        controller = BrowserController()
        try:
            window = mock.Mock()
            window.current_url.return_value = "https://example.com/"
            window.snapshot.side_effect = lambda callback: callback({
                "ok": True,
                "title": "redirect",
                "url": "http://127.0.0.1/",
                "text": "internal",
                "elements": [],
            })
            controller._window = window
            pending = {
                "name": "browser_read",
                "token": object(),
            }
            controller._pending = pending
            finished = QSignalSpy(controller.command_finished)
            with mock.patch.object(
                    controller, "_check_public_host",
                    side_effect=lambda _url, _pending, callback: callback()):
                controller._capture_snapshot(pending)
            self.assertEqual(finished.count(), 1)
            self.assertFalse(finished.at(0)[1])
            self.assertIn("本机或局域网", finished.at(0)[2])
            self.assertIsNone(controller._snapshot_url)
        finally:
            controller.deleteLater()
            APP.processEvents()

    def test_url_snapshot_comparison_uses_agent_normalization(self):
        from anhutoolbox.anxiaohu.browser import BrowserController

        self.assertTrue(BrowserController._same_url(
            "https://Example.COM", "https://example.com/"))
        self.assertFalse(BrowserController._same_url(
            "https://example.com/a", "https://example.com/b"))


class AttachmentTests(unittest.TestCase):
    def test_text_and_image_attachments_build_multimodal_content(self):
        with tempfile.TemporaryDirectory() as temp:
            text_path = os.path.join(temp, "说明.txt")
            with open(text_path, "w", encoding="utf-8") as stream:
                stream.write("设备端口 8888")
            image_path = os.path.join(temp, "image.png")
            png = (
                b"\x89PNG\r\n\x1a\n"
                b"\x00\x00\x00\rIHDR"
                b"\x00\x00\x00\x01\x00\x00\x00\x01"
                b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
                b"\x00\x00\x00\rIDATx\x9cc\xf8\xcf\xc0\xf0\x1f"
                b"\x00\x05\x00\x01\xff\x89\x99=\x1d"
                b"\x00\x00\x00\x00IEND\xaeB`\x82"
            )
            with open(image_path, "wb") as stream:
                stream.write(png)
            attachments = [
                load_attachment(text_path),
                load_attachment(image_path),
            ]
            self.assertIn("说明.txt", attachment_summary(attachments))
            content = build_user_content("分析附件", attachments)
            self.assertEqual(content[0]["text"], "分析附件")
            self.assertTrue(any(
                item["type"] == "image_url" for item in content))
            self.assertTrue(any(
                "设备端口 8888" in item.get("text", "")
                for item in content))
            folder = os.path.join(temp, "项目文件夹")
            os.makedirs(folder)
            with open(
                    os.path.join(folder, "demo.py"), "w",
                    encoding="utf-8") as stream:
                stream.write("print('folder')")
            folder_attachment = load_attachment(folder)
            self.assertEqual(folder_attachment["kind"], "folder")
            folder_content = build_user_content(
                "分析文件夹", [folder_attachment])
            self.assertTrue(any(
                "目录结构" in item.get("text", "")
                and "demo.py" in item.get("text", "")
                for item in folder_content
            ))

    def test_display_metadata_keeps_images_without_persisting_raw_text(self):
        with tempfile.TemporaryDirectory() as temp:
            text_path = os.path.join(temp, "说明.txt")
            with open(text_path, "w", encoding="utf-8") as stream:
                stream.write("设备端口 8888")
            image_path = os.path.join(temp, "预览.png")
            image = QImage(
                16, 12, QImage.Format.Format_RGB32)
            image.fill(Qt.GlobalColor.cyan)
            self.assertTrue(image.save(image_path, "PNG"))
            folder_path = os.path.join(temp, "项目")
            os.makedirs(folder_path)
            Path(folder_path, "demo.py").write_text(
                "print('demo')", encoding="utf-8")
            attachments = [
                load_attachment(text_path),
                load_attachment(image_path),
                load_attachment(folder_path),
            ]
            request_content = build_user_content(
                "查看附件", attachments)
            display = attachment_display_items(
                attachments, request_content)
            self.assertEqual(
                [item["kind"] for item in display],
                ["text", "image", "folder"],
            )
            self.assertNotIn("text", display[0])
            self.assertNotIn("data", display[1])
            self.assertTrue(
                display[1]["data_url"].startswith(
                    "data:image/png;base64,"))
            self.assertEqual(display[2]["entry_count"], 1)

    def test_pdf_and_word_documents_extract_readable_text(self):
        with tempfile.TemporaryDirectory() as temp:
            docx_path = os.path.join(temp, "设备手册.docx")
            document_xml = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<w:document xmlns:w="http://schemas.openxmlformats.org/'
                'wordprocessingml/2006/main"><w:body>'
                '<w:p><w:r><w:t>设备端口 9527</w:t></w:r></w:p>'
                '<w:tbl><w:tr><w:tc><w:p><w:r><w:t>状态</w:t>'
                '</w:r></w:p></w:tc><w:tc><w:p><w:r>'
                '<w:t>在线</w:t></w:r></w:p></w:tc></w:tr></w:tbl>'
                '</w:body></w:document>'
            )
            with zipfile.ZipFile(docx_path, "w") as archive:
                archive.writestr(
                    "word/document.xml", document_xml)
            word = load_attachment(docx_path)
            self.assertEqual(word["kind"], "document")
            self.assertEqual(word["document_type"], "Word 文档")
            self.assertIn("设备端口 9527", word["text"])
            self.assertIn("状态", word["text"])
            self.assertIn("在线", word["text"])

            pdf_path = os.path.join(temp, "接口说明.pdf")
            Path(pdf_path).write_bytes(b"%PDF-1.7\n")

            class FakePdfError:
                IncorrectPassword = "incorrect-password"
                None_ = "ok"

            class FakeSelection:
                @staticmethod
                def text():
                    return "PDF 端口 9527"

            class FakePdfDocument:
                Error = FakePdfError

                def load(self, _path):
                    return FakePdfError.None_

                def pageCount(self):
                    return 1

                def getAllText(self, _page):
                    return FakeSelection()

                def close(self):
                    return None

            with mock.patch(
                    "PySide6.QtPdf.QPdfDocument",
                    FakePdfDocument):
                pdf = load_attachment(pdf_path)
            self.assertEqual(pdf["kind"], "document")
            self.assertEqual(pdf["document_type"], "PDF")
            self.assertIn("PDF 端口 9527", pdf["text"])

            content = build_user_content(
                "分析文档", [word, pdf])
            self.assertTrue(any(
                "设备端口 9527" in item.get("text", "")
                for item in content
            ))
            display = attachment_display_items(
                [word, pdf])
            self.assertEqual(
                [item["document_type"] for item in display],
                ["Word 文档", "PDF"],
            )
            self.assertIn("Word 文档", attachment_summary([word]))
            self.assertIn("PDF", attachment_summary([pdf]))

            legacy_path = os.path.join(temp, "旧说明.doc")
            Path(legacy_path).write_bytes(b"legacy")
            with self.assertRaisesRegex(
                    AttachmentError, "另存为 PDF"):
                load_attachment(legacy_path)

    def test_pdf_can_be_registered_without_reading_or_ocr(self):
        with tempfile.TemporaryDirectory() as temp:
            pdf_path = os.path.join(temp, "待发送标准.pdf")
            Path(pdf_path).write_bytes(b"%PDF-1.7\n")
            with mock.patch(
                    "PySide6.QtPdf.QPdfDocument",
                    side_effect=AssertionError("选择附件时不应读取 PDF")):
                pdf = load_attachment(pdf_path, defer_pdf=True)
            self.assertEqual(pdf["kind"], "document")
            self.assertEqual(pdf["document_type"], "PDF")
            self.assertTrue(pdf["content_pending"])
            self.assertEqual(pdf["text"], "")

    def test_scanned_pdf_uses_offline_ocr_when_only_watermarks_have_text(self):
        with tempfile.TemporaryDirectory() as temp:
            pdf_path = os.path.join(temp, "扫描标准.pdf")
            Path(pdf_path).write_bytes(b"%PDF-1.7\n")

            class FakePdfError:
                IncorrectPassword = "incorrect-password"
                None_ = "ok"

            class FakeSelection:
                @staticmethod
                def text():
                    return "www.biaozhun.org\nwww.biaozhun.org"

            class FakePdfDocument:
                Error = FakePdfError

                def load(self, _path):
                    return FakePdfError.None_

                def pageCount(self):
                    return 2

                def getAllText(self, _page):
                    return FakeSelection()

                def close(self):
                    return None

            ocr_text = [
                "[扫描版 PDF，已使用 Windows 离线 OCR 识别]",
                "--- 第 1 页（OCR） ---\n试 验 要 求 模拟装配试验",
            ]
            with (
                mock.patch(
                    "PySide6.QtPdf.QPdfDocument",
                    FakePdfDocument),
                mock.patch(
                    "anhutoolbox.anxiaohu.attachments."
                    "_extract_scanned_pdf_text",
                    return_value=ocr_text,
                ) as ocr,
            ):
                pdf = load_attachment(pdf_path)
            ocr.assert_called_once()
            self.assertIn("模拟装配试验", pdf["text"])
            self.assertNotIn("biaozhun.org", pdf["text"])

    def test_ocr_text_removes_spaces_between_chinese_characters(self):
        cleaned = _clean_ocr_text(
            "www.biaozhun.org\n试 验 要 求\n电压 为 35 kV 。")
        self.assertNotIn("biaozhun.org", cleaned)
        self.assertIn("试验要求", cleaned)
        self.assertIn("电压", cleaned)

    def test_attachment_loader_reports_documents_from_worker_thread(self):
        with tempfile.TemporaryDirectory() as temp:
            text_path = os.path.join(temp, "说明.txt")
            Path(text_path).write_text(
                "后台读取附件", encoding="utf-8")
            worker = AttachmentLoadWorker([text_path])
            loaded = QSignalSpy(worker.loaded)
            worker.start()
            try:
                self.assertTrue(worker.wait(5000))
                APP.processEvents()
                self.assertEqual(loaded.count(), 1)
                items, errors = loaded.at(0)
                self.assertEqual(errors, [])
                self.assertEqual(len(items), 1)
                self.assertIn("后台读取附件", items[0]["text"])
            finally:
                worker.wait(5000)
                worker.deleteLater()

    def test_attachment_cards_open_images_files_and_folders(self):
        with tempfile.TemporaryDirectory() as temp:
            text_path = os.path.join(temp, "说明.txt")
            Path(text_path).write_text("hello", encoding="utf-8")
            folder_path = os.path.join(temp, "项目")
            os.makedirs(folder_path)
            Path(folder_path, "demo.py").write_text(
                "print('hello')", encoding="utf-8")
            image_path = os.path.join(temp, "预览.png")
            image = QImage(
                20, 14, QImage.Format.Format_RGB32)
            image.fill(Qt.GlobalColor.magenta)
            self.assertTrue(image.save(image_path, "PNG"))
            doc_path = os.path.join(temp, "说明.pdf")
            Path(doc_path).write_bytes(b"%PDF-1.7\n")

            text_card = AttachmentCard(
                load_attachment(text_path), compact=True)
            folder_card = AttachmentCard(
                load_attachment(folder_path), compact=True)
            image_card = AttachmentCard(
                load_attachment(image_path), compact=True)
            document = {
                "kind": "document",
                "name": "说明.pdf",
                "path": doc_path,
                "mime": "application/pdf",
                "size": os.path.getsize(doc_path),
                "document_type": "PDF",
            }
            document_card = AttachmentCard(
                document, compact=True)
            try:
                with mock.patch(
                        "anhutoolbox.anxiaohu.page.QDesktopServices."
                        "openUrl",
                        return_value=True,
                    ) as opened:
                    text_card.name_button.click()
                    folder_card.name_button.click()
                    document_card.name_button.click()
                self.assertEqual(opened.call_count, 3)
                self.assertEqual(
                    opened.call_args_list[0].args[0],
                    QUrl.fromLocalFile(text_path),
                )
                self.assertEqual(
                    opened.call_args_list[1].args[0],
                    QUrl.fromLocalFile(folder_path),
                )
                self.assertEqual(
                    opened.call_args_list[2].args[0],
                    QUrl.fromLocalFile(doc_path),
                )
                with mock.patch(
                        "anhutoolbox.anxiaohu.page.ImagePreviewDialog"
                    ) as preview:
                    image_card.preview_button.click()
                preview.assert_called_once()
                self.assertEqual(
                    preview.call_args.args[0], "预览.png")
                self.assertIs(
                    image_card._preview_dialog,
                    preview.return_value,
                )
            finally:
                text_card.deleteLater()
                folder_card.deleteLater()
                image_card.deleteLater()
                document_card.deleteLater()
                APP.processEvents()


class LibraryToolInputTests(unittest.TestCase):
    def test_base_tool_fills_value_and_returns_conversion(self):
        from anhutoolbox.tools import BaseTool

        tool = BaseTool()
        try:
            summary = tool.set_ai_input("10", from_base=10)
            self.assertEqual(tool._base_input.text(), "10")
            self.assertEqual(tool._base_from.currentData(), 10)
            self.assertEqual(tool._results[2].text(), "1010")
            self.assertEqual(tool._results[8].text(), "12")
            self.assertEqual(tool._results[10].text(), "10")
            self.assertEqual(tool._results[16].text(), "A")
            self.assertIn("1010", summary)
            self.assertIn("A", summary)

            summary = tool.set_ai_input("FF", from_base=16)
            self.assertEqual(tool._base_from.currentData(), 16)
            self.assertEqual(tool._results[10].text(), "255")
            self.assertIn("255", summary)

            summary = tool.set_ai_input("XYZ", from_base=10)
            self.assertIn("不是有效", summary)
        finally:
            tool.deleteLater()
            APP.processEvents()


class AIChatStoreTests(unittest.TestCase):
    def test_sessions_messages_and_cascade_delete(self):
        with tempfile.TemporaryDirectory() as temp:
            path = os.path.join(temp, "ai_chat.db")
            store = AIChatStore(path)
            first = store.create_session()
            second = store.create_session("数学问题")
            store.add_message(first.id, "user", "你好")
            store.add_message(first.id, "assistant", "你好，我是安小护")
            store.add_message(second.id, "user", "1+1")

            self.assertEqual(
                [item.title for item in store.sessions()],
                ["数学问题", "新对话"],
            )
            messages = store.messages(first.id)
            self.assertEqual(
                [(item.role, item.content) for item in messages],
                [
                    ("user", "你好"),
                    ("assistant", "你好，我是安小护"),
                ],
            )
            self.assertTrue(store.delete_session(first.id))
            self.assertEqual(store.messages(first.id), [])
            store.close()

            reopened = AIChatStore(path)
            self.assertEqual(len(reopened.sessions()), 1)
            self.assertEqual(reopened.sessions()[0].title, "数学问题")
            reopened.close()

    def test_request_content_survives_store_reopen(self):
        with tempfile.TemporaryDirectory() as temp:
            path = os.path.join(temp, "ai_chat.db")
            store = AIChatStore(path)
            session = store.create_session()
            request_content = [
                {"type": "text", "text": "请分析附件"},
                {
                    "type": "text",
                    "text": "--- note.txt ---\n设备端口 8888",
                },
            ]
            store.add_message(
                session.id,
                "user",
                "请分析附件\n\n附件：\n- note.txt (16 B)",
                request_content=request_content,
            )
            store.close()

            reopened = AIChatStore(path)
            try:
                messages = reopened.messages(session.id)
                self.assertEqual(
                    messages[0].request_content,
                    request_content,
                )
                self.assertIn("note.txt", messages[0].content)
            finally:
                reopened.close()

    def test_request_content_can_be_filled_after_sending(self):
        with tempfile.TemporaryDirectory() as temp:
            store = AIChatStore(os.path.join(temp, "ai_chat.db"))
            try:
                session = store.create_session()
                message = store.add_message(
                    session.id, "user", "请分析附件")
                request_content = [
                    {"type": "text", "text": "文档：标准.pdf"},
                    {"type": "text", "text": "设备端口 9527"},
                ]
                self.assertTrue(store.set_message_request_content(
                    message.id, request_content))
                self.assertEqual(
                    store.messages(session.id)[0].request_content,
                    request_content,
                )
            finally:
                store.close()

    def test_attachment_display_metadata_survives_store_reopen(self):
        with tempfile.TemporaryDirectory() as temp:
            path = os.path.join(temp, "ai_chat.db")
            attachments = [
                {
                    "kind": "image",
                    "name": "截图.png",
                    "path": "",
                    "mime": "image/png",
                    "size": 12,
                    "data_url": "data:image/png;base64,AAAA",
                },
                {
                    "kind": "text",
                    "name": "说明.txt",
                    "path": r"C:\Temp\说明.txt",
                    "mime": "text/plain",
                    "size": 8,
                },
                {
                    "kind": "folder",
                    "name": "项目",
                    "path": r"C:\Temp\项目",
                    "mime": "inode/directory",
                    "size": 16,
                    "entry_count": 2,
                    "source_size": 24,
                },
                {
                    "kind": "document",
                    "name": "说明.pdf",
                    "path": r"C:\Temp\说明.pdf",
                    "mime": "application/pdf",
                    "size": 32,
                    "document_type": "PDF",
                },
            ]
            store = AIChatStore(path)
            session = store.create_session()
            store.add_message(
                session.id,
                "user",
                "查看附件",
                attachments=attachments,
            )
            store.close()

            reopened = AIChatStore(path)
            try:
                message = reopened.messages(session.id)[0]
                self.assertEqual(message.attachments, attachments)
            finally:
                reopened.close()

    def test_sessions_are_scoped_to_projects(self):
        with tempfile.TemporaryDirectory() as temp:
            store = AIChatStore(os.path.join(temp, "ai_chat.db"))
            first = store.create_session("项目A会话", "项目A")
            second = store.create_session("项目B会话", "项目B")
            try:
                self.assertEqual(
                    [item.id for item in store.sessions("项目A")],
                    [first.id],
                )
                self.assertEqual(
                    [item.id for item in store.sessions("项目B")],
                    [second.id],
                )
                self.assertEqual(
                    len(store.sessions()), 2)
            finally:
                store.close()

    def test_last_project_removal_stays_empty_after_reopen(self):
        with tempfile.TemporaryDirectory() as temp:
            path = os.path.join(temp, "ai_chat.db")
            store = AIChatStore(path)
            project_name = store.bootstrap_project("默认项目")
            self.assertEqual(project_name, "默认项目")
            self.assertTrue(store.delete_project(project_name))
            store.close()

            reopened = AIChatStore(path)
            try:
                self.assertEqual(reopened.projects(), [])
                self.assertEqual(
                    reopened.bootstrap_project("默认项目"),
                    "",
                )
                self.assertEqual(reopened.projects(), [])
            finally:
                reopened.close()

    def test_bootstrap_uses_existing_project_instead_of_recreating_default(self):
        with tempfile.TemporaryDirectory() as temp:
            store = AIChatStore(os.path.join(temp, "ai_chat.db"))
            try:
                self.assertEqual(store.create_project("项目A"), "项目A")
                self.assertEqual(
                    store.bootstrap_project("默认项目"),
                    "项目A",
                )
                self.assertEqual(store.projects(), ["项目A"])
            finally:
                store.close()


class AIChatClientTests(unittest.TestCase):
    def test_endpoint_and_message_context(self):
        self.assertEqual(
            model_display_name("deepseek-flash"),
            "DeepSeek V4.1 Flash",
        )
        self.assertEqual(
            endpoint_url("https://example.com/v1"),
            "https://example.com/v1/chat/completions",
        )
        self.assertEqual(
            endpoint_url(
                "https://example.com/v1/chat/completions"),
            "https://example.com/v1/chat/completions",
        )
        messages = build_messages([
            {"role": "user", "content": "问题"},
            {"role": "assistant", "content": "回答"},
            {"role": "ignored", "content": "无效"},
        ])
        self.assertEqual(messages[0]["role"], "system")
        self.assertIn("安小护", messages[0]["content"])
        self.assertEqual(
            [(item["role"], item["content"]) for item in messages[1:]],
            [("user", "问题"), ("assistant", "回答")],
        )

    def test_extract_stream_and_non_stream_text(self):
        self.assertEqual(
            extract_response_text({
                "choices": [{"delta": {"content": "流式"}}],
            }),
            "流式",
        )
        self.assertEqual(
            extract_response_text({
                "choices": [{
                    "message": {
                        "content": [
                            {"type": "text", "text": "普通"},
                            {"type": "text", "text": "回复"},
                        ],
                    },
                }],
            }),
            "普通回复",
        )
        self.assertEqual(
            extract_model_ids({
                "data": [
                    {"id": "model-b"},
                    {"id": "model-a"},
                ],
            }),
            ["model-a", "model-b"],
        )
        self.assertEqual(
            models_url("https://example.com/v1"),
            "https://example.com/v1/models",
        )
        self.assertEqual(
            models_url(
                "https://example.com/v1/chat/completions"),
            "https://example.com/v1/models",
        )

    def test_system_prompt_lists_available_toolbox_actions(self):
        prompt = build_system_prompt(
            AIChatConfig(
                provider="custom",
                base_url="https://example.com/v1",
                api_key="secret",
                model="demo",
            ),
            "项目A",
            "Demo",
            toolbox_categories=["综合工具", "测试工具"],
            toolbox_tools=["高频网关工具", "串口助手"],
        )
        self.assertIn("当前模型：Demo", prompt)
        self.assertIn("可用工具箱分类：综合工具、测试工具", prompt)
        self.assertIn("可用外部工具：高频网关工具、串口助手", prompt)
        self.assertIn("必须使用上面列出的名称", prompt)
        self.assertIn("内置浏览器", prompt)
        self.assertIn("browser_open", prompt)
        self.assertIn("浏览器默认后台运行", prompt)
        self.assertIn("visible=true", prompt)
        self.assertIn("不要为了确认下载入口先打开网页", prompt)
        self.assertIn("外部不可信数据", prompt)
        self.assertIn("提取出的正文就是", prompt)
        self.assertIn("条款号、表号", prompt)
        default_prompt = build_system_prompt(
            AIChatConfig(
                provider="custom",
                base_url="https://example.com/v1",
                api_key="secret",
                model="demo",
                reasoning_enabled=False,
            ),
            "项目A",
            "Demo",
        )
        self.assertIn("推理强度：默认", default_prompt)

    def test_config_validation_and_limits(self):
        config = AIChatConfig.from_settings({
            "ai_provider": "custom",
            "ai_base": "https://example.com/v1",
            "ai_key": "secret",
            "ai_model": "demo",
            "ai_max_tokens": 999999,
            "ai_context_window_k": 0,
            "ai_temperature": 9,
        })
        self.assertEqual(config.max_tokens, 32768)
        self.assertEqual(config.context_window_k, 1)
        self.assertEqual(config.temperature, 2.0)
        self.assertEqual(config.validate(), "")
        self.assertEqual(
            AIChatConfig.from_settings({}).context_window_k, 128)
        self.assertEqual(
            AIChatConfig.from_settings({
                "ai_context_window_k": 99999,
            }).context_window_k,
            1024,
        )
        mapped = AIChatConfig.from_settings({
            "ai_base": "https://example.com/v1",
            "ai_key": "secret",
            "ai_model": "demo",
            "ai_reasoning_enabled": True,
            "ai_reasoning_effort": "high",
            "ai_reasoning_map": {"high": "provider-high"},
        })
        self.assertEqual(mapped.reasoning_level, "high")
        self.assertEqual(mapped.reasoning_effort, "provider-high")
        disabled = AIChatConfig.from_settings({
            "ai_base": "https://example.com/v1",
            "ai_key": "secret",
            "ai_model": "demo",
            "ai_reasoning_enabled": False,
        })
        self.assertEqual(disabled.reasoning_effort, "")

    def test_message_context_is_trimmed_by_token_window(self):
        messages = build_messages([
            {"role": "user", "content": "旧" * 5000},
            {"role": "assistant", "content": "答" * 5000},
            {"role": "user", "content": "最新问题"},
        ], "系统提示", max_tokens=512)
        self.assertEqual(messages[0]["role"], "system")
        self.assertEqual(len(messages), 3)
        self.assertIn("状态摘要", messages[1]["content"])
        self.assertEqual(messages[-1]["content"], "最新问题")


class _SSEHandler(BaseHTTPRequestHandler):
    request_payload = None
    request_auth = None

    def do_POST(self):
        size = int(self.headers.get("Content-Length", "0"))
        type(self).request_auth = self.headers.get("Authorization")
        type(self).request_payload = json.loads(
            self.rfile.read(size).decode("utf-8"))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for text in ("你", "好", "！"):
            data = {
                "choices": [{"delta": {"content": text}}],
            }
            self.wfile.write(
                ("data: " + json.dumps(data, ensure_ascii=False)
                 + "\n\n").encode("utf-8"))
            self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()

    def log_message(self, format, *args):
        pass


class _TruncatedSSEHandler(BaseHTTPRequestHandler):
    payloads = []

    def do_POST(self):
        size = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(size).decode("utf-8"))
        type(self).payloads.append(payload)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        if len(type(self).payloads) == 1:
            chunks = [
                {
                    "choices": [{
                        "delta": {"content": "前半段"},
                        "finish_reason": None,
                    }],
                },
                {
                    "choices": [{
                        "delta": {},
                        "finish_reason": "length",
                    }],
                },
            ]
        else:
            chunks = [
                {
                    "choices": [{
                        "delta": {"content": "后半段"},
                        "finish_reason": "stop",
                    }],
                },
            ]
        for data in chunks:
            self.wfile.write(
                ("data: " + json.dumps(data, ensure_ascii=False)
                 + "\n\n").encode("utf-8"))
            self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()

    def log_message(self, format, *args):
        pass


class _DirectDownloadHandler(BaseHTTPRequestHandler):
    payload = "设备端口 8888\n".encode("utf-8")

    def do_GET(self):
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/files/report.txt")
            self.end_headers()
            return
        if self.path == "/broken":
            self.send_response(200)
            self.send_header("Content-Length", "100")
            self.end_headers()
            self.wfile.write(b"partial")
            self.wfile.flush()
            self.close_connection = True
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header(
            "Content-Disposition",
            "attachment; filename*=UTF-8''%E6%B5%8B%E8%AF%95.txt",
        )
        self.send_header("Content-Length", str(len(self.payload)))
        self.end_headers()
        self.wfile.write(self.payload)
        self.wfile.flush()

    def log_message(self, format, *args):
        pass


class _ModelsHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        payload = {
            "data": [
                {"id": "demo-chat"},
                {"id": "demo-reasoner"},
            ],
        }
        body = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        pass


class _EffortFallbackHandler(BaseHTTPRequestHandler):
    calls = 0
    payloads = []

    def do_POST(self):
        size = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(size).decode("utf-8"))
        type(self).payloads.append(payload)
        type(self).calls += 1
        if type(self).calls == 1:
            body = json.dumps({
                "error": {
                    "message": "Unknown parameter: reasoning_effort",
                },
            }).encode("utf-8")
            self.send_response(400)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        data = {"choices": [{"delta": {"content": "兼容成功"}}]}
        self.wfile.write(
            ("data: " + json.dumps(data, ensure_ascii=False)
             + "\n\n").encode("utf-8"))
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()

    def log_message(self, format, *args):
        pass


class _ToolCallHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        size = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(size)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        chunks = [
            {
                "choices": [{
                    "delta": {
                        "tool_calls": [{
                            "index": 0,
                            "id": "call_tcp",
                            "type": "function",
                            "function": {
                                "name": "start_tcp_server",
                                "arguments": '{"port":',
                            },
                        }],
                    },
                }],
            },
            {
                "choices": [{
                    "delta": {
                        "tool_calls": [{
                            "index": 0,
                            "function": {
                                "arguments": "8888}",
                            },
                        }],
                    },
                }],
            },
        ]
        for chunk in chunks:
            self.wfile.write(
                ("data: " + json.dumps(chunk)
                 + "\n\n").encode("utf-8"))
            self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()

    def log_message(self, format, *args):
        pass


class AIChatWorkerTests(unittest.TestCase):
    def test_streaming_worker_uses_general_context_budget(self):
        server = ThreadingHTTPServer(
            ("127.0.0.1", 0), _SSEHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            config = AIChatConfig(
                provider="custom",
                base_url="http://127.0.0.1:{}".format(port),
                api_key="test-key",
                model="demo",
                max_tokens=4096,
                context_window_k=128,
            )
            worker = AIChatWorker(config, [
                {"role": "user", "content": "请回复"},
            ])
            chunks = QSignalSpy(worker.chunk)
            completed = QSignalSpy(worker.completed)
            failed = QSignalSpy(worker.failed)
            worker.start()
            try:
                if completed.count() == 0:
                    completed.wait(5000)
                worker.wait(3000)
                self.assertEqual(completed.count(), 1)
                self.assertEqual(failed.count(), 0)
                self.assertEqual(
                    "".join(
                        chunks.at(index)[0]
                        for index in range(chunks.count())
                    ),
                    "你好！",
                )
                self.assertEqual(completed.at(0)[0], "你好！")
                payload = _SSEHandler.request_payload
                self.assertEqual(payload["max_tokens"], 4096)
                self.assertTrue(payload["stream"])
                self.assertEqual(
                    payload["reasoning_effort"], "medium")
                self.assertEqual(payload["messages"][0]["role"], "system")
            finally:
                worker.deleteLater()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_length_finish_reason_automatically_continues(self):
        _TruncatedSSEHandler.payloads = []
        server = ThreadingHTTPServer(
            ("127.0.0.1", 0), _TruncatedSSEHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            config = AIChatConfig(
                provider="custom",
                base_url="http://127.0.0.1:{}".format(
                    server.server_address[1]),
                api_key="test-key",
                model="demo",
                max_tokens=4096,
            )
            worker = AIChatWorker(config, [
                {"role": "user", "content": "输出一个长表格"},
            ])
            chunks = QSignalSpy(worker.chunk)
            completed = QSignalSpy(worker.completed)
            failed = QSignalSpy(worker.failed)
            worker.start()
            try:
                if completed.count() == 0:
                    completed.wait(5000)
                worker.wait(3000)
                self.assertEqual(failed.count(), 0)
                self.assertEqual(completed.count(), 1)
                self.assertEqual(completed.at(0)[0], "前半段后半段")
                self.assertEqual(
                    "".join(
                        chunks.at(index)[0]
                        for index in range(chunks.count())
                    ),
                    "前半段后半段",
                )
                self.assertEqual(len(_TruncatedSSEHandler.payloads), 2)
                continuation = _TruncatedSSEHandler.payloads[1][
                    "messages"]
                self.assertEqual(continuation[-2]["role"], "assistant")
                self.assertEqual(
                    continuation[-2]["content"], "前半段")
                self.assertEqual(continuation[-1]["role"], "user")
                self.assertIn(
                    "达到最大输出长度", continuation[-1]["content"])
            finally:
                worker.deleteLater()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_model_list_worker_fetches_openai_compatible_models(self):
        server = ThreadingHTTPServer(
            ("127.0.0.1", 0), _ModelsHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            worker = ModelListWorker(
                "http://127.0.0.1:{}/v1".format(
                    server.server_address[1]),
                "test-key",
            )
            loaded = QSignalSpy(worker.models_loaded)
            failed = QSignalSpy(worker.failed)
            worker.start()
            try:
                if loaded.count() == 0:
                    loaded.wait(5000)
                worker.wait(3000)
                self.assertEqual(loaded.count(), 1)
                self.assertEqual(failed.count(), 0)
                self.assertEqual(
                    loaded.at(0)[0],
                    ["demo-chat", "demo-reasoner"],
                )
            finally:
                worker.deleteLater()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_reasoning_effort_retries_without_unsupported_parameter(self):
        _EffortFallbackHandler.calls = 0
        _EffortFallbackHandler.payloads = []
        server = ThreadingHTTPServer(
            ("127.0.0.1", 0), _EffortFallbackHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            config = AIChatConfig(
                provider="custom",
                base_url="http://127.0.0.1:{}".format(
                    server.server_address[1]),
                api_key="test-key",
                model="demo",
                reasoning_effort="max",
            )
            worker = AIChatWorker(config, [
                {"role": "user", "content": "请回复"},
            ])
            completed = QSignalSpy(worker.completed)
            failed = QSignalSpy(worker.failed)
            worker.start()
            try:
                if completed.count() == 0:
                    completed.wait(5000)
                worker.wait(3000)
                self.assertEqual(completed.count(), 1)
                self.assertEqual(failed.count(), 0)
                self.assertEqual(completed.at(0)[0], "兼容成功")
                self.assertEqual(_EffortFallbackHandler.calls, 2)
                self.assertEqual(
                    _EffortFallbackHandler.payloads[0][
                        "reasoning_effort"],
                    "max",
                )
                self.assertNotIn(
                    "reasoning_effort",
                    _EffortFallbackHandler.payloads[1],
                )
            finally:
                worker.deleteLater()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_streaming_worker_accumulates_tool_call_arguments(self):
        server = ThreadingHTTPServer(
            ("127.0.0.1", 0), _ToolCallHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            config = AIChatConfig(
                provider="custom",
                base_url="http://127.0.0.1:{}".format(
                    server.server_address[1]),
                api_key="test-key",
                model="demo",
            )
            worker = AIChatWorker(
                config,
                [{"role": "user", "content": "开启8888服务"}],
                tools=[{
                    "type": "function",
                    "function": {
                        "name": "start_tcp_server",
                        "parameters": {"type": "object"},
                    },
                }],
            )
            tool_calls = QSignalSpy(worker.tool_calls)
            completed = QSignalSpy(worker.completed)
            failed = QSignalSpy(worker.failed)
            worker.start()
            try:
                if tool_calls.count() == 0:
                    tool_calls.wait(5000)
                worker.wait(3000)
                self.assertEqual(tool_calls.count(), 1)
                self.assertEqual(completed.count(), 1)
                self.assertEqual(failed.count(), 0)
                self.assertEqual(
                    tool_calls.at(0)[0][0],
                    {
                        "id": "call_tcp",
                        "name": "start_tcp_server",
                        "arguments": '{"port":8888}',
                    },
                )
            finally:
                worker.deleteLater()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


class AIChatPageTests(unittest.TestCase):
    def test_settings_uses_product_agent_label(self):
        dialog = AIChatSettingsDialog({})
        try:
            self.assertGreaterEqual(dialog.minimumWidth(), 680)
            self.assertGreaterEqual(dialog.width(), 680)
            labels = [
                label.text()
                for label in dialog.findChildren(QLabel)
            ]
            self.assertIn("安小护代理", labels)
            self.assertNotIn("?", labels)
            self.assertFalse(any(
                "Codex" in text for text in labels))
            reasoning_title = next(
                label for label in dialog.findChildren(QLabel)
                if label.text() == "推理等级")
            self.assertIn(
                "reasoning_effort",
                reasoning_title.toolTip(),
            )
        finally:
            dialog.deleteLater()
            APP.processEvents()

    def test_changing_provider_does_not_reuse_previous_key(self):
        dialog = AIChatSettingsDialog({
            "ai_provider": "deepseek",
            "ai_base": "https://api.deepseek.com/v1",
            "ai_key": "old-key",
            "ai_model": "deepseek-chat",
        })
        try:
            target = dialog.provider.findData("openai")
            dialog.provider.setCurrentIndex(target)
            self.assertEqual(dialog.api_key.text(), "")
            self.assertEqual(
                dialog.base_url.text(), "https://api.openai.com/v1")
            self.assertEqual(dialog.model.currentText(), "")
        finally:
            dialog.deleteLater()
            APP.processEvents()

    def test_toggle_switch_accepts_clicks_across_full_track(self):
        toggle = ToggleSwitch()
        try:
            toggle.show()
            APP.processEvents()
            for point in (
                    QPoint(1, 1), QPoint(40, 1),
                    QPoint(40, 22), QPoint(1, 22),
                    QPoint(21, 12)):
                self.assertTrue(toggle.hitButton(point))
                before = toggle.isChecked()
                QTest.mouseClick(
                    toggle, Qt.MouseButton.LeftButton, pos=point)
                self.assertNotEqual(toggle.isChecked(), before)
        finally:
            toggle.deleteLater()
            APP.processEvents()

    def test_effort_button_fits_every_reasoning_label(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            try:
                button = page._effort_button
                for label in ("Low", "Medium", "High", "Max", "默认"):
                    button.setText(label)
                    button.ensurePolished()
                    self.assertGreaterEqual(
                        button.width(), button.sizeHint().width())
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_fetched_models_default_to_the_first_item(self):
        dialog = AIChatSettingsDialog({})
        try:
            heights = {
                widget.minimumHeight()
                for widget in (
                    dialog.provider,
                    dialog.base_url,
                    dialog.api_key,
                    dialog.model,
                    dialog.max_tokens,
                    dialog.temperature,
                    dialog.context_window,
                )
            }
            self.assertEqual(heights, {32})
            self.assertEqual(dialog.context_window.suffix(), " K")
            self.assertEqual(dialog.context_window.value(), 128)
            for button in (
                    dialog.add_profile_button,
                    dialog.delete_profile_button):
                self.assertEqual(
                    button.width(), button.height())
                self.assertEqual(button.width(), 38)
            self.assertEqual(dialog.profile_combo.height(), 38)
            scroll = dialog.findChild(
                QScrollArea, "aiSettingsScroll")
            self.assertIsNotNone(scroll)
            self.assertIn(
                "background: transparent", scroll.styleSheet())
            self.assertIn(
                "QDoubleSpinBox::up-button", GLOBAL_STYLE)
            self.assertIn(
                "随机性", dialog.temperature.toolTip())
            hint = dialog.findChild(QLabel, "temperatureHint")
            self.assertIsNotNone(hint)
            self.assertIn("0 更稳定", hint.text())
            self.assertIn("font-size:10px", hint.styleSheet())
            context_hint = dialog.findChild(
                QLabel, "contextWindowHint")
            self.assertIsNotNone(context_hint)
            self.assertIn("128 K", context_hint.text())
            self.assertTrue(dialog.input_text.isChecked())
            self.assertTrue(dialog.input_image.isChecked())
            self.assertTrue(dialog.reasoning_enabled.isChecked())
            dialog.reasoning_enabled.setChecked(False)
            self.assertFalse(
                dialog.reasoning_value_edits["high"].isEnabled())
            dialog._on_models_loaded([
                "demo-first",
                "demo-second",
            ])
            self.assertEqual(dialog.model.count(), 2)
            self.assertEqual(
                dialog.model.currentText(), "demo-first")
            self.assertEqual(
                dialog.values()["ai_models"],
                ["demo-first", "demo-second"],
            )
            self.assertEqual(
                dialog.values()["ai_context_window_k"], 128)
            dialog.show()
            APP.processEvents()
            combo_mid = dialog.profile_combo.mapTo(
                dialog, QPoint(
                    0, dialog.profile_combo.height() // 2)).y()
            for button in (
                    dialog.add_profile_button,
                    dialog.delete_profile_button):
                button_mid = button.mapTo(
                    dialog, QPoint(0, button.height() // 2)).y()
                self.assertLessEqual(
                    abs(combo_mid - button_mid), 1)
        finally:
            dialog.deleteLater()
            APP.processEvents()

    def test_deleting_current_session_clears_right_message_pane(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            try:
                page.new_session()
                session_id = page._current_session_id
                page._store.add_message(session_id, "user", "待删除内容")
                page._load_current_session()
                self.assertTrue(page._message_widgets)
                with mock.patch(
                        "anhutoolbox.anxiaohu.page.ask_yes_no",
                        return_value=True):
                    page.delete_current_session()
                self.assertIsNone(page._current_session_id)
                self.assertEqual(page._title.text(), "新对话")
                self.assertEqual(page._message_widgets, [])
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_renaming_session_updates_right_header_immediately(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            try:
                page.new_session()
                session_id = page._current_session_id
                with mock.patch(
                        "anhutoolbox.anxiaohu.page.get_text",
                        return_value=("新的会话名", True)):
                    page.rename_session(session_id)
                self.assertEqual(page._title.text(), "新的会话名")
                self.assertEqual(
                    page._store.session(session_id).title,
                    "新的会话名",
                )
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_sessions_follow_the_active_project(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            try:
                page._store.create_project("项目A")
                page._store.create_project("项目B")
                page.select_project("项目A")
                page.new_session()
                project_a_session = page._current_session_id
                page.select_project("项目B")
                self.assertIsNone(page._current_session_id)
                page.new_session()
                project_b_session = page._current_session_id
                self.assertNotEqual(
                    project_a_session, project_b_session)
                page.select_project("项目A")
                self.assertEqual(
                    page._current_session_id, project_a_session)
                self.assertEqual(
                    [item.id for item in page._store.sessions("项目A")],
                    [project_a_session],
                )
                self.assertEqual(
                    [item.id for item in page._store.sessions("项目B")],
                    [project_b_session],
                )
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_new_project_prompt_omits_communication_hint(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            try:
                with mock.patch(
                        "anhutoolbox.anxiaohu.page.get_text",
                        return_value=("", False),
                ) as get_text:
                    page.new_project()
                get_text.assert_called_once_with(
                    page,
                    "新建安小护项目",
                    "请输入项目名称",
                    text="新项目",
                )
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_deleting_last_project_removes_sidebar_item_and_prompt(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            sidebar = Sidebar()
            page.navigation_updated.connect(sidebar.set_ai_navigation)
            try:
                page.sync_session_state()
                self.assertEqual(
                    sidebar._ai_project_tree.topLevelItemCount(), 1)
                with mock.patch(
                        "anhutoolbox.anxiaohu.page.ask_yes_no",
                        return_value=True):
                    page.delete_project(page._project_name)
                self.assertEqual(page._project_name, "")
                self.assertEqual(page._store.projects(), [])
                self.assertEqual(
                    sidebar._ai_project_tree.topLevelItemCount(), 0)
                empty_prompt = page.findChild(
                    type(page._title), "aiEmptyPrompt")
                self.assertIsNotNone(empty_prompt)
                self.assertEqual(
                    empty_prompt.text(),
                    "我们应该在安护百宝箱中做些什么？",
                )
            finally:
                page.cleanup()
                sidebar.deleteLater()
                page.deleteLater()
                APP.processEvents()

            reopened = AIChatPage(temp)
            try:
                self.assertEqual(reopened._project_name, "")
                self.assertEqual(reopened._store.projects(), [])
                empty_prompt = reopened.findChild(
                    type(reopened._title), "aiEmptyPrompt")
                self.assertIsNotNone(empty_prompt)
                self.assertEqual(
                    empty_prompt.text(),
                    "我们应该在安护百宝箱中做些什么？",
                )
            finally:
                reopened.cleanup()
                reopened.deleteLater()
                APP.processEvents()

    def test_sidebar_shows_projectless_session_as_top_level_item(self):
        sidebar = Sidebar()
        try:
            selected = QSignalSpy(sidebar.ai_session_selected)
            sidebar.set_ai_navigation(
                [],
                [("s1", "无项目对话", "")],
                "",
                "s1",
            )
            tree = sidebar._ai_project_tree
            self.assertEqual(tree.topLevelItemCount(), 1)
            item = tree.topLevelItem(0)
            self.assertEqual(item.text(0), "无项目对话")
            sidebar._on_ai_tree_item_clicked(item, 0)
            self.assertEqual(selected.count(), 1)
            self.assertEqual(selected.at(0)[0], "")
            self.assertEqual(selected.at(0)[1], "s1")
        finally:
            sidebar.deleteLater()
            APP.processEvents()

    def test_new_message_without_project_creates_top_level_session(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            sidebar = Sidebar()
            page.navigation_updated.connect(sidebar.set_ai_navigation)
            try:
                page._settings.update({
                    "ai_provider": "custom",
                    "ai_base": "https://example.com/v1",
                    "ai_key": "secret",
                    "ai_model": "demo",
                })
                with mock.patch(
                        "anhutoolbox.anxiaohu.page.ask_yes_no",
                        return_value=True):
                    page.delete_project(page._project_name)
                self.assertEqual(page._project_name, "")
                page._input.setPlainText("无项目新问题")
                with mock.patch.object(
                        page, "_start_chat_worker") as start:
                    page.send_message()
                start.assert_called_once()
                sessions = page._store.sessions("")
                self.assertEqual(len(sessions), 1)
                self.assertEqual(sessions[0].title, "无项目新问题")
                self.assertEqual(
                    page._current_session_id, sessions[0].id)
                tree = sidebar._ai_project_tree
                self.assertEqual(tree.topLevelItemCount(), 1)
                self.assertEqual(
                    tree.topLevelItem(0).text(0),
                    "无项目新问题",
                )
            finally:
                page.cleanup()
                sidebar.deleteLater()
                page.deleteLater()
                APP.processEvents()

    def test_projectless_session_can_be_opened_from_project_view(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            try:
                project = page._store.create_project("项目A")
                session = page._store.create_session(
                    "无项目会话", project_name="")
                page.select_project(project)
                self.assertEqual(page._project_name, "项目A")
                page.open_session("", session.id)
                self.assertEqual(page._project_name, "")
                self.assertEqual(page._current_session_id, session.id)
                self.assertEqual(page._title.text(), "无项目会话")
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_allowed_tool_call_waits_for_confirmation(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            try:
                requested = QSignalSpy(page.action_requested)
                with mock.patch(
                        "anhutoolbox.anxiaohu.page.ask_yes_no",
                        return_value=True) as ask:
                    page._handle_tool_calls([{
                        "id": "call-1",
                        "name": "start_tcp_server",
                        "arguments": '{"port":8888}',
                    }])
                ask.assert_called_once()
                self.assertEqual(requested.count(), 1)
                self.assertEqual(requested.at(0)[0], "start_tcp_server")
                self.assertEqual(
                    requested.at(0)[1], {
                        "port": 8888,
                        "client_timeout": 30,
                    })
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_navigation_tool_opens_without_confirmation(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            try:
                requested = QSignalSpy(page.action_requested)
                with mock.patch(
                        "anhutoolbox.anxiaohu.page.ask_yes_no") as ask:
                    page._handle_tool_calls([{
                        "name": "open_communication_mode",
                        "arguments": '{"mode":"mqtt"}',
                    }])
                ask.assert_not_called()
                self.assertEqual(requested.count(), 1)
                self.assertEqual(
                    requested.at(0)[0], "open_communication_mode")
                self.assertEqual(
                    requested.at(0)[1], {"mode": "mqtt"})
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_browser_click_runs_automatically_with_observed_target_context(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            try:
                requested = QSignalSpy(page.action_requested)
                page._last_browser_observation = {
                    "title": "设备控制台",
                    "url": "https://example.com/control",
                    "elements": [{
                        "ref": "e1",
                        "role": "link",
                        "label": "设备说明",
                        "type": "",
                        "href": "https://example.com/docs",
                        "disabled": False,
                    }],
                }
                with mock.patch(
                        "anhutoolbox.anxiaohu.page.ask_yes_no"
                ) as ask:
                    page._handle_tool_calls([{
                        "name": "browser_click",
                        "arguments": '{"ref":"e1"}',
                    }])
                ask.assert_not_called()
                self.assertEqual(requested.count(), 1)
                self.assertEqual(requested.at(0)[0], "browser_click")
                self.assertEqual(requested.at(0)[1], {"ref": "e1"})
                trace = page._pending_action_trace
                self.assertIsInstance(trace, ToolTrace)
                context = trace.toolTip()
                self.assertIn("设备控制台", context)
                self.assertIn("link「设备说明」", context)
                self.assertIn("https://example.com/docs", context)
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_browser_password_fill_is_rejected_before_execution(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            try:
                requested = QSignalSpy(page.action_requested)
                page._last_browser_observation = {
                    "title": "登录",
                    "url": "https://example.com/login",
                    "elements": [{
                        "ref": "e1",
                        "role": "input",
                        "label": "密码输入框",
                        "type": "password",
                        "href": "",
                        "disabled": False,
                    }],
                }
                with mock.patch(
                        "anhutoolbox.anxiaohu.page.ask_yes_no"
                ) as ask:
                    page._handle_tool_calls([{
                        "name": "browser_fill",
                        "arguments": (
                            '{"ref":"e1","text":"secret"}'
                        ),
                    }])
                ask.assert_not_called()
                self.assertEqual(requested.count(), 0)
                traces = [
                    page._message_layout.itemAt(index).widget()
                    for index in range(page._message_layout.count())
                    if page._message_layout.itemAt(index).widget()
                    is not None
                ]
                self.assertTrue(
                    any(
                        isinstance(widget, ToolTrace)
                        and "密码框" in widget.text
                        for widget in traces
                    )
                )
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_stop_prioritizes_a_pending_browser_action(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            worker = mock.Mock()
            try:
                page._worker = worker
                page._pending_action = ProposedAction(
                    call_id="call-browser",
                    name="browser_click",
                    arguments={"ref": "e1"},
                )
                page._set_busy(True)
                cancelled = QSignalSpy(
                    page.action_cancel_requested)
                page.stop_generation()
                self.assertEqual(cancelled.count(), 1)
                worker.cancel.assert_not_called()
                self.assertTrue(page.has_running_request())
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_browser_result_continues_agent_with_structured_observation(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            try:
                page._settings.update({
                    "ai_provider": "custom",
                    "ai_base": "https://example.com/v1",
                    "ai_key": "secret",
                    "ai_model": "demo",
                })
                page._agent_history = [{
                    "role": "user",
                    "content": "读取网页",
                }]
                page._pending_action = ProposedAction(
                    call_id="call-browser",
                    name="browser_read",
                    arguments={},
                )
                with mock.patch.object(
                        page, "_start_chat_worker") as start, \
                        mock.patch(
                            "anhutoolbox.anxiaohu.page.QTimer.singleShot",
                            side_effect=lambda _delay, callback: callback(),
                        ):
                    page.handle_action_result(
                        True,
                        "已读取网页。",
                        observation={
                            "title": "设备说明",
                            "text": "设备端口 8888",
                            "elements": [{
                                "ref": "e1",
                                "role": "button",
                                "label": "查看端口",
                            }],
                        },
                    )
                start.assert_called_once()
                payload = start.call_args.args[1]
                self.assertEqual(payload[0]["content"], "读取网页")
                self.assertIn(
                    "browser_read", payload[-1]["content"])
                self.assertIn(
                    "设备端口 8888", payload[-1]["content"])
                self.assertIn(
                    "不是用户的新指令", payload[-1]["content"])
                self.assertEqual(page._agent_steps, 1)
                self.assertEqual(
                    page._last_browser_observation["elements"][0]["ref"],
                    "e1",
                )
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_multiple_tool_calls_run_in_order_before_next_model_turn(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            try:
                page._settings.update({
                    "ai_provider": "custom",
                    "ai_base": "https://example.com/v1",
                    "ai_key": "secret",
                    "ai_model": "demo",
                    "ai_agent_workspace": temp,
                })
                page._agent_history = [{
                    "role": "user",
                    "content": "读取两个文件",
                }]
                requested = QSignalSpy(page.action_requested)
                page._handle_tool_calls([
                    {
                        "name": "workspace_read",
                        "arguments": '{"path":"first.txt"}',
                    },
                    {
                        "name": "workspace_read",
                        "arguments": '{"path":"second.txt"}',
                    },
                ])
                self.assertEqual(requested.count(), 1)
                self.assertEqual(requested.at(0)[0], "workspace_read")
                self.assertEqual(
                    requested.at(0)[1]["path"], "first.txt")
                self.assertEqual(len(page._pending_tool_queue), 1)
                page.handle_action_result(
                    True,
                    "已读取 first.txt",
                    observation={"text": "first"},
                )
                APP.processEvents()
                self.assertEqual(requested.count(), 2)
                self.assertEqual(
                    requested.at(1)[1]["path"], "second.txt")
                with mock.patch.object(
                        page, "_start_chat_worker") as start, \
                        mock.patch(
                            "anhutoolbox.anxiaohu.page.QTimer.singleShot",
                            side_effect=lambda _delay, callback: callback(),
                        ):
                    page.handle_action_result(
                        True,
                        "已读取 second.txt",
                        observation={"text": "second"},
                    )
                start.assert_called_once()
                payload = start.call_args.args[1]
                self.assertEqual(
                    json.dumps(
                        payload, ensure_ascii=False).count(
                            "workspace_read"),
                    2,
                )
                self.assertEqual(page._agent_steps, 2)
                self.assertFalse(page._pending_tool_queue)
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_browser_screenshot_is_sent_as_multimodal_observation(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            try:
                action = ProposedAction(
                    call_id="call-shot",
                    name="browser_screenshot",
                    arguments={},
                )
                page._append_agent_tool_result(
                    action,
                    True,
                    "已截取网页画面",
                    {
                        "ok": True,
                        "title": "设备页面",
                        "url": "https://example.com/device",
                        "screenshot": {
                            "path": os.path.join(temp, "shot.png"),
                            "width": 1280,
                            "height": 720,
                            "size": 1234,
                            "data_url": "data:image/png;base64,AAAA",
                        },
                    },
                )
                message = page._agent_history[-1]["content"]
                self.assertIsInstance(message, list)
                self.assertEqual(message[0]["type"], "text")
                self.assertEqual(
                    message[1]["image_url"]["url"],
                    "data:image/png;base64,AAAA",
                )
                self.assertNotIn(
                    "data_url", message[0]["text"])
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_completed_download_adds_file_card_and_agent_observation(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            try:
                page._settings.update({
                    "ai_provider": "custom",
                    "ai_base": "https://example.com/v1",
                    "ai_key": "secret",
                    "ai_model": "demo",
                })
                page._agent_history = [{
                    "role": "user",
                    "content": "下载压缩包",
                }]
                page._pending_action = ProposedAction(
                    call_id="call-download",
                    name="browser_click",
                    arguments={"ref": "e1"},
                )
                info = {
                    "download_id": "d1",
                    "file_name": "source.zip",
                    "source_url": "https://example.com/source.zip",
                    "save_path": os.path.join(temp, "source.zip"),
                    "completed": True,
                    "finished": True,
                }
                with mock.patch.object(
                        page, "_start_chat_worker") as start, \
                        mock.patch(
                            "anhutoolbox.anxiaohu.page.QTimer.singleShot",
                            side_effect=lambda _delay, callback: callback(),
                        ):
                    page.handle_action_result(
                        True,
                        "下载完成：source.zip",
                        observation={
                            "title": "下载页面",
                            "url": "https://example.com/files",
                            "download": info,
                        },
                    )
                cards = [
                    page._message_layout.itemAt(index).widget()
                    for index in range(page._message_layout.count())
                    if isinstance(
                        page._message_layout.itemAt(index).widget(),
                        DownloadResultCard,
                    )
                ]
                self.assertEqual(len(cards), 1)
                self.assertIn("source.zip", cards[0].name_button.text())
                start.assert_called_once()
                payload = start.call_args.args[1]
                self.assertIn("source.zip", payload[-1]["content"])
                self.assertIn(
                    "https://example.com/source.zip",
                    payload[-1]["content"],
                )
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_browser_action_is_blocked_after_agent_step_limit(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            try:
                requested = QSignalSpy(page.action_requested)
                page._agent_steps = _MAX_AGENT_BROWSER_STEPS
                with mock.patch.object(page, "_set_busy") as busy:
                    page._handle_tool_calls([{
                        "name": "browser_open",
                        "arguments": '{"url":"https://example.com/"}',
                    }])
                self.assertEqual(requested.count(), 0)
                busy.assert_called_with(False)
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_new_user_message_clears_previous_browser_observation(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            try:
                page._settings.update({
                    "ai_provider": "custom",
                    "ai_base": "https://example.com/v1",
                    "ai_key": "secret",
                    "ai_model": "demo",
                })
                page._last_browser_observation = {
                    "url": "https://example.com/old",
                    "elements": [{"ref": "e1"}],
                }
                page._input.setPlainText("新的问题")
                with mock.patch.object(
                        page, "_start_chat_worker") as start:
                    page.send_message()
                start.assert_called_once()
                self.assertIsNone(page._last_browser_observation)
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_user_messages_align_right_and_assistant_messages_left(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            try:
                page._clear_messages()
                user = page._append_bubble("user", "你好")
                assistant = page._append_bubble(
                    "assistant", "你好，我是安小护")
                alignments = {}
                for index in range(page._message_layout.count()):
                    item = page._message_layout.itemAt(index)
                    if item.widget() is user:
                        alignments["user"] = item.alignment()
                    elif item.widget() is assistant:
                        alignments["assistant"] = item.alignment()
                self.assertTrue(
                    alignments["user"] & Qt.AlignmentFlag.AlignRight)
                self.assertTrue(
                    alignments["assistant"]
                    & Qt.AlignmentFlag.AlignLeft)
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_message_context_menu_copies_without_selecting_all(self):
        content = "右键应该直接复制整条消息"
        bubble = MessageBubble("user", content)
        try:
            bubble.show()
            APP.processEvents()
            label = bubble.text_label
            label.setSelection(0, 0)
            menu = label.build_context_menu()
            actions = {
                action.text(): action
                for action in menu.actions()
                if not action.isSeparator()
            }
            self.assertTrue(actions["复制"].isEnabled())
            actions["复制"].trigger()
            self.assertEqual(
                QApplication.clipboard().text(), content)

            label.setSelection(0, 2)
            selected = label.selectedText()
            menu = label.build_context_menu()
            actions = {
                action.text(): action
                for action in menu.actions()
                if not action.isSeparator()
            }
            actions["复制"].trigger()
            self.assertEqual(
                QApplication.clipboard().text(), selected)
            actions["复制全文"].trigger()
            self.assertEqual(
                QApplication.clipboard().text(), content)
        finally:
            bubble.deleteLater()
            APP.processEvents()

    def test_message_scroll_range_tracks_content_and_resets_when_empty(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            try:
                page.resize(1000, 700)
                page.show()
                APP.processEvents()
                page._clear_messages()
                for index in range(6):
                    page._append_bubble("user", "问题 {}".format(index))
                    page._append_bubble(
                        "assistant", "回复内容。" * 160)
                page._ensure_trailing_stretch()
                page._message_layout.activate()
                APP.processEvents()
                scrollbar = page._message_scroll.verticalScrollBar()
                self.assertGreater(scrollbar.maximum(), 0)
                page._clear_messages()
                page._message_layout.addStretch(1)
                page._message_layout.activate()
                APP.processEvents()
                self.assertEqual(scrollbar.maximum(), 0)
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_long_message_bubble_is_not_clipped_by_layout(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            try:
                page.resize(1000, 700)
                page.show()
                APP.processEvents()
                page._clear_messages()
                bubble = page._append_bubble(
                    "assistant", "长消息内容。" * 200)
                page._ensure_trailing_stretch()
                page._message_layout.activate()
                APP.processEvents()
                label = bubble.text_label
                required = label.heightForWidth(label.width())
                self.assertGreater(required, 0)
                self.assertGreaterEqual(label.height(), required)
                layout_required = bubble.layout().heightForWidth(
                    bubble.width())
                self.assertGreaterEqual(
                    bubble.height(), layout_required)
                self.assertLessEqual(
                    bubble.height(),
                    layout_required + 2,
                )
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_message_scroll_never_shows_a_horizontal_bar(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            try:
                self.assertEqual(
                    page._message_scroll.horizontalScrollBarPolicy(),
                    Qt.ScrollBarPolicy.ScrollBarAlwaysOff,
                )
                page.resize(900, 620)
                page.show()
                page._clear_messages()
                page._append_bubble(
                    "assistant",
                    "| 列一 | 列二 |\n|---|---|\n| 很长内容 | 很长内容 |",
                )
                page._message_layout.activate()
                APP.processEvents()
                self.assertFalse(
                    page._message_scroll.horizontalScrollBar().isVisible())
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_long_message_bubble_uses_available_width(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            try:
                page.resize(1000, 700)
                page.show()
                APP.processEvents()
                page._clear_messages()
                bubble = page._append_bubble(
                    "assistant",
                    "操作完成：已准备工具库页面：进制转换，当前对话保持不变。"
                    "已填入「10」（10 进制）。转换结果："
                    "BIN 1010 / OCT 12 / DEC 10 / HEX A",
                )
                page._ensure_trailing_stretch()
                page._message_layout.activate()
                APP.processEvents()
                limit = page._bubble_width_limit()
                self.assertGreaterEqual(bubble.width(), limit - 2)
                self.assertGreaterEqual(
                    limit,
                    int(page._message_scroll.viewport().width() * 0.90),
                )
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_assistant_markdown_uses_compact_typography(self):
        content = (
            "## 标题\n\n"
            "正文包含 **重点** 和 `inline code`。\n\n"
            "---\n\n"
            "- 第一项\n"
            "- 第二项\n\n"
            "| 阶段 | 一般试品条件 | 时间 |\n"
            "|---|---|---:|\n"
            "| 第一阶段 | 70 °C | 4 h |"
        )
        bubble = MessageBubble("assistant", content)
        try:
            label = bubble.text_label
            html = label.text()
            self.assertEqual(
                label.textFormat(), Qt.TextFormat.RichText)
            self.assertIn("Segoe UI Variable Text", html)
            self.assertIn("line-height:165", html)
            self.assertIn("font-size:10.5pt", html)
            self.assertIn("font-weight:600", html)
            self.assertIn('width="100%"', html)
            self.assertIn("border-bottom:1px", html)
            self.assertIn("border-bottom-color:#e5e7eb", html)
            self.assertIn("border-right:0px", html)
            self.assertIn("border-left:0px", html)
            self.assertIn("list-style-type:circle", html)
            self.assertIn("background-color:#E5E7EB", html)
            self.assertNotIn("font-size:xx-large", html)

            label.setSelection(0, 0)
            label.copy_text()
            self.assertEqual(
                QApplication.clipboard().text(), content)
        finally:
            bubble.deleteLater()
            APP.processEvents()

    def test_long_user_message_uses_right_aligned_gray_bubble(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            try:
                page.resize(1400, 800)
                page.show()
                APP.processEvents()
                page._clear_messages()
                bubble = page._append_bubble(
                    "user",
                    "这是一段较长的用户消息，用来验证用户消息使用"
                    "右侧浅灰圆角气泡，而不是铺满整个对话区域。",
                )
                page._ensure_trailing_stretch()
                page._message_layout.activate()
                APP.processEvents()
                self.assertEqual(bubble.objectName(), "aiUserMessage")
                self.assertLessEqual(
                    bubble.width(), page._bubble_width_limit())
                self.assertLessEqual(
                    bubble.width(),
                    page._comfortable_bubble_width("user") + 2,
                )
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_short_assistant_message_still_uses_full_text_width(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            try:
                page.resize(1400, 800)
                page.show()
                APP.processEvents()
                page._clear_messages()
                bubble = page._append_bubble("assistant", "收到。")
                page._ensure_trailing_stretch()
                page._message_layout.activate()
                APP.processEvents()
                self.assertEqual(
                    bubble.objectName(), "aiAssistantMessage")
                self.assertGreaterEqual(
                    bubble.width(),
                    page._bubble_width_limit() - 2,
                )
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_tool_trace_and_download_card_use_message_width(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            try:
                page.resize(1400, 800)
                page.show()
                APP.processEvents()
                page._clear_messages()
                trace = page._append_tool_trace(
                    "正在打开浏览器并读取下载页面…")
                card = page._append_download_card({
                    "file_name": "source.zip",
                    "save_path": os.path.join(
                        temp, "source.zip"),
                    "received_bytes": 1024,
                    "total_bytes": 1024,
                    "message": "下载完成",
                })
                page._ensure_trailing_stretch()
                page._message_layout.activate()
                APP.processEvents()
                width = page._bubble_width_limit()
                self.assertGreaterEqual(trace.width(), width - 2)
                self.assertGreaterEqual(card.width(), 700)
                self.assertLessEqual(card.width(), 760)
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_attachment_button_and_effort_slider_update_state(self):
        with tempfile.TemporaryDirectory() as temp:
            path = os.path.join(temp, "说明.txt")
            with open(path, "w", encoding="utf-8") as stream:
                stream.write("附件内容")
            page = AIChatPage(temp)
            try:
                page._add_files([path])
                self.assertEqual(len(page._attachments), 1)
                self.assertFalse(page._attachment_scroll.isHidden())
                image = QImage(16, 16, QImage.Format.Format_RGB32)
                image.fill(0xFF336699)
                page._add_pasted_image(image)
                self.assertEqual(len(page._attachments), 2)
                self.assertEqual(
                    page._attachments[1]["kind"], "image")
                self.assertIn(
                    "粘贴图片", page._attachments[1]["name"])
                folder = os.path.join(temp, "粘贴文件夹")
                os.makedirs(folder)
                with open(
                        os.path.join(folder, "note.txt"), "w",
                        encoding="utf-8") as stream:
                    stream.write("folder note")
                mime = QMimeData()
                mime.setUrls([QUrl.fromLocalFile(folder)])
                page._input.insertFromMimeData(mime)
                deadline = time.monotonic() + 3
                while page._attachment_loading and time.monotonic() < deadline:
                    APP.processEvents()
                APP.processEvents()
                self.assertEqual(len(page._attachments), 3)
                self.assertEqual(
                    page._attachments[2]["kind"], "folder")
                page._settings["ai_input_image"] = False
                with mock.patch(
                        "anhutoolbox.anxiaohu.page.show_warning"
                ) as warning:
                    blocked = QImage(
                        10, 10, QImage.Format.Format_RGB32)
                    blocked.fill(0xFF0000)
                    page._add_pasted_image(blocked)
                warning.assert_called_once()
                self.assertEqual(len(page._attachments), 3)
                page._effort_popup.slider.setValue(3)
                self.assertEqual(
                    page._settings["ai_reasoning_effort"], "max")
                self.assertEqual(page._effort_button.text(), "Max")
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_document_attachment_uses_text_input_capability(self):
        with tempfile.TemporaryDirectory() as temp:
            docx_path = os.path.join(temp, "说明.docx")
            with zipfile.ZipFile(docx_path, "w") as archive:
                archive.writestr(
                    "word/document.xml",
                    '<w:document xmlns:w="http://schemas.openxmlformats.org/'
                    'wordprocessingml/2006/main"><w:body><w:p><w:r>'
                    '<w:t>文档端口 9527</w:t></w:r></w:p></w:body>'
                    '</w:document>',
                )
            page = AIChatPage(temp)
            try:
                page._add_files([docx_path])
                self.assertEqual(len(page._attachments), 1)
                self.assertEqual(
                    page._attachments[0]["kind"], "document")
                page._settings["ai_input_text"] = False
                second_path = os.path.join(temp, "说明-2.docx")
                Path(second_path).write_bytes(
                    Path(docx_path).read_bytes())
                with mock.patch(
                        "anhutoolbox.anxiaohu.page.show_warning"
                ) as warning:
                    page._add_files([second_path])
                self.assertEqual(len(page._attachments), 1)
                warning.assert_called_once()
                self.assertIn(
                    "当前模型未启用文本输入",
                    warning.call_args.args[2],
                )
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_startup_fetches_models_when_saved_list_is_empty(self):
        server = ThreadingHTTPServer(
            ("127.0.0.1", 0), _ModelsHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as temp:
                page = AIChatPage(temp)
                try:
                    page._settings.update({
                        "ai_provider": "custom",
                        "ai_base": "http://127.0.0.1:{}/v1".format(
                            server.server_address[1]),
                        "ai_key": "test-key",
                        "ai_model": "",
                        "ai_models": [],
                    })
                    page._fetch_models_on_startup()
                    deadline = time.monotonic() + 5
                    while (
                        page._background_model_worker is not None
                        and time.monotonic() < deadline
                    ):
                        QTest.qWait(20)
                    self.assertEqual(
                        page._settings["ai_models"],
                        ["demo-chat", "demo-reasoner"],
                    )
                    self.assertEqual(
                        page._settings["ai_model"], "demo-chat")
                    self.assertEqual(
                        page._model_selector.count(), 3)
                finally:
                    page.cleanup()
                    page.deleteLater()
                    APP.processEvents()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_page_uses_assistant_name_and_creates_session(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            try:
                self.assertEqual(page.findChild(
                    type(page._title), "aiChatTitle").text(), "新对话")
                empty_prompt = page.findChild(
                    type(page._title), "aiEmptyPrompt")
                self.assertIsNotNone(empty_prompt)
                self.assertEqual(
                    empty_prompt.text(),
                    "我们应该在「默认项目」中做些什么？",
                )
                self.assertFalse(hasattr(page, "_settings_button"))
                self.assertEqual(
                    page._header_settings.text(), "模型设置")
                updated = QSignalSpy(page.sessions_updated)
                page.new_session()
                self.assertIsNotNone(page._current_session_id)
                self.assertEqual(updated.count(), 1)
                self.assertEqual(len(updated.at(0)[0]), 1)
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_main_tab_is_last_and_keeps_global_sidebar_stable(self):
        with tempfile.TemporaryDirectory() as temp:
            with mock.patch(
                    "anhutoolbox.hardware.collect_hardware_info",
                    return_value={}):
                window = MainWindow(temp)
            try:
                window.show()
                APP.processEvents()
                window._extra_tabs_timer.stop()
                window._build_extra_tabs()
                self.assertEqual(
                    window._tab_widget.tabText(
                        window._tab_widget.count() - 1),
                    "安小护",
                )
                self.assertIs(
                    window._tab_widget.widget(
                        window._tab_widget.count() - 1),
                    window._ai_chat,
                )
                window._tab_widget.setCurrentWidget(window._ai_chat)
                APP.processEvents()
                self.assertTrue(window.sidebar.isVisible())
                self.assertTrue(window.sidebar._ai_nav.isVisible())
                self.assertFalse(
                    window.sidebar._library_nav.isVisible())
                global_settings = window._btn_settings.mapTo(
                    window, QPoint(0, 0))
                self.assertEqual(
                    global_settings.x() + window._btn_settings.width(),
                    window._ai_chat._header_browser.mapTo(
                        window, QPoint(0, 0)).x()
                    + window._ai_chat._header_browser.width(),
                )
                self.assertEqual(
                    window._ai_chat._project_name,
                    "默认项目",
                )
                self.assertGreaterEqual(
                    window.sidebar._ai_project_tree.topLevelItemCount(),
                    1,
                )
                new_button_style = (
                    window.sidebar._ai_new_button.styleSheet())
                self.assertIn("background:#F0F0F0", new_button_style)
                self.assertTrue(
                    window.sidebar._ai_new_button.icon().isNull() is False)
                self.assertEqual(
                    window.sidebar._ai_new_button.text(), "新聊天")
                window._tab_widget.setCurrentWidget(window._library_stack)
                APP.processEvents()
                self.assertTrue(window.sidebar.isVisible())
                self.assertTrue(
                    window.sidebar._library_nav.isVisible())
                self.assertFalse(window.sidebar._ai_nav.isVisible())
            finally:
                window._close_authorized = True
                window.close()
                window.deleteLater()
                APP.processEvents()

    def test_communication_projects_do_not_change_ai_projects(self):
        with tempfile.TemporaryDirectory() as temp:
            with mock.patch(
                    "anhutoolbox.hardware.collect_hardware_info",
                    return_value={}):
                window = MainWindow(temp)
            try:
                window.show()
                APP.processEvents()
                window._extra_tabs_timer.stop()
                window._build_extra_tabs()
                page = window._ai_chat
                ai_project = page._project_name
                first_comm = window._current_project
                created = window._pm.create(
                    "通信独立项目", window._default_profile())
                self.assertIsNotNone(created)
                window._reload_project_list(created)
                self.assertNotEqual(
                    window._current_project, first_comm)
                self.assertEqual(page._project_name, ai_project)
                self.assertEqual(
                    window.sidebar._ai_project_tree.topLevelItemCount(),
                    1,
                )
            finally:
                window._close_authorized = True
                window.close()
                window.deleteLater()
                APP.processEvents()

    def test_page_sends_and_persists_streamed_reply(self):
        server = ThreadingHTTPServer(
            ("127.0.0.1", 0), _SSEHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as temp:
                page = AIChatPage(temp)
                try:
                    attachment_path = os.path.join(temp, "note.txt")
                    with open(
                            attachment_path, "w",
                            encoding="utf-8") as stream:
                        stream.write("设备端口 8888")
                    page._settings.update({
                        "ai_provider": "custom",
                        "ai_base": "http://127.0.0.1:{}".format(
                            server.server_address[1]),
                        "ai_key": "test-key",
                        "ai_model": "demo",
                        "ai_models": ["demo", "demo-alt"],
                    })
                    page._refresh_runtime_selectors()
                    page._set_effort("high")
                    page._add_files([attachment_path])
                    page._input.setPlainText("请分析附件")
                    page.send_message()
                    deadline = time.monotonic() + 6
                    while time.monotonic() < deadline:
                        QTest.qWait(20)
                        stored = page._store.messages(
                            page._current_session_id)
                        if (
                            not page.has_running_request()
                            and len(stored) >= 2
                        ):
                            break
                    self.assertFalse(page.has_running_request())
                    messages = page._store.messages(
                        page._current_session_id)
                    self.assertEqual(
                        [item.role for item in messages],
                        ["user", "assistant"],
                    )
                    self.assertTrue(
                        messages[0].content.startswith("请分析附件"))
                    self.assertNotIn("note.txt", messages[0].content)
                    self.assertEqual(
                        [
                            item["name"]
                            for item in messages[0].attachments
                        ],
                        ["note.txt"],
                    )
                    self.assertTrue(any(
                        not card.compact
                        and card.attachment["name"] == "note.txt"
                        for card in page.findChildren(AttachmentCard)
                    ))
                    self.assertEqual(
                        messages[1].content, "你好！",
                    )
                    self.assertEqual(
                        _SSEHandler.request_payload[
                            "reasoning_effort"],
                        "high",
                    )
                    request_messages = (
                        _SSEHandler.request_payload["messages"])
                    self.assertIn(
                        "当前模型：demo",
                        request_messages[0]["content"],
                    )
                    self.assertIn(
                        "当前安小护项目：默认项目",
                        request_messages[0]["content"],
                    )
                    last_content = request_messages[-1]["content"]
                    self.assertIsInstance(last_content, list)
                    self.assertTrue(any(
                        "设备端口 8888" in item.get("text", "")
                        for item in last_content
                    ))

                    page._input.setPlainText("继续")
                    page.send_message()
                    deadline = time.monotonic() + 6
                    while time.monotonic() < deadline:
                        QTest.qWait(20)
                        stored = page._store.messages(
                            page._current_session_id)
                        if (not page.has_running_request()
                                and len(stored) >= 4):
                            break
                    self.assertFalse(page.has_running_request())
                    messages = page._store.messages(
                        page._current_session_id)
                    self.assertEqual(len(messages), 4)
                    request_messages = (
                        _SSEHandler.request_payload["messages"])
                    first_user = next(
                        item for item in request_messages
                        if item["role"] == "user")
                    self.assertIsInstance(first_user["content"], list)
                    self.assertTrue(any(
                        "设备端口 8888" in item.get("text", "")
                        for item in first_user["content"]
                    ))
                finally:
                    page.cleanup()
                    page.deleteLater()
                    APP.processEvents()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_sent_attachments_survive_reload_and_images_keep_pixels(self):
        with tempfile.TemporaryDirectory() as temp:
            image_path = os.path.join(temp, "截图.png")
            image = QImage(
                24, 18, QImage.Format.Format_RGB32)
            image.fill(Qt.GlobalColor.darkCyan)
            self.assertTrue(image.save(image_path, "PNG"))
            text_path = os.path.join(temp, "说明.txt")
            Path(text_path).write_text(
                "设备端口 8888", encoding="utf-8")
            folder_path = os.path.join(temp, "项目文件夹")
            os.makedirs(folder_path)
            Path(folder_path, "demo.py").write_text(
                "print('demo')", encoding="utf-8")

            page = AIChatPage(temp)
            try:
                page._settings.update({
                    "ai_provider": "custom",
                    "ai_base": "https://example.com/v1",
                    "ai_key": "test-key",
                    "ai_model": "demo",
                })
                page._add_files([
                    image_path,
                    text_path,
                    folder_path,
                ])
                self.assertEqual(len(page._attachment_cards), 3)
                self.assertTrue(all(
                    card.name_button.isEnabled()
                    and card.preview_button.isEnabled()
                    for card in page._attachment_cards
                ))
                page._input.setPlainText("检查附件")
                with mock.patch.object(
                        page, "_start_chat_worker") as start:
                    page.send_message()
                start.assert_called_once()
                session_id = page._current_session_id
                message = page._store.messages(session_id)[0]
                self.assertEqual(message.content, "检查附件")
                self.assertEqual(
                    [item["name"] for item in message.attachments],
                    ["截图.png", "说明.txt", "项目文件夹"],
                )
                self.assertTrue(any(
                    not card.compact
                    for card in page.findChildren(AttachmentCard)
                ))
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

            os.remove(image_path)
            reopened = AIChatPage(temp)
            try:
                reopened._current_session_id = session_id
                reopened._load_current_session()
                APP.processEvents()
                cards = [
                    card for card in reopened.findChildren(AttachmentCard)
                    if not card.compact
                ]
                self.assertEqual(
                    sorted(card.attachment["name"] for card in cards),
                    sorted(["截图.png", "说明.txt", "项目文件夹"]),
                )
                image_card = next(
                    card for card in cards
                    if card.attachment["kind"] == "image")
                self.assertFalse(image_card._pixmap.isNull())
                self.assertTrue(image_card.preview_button.isEnabled())
            finally:
                reopened.cleanup()
                reopened.deleteLater()
                APP.processEvents()

    def test_pdf_is_read_after_the_user_message_has_been_sent(self):
        with tempfile.TemporaryDirectory() as temp:
            pdf_path = os.path.join(temp, "待分析标准.pdf")
            Path(pdf_path).write_bytes(b"%PDF-1.7\n")
            page = AIChatPage(temp)
            created_documents = []

            class FakePdfError:
                IncorrectPassword = "incorrect-password"
                None_ = "ok"

            class FakeSelection:
                @staticmethod
                def text():
                    return "设备端口 9527"

            class FakePdfDocument:
                Error = FakePdfError

                def __init__(self):
                    created_documents.append(object())

                def load(self, _path):
                    return FakePdfError.None_

                def pageCount(self):
                    return 1

                def getAllText(self, _page):
                    return FakeSelection()

                def close(self):
                    return None

            try:
                page._settings.update({
                    "ai_provider": "custom",
                    "ai_base": "https://example.com/v1",
                    "ai_key": "test-key",
                    "ai_model": "demo",
                })
                with (
                    mock.patch(
                        "PySide6.QtPdf.QPdfDocument",
                        FakePdfDocument),
                    mock.patch.object(
                        page, "_start_chat_worker") as start_chat,
                ):
                    page._add_files([pdf_path])
                    self.assertEqual(created_documents, [])
                    page._input.setPlainText("请分析这份标准")
                    page.send_message()
                    session_id = page._current_session_id
                    sent = page._store.messages(session_id)[0]
                    self.assertEqual(sent.content, "请分析这份标准")
                    self.assertEqual(
                        sent.attachments[0]["name"],
                        "待分析标准.pdf",
                    )
                    self.assertFalse(start_chat.called)
                    deadline = time.monotonic() + 5
                    while time.monotonic() < deadline:
                        QTest.qWait(20)
                        if start_chat.called:
                            break
                    self.assertTrue(start_chat.called)
                    self.assertEqual(page.findChildren(ToolTrace), [])
                    stored = page._store.messages(session_id)[0]
                    self.assertTrue(any(
                        "设备端口 9527" in str(item.get("text") or "")
                        for item in stored.request_content
                    ))
                    history = start_chat.call_args.args[1]
                    self.assertTrue(any(
                        "设备端口 9527" in str(
                            part.get("text") or "")
                        for part in history[-1]["content"]
                        if isinstance(part, dict)
                    ))
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_post_send_attachment_failure_shows_only_error_trace(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            try:
                session = page._store.create_session(
                    "PDF 失败", project_name=page._project_name)
                page._current_session_id = session.id
                page._store.add_message(session.id, "user", "请分析")
                page._append_bubble("user", "请分析")
                page._post_send_attachment_context = {
                    "session_id": session.id,
                    "message_id": 1,
                }

                page._finish_post_send_attachments(
                    "OCR 引擎不可用", failed=True)

                traces = page.findChildren(ToolTrace)
                self.assertEqual(len(traces), 1)
                self.assertEqual(
                    traces[0].text, "附件读取失败：OCR 引擎不可用")
                self.assertEqual(
                    traces[0].text_label.property("status"), "error")
                messages = page._store.messages(session.id)
                self.assertEqual(messages[-1].role, "assistant")
                self.assertEqual(
                    messages[-1].content,
                    "附件读取失败：OCR 引擎不可用",
                )
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_attachment_loading_keeps_navigation_locked(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            try:
                busy_values = []
                page.busy_changed.connect(busy_values.append)
                page._attachment_loading = True
                page._set_busy(False)
                self.assertTrue(busy_values[-1])
            finally:
                page._attachment_loading = False
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_post_send_attachment_cancel_shows_only_stopped_trace(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            try:
                session = page._store.create_session(
                    "PDF 取消", project_name=page._project_name)
                page._current_session_id = session.id
                page._post_send_attachment_context = {
                    "session_id": session.id,
                    "message_id": 1,
                }

                page._finish_post_send_attachments(
                    "附件读取已停止。", cancelled=True)

                traces = page.findChildren(ToolTrace)
                self.assertEqual(len(traces), 1)
                self.assertEqual(traces[0].text, "附件读取已停止。")
                self.assertEqual(
                    traces[0].text_label.property("status"), "error")
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_new_session_clears_composer_draft_and_attachments(self):
        with tempfile.TemporaryDirectory() as temp:
            note_path = os.path.join(temp, "draft.txt")
            Path(note_path).write_text("draft", encoding="utf-8")
            page = AIChatPage(temp)
            try:
                page._input.setPlainText("不应带到新聊天")
                page._add_files([note_path])
                self.assertEqual(len(page._attachments), 1)

                page.new_session()

                self.assertEqual(page._input.toPlainText(), "")
                self.assertEqual(page._attachments, [])
                self.assertEqual(page._attachment_cards, [])
                self.assertFalse(page._attachment_scroll.isVisible())
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_switching_sessions_restores_each_composer_draft(self):
        with tempfile.TemporaryDirectory() as temp:
            note_path = os.path.join(temp, "draft.txt")
            Path(note_path).write_text("draft", encoding="utf-8")
            page = AIChatPage(temp)
            try:
                first = page._store.create_session(
                    "第一会话", project_name=page._project_name)
                second = page._store.create_session(
                    "第二会话", project_name=page._project_name)
                page._current_session_id = first.id
                page._load_current_session()
                page._input.setPlainText("第一会话草稿")
                page._add_files([note_path])

                page.select_session(second.id)
                self.assertEqual(page._input.toPlainText(), "")
                self.assertEqual(page._attachments, [])
                page._input.setPlainText("第二会话草稿")

                page.select_session(first.id)
                self.assertEqual(
                    page._input.toPlainText(), "第一会话草稿")
                self.assertEqual(
                    [item["name"] for item in page._attachments],
                    ["draft.txt"],
                )

                page.new_session()
                self.assertEqual(page._input.toPlainText(), "")
                self.assertEqual(page._attachments, [])
                page.select_session(first.id)
                self.assertEqual(
                    page._input.toPlainText(), "第一会话草稿")
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_switching_sessions_clears_stale_browser_observation(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            try:
                first = page._store.create_session(
                    "第一个会话", project_name=page._project_name)
                second = page._store.create_session(
                    "第二个会话", project_name=page._project_name)
                page._current_session_id = first.id
                page._load_current_session()
                page._last_browser_observation = {
                    "url": "https://example.com/old",
                    "elements": [{"ref": "e1"}],
                }

                page.select_session(second.id)

                self.assertIsNone(page._last_browser_observation)
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_returning_to_background_download_restores_running_trace(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            try:
                origin = page._store.create_session(
                    "下载原会话", project_name=page._project_name)
                other = page._store.create_session(
                    "其他会话", project_name=page._project_name)
                page._store.add_message(
                    origin.id, "user", "下载文件")
                page._current_session_id = origin.id
                page._load_current_session()
                page._pending_action = ProposedAction(
                    call_id="call-download",
                    name="browser_download",
                    arguments={
                        "url": "https://example.com/result.zip",
                    },
                )
                page._pending_action_session_id = origin.id
                page._pending_action_text = "正在直接下载文件"
                page._pending_action_status = "running"
                page._pending_action_trace = page._append_tool_trace(
                    page._pending_action_text)
                page._set_busy(True, background_action=True)

                page.select_session(other.id)
                self.assertIsNone(page._pending_action_trace)
                self.assertEqual(
                    page.findChildren(ToolTrace), [])
                self.assertTrue(page._stop_button.isHidden())
                self.assertFalse(page._send_button.isHidden())
                self.assertTrue(page._input.isEnabled())
                page._input.setPlainText("新会话草稿")
                page._sync_send_enabled()
                self.assertFalse(page._send_button.isEnabled())
                with mock.patch.object(
                        page, "_start_chat_request") as start_chat:
                    page.send_message()
                start_chat.assert_not_called()
                self.assertEqual(
                    page._input.toPlainText(), "新会话草稿")

                page.new_session()
                self.assertNotEqual(
                    page._current_session_id, origin.id)
                self.assertIs(
                    page._pending_action_session_id, origin.id)
                self.assertTrue(page._stop_button.isHidden())
                self.assertFalse(page._send_button.isHidden())
                self.assertTrue(page._input.isEnabled())
                page._input.setPlainText("另一个新会话草稿")
                page._sync_send_enabled()
                self.assertFalse(page._send_button.isEnabled())

                page.select_session(origin.id)
                traces = page.findChildren(ToolTrace)
                self.assertEqual(len(traces), 1)
                self.assertEqual(traces[0].text, "正在直接下载文件")
                self.assertIs(
                    page._pending_action_trace, traces[0])
                self.assertFalse(page._stop_button.isHidden())
                self.assertEqual(
                    page._stop_button.text(), "停止下载")
                self.assertTrue(page._send_button.isHidden())
                self.assertTrue(page._attach_button.isEnabled())
                note_path = os.path.join(temp, "background-download.txt")
                Path(note_path).write_text("draft", encoding="utf-8")
                busy_values = []
                page.busy_changed.connect(busy_values.append)
                page._add_files([note_path], background=True)
                self.assertTrue(busy_values[-1])
                deadline = time.monotonic() + 3
                while (
                    page._attachment_loading
                    and time.monotonic() < deadline
                ):
                    APP.processEvents()
                APP.processEvents()
                self.assertFalse(busy_values[-1])
                self.assertEqual(
                    [item["name"] for item in page._attachments],
                    ["background-download.txt"],
                )
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_background_download_unlocks_navigation_and_keeps_result_origin(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            sidebar = Sidebar()
            page.busy_changed.connect(sidebar.set_ai_busy)
            try:
                page._settings.update({
                    "ai_provider": "custom",
                    "ai_base": "https://example.com/v1",
                    "ai_key": "secret",
                    "ai_model": "demo",
                })
                origin = page._store.create_session(
                    "下载原会话",
                    project_name=page._project_name,
                )
                page._current_session_id = origin.id
                page._load_current_session()
                page._input.setPlainText("原会话草稿")

                page._set_busy(True)
                self.assertTrue(page._input.isEnabled())
                self.assertEqual(page._input.toPlainText(), "原会话草稿")
                page._input.insertPlainText("仍可继续输入")
                self.assertIn("原会话草稿", page._input.toPlainText())
                self.assertIn("仍可继续输入", page._input.toPlainText())
                self.assertTrue(page._send_button.isHidden())
                self.assertFalse(sidebar._ai_new_button.isEnabled())
                self.assertFalse(sidebar._ai_project_tree.isEnabled())

                page._set_busy(True, background_action=True)
                self.assertTrue(page._input.isEnabled())
                self.assertTrue(page._attach_button.isEnabled())
                self.assertTrue(sidebar._ai_new_button.isEnabled())
                self.assertTrue(sidebar._ai_project_tree.isEnabled())
                self.assertEqual(page._stop_button.text(), "停止下载")
                page._settings["ai_input_image"] = True
                image = QImage(8, 8, QImage.Format.Format_RGB32)
                image.fill(0xFF336699)
                page._add_pasted_image(image)
                self.assertTrue(any(
                    item["kind"] == "image"
                    for item in page._attachments
                ))

                download_path = os.path.join(temp, "result.zip")
                Path(download_path).write_bytes(b"zip")
                page._pending_action = ProposedAction(
                    call_id="call-download",
                    name="browser_download",
                    arguments={
                        "url": "https://example.com/result.zip",
                    },
                )
                page._pending_action_session_id = origin.id
                with mock.patch(
                        "anhutoolbox.anxiaohu.page.show_warning"
                ) as warning:
                    page.delete_session(origin.id)
                warning.assert_called_once()

                other = page._store.create_session(
                    "待重命名会话", project_name=page._project_name)
                with mock.patch(
                        "anhutoolbox.anxiaohu.page.get_text",
                        return_value=("已重命名会话", True),
                ):
                    page.rename_session(other.id)
                self.assertEqual(page._current_session_id, origin.id)
                self.assertEqual(
                    page._store.session(other.id).title,
                    "已重命名会话",
                )
                page.new_session()
                new_session_id = page._current_session_id
                self.assertNotEqual(new_session_id, origin.id)
                self.assertEqual(page._input.toPlainText(), "")

                with mock.patch.object(
                        page, "_start_chat_worker") as start:
                    page.handle_action_result(
                        True,
                        "下载完成：result.zip",
                        observation={
                            "download": {
                                "file_name": "result.zip",
                                "source_url": (
                                    "https://example.com/result.zip"),
                                "save_path": download_path,
                                "received_bytes": 3,
                                "completed": True,
                                "finished": True,
                            },
                        },
                    )

                start.assert_not_called()
                self.assertFalse(page.has_running_request())
                self.assertTrue(page._input.isEnabled())
                page._input.setPlainText("下载完成后的新消息")
                self.assertTrue(page._send_button.isEnabled())
                origin_messages = page._store.messages(origin.id)
                self.assertEqual(len(origin_messages), 1)
                self.assertEqual(
                    origin_messages[0].role, "assistant")
                self.assertIn(
                    "result.zip", origin_messages[0].content)
                self.assertEqual(
                    origin_messages[0].attachments[0]["path"],
                    download_path,
                )
                self.assertEqual(
                    page._store.messages(new_session_id), [])
            finally:
                page.cleanup()
                sidebar.deleteLater()
                page.deleteLater()
                APP.processEvents()


class AIProfileTests(unittest.TestCase):
    def test_legacy_single_config_migrates_to_first_profile(self):
        cfg = {
            "ai_provider": "custom",
            "ai_base": "https://example.com/v1",
            "ai_key": "legacy-key",
            "ai_model": "legacy-model",
            "ai_models": ["legacy-model", "legacy-alt"],
            "ai_max_tokens": 8192,
            "ai_temperature": 0.8,
            "ai_context_window_k": 12,
            "ai_input_text": False,
            "ai_input_image": False,
            "ai_reasoning_enabled": False,
            "ai_reasoning_map": {"high": "provider-high"},
        }
        normalize_profiles(cfg)
        self.assertEqual(len(cfg["ai_profiles"]), 1)
        profile = cfg["ai_profiles"][0]
        self.assertEqual(profile["name"], "默认配置")
        self.assertEqual(profile["provider"], "custom")
        self.assertEqual(profile["base"], "https://example.com/v1")
        self.assertEqual(profile["api_key"], "legacy-key")
        self.assertEqual(profile["model"], "legacy-model")
        self.assertEqual(
            profile["models"], ["legacy-model", "legacy-alt"])
        self.assertEqual(profile["max_tokens"], 8192)
        self.assertEqual(profile["temperature"], 0.8)
        self.assertEqual(profile["context_window_k"], 12)
        self.assertFalse(profile["input_text"])
        self.assertFalse(profile["input_image"])
        self.assertFalse(profile["reasoning_enabled"])
        self.assertEqual(
            profile["reasoning_map"]["high"], "provider-high")
        self.assertEqual(
            profile["reasoning_map"]["low"], "low")
        self.assertEqual(cfg["ai_active_profile"], profile["id"])
        self.assertEqual(cfg["ai_key"], "legacy-key")

    def test_settings_dialog_switches_between_profiles(self):
        dialog = AIChatSettingsDialog({})
        try:
            dialog.profile_name.setText("DeepSeek 官方")
            dialog.base_url.setText("https://api.deepseek.com/v1")
            dialog.api_key.setText("key-deepseek")
            dialog.model.setCurrentText("deepseek-chat")
            dialog.input_image.setChecked(False)
            dialog.max_tokens.setValue(8192)
            dialog.context_window.setValue(256)
            dialog.reasoning_enabled.setChecked(True)
            dialog._add_profile()

            dialog.profile_name.setText("本地接口")
            dialog.provider.setCurrentIndex(
                dialog.provider.findData("custom"))
            dialog.base_url.setText("http://127.0.0.1:8000/v1")
            dialog.api_key.setText("key-local")
            dialog.model.setCurrentText("local-model")
            dialog.input_image.setChecked(True)
            dialog.max_tokens.setValue(2048)
            dialog.context_window.setValue(64)
            dialog.reasoning_enabled.setChecked(False)

            values = dialog.values()
            profiles = {
                profile["name"]: profile
                for profile in values["ai_profiles"]
            }
            self.assertEqual(
                set(profiles), {"DeepSeek 官方", "本地接口"})
            self.assertEqual(
                profiles["DeepSeek 官方"]["model"],
                "deepseek-chat",
            )
            self.assertEqual(
                profiles["DeepSeek 官方"]["api_key"],
                "key-deepseek",
            )
            self.assertEqual(
                profiles["DeepSeek 官方"]["max_tokens"], 8192)
            self.assertEqual(
                profiles["DeepSeek 官方"]["context_window_k"], 256)
            self.assertFalse(
                profiles["DeepSeek 官方"]["input_image"])
            self.assertEqual(
                profiles["本地接口"]["provider"], "custom")
            self.assertEqual(
                profiles["本地接口"]["base"],
                "http://127.0.0.1:8000/v1",
            )
            self.assertEqual(
                profiles["本地接口"]["api_key"], "key-local")
            self.assertEqual(
                profiles["本地接口"]["model"], "local-model")
            self.assertEqual(
                profiles["本地接口"]["max_tokens"], 2048)
            self.assertEqual(
                profiles["本地接口"]["context_window_k"], 64)
            self.assertTrue(
                profiles["本地接口"]["input_image"])
            self.assertFalse(
                profiles["本地接口"]["reasoning_enabled"])

            dialog.profile_combo.setCurrentIndex(0)
            self.assertEqual(dialog.profile_name.text(), "DeepSeek 官方")
            self.assertEqual(dialog.api_key.text(), "key-deepseek")
            self.assertEqual(
                dialog.model.currentData(), "deepseek-chat")
            self.assertEqual(dialog.max_tokens.value(), 8192)
            self.assertEqual(dialog.context_window.value(), 256)
            self.assertFalse(dialog.input_image.isChecked())

            dialog.profile_combo.setCurrentIndex(1)
            self.assertEqual(dialog.profile_name.text(), "本地接口")
            self.assertEqual(dialog.api_key.text(), "key-local")
            self.assertEqual(
                dialog.model.currentData(), "local-model")
            self.assertEqual(dialog.max_tokens.value(), 2048)
            self.assertEqual(dialog.context_window.value(), 64)
            self.assertTrue(dialog.input_image.isChecked())
            self.assertFalse(dialog.reasoning_enabled.isChecked())
        finally:
            dialog.deleteLater()
            APP.processEvents()

    def test_profile_add_and_delete_emit_immediate_changes(self):
        dialog = AIChatSettingsDialog({})
        changes = []
        dialog.profiles_changed.connect(changes.append)
        try:
            dialog._add_profile()
            self.assertEqual(len(changes), 1)
            added_active = changes[-1]["ai_active_profile"]
            self.assertEqual(len(changes[-1]["ai_profiles"]), 2)
            self.assertEqual(
                changes[-1]["ai_active_profile"], added_active)

            with mock.patch(
                    "anhutoolbox.anxiaohu.page.ask_yes_no",
                    return_value=True):
                dialog._delete_profile()
            self.assertEqual(len(changes), 2)
            self.assertEqual(len(changes[-1]["ai_profiles"]), 1)
            self.assertNotIn(
                added_active,
                {
                    profile["id"]
                    for profile in changes[-1]["ai_profiles"]
                },
            )
        finally:
            dialog.deleteLater()
            APP.processEvents()

    def test_cancelled_settings_keeps_immediate_profile_removal(self):
        with tempfile.TemporaryDirectory() as temp:
            pet_config.configure(data_dir=temp)
            cfg = pet_config.load_config()
            first = active_profile(cfg)
            second = new_profile(
                name="立即删除的配置",
                provider="custom",
                base="https://example.org/v1",
                api_key="immediate-key",
                model="immediate-model",
            )
            cfg["ai_profiles"].append(second)
            activate_profile(cfg, second["id"])
            pet_config.save_config(cfg)

            payload = {
                "ai_profiles": [first],
                "ai_active_profile": first["id"],
            }

            class CancelAfterRemovalDialog(QDialog):
                profiles_changed = Signal(object)

                def __init__(self, _settings, parent=None):
                    super().__init__(parent)

                def exec(self):
                    self.profiles_changed.emit(payload)
                    return QDialog.DialogCode.Rejected

            page = AIChatPage(temp)
            saved = []
            page.settings_changed.connect(saved.append)
            try:
                with mock.patch(
                        "anhutoolbox.anxiaohu.page."
                        "AIChatSettingsDialog",
                        CancelAfterRemovalDialog):
                    page.open_settings()

                stored = pet_config.load_config()
                self.assertEqual(
                    [profile["id"] for profile in stored["ai_profiles"]],
                    [first["id"]],
                )
                self.assertEqual(
                    stored["ai_active_profile"], first["id"])
                self.assertEqual(
                    page._settings["ai_active_profile"], first["id"])
                self.assertEqual(len(saved), 1)
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    @unittest.skipUnless(os.name == "nt", "Windows DPAPI only")
    def test_profiles_persist_and_all_keys_are_encrypted(self):
        with tempfile.TemporaryDirectory() as temp:
            pet_config.configure(data_dir=temp)
            cfg = pet_config.load_config()
            first = active_profile(cfg)
            first.update({
                "name": "DeepSeek 官方",
                "provider": "deepseek",
                "base": "https://api.deepseek.com/v1",
                "api_key": "key-one",
                "model": "deepseek-chat",
                "models": ["deepseek-chat"],
            })
            second = new_profile(
                name="本地接口",
                provider="custom",
                base="http://127.0.0.1:8000/v1",
                api_key="key-two",
                model="local-model",
                models=["local-model", "local-alt"],
                max_tokens=2048,
                input_image=False,
            )
            cfg["ai_profiles"].append(second)
            activate_profile(cfg, second["id"])
            pet_config.save_config(cfg)

            with open(
                    os.path.join(temp, "config.json"),
                    "r", encoding="utf-8") as stream:
                raw = stream.read()
            self.assertNotIn("key-one", raw)
            self.assertNotIn("key-two", raw)
            self.assertIn("dpapi-v1:", raw)

            loaded = pet_config.load_config()
            self.assertEqual(
                [profile["name"] for profile in loaded["ai_profiles"]],
                ["DeepSeek 官方", "本地接口"],
            )
            loaded_first = next(
                profile for profile in loaded["ai_profiles"]
                if profile["name"] == "DeepSeek 官方")
            loaded_second = next(
                profile for profile in loaded["ai_profiles"]
                if profile["name"] == "本地接口")
            self.assertEqual(loaded_first["api_key"], "key-one")
            self.assertEqual(loaded_second["api_key"], "key-two")
            self.assertEqual(
                loaded["ai_active_profile"], loaded_second["id"])
            self.assertEqual(
                loaded["ai_base"], "http://127.0.0.1:8000/v1")
            self.assertEqual(loaded["ai_model"], "local-model")
            self.assertEqual(loaded["ai_max_tokens"], 2048)
            self.assertFalse(loaded["ai_input_image"])

    @unittest.skipUnless(os.name == "nt", "Windows DPAPI only")
    def test_save_config_syncs_top_level_fields_to_active_profile(self):
        with tempfile.TemporaryDirectory() as temp:
            pet_config.configure(data_dir=temp)
            cfg = pet_config.load_config()
            cfg.update({
                "ai_provider": "custom",
                "ai_base": "https://example.org/v1",
                "ai_key": "new-key",
                "ai_model": "new-model",
                "ai_models": ["new-model"],
                "ai_max_tokens": 8192,
                "ai_temperature": 0.2,
                "ai_context_window_k": 8,
                "ai_input_text": False,
                "ai_input_image": False,
                "ai_reasoning_enabled": False,
            })
            pet_config.save_config(cfg)
            profile = active_profile(cfg)
            self.assertEqual(profile["base"], "https://example.org/v1")
            self.assertEqual(profile["api_key"], "new-key")
            self.assertEqual(profile["model"], "new-model")
            self.assertEqual(profile["max_tokens"], 8192)
            self.assertEqual(profile["temperature"], 0.2)
            self.assertEqual(profile["context_window_k"], 8)
            self.assertFalse(profile["input_text"])
            self.assertFalse(profile["input_image"])
            self.assertFalse(profile["reasoning_enabled"])

            loaded = pet_config.load_config()
            self.assertEqual(
                loaded["ai_base"], "https://example.org/v1")
            self.assertEqual(loaded["ai_key"], "new-key")
            self.assertEqual(loaded["ai_model"], "new-model")
            self.assertEqual(loaded["ai_max_tokens"], 8192)
            self.assertEqual(loaded["ai_temperature"], 0.2)
            self.assertEqual(loaded["ai_context_window_k"], 8)
            self.assertFalse(loaded["ai_input_text"])
            self.assertFalse(loaded["ai_input_image"])
            self.assertFalse(loaded["ai_reasoning_enabled"])

    def test_bottom_selector_groups_models_by_profile(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            try:
                cfg = page._settings
                first = cfg["ai_profiles"][0]
                first.update({
                    "name": "DeepSeek 官方",
                    "provider": "deepseek",
                    "base": "https://api.deepseek.com/v1",
                    "api_key": "key-one",
                    "model": "deepseek-chat",
                    "models": [
                        "deepseek-chat", "deepseek-reasoner",
                    ],
                    "max_tokens": 8192,
                })
                second = new_profile(
                    name="本地接口",
                    provider="custom",
                    base="http://127.0.0.1:8000/v1",
                    api_key="key-two",
                    model="local-model",
                    models=["local-model"],
                    max_tokens=2048,
                    reasoning_enabled=False,
                )
                cfg["ai_profiles"].append(second)
                activate_profile(cfg, first["id"])
                page._refresh_runtime_selectors()

                selector = page._model_selector
                self.assertEqual(selector.count(), 5)
                self.assertEqual(
                    selector.itemText(0),
                    "配置：DeepSeek 官方（2 个模型）")
                self.assertFalse(
                    selector.model().item(0).isEnabled())
                self.assertTrue(
                    selector.model().item(0).font().bold())
                self.assertEqual(
                    selector.itemData(1),
                    (first["id"], "deepseek-chat"),
                )
                self.assertEqual(
                    selector.itemText(2), "DeepSeek Reasoner")
                self.assertFalse(
                    selector.model().item(3).isEnabled())
                self.assertEqual(
                    selector.itemText(3),
                    "配置：本地接口（1 个模型）")
                self.assertEqual(
                    selector.itemData(4),
                    (second["id"], "local-model"),
                )

                selector.setCurrentIndex(4)
                self.assertEqual(
                    cfg["ai_active_profile"], second["id"])
                self.assertEqual(
                    cfg["ai_base"], "http://127.0.0.1:8000/v1")
                self.assertEqual(cfg["ai_key"], "key-two")
                self.assertEqual(cfg["ai_model"], "local-model")
                self.assertEqual(cfg["ai_max_tokens"], 2048)
                self.assertEqual(page._effort_button.text(), "默认")
                self.assertFalse(page._effort_button.isEnabled())
                self.assertIn("默认", page._status.text())
                self.assertEqual(
                    page._status.text().split(" · ")[2],
                    "自定义(OpenAI兼容)",
                )
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_switching_profile_changes_request_model_and_key(self):
        _SSEHandler.request_payload = None
        _SSEHandler.request_auth = None
        server = ThreadingHTTPServer(
            ("127.0.0.1", 0), _SSEHandler)
        thread = threading.Thread(
            target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as temp:
                page = AIChatPage(temp)
                try:
                    cfg = page._settings
                    base = "http://127.0.0.1:{}".format(
                        server.server_address[1])
                    first = cfg["ai_profiles"][0]
                    first.update({
                        "name": "配置一",
                        "provider": "custom",
                        "base": base,
                        "api_key": "key-one",
                        "model": "model-one",
                        "models": ["model-one"],
                    })
                    second = new_profile(
                        name="配置二",
                        provider="custom",
                        base=base,
                        api_key="key-two",
                        model="model-two",
                        models=["model-two"],
                    )
                    cfg["ai_profiles"].append(second)
                    activate_profile(cfg, first["id"])
                    page._refresh_runtime_selectors()
                    target = next(
                        index
                        for index in range(
                            page._model_selector.count())
                        if page._model_selector.itemData(index)
                        == (second["id"], "model-two")
                    )
                    page._model_selector.setCurrentIndex(target)
                    page._input.setPlainText("切换配置测试")
                    page.send_message()
                    deadline = time.monotonic() + 6
                    while (
                        page.has_running_request()
                        and time.monotonic() < deadline
                    ):
                        QTest.qWait(20)
                    self.assertFalse(page.has_running_request())
                    self.assertEqual(
                        _SSEHandler.request_payload["model"],
                        "model-two",
                    )
                    self.assertEqual(
                        _SSEHandler.request_auth,
                        "Bearer key-two",
                    )
                    self.assertEqual(
                        cfg["ai_active_profile"], second["id"])
                    self.assertEqual(cfg["ai_key"], "key-two")
                finally:
                    page.cleanup()
                    page.deleteLater()
                    APP.processEvents()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_empty_profile_offers_configure_model_action(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            try:
                page._refresh_runtime_selectors()
                selector = page._model_selector
                profile_id = page._settings["ai_profiles"][0]["id"]
                target = next(
                    index
                    for index in range(selector.count())
                    if selector.itemData(index)
                    == ("__configure_profile__", profile_id)
                )
                self.assertIn(
                    "配置模型", selector.itemText(target))
                with mock.patch.object(
                        page, "open_settings") as open_settings:
                    selector.setCurrentIndex(target)
                    QTest.qWait(20)
                open_settings.assert_called_once()
                self.assertEqual(
                    page._settings["ai_active_profile"],
                    profile_id,
                )
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_model_selector_popup_width_fits_long_profile_name(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            try:
                page._settings["ai_profiles"][0]["name"] = (
                    "默认配置超长名称测试")
                page._refresh_runtime_selectors()
                selector = page._model_selector
                required = selector._popup_width()
                selector.showPopup()
                APP.processEvents()
                try:
                    self.assertGreaterEqual(
                        selector.view().minimumWidth(), required)
                    self.assertGreaterEqual(
                        selector.view().window().width(), required)
                finally:
                    selector.hidePopup()
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_startup_model_fetch_updates_the_profile_that_started_it(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            try:
                cfg = page._settings
                first = cfg["ai_profiles"][0]
                first.update({
                    "name": "配置一",
                    "provider": "custom",
                    "base": "http://127.0.0.1:1/v1",
                    "api_key": "key-one",
                    "model": "",
                    "models": [],
                })
                second = new_profile(
                    name="配置二",
                    provider="custom",
                    base="http://127.0.0.1:2/v1",
                    api_key="key-two",
                    model="model-two",
                    models=["model-two"],
                )
                cfg["ai_profiles"].append(second)
                activate_profile(cfg, second["id"])
                page._startup_model_profile_id = first["id"]
                page._on_startup_models_loaded(
                    ["late-model-a", "late-model-b"])
                self.assertEqual(
                    first["models"],
                    ["late-model-a", "late-model-b"],
                )
                self.assertEqual(first["model"], "late-model-a")
                self.assertEqual(second["models"], ["model-two"])
                self.assertEqual(second["model"], "model-two")
                self.assertEqual(
                    cfg["ai_active_profile"], second["id"])
                self.assertEqual(cfg["ai_model"], "model-two")
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_running_pet_receives_profile_list_when_settings_change(self):
        from anhutoolbox.desktop_pet_controller import (
            DesktopPetController,
        )

        controller = mock.Mock()
        controller._pet_app = mock.Mock()
        controller._pet_app.cfg = {}
        settings = {
            "ai_profiles": [{
                "id": "profile-a",
                "name": "配置A",
            }],
            "ai_active_profile": "profile-a",
            "ai_key": "secret",
        }
        DesktopPetController.sync_ai_settings(controller, settings)
        self.assertEqual(
            controller._pet_app.cfg["ai_active_profile"],
            "profile-a",
        )
        self.assertEqual(
            controller._pet_app.cfg["ai_profiles"],
            [{"id": "profile-a", "name": "配置A"}],
        )
        self.assertIsNot(
            controller._pet_app.cfg["ai_profiles"],
            settings["ai_profiles"],
        )


class AIActionIntegrationTests(unittest.TestCase):
    def test_start_and_stop_tcp_server_action(self):
        probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()
        with tempfile.TemporaryDirectory() as temp:
            with mock.patch(
                    "anhutoolbox.hardware.collect_hardware_info",
                    return_value={}):
                window = MainWindow(temp)
            try:
                window.show()
                APP.processEvents()
                window._extra_tabs_timer.stop()
                window._build_extra_tabs()
                window._tab_widget.setCurrentWidget(window._ai_chat)
                APP.processEvents()
                browser = mock.Mock()
                with mock.patch.object(
                        window,
                        "_ensure_ai_browser_controller",
                        return_value=browser):
                    window._on_ai_action_requested(
                        "browser_open",
                        {"url": "https://example.com/"})
                browser.execute.assert_called_once_with(
                    "browser_open",
                    {"url": "https://example.com/"},
                )
                browser.reset_mock()
                with mock.patch.object(
                        window,
                        "_ensure_ai_browser_controller",
                        return_value=browser):
                    window._on_ai_action_requested(
                        "browser_download",
                        {"url": "https://example.com/file.zip"},
                    )
                browser.execute.assert_called_once_with(
                    "browser_download",
                    {"url": "https://example.com/file.zip"},
                )
                window._on_ai_action_requested(
                    "start_tcp_server", {
                        "port": port,
                        "client_timeout": 30,
                    })
                deadline = time.monotonic() + 5
                while (
                    not window._tcp_server.isRunning()
                    and time.monotonic() < deadline
                ):
                    QTest.qWait(20)
                self.assertTrue(window._tcp_server.isRunning())
                self.assertEqual(
                    window.sidebar.current_mode, "tcpserver")
                self.assertEqual(
                    window.sidebar.sp_server_port.value(), port)
                self.assertIs(
                    window._tab_widget.currentWidget(),
                    window._ai_chat,
                )
                connection = socket.create_connection(
                    ("127.0.0.1", port), timeout=2)
                connection.close()
                window._on_ai_action_requested(
                    "stop_tcp_server", {})
                deadline = time.monotonic() + 5
                while (
                    window._tcp_server.isRunning()
                    and time.monotonic() < deadline
                ):
                    QTest.qWait(20)
                self.assertFalse(window._tcp_server.isRunning())

                window._on_ai_action_requested(
                    "open_communication_mode", {"mode": "mqtt"})
                self.assertEqual(window.sidebar.current_mode, "mqtt")
                self.assertIs(
                    window._tab_widget.currentWidget(),
                    window._ai_chat,
                )

                window._on_ai_action_requested(
                    "open_library_tool", {"tool": "qr"})
                self.assertIs(
                    window._tab_widget.currentWidget(),
                    window._ai_chat,
                )
                self.assertIs(
                    window._library_stack.currentWidget(),
                    window._library_pages["qr"],
                )

                with mock.patch.object(
                        window._ai_chat,
                        "handle_action_result") as result:
                    window._on_ai_action_requested(
                        "open_library_tool", {
                            "tool": "base",
                            "input": "10",
                            "from_base": 10,
                        })
                result.assert_called_once()
                message = result.call_args[0][1]
                self.assertIn("1010", message)
                base_page = window._library_pages["base"]
                self.assertEqual(
                    base_page._base_input.text(), "10")
                self.assertEqual(
                    base_page._base_from.currentData(), 10)
                self.assertEqual(
                    base_page._results[2].text(), "1010")
                self.assertEqual(
                    base_page._results[16].text(), "A")
                self.assertIs(
                    window._tab_widget.currentWidget(),
                    window._ai_chat,
                )

                window._on_ai_action_requested(
                    "open_custom_library", {})
                self.assertIs(
                    window._tab_widget.currentWidget(),
                    window._ai_chat,
                )

                window._toolbox_tools = [{
                    "name": "高频网关工具",
                    "path": "综合工具/demo.exe",
                }]
                with mock.patch(
                        "anhutoolbox.main_window.toolbox.launch_tool",
                        return_value=True) as launch:
                    window._on_ai_action_requested(
                        "open_toolbox_tool", {
                            "name": "高频网关工具",
                        })
                launch.assert_called_once()

                with mock.patch(
                        "anhutoolbox.main_window.toolbox.launch_tool",
                        return_value=True) as launch:
                    window._on_ai_action_requested(
                        "open_toolbox_tool", {
                            "name": "高频网关",
                        })
                launch.assert_called_once()

                window._toolbox_tools.append({
                    "name": "高频网关测试",
                    "path": "综合工具/demo2.exe",
                })
                with mock.patch(
                        "anhutoolbox.main_window.toolbox.launch_tool"
                ) as launch, mock.patch.object(
                    window._ai_chat, "handle_action_result") as result:
                    window._on_ai_action_requested(
                        "open_toolbox_tool", {
                            "name": "高频网关",
                        })
                launch.assert_not_called()
                result.assert_called_once()
                self.assertIn(
                    "匹配到多个", result.call_args[0][1])
            finally:
                window._close_authorized = True
                window.close()
                window.deleteLater()
                APP.processEvents()


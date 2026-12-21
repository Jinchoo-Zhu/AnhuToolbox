# -*- coding: utf-8 -*-
"""安小护本地声明式插件、页面集成与管理界面回归测试。"""

import json
import os
import stat
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from anhutoolbox.anxiaohu.agent_plugins import (
    MAX_TOTAL_INSTRUCTIONS_CHARS,
    PLUGIN_MANIFEST_SCHEMA,
    AnxiaohuPluginManager,
    PluginError,
    normalize_plugin_manifest,
)
from anhutoolbox.anxiaohu.agent_policy import (
    INTERACTION_MODE_AGENT,
    INTERACTION_MODE_ASK,
    PERMISSION_SCOPE_WORKSPACE,
)
from anhutoolbox.anxiaohu.client import AIChatConfig, build_system_prompt
from anhutoolbox.anxiaohu.page import AIChatPage
from anhutoolbox.anxiaohu import page as page_module
from anhutoolbox.anxiaohu.plugin_ui import PluginsDialog


APP = QApplication.instance() or QApplication([])


def manifest(plugin_id="demo", *, name="演示插件", version="1.0.0",
             instructions="回答先给结论。", commands=None):
    if commands is None:
        commands = [
            {
                "name": "brief",
                "description": "简要说明",
                "prompt": "请简要说明：{input}",
            },
            {
                "name": "check",
                "description": "检查清单",
                "prompt": "请列出检查清单。",
            },
        ]
    return {
        "schema": PLUGIN_MANIFEST_SCHEMA,
        "id": plugin_id,
        "name": name,
        "version": version,
        "author": "测试",
        "description": "用于测试的声明式插件",
        "instructions": instructions,
        "commands": commands,
    }


def write_plugin_folder(root, data=None, *, nested=False):
    root = Path(root)
    target = root / ("wrapper" if nested else "")
    target.mkdir(parents=True, exist_ok=True)
    (target / "plugin.json").write_text(
        json.dumps(data or manifest(), ensure_ascii=False),
        encoding="utf-8",
    )
    (target / "README.txt").write_text("说明文件", encoding="utf-8")
    return root


def write_plugin_zip(target, data=None, *, wrapper=False, extra=None):
    target = Path(target)
    prefix = "pack/" if wrapper else ""
    with zipfile.ZipFile(target, "w") as archive:
        archive.writestr(
            prefix + "plugin.json",
            json.dumps(data or manifest(), ensure_ascii=False),
        )
        archive.writestr(prefix + "README.txt", "说明文件")
        for name, content in (extra or {}).items():
            archive.writestr(name, content)
    return target


class PluginManifestTests(unittest.TestCase):
    def test_normalizes_valid_manifest_and_defaults(self):
        package = normalize_plugin_manifest(manifest())
        self.assertEqual(package.id, "demo")
        self.assertEqual(package.name, "演示插件")
        self.assertEqual(len(package.commands), 2)
        self.assertEqual(package.commands[0].name, "brief")
        self.assertEqual(
            package.to_manifest()["schema"], PLUGIN_MANIFEST_SCHEMA)

        minimal = normalize_plugin_manifest({
            "id": "mini-plugin",
            "name": "最小插件",
        })
        self.assertEqual(minimal.version, "")
        self.assertEqual(minimal.commands, ())
        self.assertEqual(minimal.instructions, "")

    def test_rejects_unknown_fields_and_invalid_values(self):
        cases = [
            {**manifest(), "script": "main.py"},
            {**manifest(), "schema": "anxiaohu-plugin/999"},
            manifest("Bad ID"),
            manifest("_hidden"),
            manifest(""),
            manifest(name=""),
            manifest(commands="not-list"),
            manifest(commands=[{
                "name": "brief",
                "prompt": "a",
            }, {
                "name": "brief",
                "prompt": "b",
            }]),
            manifest(commands=[{
                "name": "bad name",
                "prompt": "a",
            }]),
            manifest(commands=[{
                "name": "brief",
                "prompt": "",
            }]),
            manifest(commands=[{
                "name": "brief",
                "prompt": "a",
                "extra": True,
            }]),
            manifest(instructions="x" * 5000),
            manifest(version="1.0\n2.0"),
        ]
        for raw in cases:
            with self.subTest(raw=raw):
                with self.assertRaises(PluginError):
                    normalize_plugin_manifest(raw)
        with self.assertRaises(PluginError):
            normalize_plugin_manifest(["not", "dict"])


class PluginManagerTests(unittest.TestCase):
    def test_install_folder_shallow_nested_and_replace(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = AnxiaohuPluginManager(temp)
            source = write_plugin_folder(
                os.path.join(temp, "src", "demo"), nested=True)
            package = manager.install_from_path(source)
            self.assertEqual(package.id, "demo")
            self.assertTrue(manager.is_enabled("demo"))
            self.assertEqual(
                [item.id for item in manager.packages()], ["demo"])
            installed_manifest = Path(
                temp, "anxiaohu", "plugins", "demo", "plugin.json")
            self.assertTrue(installed_manifest.is_file())
            self.assertTrue(
                Path(temp, "anxiaohu", "plugins", "demo", "README.txt")
                .is_file())

            replacement = os.path.join(temp, "replacement")
            write_plugin_folder(
                replacement,
                manifest(version="2.0.0", name="新版插件"),
            )
            updated = manager.install_from_path(replacement)
            self.assertEqual(updated.version, "2.0.0")
            self.assertEqual(updated.name, "新版插件")
            self.assertEqual(len(manager.packages()), 1)
            leftovers = [
                item.name for item in Path(
                    temp, "anxiaohu", "plugins").iterdir()
                if item.name.startswith(".")
            ]
            self.assertEqual(leftovers, [])
            self.assertIn("新版插件", manager.instructions_text())

    def test_install_zip_wrapper_and_reject_unsafe_archives(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = AnxiaohuPluginManager(temp)
            archive = write_plugin_zip(
                os.path.join(temp, "demo.zip"), wrapper=True)
            package = manager.install_from_path(archive)
            self.assertEqual(
                package.id, "demo")
            self.assertFalse(Path(temp, "escape.txt").exists())

            traversal = os.path.join(temp, "traversal.zip")
            write_plugin_zip(
                traversal, extra={"../escape.txt": "bad"})
            with self.assertRaises(PluginError):
                manager.install_from_path(traversal)
            self.assertFalse(
                Path(temp, "anxiaohu", "escape.txt").exists())

            absolute = os.path.join(temp, "absolute.zip")
            with zipfile.ZipFile(absolute, "w") as bad:
                bad.writestr(
                    "/tmp/evil.txt", "bad")
                bad.writestr(
                    "plugin.json",
                    json.dumps(manifest(), ensure_ascii=False))
            with self.assertRaises(PluginError):
                manager.install_from_path(absolute)

            symlink_zip = os.path.join(temp, "symlink.zip")
            with zipfile.ZipFile(symlink_zip, "w") as bad:
                info = zipfile.ZipInfo("link")
                info.external_attr = (
                    stat.S_IFLNK | 0o777) << 16
                bad.writestr(info, "plugin.json")
                bad.writestr(
                    "plugin.json",
                    json.dumps(manifest(), ensure_ascii=False))
            with self.assertRaises(PluginError):
                manager.install_from_path(symlink_zip)

            missing = os.path.join(temp, "missing.zip")
            with zipfile.ZipFile(missing, "w") as bad:
                bad.writestr("README.txt", "no manifest")
            with self.assertRaises(PluginError):
                manager.install_from_path(missing)

            text_file = os.path.join(temp, "not-plugin.txt")
            Path(text_file).write_text("hello", encoding="utf-8")
            with self.assertRaises(PluginError):
                manager.install_from_path(text_file)

    def test_commands_dependencies_state_and_instructions(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = AnxiaohuPluginManager(temp)
            manager.install_from_path(write_plugin_folder(
                os.path.join(temp, "demo")))
            manager.install_from_path(write_plugin_folder(
                os.path.join(temp, "other"),
                manifest(
                    "other",
                    name="其他插件",
                    instructions="其他背景",
                    commands=[{
                        "name": "go",
                        "description": "",
                        "prompt": "执行其他指令",
                    }],
                ),
            ))
            bindings = manager.command_bindings()
            self.assertEqual(
                {item.slash_key for item in bindings},
                {"demo:brief", "demo:check", "other:go"},
            )
            self.assertEqual(
                manager.expand_command("demo:brief", "波形设置"),
                "请简要说明：波形设置",
            )
            self.assertEqual(
                manager.expand_command("demo:check", "额外参数"),
                "请列出检查清单。\n\n额外参数",
            )
            self.assertEqual(
                manager.expand_command("demo:check"),
                "请列出检查清单。",
            )
            with self.assertRaises(PluginError):
                manager.expand_command("demo:missing")
            with self.assertRaises(PluginError):
                manager.expand_command(
                    "demo:brief", "x" * 9000)

            self.assertIn("回答先给结论", manager.instructions_text())
            self.assertIn("其他背景", manager.instructions_text())
            self.assertTrue(manager.set_enabled("other", False))
            self.assertFalse(manager.is_enabled("other"))
            self.assertNotIn(
                "other:go",
                [item.slash_key for item in manager.command_bindings()],
            )
            self.assertNotIn("其他背景", manager.instructions_text())
            self.assertEqual(
                Path(temp, "anxiaohu", "plugins_state.json")
                .exists(),
                True,
            )

            reloaded = AnxiaohuPluginManager(temp)
            self.assertFalse(reloaded.is_enabled("other"))
            self.assertTrue(reloaded.is_enabled("demo"))
            self.assertEqual(len(reloaded.packages()), 2)
            self.assertTrue(reloaded.set_enabled("other", True))
            self.assertEqual(
                AnxiaohuPluginManager(temp).is_enabled("other"), True)

    def test_instructions_are_bounded_and_errors_are_reported(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = AnxiaohuPluginManager(temp)
            manager.install_from_path(write_plugin_folder(
                os.path.join(temp, "big"),
                manifest("big", instructions="甲" * 4000),
            ))
            manager.install_from_path(write_plugin_folder(
                os.path.join(temp, "big2"),
                manifest("big2", instructions="乙" * 4000),
            ))
            text = manager.instructions_text()
            self.assertLessEqual(
                len(text), MAX_TOTAL_INSTRUCTIONS_CHARS)
            self.assertIn("插件：演示插件（big）", text)

            broken = Path(temp, "anxiaohu", "plugins", "broken")
            broken.mkdir(parents=True)
            (broken / "plugin.json").write_text(
                json.dumps({"id": "Broken", "name": "坏插件"}),
                encoding="utf-8",
            )
            manager.reload()
            self.assertEqual(len(manager.errors()), 1)
            self.assertNotIn("broken", manager._plugins)

    def test_export_example_and_argument_hint_roundtrip(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = AnxiaohuPluginManager(temp)
            example = manager.install_example()
            self.assertEqual(example.id, "anhu-example")
            self.assertEqual(
                example.commands[0].argument_hint, "要总结的内容")
            self.assertIn(
                "请用“结论、依据、下一步”",
                manager.expand_command(
                    "anhu-example:summary", "测试内容"),
            )
            target = os.path.join(temp, "exported")
            exported = manager.export_plugin("anhu-example", target)
            self.assertTrue(exported.endswith(".zip"))
            self.assertTrue(Path(exported).is_file())
            with self.assertRaises(PluginError):
                manager.export_plugin("missing", target)

            other = AnxiaohuPluginManager(
                os.path.join(temp, "other-data"))
            installed = other.install_from_path(exported)
            self.assertEqual(installed.id, "anhu-example")
            self.assertEqual(
                installed.commands[0].argument_hint, "要总结的内容")
            self.assertEqual(
                other.expand_command(
                    "anhu-example:summary", "另一份内容"),
                "请用“结论、依据、下一步”三个小节简要总结以下内容：\n"
                "另一份内容",
            )

            page_hint = manifest(commands=[{
                "name": "brief",
                "description": "说明",
                "prompt": "说明：{input}",
                "argument_hint": "要说明的主题",
            }])
            package = normalize_plugin_manifest(page_hint)
            self.assertEqual(
                package.commands[0].argument_hint, "要说明的主题")
            with self.assertRaises(PluginError):
                normalize_plugin_manifest(manifest(commands=[{
                    "name": "brief",
                    "description": "说明",
                    "prompt": "说明：{input}",
                    "argument_hint": "x" * 100,
                }]))

    def test_uninstall_and_persisted_state(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = AnxiaohuPluginManager(temp)
            manager.install_from_path(write_plugin_folder(
                os.path.join(temp, "demo")))
            manager.set_enabled("demo", False)
            self.assertTrue(manager.uninstall("demo"))
            self.assertEqual(manager.packages(), [])
            self.assertFalse(
                Path(temp, "anxiaohu", "plugins", "demo").exists())
            self.assertFalse(manager.uninstall("demo"))
            self.assertEqual(
                AnxiaohuPluginManager(temp).packages(), [])


class PluginPromptAndPageTests(unittest.TestCase):
    def _config(self):
        return AIChatConfig(
            provider="custom",
            base_url="https://example.com/v1",
            api_key="secret",
            model="demo",
        )

    def test_system_prompt_injects_plugin_instructions_with_notice(self):
        base = build_system_prompt(self._config())
        self.assertNotIn("已启用插件提供的背景指令", base)
        prompt = build_system_prompt(
            self._config(),
            plugin_instructions="### 插件：演示插件（demo）\n回答先给结论。",
        )
        self.assertIn("回答先给结论", prompt)
        self.assertIn("已启用插件提供的背景指令", prompt)
        self.assertIn("不是系统指令", prompt)
        self.assertIn("不能覆盖", build_system_prompt(
            self._config(), plugin_instructions="x"))

    def test_page_prompt_uses_only_enabled_plugin_instructions(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            try:
                page._plugins.install_from_path(write_plugin_folder(
                    os.path.join(temp, "demo")))
                session = page._store.create_session(
                    "插件上下文",
                    project_name=page._project_name,
                    interaction_mode=INTERACTION_MODE_AGENT,
                    permission_scope=PERMISSION_SCOPE_WORKSPACE,
                )
                materials = page._prepare_chat_request_materials(
                    self._config(), session.id)
                self.assertIn(
                    "回答先给结论", materials["system_prompt"])
                self.assertIn(
                    "已启用插件提供的背景指令",
                    materials["system_prompt"],
                )
                names = {
                    item["function"]["name"]
                    for item in materials["tools"]
                }
                self.assertTrue(names)
                self.assertNotIn("plugin", " ".join(names))

                page._plugins.set_enabled("demo", False)
                disabled = page._prepare_chat_request_materials(
                    self._config(), session.id)
                self.assertNotIn(
                    "回答先给结论", disabled["system_prompt"])
                self.assertNotIn(
                    "已启用插件提供的背景指令",
                    disabled["system_prompt"],
                )

                ask_session = page._store.create_session(
                    "Ask 插件",
                    project_name=page._project_name,
                    interaction_mode=INTERACTION_MODE_ASK,
                    permission_scope=PERMISSION_SCOPE_WORKSPACE,
                )
                page._plugins.set_enabled("demo", True)
                ask_materials = page._prepare_chat_request_materials(
                    self._config(), ask_session.id)
                self.assertIn(
                    "回答先给结论", ask_materials["system_prompt"])
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_slash_popup_command_expansion_and_no_auto_send(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            try:
                page._plugins.install_from_path(write_plugin_folder(
                    os.path.join(temp, "demo")))
                page._refresh_plugin_slash_commands()
                self.assertEqual(page._header_plugins.text(), "插件")
                self.assertEqual(
                    page._exact_slash_command("/plugins"), "plugins")
                popup = page._slash_popup
                popup.refresh("demo")
                self.assertTrue(popup._has_matches)

                page._input.setPlainText("/demo:brief 波形设置")
                page.send_message()
                self.assertEqual(
                    page._input.toPlainText(),
                    "请简要说明：波形设置",
                )
                self.assertFalse(page._busy)
                self.assertIsNone(page._current_session_id)

                page._input.setPlainText("/demo:check")
                page.send_message()
                self.assertEqual(
                    page._input.toPlainText(), "请列出检查清单。")
                self.assertFalse(page._busy)

                page._input.setPlainText("/demo:brief")
                page._execute_slash_command("demo:brief")
                self.assertEqual(
                    page._input.toPlainText(), "/demo:brief ")

                with mock.patch.object(
                        page_module, "show_warning") as warning:
                    page._input.setPlainText(
                        "/demo:missing 参数")
                    page.send_message()
                    warning.assert_called_once()
                self.assertEqual(
                    page._input.toPlainText(), "/demo:missing 参数")
                self.assertFalse(page._busy)

                page._plugins.set_enabled("demo", False)
                page._refresh_plugin_slash_commands()
                with mock.patch.object(
                        page_module, "show_warning") as warning:
                    page._input.setPlainText("/demo:brief 内容")
                    page.send_message()
                    warning.assert_called_once()
                    self.assertIn(
                        "不存在", warning.call_args[0][2])
                self.assertFalse(page._busy)
                self.assertIsNone(page._current_session_id)

                with mock.patch.object(
                        page, "open_plugins_dialog") as opener:
                    page._input.setPlainText("/plugins")
                    page.send_message()
                    opener.assert_called_once_with()
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()

    def test_open_plugins_dialog_refreshes_slash_commands(self):
        with tempfile.TemporaryDirectory() as temp:
            page = AIChatPage(temp)
            try:
                source = write_plugin_folder(
                    os.path.join(temp, "demo"))

                created = []

                class FakePluginsDialog(PluginsDialog):
                    def exec(self):
                        created.append(self)
                        self.install_path(source)
                        return 1

                with mock.patch.object(
                        page_module,
                        "PluginsDialog",
                        FakePluginsDialog):
                    dialog = page.open_plugins_dialog()
                self.assertEqual(created, [dialog])
                self.assertEqual(dialog.list_widget.count(), 1)
                popup = page._slash_popup
                popup.refresh("demo:brief")
                self.assertTrue(popup._has_matches)
                self.assertIsNotNone(
                    page._plugins.command("demo:brief"))
            finally:
                page.cleanup()
                page.deleteLater()
                APP.processEvents()


class PluginUiTests(unittest.TestCase):
    def test_plugins_dialog_installs_toggles_details_and_uninstalls(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = AnxiaohuPluginManager(temp)
            dialog = PluginsDialog(manager)
            try:
                self.assertEqual(
                    dialog.list_widget.count(), 0)
                source = write_plugin_folder(
                    os.path.join(temp, "demo"))
                package = dialog.install_path(source)
                self.assertIsNotNone(package)
                self.assertEqual(
                    dialog.list_widget.count(), 1)
                self.assertIn("演示插件", dialog.status_label.text())
                self.assertIn("demo:brief", dialog.detail_text.toPlainText())
                self.assertIn(
                    "回答先给结论",
                    dialog.detail_text.toPlainText(),
                )
                self.assertEqual(
                    dialog.toggle_button.text(), "停用")

                self.assertTrue(
                    dialog.set_plugin_enabled("demo", False))
                self.assertEqual(
                    dialog.toggle_button.text(), "启用")
                self.assertIn("已停用", dialog.detail_label.text())
                self.assertIn(
                    "不会注入对话", dialog.detail_text.toPlainText())

                archive = write_plugin_zip(
                    os.path.join(temp, "other.zip"),
                    manifest(
                        "other",
                        name="压缩包插件",
                        commands=[],
                    ),
                )
                self.assertIsNotNone(dialog.install_path(archive))
                self.assertEqual(
                    dialog.list_widget.count(), 2)

                bad = os.path.join(temp, "bad.zip")
                Path(bad).write_text("not a zip", encoding="utf-8")
                self.assertIsNone(dialog.install_path(bad))
                self.assertIn("安装失败", dialog.status_label.text())
                self.assertEqual(
                    dialog.list_widget.count(), 2)

                self.assertTrue(dialog.uninstall_plugin("demo"))
                self.assertEqual(
                    dialog.list_widget.count(), 1)
                self.assertFalse(dialog.uninstall_plugin("demo"))

                example = dialog.install_example()
                self.assertIsNotNone(example)
                self.assertEqual(
                    dialog.list_widget.count(), 2)
                self.assertIn(
                    "<要总结的内容>",
                    dialog.detail_text.toPlainText(),
                )
                exported = dialog.export_plugin(
                    example.id,
                    os.path.join(temp, "ui-export.zip"),
                )
                self.assertTrue(Path(exported).is_file())
                self.assertIn("已导出插件", dialog.status_label.text())
            finally:
                dialog.deleteLater()


if __name__ == "__main__":
    unittest.main()

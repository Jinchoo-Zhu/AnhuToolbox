# -*- coding: utf-8 -*-
"""安小护项目上下文读取测试。"""

from pathlib import Path
import tempfile
import unittest

from anhutoolbox.anxiaohu.agent_context import build_workspace_context


class WorkspaceContextTests(unittest.TestCase):

    def test_builds_bounded_read_only_project_context(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "src").mkdir()
            (root / "src" / "main.py").write_text(
                "print('hello')\n", encoding="utf-8")
            (root / "AGENTS.md").write_text(
                "使用 unittest。\n不要提交凭据。\n", encoding="utf-8")
            (root / "pyproject.toml").write_text(
                "[project]\nname='demo'\n", encoding="utf-8")
            (root / "node_modules").mkdir()
            (root / "node_modules" / "ignored.js").write_text(
                "ignored\n", encoding="utf-8")

            context = build_workspace_context(root)

        self.assertIn("项目目录概览", context)
        self.assertIn("src/main.py", context)
        self.assertIn("pyproject.toml", context)
        self.assertIn("AGENTS.md", context)
        self.assertIn("使用 unittest", context)
        self.assertNotIn("node_modules", context)
        self.assertLessEqual(len(context), 24_100)

    def test_rejects_missing_workspace_and_bounds_instruction_text(self):
        self.assertEqual(build_workspace_context(""), "")
        self.assertEqual(
            build_workspace_context("Z:/definitely-not-anhu-workspace"), "")

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "AGENTS.md").write_text(
                "规则" * 10_000, encoding="utf-8")
            context = build_workspace_context(root)

        self.assertIn("内容过长，已截断", context)
        self.assertLessEqual(len(context), 24_100)


if __name__ == "__main__":
    unittest.main()

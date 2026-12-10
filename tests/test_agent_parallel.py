# -*- coding: utf-8 -*-
"""安小护受限并行只读执行测试。"""

import os
import tempfile
import unittest
from threading import Event

from anhutoolbox.anxiaohu.actions import (
    ActionValidationError, parse_tool_calls,
)
from anhutoolbox.anxiaohu.agent_parallel import (
    ParallelReadError, normalize_parallel_read, run_parallel_read,
)
from anhutoolbox.anxiaohu.agent_policy import (
    PERMISSION_SCOPE_FULL, PERMISSION_SCOPE_WORKSPACE,
)
from anhutoolbox.anxiaohu.agent_runtime import AgentRuntimeError


class ParallelReadTests(unittest.TestCase):
    def test_normalization_accepts_only_supported_read_operations(self):
        checked = normalize_parallel_read({
            "operations": [
                {
                    "tool": "workspace_list",
                    "arguments": {"path": "."},
                },
                {
                    "tool": "workspace_read",
                    "arguments": {
                        "path": "notes.txt",
                        "start_line": "2",
                        "end_line": 5,
                    },
                },
                {
                    "tool": "workspace_search",
                    "arguments": {
                        "query": "完成",
                        "glob": "*.txt",
                    },
                },
            ],
        })

        self.assertEqual(len(checked["operations"]), 3)
        self.assertEqual(
            checked["operations"][1]["arguments"]["start_line"], 2)
        self.assertEqual(
            checked["operations"][1]["arguments"]["end_line"], 5)

    def test_normalization_rejects_writes_and_invalid_batches(self):
        with self.assertRaises(ParallelReadError):
            normalize_parallel_read({"operations": [{
                "tool": "workspace_read",
                "arguments": {"path": "notes.txt"},
            }]})
        with self.assertRaises(ParallelReadError):
            normalize_parallel_read({"operations": [
                {
                    "tool": "workspace_write",
                    "arguments": {
                        "path": "a.txt", "content": "x"},
                },
                {
                    "tool": "workspace_list",
                    "arguments": {"path": "."},
                },
            ]})
        with self.assertRaises(ParallelReadError):
            normalize_parallel_read({"operations": [
                {
                    "tool": "workspace_search",
                    "arguments": {
                        "query": "x", "glob": "../*.txt"},
                },
                {
                    "tool": "workspace_list",
                    "arguments": {"path": "."},
                },
            ]})

    def test_parallel_reads_preserve_order_and_isolate_failures(self):
        with tempfile.TemporaryDirectory() as temp:
            with open(
                    os.path.join(temp, "notes.txt"),
                    "w", encoding="utf-8") as handle:
                handle.write("第一行\n第二行：完成\n")
            result = run_parallel_read(temp, [
                {
                    "tool": "workspace_list",
                    "arguments": {"path": "."},
                },
                {
                    "tool": "workspace_read",
                    "arguments": {
                        "path": "missing.txt",
                    },
                },
                {
                    "tool": "workspace_search",
                    "arguments": {
                        "query": "完成",
                        "glob": "*.txt",
                    },
                },
            ])

        self.assertFalse(result["ok"])
        operations = result["observation"]["operations"]
        self.assertEqual(
            [item["tool"] for item in operations],
            [
                "workspace_list",
                "workspace_read",
                "workspace_search",
            ],
        )
        self.assertFalse(operations[1]["ok"])
        self.assertTrue(operations[2]["ok"])
        self.assertIn("成功 2 / 3", result["message"])

    def test_full_scope_allows_absolute_reads_without_project_folder(self):
        with tempfile.TemporaryDirectory() as temp:
            path = os.path.join(temp, "outside-project.txt")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("完全权限读取")
            operations = [{
                "tool": "workspace_read",
                "arguments": {"path": path},
            }, {
                "tool": "workspace_list",
                "arguments": {"path": temp},
            }]

            with self.assertRaises(AgentRuntimeError) as denied:
                run_parallel_read(
                    "", operations,
                    permission_scope=PERMISSION_SCOPE_WORKSPACE,
                )
            allowed = run_parallel_read(
                "", operations,
                permission_scope=PERMISSION_SCOPE_FULL,
            )

        self.assertIn("选择有效的项目文件夹", str(denied.exception))
        self.assertTrue(allowed["ok"])
        self.assertIn(
            "完全权限读取",
            allowed["observation"]["operations"][0]["observation"]["text"],
        )

    def test_parser_accepts_parallel_schema_and_rejects_nested_write(self):
        action = parse_tool_calls([{
            "id": "call-parallel",
            "function": {
                "name": "parallel_workspace_read",
                "arguments": {
                    "operations": [
                        {
                            "tool": "workspace_list",
                            "arguments": {"path": "."},
                        },
                        {
                            "tool": "workspace_search",
                            "arguments": {"query": "def "},
                        },
                    ],
                },
            },
        }])[0]
        self.assertEqual(action.name, "parallel_workspace_read")
        self.assertEqual(len(action.arguments["operations"]), 2)

        with self.assertRaises(ActionValidationError):
            parse_tool_calls([{
                "function": {
                    "name": "parallel_workspace_read",
                    "arguments": {
                        "operations": [
                            {
                                "tool": "workspace_write",
                                "arguments": {
                                    "path": "a.txt",
                                    "content": "x",
                                },
                            },
                            {
                                "tool": "workspace_list",
                                "arguments": {"path": "."},
                            },
                        ],
                    },
                },
            }])

    def test_pre_cancelled_batch_is_reported_as_cancelled(self):
        with tempfile.TemporaryDirectory() as temp:
            cancel_event = Event()
            cancel_event.set()
            result = run_parallel_read(
                temp,
                [
                    {
                        "tool": "workspace_list",
                        "arguments": {"path": "."},
                    },
                    {
                        "tool": "workspace_search",
                        "arguments": {"query": "x"},
                    },
                ],
                cancel_event,
            )

        self.assertFalse(result["ok"])
        self.assertTrue(result["observation"]["cancelled"])
        self.assertEqual(result["message"], "并行读取已取消。")

    def test_parallel_read_bounds_large_file_result(self):
        with tempfile.TemporaryDirectory() as temp:
            with open(
                    os.path.join(temp, "large.txt"),
                    "w", encoding="utf-8") as handle:
                handle.write("x" * 50_000)
            result = run_parallel_read(temp, [
                {
                    "tool": "workspace_read",
                    "arguments": {"path": "large.txt"},
                },
                {
                    "tool": "workspace_list",
                    "arguments": {"path": "."},
                },
            ])

        operation = result["observation"]["operations"][0]
        self.assertTrue(operation["truncated"])
        self.assertLessEqual(
            len(operation["observation"]["text"]), 40_000)
        self.assertTrue(
            operation["observation"]["truncated"])
        self.assertIn("结果已截断", operation["message"])


if __name__ == "__main__":
    unittest.main()

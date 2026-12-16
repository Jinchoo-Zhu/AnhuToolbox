"""Regression tests for the bounded, dependency-free UIA snap helper."""

from __future__ import annotations

import os
import unittest
from dataclasses import FrozenInstanceError, dataclass

from PySide6.QtCore import QPoint, QRect

from anhutoolbox.screenshot.uia_snap import (
    UiaControlTarget,
    UiaSearchLimits,
    _ElementProperties,
    _find_control_at,
    query_uia_control,
)


@dataclass
class _FakeElement:
    name: str


class _FakeBackend:
    def __init__(self, elements, properties, children):
        self.elements = elements
        self.element_properties = properties
        self.child_map = children
        self.released: list[str] = []
        self.property_calls = 0

    def element_from_handle(self, hwnd: int):
        return self.elements.get(hwnd)

    def element_from_point(self, point: QPoint):
        return None

    def children(self, element):
        return list(self.child_map.get(element.name, ()))

    def properties(self, element):
        self.property_calls += 1
        return self.element_properties.get(element.name)

    def release(self, element):
        self.released.append(element.name)


def _props(
    rect: QRect,
    *,
    name: str = "",
    control_type: int = 50000,
    offscreen: bool = False,
    is_control: bool = True,
    hwnd: int = 0,
) -> _ElementProperties:
    return _ElementProperties(
        rect=rect,
        is_offscreen=offscreen,
        is_control=is_control,
        control_type=control_type,
        name=name,
        native_hwnd=hwnd,
    )


class UiaSnapTests(unittest.TestCase):
    def test_finds_deepest_smallest_control_and_ignores_text_nodes(self):
        root = _FakeElement("root")
        pane = _FakeElement("pane")
        button = _FakeElement("button")
        text = _FakeElement("text")
        backend = _FakeBackend(
            {100: root},
            {
                "root": _props(QRect(0, 0, 800, 600)),
                "pane": _props(
                    QRect(10, 10, 400, 300),
                    control_type=50033,
                ),
                "button": _props(
                    QRect(50, 60, 100, 30),
                    name="保存",
                    control_type=50000,
                    hwnd=101,
                ),
                "text": _props(
                    QRect(60, 65, 50, 20),
                    name="内部文本",
                    control_type=50020,
                ),
            },
            {
                "root": [pane, text],
                "pane": [button],
                "button": [],
                "text": [],
            },
        )
        result = _find_control_at(
            backend,
            100,
            QPoint(75, 75),
            UiaSearchLimits(),
        )
        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(result.rect, QRect(50, 60, 100, 30))
        self.assertEqual(result.name, "保存")
        self.assertEqual(result.control_type, 50000)
        self.assertEqual(result.window_hwnd, 101)
        self.assertTrue(
            {"root", "pane", "button", "text"}
            <= set(backend.released)
        )

    def test_traverses_structural_nodes_with_empty_bounds(self):
        root = _FakeElement("root")
        structural = _FakeElement("structural")
        leaf = _FakeElement("leaf")
        backend = _FakeBackend(
            {55: root},
            {
                "root": _props(QRect(0, 0, 500, 400)),
                "structural": _props(QRect(), is_control=False),
                "leaf": _props(
                    QRect(20, 20, 80, 30),
                    name="设置",
                    control_type=50000,
                ),
            },
            {
                "root": [structural],
                "structural": [leaf],
                "leaf": [],
            },
        )
        result = _find_control_at(
            backend,
            55,
            QPoint(25, 25),
            UiaSearchLimits(),
        )
        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(result.name, "设置")

    def test_skips_offscreen_and_outside_branches(self):
        root = _FakeElement("root")
        outside = _FakeElement("outside")
        hidden = _FakeElement("hidden")
        backend = _FakeBackend(
            {12: root},
            {
                "root": _props(QRect(0, 0, 500, 400)),
                "outside": _props(QRect(300, 300, 50, 50)),
                "hidden": _props(
                    QRect(10, 10, 50, 50),
                    offscreen=True,
                ),
            },
            {
                "root": [outside, hidden],
                "outside": [],
                "hidden": [],
            },
        )
        result = _find_control_at(
            backend,
            12,
            QPoint(20, 20),
            UiaSearchLimits(),
        )
        self.assertIsNone(result)

    def test_ignores_missing_root_and_respects_node_budget(self):
        backend = _FakeBackend({}, {}, {})
        self.assertIsNone(
            _find_control_at(
                backend,
                999,
                QPoint(1, 1),
                UiaSearchLimits(),
            )
        )
        root = _FakeElement("root")
        children = [
            _FakeElement(f"child-{index}")
            for index in range(5)
        ]
        properties = {
            "root": _props(QRect(0, 0, 200, 200)),
        }
        properties.update(
            {
                child.name: _props(
                    QRect(0, 0, 20, 20),
                    name=child.name,
                )
                for child in children
            }
        )
        backend = _FakeBackend(
            {1: root},
            properties,
            {"root": children, **{child.name: [] for child in children}},
        )
        result = _find_control_at(
            backend,
            1,
            QPoint(10, 10),
            UiaSearchLimits(max_nodes=2),
        )
        self.assertIsNotNone(result)
        self.assertEqual(backend.property_calls, 2)
        self.assertEqual(
            len(
                {
                    name
                    for name in backend.released
                    if name.startswith("child-")
                }
            ),
            5,
        )

    def test_query_validates_input_and_non_windows(self):
        self.assertIsNone(
            query_uia_control(QPoint(1, 1), root_hwnd=0)
        )
        if os.name != "nt":
            self.assertIsNone(
                query_uia_control(QPoint(1, 1), root_hwnd=10)
            )

    def test_backend_errors_degrade_to_none(self):
        class BrokenBackend(_FakeBackend):
            def children(self, element):
                raise OSError("provider died")

        backend = BrokenBackend(
            {10: _FakeElement("root")},
            {"root": _props(QRect(0, 0, 100, 100))},
            {},
        )
        result = query_uia_control(
            QPoint(1, 1),
            root_hwnd=10,
            backend_factory=lambda _timeout: backend,
        )
        self.assertIsNone(result)

    def test_target_dataclass_is_immutable_value(self):
        target = UiaControlTarget(
            rect=QRect(1, 2, 3, 4),
            name="按钮",
            control_type=50000,
            window_hwnd=10,
        )
        with self.assertRaises(FrozenInstanceError):
            target.name = "other"  # type: ignore[misc]


if __name__ == "__main__":
    unittest.main()

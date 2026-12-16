import unittest
from pathlib import Path
from unittest import mock

from anhutoolbox.core.packaging_filters import prune_release_payload


ROOT = Path(__file__).resolve().parents[1]
CAPTURE = ROOT / "capture" / "engine"
CAPTURE_TEXT = str(CAPTURE)


class PackagingFilterTests(unittest.TestCase):
    def test_removes_only_capture_engine_root_duplicates(self):
        binaries = [
            ("libwireshark.dll", str(CAPTURE / "libwireshark.dll"), "BINARY"),
            ("libffi-8.dll", str(CAPTURE / "libffi-8.dll"), "BINARY"),
            ("MSVCP140.dll", str(CAPTURE / "MSVCP140.dll"), "BINARY"),
            ("outside.dll", str(ROOT / "outside.dll"), "BINARY"),
        ]

        kept, _, counts = prune_release_payload(binaries, [], CAPTURE_TEXT)

        self.assertEqual(
            [entry[0] for entry in kept],
            ["libffi-8.dll", "MSVCP140.dll", "outside.dll"],
        )
        self.assertEqual(counts["capture_duplicates"], 1)

    def test_keeps_only_release_webengine_and_chinese_qt_resources(self):
        datas = [
            ("PySide6\\resources\\qtwebengine_resources.pak", "keep-resources", "DATA"),
            ("PySide6\\resources\\qtwebengine_devtools_resources.debug.pak", "drop-debug", "DATA"),
            ("PySide6\\resources\\v8_context_snapshot.debug.bin", "drop-debug", "DATA"),
            ("PySide6\\translations\\qtwebengine_locales\\zh-CN.pak", "keep-locale", "DATA"),
            ("PySide6\\translations\\qtwebengine_locales\\en-US.pak", "keep-locale", "DATA"),
            ("PySide6\\translations\\qtwebengine_locales\\zh-TW.pak", "drop-locale", "DATA"),
            ("PySide6\\translations\\qtwebengine_locales\\de.pak", "drop-locale", "DATA"),
            ("PySide6\\translations\\qtbase_zh_CN.qm", "keep-translation", "DATA"),
            ("PySide6\\translations\\qtbase_de.qm", "drop-translation", "DATA"),
            ("PySide6\\translations\\qtbase_zh_TW.qm", "drop-translation", "DATA"),
            ("anhutoolbox\\assets\\qtbase_zh_CN.qm", "keep-app-copy", "DATA"),
        ]

        with mock.patch(
            "anhutoolbox.core.packaging_filters._is_inside",
            return_value=False,
        ):
            _, kept, counts = prune_release_payload([], datas, CAPTURE_TEXT)

        self.assertEqual(
            [entry[0] for entry in kept],
            [
                "PySide6\\resources\\qtwebengine_resources.pak",
                "PySide6\\translations\\qtwebengine_locales\\zh-CN.pak",
                "PySide6\\translations\\qtwebengine_locales\\en-US.pak",
                "PySide6\\translations\\qtbase_zh_CN.qm",
                "anhutoolbox\\assets\\qtbase_zh_CN.qm",
            ],
        )
        self.assertEqual(counts["webengine_debug"], 2)
        self.assertEqual(counts["webengine_locales"], 2)
        self.assertEqual(counts["qt_translations"], 2)

    def test_spec_applies_the_release_pruning_before_collect(self):
        spec = (ROOT / "AnhuToolbox.spec").read_text(encoding="utf-8")

        self.assertIn("from anhutoolbox.core.packaging_filters import prune_release_payload", spec)
        self.assertIn("a.binaries = _kept_binaries", spec)
        self.assertIn("a.datas = _kept_datas", spec)
        self.assertLess(spec.index("prune_release_payload("), spec.index("pyz = PYZ"))


if __name__ == "__main__":
    unittest.main()

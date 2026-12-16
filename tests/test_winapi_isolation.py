# -*- coding: utf-8 -*-
"""Windows ctypes prototype isolation regressions."""

import ctypes
import sys
import unittest


@unittest.skipUnless(sys.platform == "win32", "Windows API behavior")
class WindowsApiIsolationTests(unittest.TestCase):
    def test_screenshot_win32_prototypes_do_not_break_desktop_pet(self):
        from anhutoolbox.desktop_pet import winapi
        from anhutoolbox.screenshot.monitors import _win32_monitor_rects
        from anhutoolbox.screenshot.window_snap import (
            WindowsWindowSnapProvider,
        )

        WindowsWindowSnapProvider()
        desktop_hwnd = ctypes.windll.user32.GetDesktopWindow()

        # Screenshot window snapping declares GetWindowRect with its own
        # ctypes RECT type.  It must not rewrite the shared windll cache used
        # by the desktop pet, which has an incompatible RECT class.
        self.assertIsNotNone(winapi._window_rect(desktop_hwnd))

        self.assertTrue(_win32_monitor_rects())
        monitor = ctypes.windll.user32.MonitorFromWindow(desktop_hwnd, 0x2)
        info = winapi.MONITORINFO()
        info.cbSize = ctypes.sizeof(info)
        self.assertTrue(
            ctypes.windll.user32.GetMonitorInfoW(
                monitor, ctypes.byref(info)
            )
        )


if __name__ == "__main__":
    unittest.main()

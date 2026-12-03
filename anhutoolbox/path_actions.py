# -*- coding: utf-8 -*-
"""文件路径在系统文件管理器中的共享操作。"""

import os

from PySide6.QtCore import QProcess, QUrl
from PySide6.QtGui import QDesktopServices


def reveal_path(path):
    """打开路径所在位置；Windows 下优先选中并高亮目标文件。"""
    normalized = os.path.normpath(os.path.abspath(str(path or "")))
    if not normalized:
        return False
    if os.path.isfile(normalized):
        if os.name == "nt":
            started, _process_id = QProcess.startDetached(
                "explorer.exe", ["/select,", normalized])
            if started:
                return True
        return QDesktopServices.openUrl(
            QUrl.fromLocalFile(os.path.dirname(normalized)))
    if os.path.isdir(normalized):
        return QDesktopServices.openUrl(
            QUrl.fromLocalFile(normalized))
    return False

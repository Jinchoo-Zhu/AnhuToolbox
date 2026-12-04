# -*- coding: utf-8 -*-
"""文件路径在系统文件管理器中的共享操作。"""

import os

from PySide6.QtCore import QProcess, QUrl
from PySide6.QtGui import QDesktopServices


def reveal_path(path):
    """打开路径所在位置；Windows 下优先选中并高亮目标。"""
    normalized = os.path.normpath(os.path.abspath(str(path or "")))
    if not normalized:
        return False
    is_file = os.path.isfile(normalized)
    is_directory = os.path.isdir(normalized)
    if (is_file or is_directory) and os.name == "nt":
        started, _process_id = QProcess.startDetached(
            "explorer.exe", ["/select,", normalized])
        if started:
            return True
    if is_file:
        return QDesktopServices.openUrl(
            QUrl.fromLocalFile(os.path.dirname(normalized)))
    if is_directory:
        return QDesktopServices.openUrl(
            QUrl.fromLocalFile(normalized))
    return False

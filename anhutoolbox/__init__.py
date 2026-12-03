"""AnhuToolbox package."""

# QtWebEngine 与 Qt Quick 共享 OpenGL 上下文；该属性必须在
# QApplication 创建前设置。此包总会在主窗口前导入。
from PySide6.QtCore import QCoreApplication, Qt

QCoreApplication.setAttribute(
    Qt.ApplicationAttribute.AA_ShareOpenGLContexts, True)

# SVG 图标插件必须在创建 QApplication 前加载；否则 QIcon 无法解码 SVG，
# 且 QApplication 创建后再导入 QtSvg 也不会补注册图标插件。
from PySide6 import QtSvg as _QtSvg  # noqa: F401

"""Result dialogs used by the screenshot workspace."""

from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import QUrl, Qt, Signal
from PySide6.QtGui import QDesktopServices, QImage, QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .image_io import copy_text
from .ocr import OcrResult


_DIALOG_STYLE = """
QDialog {
    background: #F4F7FA;
    color: #1F2937;
}
QLabel#resultTitle {
    color: #1F2937;
    font-size: 17px;
    font-weight: 600;
}
QLabel#resultHint {
    color: #5F6B7A;
    font-size: 12px;
}
QLabel#resultStatus {
    color: #0078D4;
    font-size: 12px;
}
QTextEdit {
    background: #FFFFFF;
    color: #1F2937;
    border: 1px solid #D8E0E8;
    border-radius: 6px;
    padding: 8px;
    selection-background-color: #B8D9F5;
}
QPushButton {
    min-height: 30px;
    padding: 0 14px;
    border: 1px solid #C6D0DA;
    border-radius: 5px;
    background: #FFFFFF;
    color: #1F2937;
}
QPushButton:hover {
    background: #F1F6FB;
    border-color: #9FB7CD;
}
QPushButton[primary="true"] {
    background: #0078D4;
    border-color: #0078D4;
    color: #FFFFFF;
}
QPushButton[primary="true"]:hover {
    background: #106EBE;
}
QTabWidget::pane {
    border: 1px solid #D8E0E8;
    border-radius: 6px;
    background: #FFFFFF;
}
QTabBar::tab {
    min-height: 30px;
    padding: 0 16px;
    color: #5F6B7A;
    background: transparent;
}
QTabBar::tab:selected {
    color: #0078D4;
    border-bottom: 2px solid #0078D4;
}
"""


def _primary(text: str) -> QPushButton:
    button = QPushButton(text)
    button.setProperty("primary", True)
    return button


class _ScaledImageLabel(QLabel):
    def __init__(self, image: QImage, parent=None) -> None:
        super().__init__(parent)
        self._image = QImage(image)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumSize(400, 320)
        self.setStyleSheet(
            "background:#E8EDF3;border:1px solid #D8E0E8;"
            "border-radius:6px;padding:8px;")
        self._refresh_pixmap()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._refresh_pixmap()

    def _refresh_pixmap(self) -> None:
        pixmap = QPixmap.fromImage(self._image)
        if pixmap.isNull():
            self.clear()
            return
        target = self.size()
        target.setWidth(max(1, target.width() - 16))
        target.setHeight(max(1, target.height() - 16))
        self.setPixmap(
            pixmap.scaled(
                target,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )


class OCRResultDialog(QDialog):
    """Show recognized text and conservative table output."""

    def __init__(
        self,
        result: OcrResult,
        parent=None,
        *,
        show_table: bool = True,
    ) -> None:
        super().__init__(parent)
        self._result = result
        self.setWindowTitle("OCR 文字识别")
        self.setModal(False)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.resize(760, 540)
        self.setStyleSheet(_DIALOG_STYLE)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)
        title = QLabel("识别结果")
        title.setObjectName("resultTitle")
        root.addWidget(title)
        language = result.language or "系统语言"
        hint = QLabel(f"识别语言：{language}  ·  {len(result.lines)} 行")
        hint.setObjectName("resultHint")
        root.addWidget(hint)

        self._tabs = QTabWidget()
        self._text = QTextEdit()
        self._text.setReadOnly(True)
        self._text.setPlainText(result.text)
        self._text.setPlaceholderText("未识别到文字")
        self._tabs.addTab(self._text, "文字")
        self._table = None
        self._table_tab = None
        if show_table and result.table_markdown:
            self._table = QTextEdit()
            self._table.setReadOnly(True)
            self._table.setPlainText(result.table_markdown)
            self._table_tab = QWidget()
            table_layout = QVBoxLayout(self._table_tab)
            table_layout.setContentsMargins(0, 0, 0, 0)
            table_layout.setSpacing(6)
            table_layout.addWidget(self._table, 1)
            table_hint = QLabel(
                "表格结果按文字坐标推断，可复制 Markdown 或 TSV。")
            table_hint.setObjectName("resultHint")
            table_layout.addWidget(table_hint)
            self._tabs.addTab(self._table_tab, "表格")
        else:
            self._text.setMarkdown(result.text)
            self._text.setPlainText(result.text)
        root.addWidget(self._tabs, 1)

        self._status = QLabel()
        self._status.setObjectName("resultStatus")
        root.addWidget(self._status)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        copy_primary = _primary("复制文字")
        copy_primary.clicked.connect(self.copy_all_text)
        actions.addWidget(copy_primary)
        if self._table is not None:
            copy_table = QPushButton("复制表格")
            copy_table.clicked.connect(self.copy_table)
            actions.addWidget(copy_table)
            save_tsv = QPushButton("导出 TSV")
            save_tsv.clicked.connect(self.save_table_tsv)
            actions.addWidget(save_tsv)
        actions.addStretch()
        close = QPushButton("关闭")
        close.clicked.connect(self.close)
        actions.addWidget(close)
        root.addLayout(actions)

    def copy_all_text(self) -> None:
        copy_text(self._result.text)
        self._status.setText("已复制识别文字")

    def copy_table(self) -> None:
        if not self._result.table_tsv:
            return
        copy_text(self._result.table_tsv)
        self._status.setText("已复制表格 TSV")

    def save_table_tsv(self) -> None:
        path, _selected = QFileDialog.getSaveFileName(
            self,
            "导出表格",
            str(Path.home() / "OCR表格.tsv"),
            "TSV 表格 (*.tsv);;文本文件 (*.txt)",
        )
        if not path:
            return
        destination = Path(path)
        if not destination.suffix:
            destination = destination.with_suffix(".tsv")
        try:
            destination.write_text(
                self._result.table_tsv, encoding="utf-8-sig")
        except OSError as exc:
            self._status.setText(f"导出失败：{exc}")
            return
        self._status.setText(f"已导出：{destination}")


class ImageResultDialog(QDialog):
    """Preview a long screenshot and expose the common follow-up actions."""

    copy_requested = Signal()
    save_requested = Signal()
    pin_requested = Signal()
    ocr_requested = Signal()

    def __init__(self, image: QImage, parent=None) -> None:
        super().__init__(parent)
        self._image = QImage(image)
        self.setWindowTitle("长截图结果")
        self.setModal(False)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.resize(820, 640)
        self.setStyleSheet(_DIALOG_STYLE)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)
        title = QLabel("长截图结果")
        title.setObjectName("resultTitle")
        root.addWidget(title)
        hint = QLabel(f"{image.width()} × {image.height()} 像素")
        hint.setObjectName("resultHint")
        root.addWidget(hint)

        preview = _ScaledImageLabel(image)
        self._preview = preview
        root.addWidget(preview, 1)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        copy = _primary("复制图片")
        copy.clicked.connect(self.copy_requested.emit)
        actions.addWidget(copy)
        save = QPushButton("保存…")
        save.clicked.connect(self.save_requested.emit)
        actions.addWidget(save)
        pin = QPushButton("贴到桌面")
        pin.clicked.connect(self.pin_requested.emit)
        actions.addWidget(pin)
        ocr = QPushButton("识别文字")
        ocr.clicked.connect(self.ocr_requested.emit)
        actions.addWidget(ocr)
        actions.addStretch()
        close = QPushButton("关闭")
        close.clicked.connect(self.close)
        actions.addWidget(close)
        root.addLayout(actions)

class RecordingResultDialog(QDialog):
    """Show the output path after a recording ends."""

    def __init__(
        self,
        path: str,
        duration_ms: int,
        parent=None,
        *,
        warnings: list[str] | tuple[str, ...] | None = None,
    ) -> None:
        super().__init__(parent)
        self._path = str(path)
        self.setWindowTitle("录屏完成")
        self.setModal(False)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setFixedWidth(560)
        self.setStyleSheet(_DIALOG_STYLE)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)
        title = QLabel("录屏已保存")
        title.setObjectName("resultTitle")
        root.addWidget(title)
        seconds = max(0, int(duration_ms)) / 1000.0
        hint = QLabel(f"时长 {seconds:.1f} 秒")
        hint.setObjectName("resultHint")
        root.addWidget(hint)
        clean_warnings = [str(item).strip() for item in (warnings or ())
                          if str(item).strip()]
        if clean_warnings:
            warning = QLabel("\n".join(clean_warnings))
            warning.setObjectName("recordingWarning")
            warning.setWordWrap(True)
            warning.setStyleSheet(
                "background:#FFF7E6;border:1px solid #F0C36D;"
                "border-radius:6px;color:#7A4B00;padding:9px;")
            root.addWidget(warning)
        path_label = QLabel(self._path)
        path_label.setWordWrap(True)
        path_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        path_label.setStyleSheet(
            "background:#FFFFFF;border:1px solid #D8E0E8;"
            "border-radius:6px;padding:10px;")
        root.addWidget(path_label)

        actions = QHBoxLayout()
        actions.addStretch()
        folder = QPushButton("打开文件夹")
        folder.clicked.connect(self.open_folder)
        actions.addWidget(folder)
        open_file = _primary("打开录屏")
        open_file.clicked.connect(self.open_file)
        actions.addWidget(open_file)
        close = QPushButton("关闭")
        close.clicked.connect(self.close)
        actions.addWidget(close)
        root.addLayout(actions)

    def open_folder(self) -> None:
        folder = os.path.dirname(self._path)
        QDesktopServices.openUrl(QUrl.fromLocalFile(folder))

    def open_file(self) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(self._path))

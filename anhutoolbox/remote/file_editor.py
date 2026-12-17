# -*- coding: utf-8 -*-
"""Remote UTF-8 text editor with debounced, serialized autosave."""

from datetime import datetime

from PySide6.QtCore import QRect, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFontDatabase, QPainter, QTextFormat
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)


class _LineNumberArea(QWidget):
    def __init__(self, editor):
        super().__init__(editor)
        self.setObjectName("remoteFileLineNumbers")
        self._editor = editor

    def sizeHint(self):
        return QSize(self._editor.line_number_area_width(), 0)

    def paintEvent(self, event):
        self._editor.paint_line_numbers(event)


class _RemoteCodeEditor(QPlainTextEdit):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("remoteFileEditorText")
        fixed_font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        fixed_font.setPointSize(10)
        self.setFont(fixed_font)
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.setTabStopDistance(
            self.fontMetrics().horizontalAdvance(" ") * 4)
        self._line_number_area = _LineNumberArea(self)
        self.blockCountChanged.connect(self._update_line_number_area_width)
        self.updateRequest.connect(self._update_line_number_area)
        self.cursorPositionChanged.connect(self._highlight_current_line)
        self._update_line_number_area_width()
        self._highlight_current_line()

    def line_number_area_width(self):
        digits = max(1, len(str(max(1, self.blockCount()))))
        return 14 + self.fontMetrics().horizontalAdvance("9") * digits

    def _update_line_number_area_width(self, _block_count=0):
        self.setViewportMargins(self.line_number_area_width(), 0, 0, 0)

    def _update_line_number_area(self, rect, dy):
        if dy:
            self._line_number_area.scroll(0, dy)
        else:
            self._line_number_area.update(
                0, rect.y(), self._line_number_area.width(), rect.height())
        if rect.contains(self.viewport().rect()):
            self._update_line_number_area_width()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        contents = self.contentsRect()
        self._line_number_area.setGeometry(QRect(
            contents.left(),
            contents.top(),
            self.line_number_area_width(),
            contents.height(),
        ))

    def paint_line_numbers(self, event):
        painter = QPainter(self._line_number_area)
        painter.fillRect(event.rect(), QColor("#F4F6F8"))
        block = self.firstVisibleBlock()
        block_number = block.blockNumber()
        top = self.blockBoundingGeometry(block).translated(
            self.contentOffset()).top()
        bottom = top + self.blockBoundingRect(block).height()
        current_block = self.textCursor().blockNumber()
        width = self._line_number_area.width() - 8
        while block.isValid() and top <= event.rect().bottom():
            if block.isVisible() and bottom >= event.rect().top():
                painter.setPen(QColor(
                    "#46515D" if block_number == current_block else "#9AA3AE"))
                painter.drawText(
                    0,
                    int(top),
                    width,
                    self.fontMetrics().height(),
                    Qt.AlignmentFlag.AlignRight,
                    str(block_number + 1),
                )
            block = block.next()
            top = bottom
            bottom = top + self.blockBoundingRect(block).height()
            block_number += 1

    def _highlight_current_line(self):
        selection = QTextEdit.ExtraSelection()
        selection.format.setBackground(QColor("#F4F8FC"))
        selection.format.setProperty(
            QTextFormat.Property.FullWidthSelection, True)
        selection.cursor = self.textCursor()
        selection.cursor.clearSelection()
        self.setExtraSelections([selection])


class RemoteFileEditorDialog(QDialog):
    """Edit one remote UTF-8 file and save changes after short idle periods."""

    _HEADER_DOUBLE_CLICK_HEIGHT = 58

    def __init__(
        self,
        path,
        name,
        *,
        read_request,
        write_request,
        parent=None,
        autosave_delay_ms=650,
    ):
        super().__init__(parent)
        self._path = str(path)
        self._name = str(name)
        self._read_request = read_request
        self._write_request = write_request
        self._document_ready = False
        self._loading_failed = False
        self._newline = "\n"
        self._change_serial = 0
        self._saved_serial = 0
        self._save_in_flight = False
        self._saving_serial = 0
        self._pending_close = False
        self._accepted_close = False
        self._applying_text = False

        self.setWindowTitle("编辑远程文件 - {}".format(self._name))
        self.setWindowFlag(
            Qt.WindowType.WindowMinimizeButtonHint, True)
        self.setWindowFlag(
            Qt.WindowType.WindowMaximizeButtonHint, True)
        self.setMinimumSize(700, 460)
        self.resize(1020, 700)
        self.setStyleSheet("""
            QDialog { background: #FFFFFF; }
            QLabel#remoteFileEditorTitle {
                color: #1F2933; font-size: 14px; font-weight: 600;
            }
            QLabel#remoteFileEditorPath {
                color: #75808C; font-size: 11px;
            }
            QLabel#remoteFileEditorStatus {
                color: #6E7884; font-size: 11px;
            }
            QLabel#remoteFileEditorStatus[state="dirty"] { color: #B26B00; }
            QLabel#remoteFileEditorStatus[state="saved"] { color: #287A45; }
            QLabel#remoteFileEditorStatus[state="error"] { color: #B42318; }
            QPlainTextEdit#remoteFileEditorText {
                color: #202A33;
                background: #FFFFFF;
                border: 1px solid #D8E0E8;
                border-radius: 6px;
                selection-background-color: #DCEBFA;
                selection-color: #17212B;
                padding: 8px 10px;
            }
            QWidget#remoteFileLineNumbers {
                border-top-left-radius: 6px;
                border-bottom-left-radius: 6px;
            }
        """)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(8)

        heading = QHBoxLayout()
        heading.setSpacing(8)
        self.title_label = QLabel(self._name)
        self.title_label.setObjectName("remoteFileEditorTitle")
        self.path_label = QLabel(self._path)
        self.path_label.setObjectName("remoteFileEditorPath")
        self.path_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        self.status_label = QLabel("正在读取远程文件…")
        self.status_label.setObjectName("remoteFileEditorStatus")
        heading.addWidget(self.title_label)
        heading.addWidget(self.status_label)
        heading.addStretch(1)
        root.addLayout(heading)
        root.addWidget(self.path_label)

        self.editor = _RemoteCodeEditor(self)
        self.editor.setEnabled(False)
        self.editor.textChanged.connect(self._on_text_changed)
        root.addWidget(self.editor, 1)

        footer = QHBoxLayout()
        footer.setContentsMargins(1, 0, 1, 0)
        hint = QLabel("修改后自动保存；关闭窗口也会等待最后一次保存完成。")
        hint.setObjectName("remoteFileEditorPath")
        footer.addWidget(hint)
        footer.addStretch(1)
        root.addLayout(footer)

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(max(150, int(autosave_delay_ms)))
        self._save_timer.timeout.connect(self._flush_save)
        QTimer.singleShot(0, self._load_file)

    def _toggle_maximized(self):
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()

    def mouseDoubleClickEvent(self, event):
        if (
            event.button() == Qt.MouseButton.LeftButton
            and event.position().y()
            <= self._HEADER_DOUBLE_CLICK_HEIGHT
        ):
            self._toggle_maximized()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def _set_status(self, text, state="normal"):
        self.status_label.setText(str(text))
        self.status_label.setProperty("state", state)
        self.status_label.style().unpolish(self.status_label)
        self.status_label.style().polish(self.status_label)

    def _load_file(self):
        if self._accepted_close:
            return
        try:
            self._read_request(
                self._path,
                self._on_file_loaded,
                self._on_load_failed,
            )
        except Exception as exc:
            self._on_load_failed(str(exc))

    def _on_file_loaded(self, text):
        if self._accepted_close:
            return
        text = str(text)
        self._newline = "\r\n" if "\r\n" in text else "\n"
        normalized = text.replace("\r\n", "\n").replace("\r", "\n")
        self._applying_text = True
        try:
            self.editor.setPlainText(normalized)
            self.editor.document().setModified(False)
        finally:
            self._applying_text = False
        self._document_ready = True
        self._loading_failed = False
        self._change_serial = 0
        self._saved_serial = 0
        self.editor.setEnabled(True)
        self.editor.setFocus()
        self._set_status("已打开", "saved")

    def _on_load_failed(self, message):
        if self._accepted_close:
            return
        self._loading_failed = True
        self.editor.setEnabled(False)
        self._set_status("打开失败", "error")
        QMessageBox.warning(
            self,
            "无法打开远程文件",
            str(message),
        )

    def _on_text_changed(self):
        if not self._document_ready or self._applying_text:
            return
        self._change_serial += 1
        self.editor.document().setModified(True)
        self._set_status("有未保存的修改", "dirty")
        self._save_timer.start()

    def _remote_text(self):
        text = self.editor.toPlainText()
        if self._newline != "\n":
            return text.replace("\n", self._newline)
        return text

    def _flush_save(self):
        if (
            not self._document_ready
            or self._save_in_flight
            or self._saved_serial >= self._change_serial
        ):
            return
        serial = self._change_serial
        text = self._remote_text()
        self._save_in_flight = True
        self._saving_serial = serial
        self._set_status("正在保存…", "dirty")
        try:
            self._write_request(
                self._path,
                text,
                lambda _result, serial=serial:
                self._on_save_finished(serial),
                lambda message, serial=serial:
                self._on_save_failed(serial, message),
            )
        except Exception as exc:
            self._on_save_failed(serial, str(exc))

    def _on_save_finished(self, serial):
        if self._accepted_close:
            return
        self._save_in_flight = False
        self._saved_serial = max(self._saved_serial, int(serial))
        if self._saved_serial < self._change_serial:
            self._save_timer.start(0)
            return
        self.editor.document().setModified(False)
        self._set_status(
            "已保存 {}".format(datetime.now().strftime("%H:%M:%S")),
            "saved",
        )
        if self._pending_close:
            self._accepted_close = True
            QTimer.singleShot(0, self.accept)

    def _on_save_failed(self, serial, message):
        if self._accepted_close:
            return
        if self._saving_serial == serial:
            self._save_in_flight = False
        self._set_status("保存失败", "error")
        if self._pending_close:
            # 关闭时保存失败（例如 SFTP 已断开）：不能把用户困在模态框里，
            # 询问是否放弃修改后关闭。
            self._pending_close = False
            answer = QMessageBox.question(
                self,
                "远程文件保存失败",
                "{}\n\n无法保存到远程文件。是否放弃未保存的修改并关闭？"
                .format(message),
                QMessageBox.StandardButton.Discard
                | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if answer == QMessageBox.StandardButton.Discard:
                self._accepted_close = True
                QTimer.singleShot(0, self.accept)
            return
        QMessageBox.critical(
            self,
            "远程文件保存失败",
            "{}\n\n修改仍保留在编辑器中，请修复连接后继续编辑。".format(
                message),
        )

    def closeEvent(self, event):
        if self._accepted_close:
            event.accept()
            return
        if (
            self._document_ready
            and not self._loading_failed
            and self._saved_serial < self._change_serial
        ):
            self._pending_close = True
            self._save_timer.stop()
            self._flush_save()
            if self._accepted_close:
                event.accept()
                return
            event.ignore()
            return
        self._accepted_close = True
        event.accept()

# -*- coding: utf-8 -*-
"""独立实时日志查看工具。"""

import codecs
import os
import threading
from dataclasses import dataclass

from PySide6.QtCore import QEvent, QSize, QThread, QTimer, Qt, Signal
from PySide6.QtGui import (
    QColor, QIcon, QKeySequence, QShortcut, QTextCharFormat, QTextCursor,
)
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QFrame, QGridLayout,
    QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton,
    QSizePolicy, QTextEdit, QToolButton, QVBoxLayout, QWidget,
)

from ..core.path_actions import reveal_path
from ..ui.styles import CHECKBOX_STYLE, _find_assets_dir
from ..ui.ui_tokens import (
    COLOR_BORDER, COLOR_BORDER_STRONG, COLOR_DANGER, COLOR_DIVIDER,
    COLOR_PRIMARY, COLOR_PRIMARY_BORDER, COLOR_PRIMARY_HOVER,
    COLOR_PRIMARY_SOFT, COLOR_SURFACE, COLOR_SURFACE_HOVER,
    COLOR_SURFACE_HEADER, COLOR_SURFACE_SUBTLE, COLOR_TEXT, COLOR_TEXT_MUTED,
    COLOR_TEXT_SECONDARY, FONT_UI, RADIUS_SMALL, SPACE_MD, SPACE_SM,
    TOOL_PAGE_STYLE,
)
from .pages import _tool_page


LIVE_FILE_TAIL_BYTES = 512 * 1024
LIVE_FILE_READ_BYTES = 256 * 1024
LIVE_FILE_INITIAL_LINES = 2000
LIVE_FILE_MAX_BLOCKS = 100_000
LIVE_FILE_POLL_MS = 300
LIVE_FILE_FIND_MAX_MATCHES = 2_000
LIVE_FILE_FIND_DELAY_MS = 140

_LAYOUT_COUNTS = {"single": 1, "dual": 2, "quad": 4}


class LiveFileError(RuntimeError):
    """实时日志无法读取。"""


@dataclass(frozen=True)
class LiveFileReadResult:
    content: str
    reset: bool
    status: str
    message: str
    size: int
    encoding: str
    pending_bytes: int = 0

    def info(self):
        return {
            "status": self.status,
            "message": self.message,
            "size": self.size,
            "encoding": self.encoding,
            "pending_bytes": self.pending_bytes,
        }


class LiveFileReader:
    """增量读取一个持续增长的文本文件。"""

    def __init__(
        self,
        path,
        initial_bytes=LIVE_FILE_TAIL_BYTES,
        max_read_bytes=LIVE_FILE_READ_BYTES,
        initial_lines=LIVE_FILE_INITIAL_LINES,
    ):
        self.path = os.path.abspath(os.fspath(path))
        self.initial_bytes = max(1024, int(initial_bytes))
        self.max_read_bytes = max(1024, int(max_read_bytes))
        self.initial_lines = max(1, int(initial_lines))
        self._handle = None
        self._decoder = None
        self._encoding = ""
        self._position = 0
        self._size = 0
        self._identity = None
        self._loading = False
        self.initial_content = ""
        self.initial_message = ""
        self.initial_truncated = False
        self._load_initial()

    @staticmethod
    def _detect_encoding(sample):
        if sample.startswith(codecs.BOM_UTF8):
            return "utf-8-sig"
        if sample.startswith(codecs.BOM_UTF32_LE) or sample.startswith(
                codecs.BOM_UTF32_BE):
            return "utf-32"
        if sample.startswith(codecs.BOM_UTF16_LE) or sample.startswith(
                codecs.BOM_UTF16_BE):
            return "utf-16"
        if b"\x00" in sample:
            return ""
        try:
            sample.decode("utf-8")
        except UnicodeDecodeError:
            return "gb18030"
        return "utf-8"

    def _open_handle(self):
        handle = None
        try:
            handle = open(self.path, "rb")
            stat = os.fstat(handle.fileno())
            sample = handle.read(min(64 * 1024, stat.st_size))
            encoding = self._detect_encoding(sample)
            if not encoding:
                raise LiveFileError("文件包含二进制数据，无法作为文本实时查看。")
            start = max(0, stat.st_size - self.initial_bytes)
            handle.seek(start)
            raw = handle.read()
            if b"\x00" in raw and not encoding.startswith(("utf-16", "utf-32")):
                raise LiveFileError("文件包含二进制数据，无法作为文本实时查看。")
            decoder = codecs.getincrementaldecoder(encoding)(errors="replace")
            text = decoder.decode(raw)
            lines = text.splitlines(keepends=True)
            trimmed_lines = len(lines) > self.initial_lines
            if trimmed_lines:
                text = "".join(lines[-self.initial_lines:])

            self._handle = handle
            self._decoder = decoder
            self._encoding = encoding
            self._position = handle.tell()
            self._size = stat.st_size
            inode = getattr(stat, "st_ino", 0)
            self._identity = (
                (getattr(stat, "st_dev", 0), inode)
                if inode else None
            )
            self.initial_truncated = start > 0 or trimmed_lines
            if self.initial_truncated:
                self.initial_message = "已加载文件末尾，之后的新内容会自动追加。"
            else:
                self.initial_message = "实时跟随中。"
            return text
        except LiveFileError:
            if handle is not None:
                handle.close()
            raise
        except OSError as exc:
            if handle is not None:
                handle.close()
            raise LiveFileError("无法打开文件：{}".format(exc)) from exc

    def _load_initial(self):
        self._loading = True
        try:
            self.initial_content = self._open_handle()
        finally:
            self._loading = False
        return self.initial_content

    def _reload(self, message):
        self.close()
        content = self._load_initial()
        return LiveFileReadResult(
            content=content,
            reset=True,
            status="reloaded",
            message=message or self.initial_message,
            size=self._size,
            encoding=self._encoding,
        )

    def poll(self):
        if self._handle is None:
            if not os.path.exists(self.path):
                return self._missing_result("文件暂不可用，正在等待它重新出现。")
            return self._reload("文件已重新出现，已从末尾重新加载。")

        try:
            stat = os.stat(self.path)
        except OSError:
            self.close()
            return self._missing_result("文件暂不可用，正在等待它重新出现。")

        inode = getattr(stat, "st_ino", 0)
        identity = (
            (getattr(stat, "st_dev", 0), inode)
            if inode else None
        )
        if ((self._identity is not None and identity is not None
             and identity != self._identity)
                or stat.st_size < self._position):
            return self._reload("文件已截断或轮转，已从新文件末尾重新加载。")

        if stat.st_size <= self._position:
            self._size = stat.st_size
            return LiveFileReadResult(
                content="",
                reset=False,
                status="following",
                message="实时跟随中。",
                size=self._size,
                encoding=self._encoding,
            )

        try:
            raw = self._handle.read(min(
                self.max_read_bytes, stat.st_size - self._position))
            if not raw:
                self._size = stat.st_size
                return LiveFileReadResult(
                    content="",
                    reset=False,
                    status="following",
                    message="实时跟随中。",
                    size=self._size,
                    encoding=self._encoding,
                )
            content = self._decoder.decode(raw)
            self._position = self._handle.tell()
            self._size = os.fstat(self._handle.fileno()).st_size
        except (OSError, UnicodeError) as exc:
            self.close()
            return LiveFileReadResult(
                content="",
                reset=False,
                status="error",
                message="读取文件失败：{}".format(exc),
                size=0,
                encoding=self._encoding,
            )

        pending = max(0, self._size - self._position)
        if pending:
            status = "catching_up"
            message = "正在追赶最新内容。"
        else:
            status = "following"
            message = "实时跟随中。"
        return LiveFileReadResult(
            content=content,
            reset=False,
            status=status,
            message=message,
            size=self._size,
            encoding=self._encoding,
            pending_bytes=pending,
        )

    @staticmethod
    def _missing_result(message):
        return LiveFileReadResult(
            content="",
            reset=False,
            status="missing",
            message=message,
            size=0,
            encoding="",
        )

    @property
    def encoding(self):
        return self._encoding

    @property
    def size(self):
        return self._size

    def close(self):
        handle = self._handle
        self._handle = None
        self._decoder = None
        self._position = 0
        if handle is not None:
            try:
                handle.close()
            except OSError:
                pass


class LiveFilePollWorker(QThread):
    """在后台线程中轮询文件，避免网络盘或大文件阻塞 UI。"""

    result_ready = Signal(str, bool, object)
    error_occurred = Signal(str)

    def __init__(self, reader, interval_ms=LIVE_FILE_POLL_MS, parent=None):
        super().__init__(parent)
        self._reader = reader
        self._interval = max(50, int(interval_ms)) / 1000.0
        self._stop_event = threading.Event()
        self._paused = threading.Event()

    def set_paused(self, paused):
        if paused:
            self._paused.set()
        else:
            self._paused.clear()

    def request_stop(self):
        self._stop_event.set()
        self._paused.clear()
        if self.isRunning():
            self.wait(2500)

    def run(self):
        last_fingerprint = None
        last_error = ""
        while not self._stop_event.is_set():
            if self._paused.is_set():
                self._stop_event.wait(0.1)
                continue
            try:
                result = self._reader.poll()
                fingerprint = (
                    result.status, result.message, result.size,
                    result.pending_bytes,
                )
                if result.content or result.reset or fingerprint != last_fingerprint:
                    self.result_ready.emit(
                        result.content, result.reset, result.info())
                    last_fingerprint = fingerprint
                last_error = ""
            except Exception as exc:
                message = str(exc) or exc.__class__.__name__
                if message != last_error:
                    self.error_occurred.emit(message)
                    last_error = message
            self._stop_event.wait(self._interval)


class LiveFileEditor(QPlainTextEdit):
    focused = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._bottom_overscan = 0

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self.focused.emit()

    def prepare_bottom_view(self):
        """让最后一行贴近可见区域底部，避免滚到底后留下空白带。"""
        self.ensurePolished()
        overscan = max(8, self.fontMetrics().lineSpacing() - 2)
        if self._bottom_overscan == overscan:
            return
        margins = self.viewportMargins()
        self._bottom_overscan = overscan
        self.setViewportMargins(
            margins.left(), margins.top(), margins.right(), -overscan)


class LiveFileFindPopup(QDialog):
    """独立显示、始终针对当前活动日志窗口的查找弹窗。"""

    query_changed = Signal(str)
    next_requested = Signal()
    previous_requested = Signal()
    dismissed = Signal()

    def __init__(self, parent=None):
        super().__init__(
            parent,
            Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint,
        )
        self.setObjectName("liveFileFindPopup")
        self.setWindowTitle("查找内容")
        self.setModal(False)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setFixedWidth(470)

        self._drag_offset = None
        shell = QVBoxLayout(self)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)

        self.title_bar = QWidget()
        self.title_bar.setObjectName("liveFileFindTitleBar")
        self.title_bar.setFixedHeight(34)
        title_bar_layout = QHBoxLayout(self.title_bar)
        title_bar_layout.setContentsMargins(12, 0, 4, 0)
        title_bar_layout.setSpacing(SPACE_SM)
        self.title_label = QLabel("查找内容")
        self.title_label.setObjectName("liveFileFindWindowTitle")
        self.title_label.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        title_bar_layout.addWidget(self.title_label)
        title_bar_layout.addStretch(1)
        self.close_button = QToolButton()
        self.close_button.setObjectName("liveFileFindClose")
        self.close_button.setToolTip("关闭")
        self.close_button.setAccessibleName("关闭查找")
        self.close_button.setAutoRaise(True)
        self.close_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_button.setFixedSize(30, 24)
        self.close_button.setIconSize(QSize(16, 16))
        self.close_button.setIcon(QIcon(
            os.path.join(_find_assets_dir(), "live_find_close.svg")))
        self.close_button.clicked.connect(self.hide)
        title_bar_layout.addWidget(self.close_button)
        self.title_bar.installEventFilter(self)
        shell.addWidget(self.title_bar)

        body = QWidget()
        body.setObjectName("liveFileFindBody")
        root = QVBoxLayout(body)
        root.setContentsMargins(18, 16, 18, 14)
        root.setSpacing(10)
        shell.addWidget(body)

        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(SPACE_SM)
        title = QLabel("在当前窗口查找内容")
        title.setObjectName("liveFileFindTitle")
        title_row.addWidget(title)
        self.scope_label = QLabel("当前窗口")
        self.scope_label.setObjectName("liveFileFindScope")
        title_row.addWidget(self.scope_label)
        title_row.addStretch(1)
        root.addLayout(title_row)

        search_row = QHBoxLayout()
        search_row.setContentsMargins(0, 0, 0, 0)
        search_row.setSpacing(SPACE_SM)
        self.query_edit = QLineEdit()
        self.query_edit.setObjectName("liveFileFindInput")
        self.query_edit.setPlaceholderText("输入要查找的内容")
        self.query_edit.setClearButtonEnabled(True)
        self.query_edit.textChanged.connect(self.query_changed.emit)
        search_row.addWidget(self.query_edit, 1)
        self.status_label = QLabel("")
        self.status_label.setObjectName("liveFileFindStatus")
        self.status_label.setMinimumWidth(38)
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status_label.hide()
        search_row.addWidget(self.status_label)
        self.previous_button = QPushButton("上一个")
        self.previous_button.setObjectName("liveFileFindPrevious")
        self.previous_button.setToolTip("上一个匹配 (Shift+Enter)")
        self.previous_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.previous_button.clicked.connect(self.previous_requested.emit)
        search_row.addWidget(self.previous_button)
        self.next_button = QPushButton("下一个")
        self.next_button.setObjectName("liveFileFindNext")
        self.next_button.setToolTip("下一个匹配 (Enter)")
        self.next_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.next_button.clicked.connect(self.next_requested.emit)
        search_row.addWidget(self.next_button)
        root.addLayout(search_row)

        footer_row = QHBoxLayout()
        footer_row.setContentsMargins(0, 0, 0, 0)
        footer_row.setSpacing(SPACE_SM)
        self.loop_checkbox = QCheckBox("循环查找")
        self.loop_checkbox.setObjectName("liveFileFindLoop")
        self.loop_checkbox.setChecked(True)
        self.loop_checkbox.setToolTip(
            "勾选后，到末尾或开头会从另一端继续查找。")
        self.loop_checkbox.setCursor(Qt.CursorShape.PointingHandCursor)
        self.loop_checkbox.toggled.connect(self.clear_boundary_message)
        footer_row.addWidget(self.loop_checkbox)
        footer_row.addStretch(1)
        self.boundary_label = QLabel("")
        self.boundary_label.setObjectName("liveFileFindBoundary")
        self.boundary_label.hide()
        footer_row.addWidget(self.boundary_label)
        root.addLayout(footer_row)
        self._boundary_timer = QTimer(self)
        self._boundary_timer.setSingleShot(True)
        self._boundary_timer.timeout.connect(self.clear_boundary_message)
        self.query_edit.installEventFilter(self)
        self.setStyleSheet(_LIVE_FILE_STYLE + CHECKBOX_STYLE)

    def eventFilter(self, watched, event):
        if watched is self.title_bar:
            if (event.type() == QEvent.Type.MouseButtonPress
                    and event.button() == Qt.MouseButton.LeftButton):
                self._drag_offset = (
                    event.globalPosition().toPoint() - self.pos())
                self.raise_()
                return True
            if (event.type() == QEvent.Type.MouseMove
                    and self._drag_offset is not None
                    and event.buttons() & Qt.MouseButton.LeftButton):
                self.move(event.globalPosition().toPoint() - self._drag_offset)
                return True
            if event.type() == QEvent.Type.MouseButtonRelease:
                self._drag_offset = None
                return True
        if (watched is getattr(self, "query_edit", None)
                and event.type() == QEvent.Type.KeyPress):
            key = event.key()
            if key == Qt.Key.Key_Escape:
                self.hide()
                return True
            if (key == Qt.Key.Key_F
                    and event.modifiers() & Qt.KeyboardModifier.ControlModifier):
                self.query_edit.setFocus()
                self.query_edit.selectAll()
                return True
            if key == Qt.Key.Key_F3:
                if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                    self.previous_requested.emit()
                else:
                    self.next_requested.emit()
                return True
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                    self.previous_requested.emit()
                else:
                    self.next_requested.emit()
                return True
        return super().eventFilter(watched, event)

    def show_for(self, scope, selected_text=""):
        self.clear_boundary_message()
        self.scope_label.setText(scope)
        selected_text = str(selected_text or "").replace("\u2029", " ").strip()
        if selected_text:
            self.query_edit.setText(selected_text[:200])
        self.show()
        self.raise_()
        self.activateWindow()
        self.query_edit.setFocus()
        self.query_edit.selectAll()

    def set_available(self, available):
        self.query_edit.setEnabled(bool(available))
        self.previous_button.setEnabled(bool(available))
        self.next_button.setEnabled(bool(available))
        if not available:
            self.set_status("")
            self.clear_boundary_message()

    def set_status(self, text):
        text = str(text or "")
        self.status_label.setText(text)
        self.status_label.setVisible(bool(text))

    def show_boundary_message(self, text):
        text = str(text or "")
        self.boundary_label.setText(text)
        self.boundary_label.setVisible(bool(text))
        if text:
            self._boundary_timer.start(1400)
        else:
            self._boundary_timer.stop()

    def clear_boundary_message(self, *_args):
        self._boundary_timer.stop()
        self.boundary_label.clear()
        self.boundary_label.hide()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.hide()
            return
        super().keyPressEvent(event)

    def hideEvent(self, event):
        self.clear_boundary_message()
        self._drag_offset = None
        super().hideEvent(event)
        self.dismissed.emit()


class LiveFilePane(QFrame):
    activated = Signal(int)
    content_updated = Signal(int)
    state_changed = Signal(int)

    def __init__(self, index, parent=None):
        super().__init__(parent)
        self.index = int(index)
        self._reader = None
        self._worker = None
        self._path = ""
        self._paused = False
        self._pending_line_break = ""
        self._bottom_following = False
        self._syncing_scroll = False
        self.setObjectName("liveFilePane")
        self.setProperty("active", False)

        root = QVBoxLayout(self)
        root.setContentsMargins(2, 2, 2, 2)
        root.setSpacing(0)

        self.header = QWidget()
        self.header.setObjectName("liveFileActiveHeader")
        self.header.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        header = QHBoxLayout(self.header)
        header.setContentsMargins(0, 3, 5, 3)
        header.setSpacing(SPACE_SM)
        window_label = QLabel("窗口 {}".format(self.index + 1))
        window_label.setObjectName("liveFileWindow")
        header.addWidget(window_label)

        file_box = QVBoxLayout()
        file_box.setContentsMargins(0, 0, 0, 0)
        file_box.setSpacing(1)
        self._name_label = QLabel("未选择文件")
        self._name_label.setObjectName("liveFileName")
        self._name_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._path_label = QLabel("每个窗口可独立跟随不同文件")
        self._path_label.setObjectName("liveFilePath")
        self._path_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        file_box.addWidget(self._name_label)
        file_box.addWidget(self._path_label)
        header.addLayout(file_box, 1)

        self._status = QLabel("")
        self._status.setProperty("toolBadge", True)
        self._status.setProperty("tone", "default")
        self._status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._status.hide()
        header.addWidget(self._status)

        self._editor = LiveFileEditor()
        self._editor.setReadOnly(True)
        self._editor.setProperty("toolReadonly", True)
        self._editor.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self._editor.setStyleSheet(
            'QPlainTextEdit { font-family: "Consolas"; '
            'font-size: 12px; padding: 0px; } '
            f'QPlainTextEdit:focus {{ border-color: {COLOR_DIVIDER}; }}')
        self._editor.setMinimumHeight(80)
        self._editor.document().setMaximumBlockCount(LIVE_FILE_MAX_BLOCKS)
        self._editor.prepare_bottom_view()
        self._editor.focused.connect(
            lambda: self.activated.emit(self.index))
        scrollbar = self._editor.verticalScrollBar()
        scrollbar.valueChanged.connect(self._on_scroll_value_changed)
        scrollbar.rangeChanged.connect(self._on_scroll_range_changed)
        root.addWidget(self._editor, 1)
        for widget in [self, *self.findChildren(QWidget)]:
            widget.installEventFilter(self)

    @property
    def path(self):
        return self._path

    @property
    def reader(self):
        return self._reader

    @property
    def has_file(self):
        return self._reader is not None

    @property
    def paused(self):
        return bool(self._paused)

    @property
    def can_pause(self):
        return self._worker is not None

    def text(self):
        return self._editor.toPlainText()

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.MouseButtonPress:
            self.activated.emit(self.index)
        return super().eventFilter(watched, event)

    def _sync_scroll_to_bottom(self):
        if not self.has_file or not self._bottom_following:
            return
        self._editor.prepare_bottom_view()
        scrollbar = self._editor.verticalScrollBar()
        self._syncing_scroll = True
        try:
            scrollbar.setValue(scrollbar.maximum())
        finally:
            self._syncing_scroll = False

    def _scroll_to_bottom(self):
        if not self.has_file:
            return
        self._bottom_following = True
        self._sync_scroll_to_bottom()
        QTimer.singleShot(0, self._sync_scroll_to_bottom)

    def _on_scroll_value_changed(self, value):
        if self._syncing_scroll or not self.has_file:
            return
        scrollbar = self._editor.verticalScrollBar()
        self._bottom_following = int(value) >= scrollbar.maximum() - 1

    def _on_scroll_range_changed(self, _minimum, _maximum):
        if self.has_file and self._bottom_following:
            QTimer.singleShot(0, self._sync_scroll_to_bottom)

    def set_file(self, path, start_worker=True):
        self.stop_following()
        self._path = os.path.abspath(os.fspath(path))
        self._name_label.setText(os.path.basename(self._path) or self._path)
        self._path_label.setText(self._path)
        self._path_label.setToolTip(self._path)
        self._editor.clear()
        self._pending_line_break = ""
        try:
            reader = LiveFileReader(self._path)
        except LiveFileError as exc:
            self._reader = None
            self._set_status("error", "读取失败", str(exc))
            self.state_changed.emit(self.index)
            return ""

        self._reader = reader
        self._bottom_following = True
        self._replace_content(reader.initial_content)
        self._scroll_to_bottom()
        self._set_status(
            "success", "跟随中",
            "{} 编码：{}".format(reader.initial_message, reader.encoding.upper()))
        self._paused = False
        if start_worker:
            worker = LiveFilePollWorker(reader, parent=self)
            worker.result_ready.connect(
                lambda content, reset, info, source=worker:
                self._on_result(source, content, reset, info))
            worker.error_occurred.connect(
                lambda message, source=worker:
                self._on_worker_error(source, message))
            self._worker = worker
            worker.start()
        self.state_changed.emit(self.index)
        self.activated.emit(self.index)
        return reader.initial_content

    def load_file_dialog(self):
        start_dir = os.path.dirname(self._path) if self._path else ""
        path, _selected_filter = QFileDialog.getOpenFileName(
            self,
            "选择要实时查看的文件",
            start_dir,
            "日志和文本 (*.log *.txt *.out *.err *.json *.csv *.xml *.yaml *.yml);;所有文件 (*.*)",
        )
        if path:
            self.set_file(path)

    def _on_result(self, source, content, reset, info):
        if source is not self._worker:
            return
        if reset:
            self._replace_content(content)
            self._scroll_to_bottom()
        elif content:
            scrollbar = self._editor.verticalScrollBar()
            at_bottom = (
                self._bottom_following or
                scrollbar.value() >= scrollbar.maximum() - 3
            )
            cursor = self._editor.textCursor()
            cursor.movePosition(QTextCursor.MoveOperation.End)
            display_content, pending = self._split_final_line_break(content)
            cursor.insertText(self._pending_line_break + display_content)
            self._pending_line_break = pending
            if at_bottom:
                self._bottom_following = True
                self._scroll_to_bottom()
        status = info.get("status", "following")
        labels = {
            "following": ("success", "跟随中"),
            "catching_up": ("primary", "追赶中"),
            "reloaded": ("primary", "已重载"),
            "missing": ("error", "等待文件"),
            "error": ("error", "读取失败"),
        }
        tone, text = labels.get(status, ("default", status))
        self._set_status(tone, text, info.get("message", ""))
        self.state_changed.emit(self.index)
        if content or reset:
            self.content_updated.emit(self.index)

    @staticmethod
    def _split_final_line_break(content):
        if content.endswith("\r\n"):
            return content[:-2], "\r\n"
        if content.endswith(("\r", "\n")):
            return content[:-1], content[-1]
        return content, ""

    def _replace_content(self, content):
        display_content, pending = self._split_final_line_break(content)
        self._pending_line_break = pending
        self._editor.setPlainText(display_content)

    def _on_worker_error(self, source, message):
        if source is not self._worker:
            return
        self._set_status("error", "读取失败", message)
        self.state_changed.emit(self.index)

    def toggle_pause(self):
        if self._worker is None:
            return
        self._paused = not self._paused
        self._worker.set_paused(self._paused)
        if self._paused:
            self._set_status("default", "已暂停", "文件仍保持打开，继续后追赶到最新位置。")
        else:
            self._set_status("success", "跟随中", "实时跟随中。")
        self.state_changed.emit(self.index)

    def clear_display(self):
        self._editor.clear()
        self._pending_line_break = ""
        self._bottom_following = bool(self._path)

    def remove_file(self):
        self.stop_following()
        self._path = ""
        self._name_label.setText("未选择文件")
        self._path_label.setText("每个窗口可独立跟随不同文件")
        self._path_label.setToolTip("")
        self._editor.clear()
        self._pending_line_break = ""
        self._set_status("default", "", "")
        self.state_changed.emit(self.index)
        self.content_updated.emit(self.index)

    def reveal_file(self):
        if self._path and os.path.exists(self._path):
            reveal_path(self._path)
        else:
            self._set_status("error", "文件不存在", "文件已被移动或删除。")

    def _set_status(self, tone, text, tooltip):
        self._status.setText(text)
        self._status.setVisible(bool(text))
        self._status.setToolTip(tooltip)
        self._status.setProperty("tone", tone)
        self._status.style().unpolish(self._status)
        self._status.style().polish(self._status)
        self._status.update()

    def stop_following(self):
        worker = self._worker
        self._worker = None
        if worker is not None:
            worker.request_stop()
            worker.deleteLater()
        reader = self._reader
        self._reader = None
        if reader is not None:
            reader.close()
        self._paused = False
        self._bottom_following = False

    def cleanup(self):
        self.stop_following()


class LiveFileTool(QWidget):
    """单/双/四窗口的独立实时日志工具。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        body = _tool_page(
            self,
            "实时日志",
            "独立跟随日志和文本更新；每个窗口可打开不同文件",
        )
        self.setStyleSheet(TOOL_PAGE_STYLE + _LIVE_FILE_STYLE)

        toolbar = QFrame()
        toolbar.setObjectName("liveFileToolbar")
        toolbar_lo = QVBoxLayout(toolbar)
        toolbar_lo.setContentsMargins(SPACE_MD, SPACE_SM, SPACE_MD, SPACE_SM)
        toolbar_lo.setSpacing(4)
        controls = QHBoxLayout()
        controls.setContentsMargins(0, 0, 0, 0)
        controls.setSpacing(SPACE_SM)
        toolbar_lo.addLayout(controls)
        layout_label = QLabel("窗口布局")
        layout_label.setObjectName("liveFileToolbarLabel")
        controls.addWidget(layout_label)
        self.layout_combo = QComboBox()
        self.layout_combo.addItem("单窗口", "single")
        self.layout_combo.addItem("双窗口", "dual")
        self.layout_combo.addItem("四窗口", "quad")
        self.layout_combo.setMinimumWidth(120)
        self.layout_combo.currentIndexChanged.connect(
            self._on_layout_changed)
        controls.addWidget(self.layout_combo)
        controls.addSpacing(SPACE_SM)
        hint = QLabel("自动跟随文件末尾；滚动查看历史时不会被强制拉回")
        hint.setObjectName("liveFileToolbarHint")
        hint.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        controls.addWidget(hint)
        controls.addStretch(1)
        self.active_label = QLabel("当前：窗口 1")
        self.active_label.setObjectName("liveFileActive")
        controls.addWidget(self.active_label)

        self.find_button = QPushButton("查找")
        self.find_button.setObjectName("liveFileFindButton")
        self.find_button.setToolTip("在当前窗口查找内容 (Ctrl+F)")
        self.find_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.find_button.clicked.connect(self.open_find)
        controls.addWidget(self.find_button)

        self.pause_button = QPushButton("暂停页面刷新")
        self.pause_button.setObjectName("liveFilePauseButton")
        self.pause_button.setToolTip("暂停或恢复当前窗口的页面刷新")
        self.pause_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.pause_button.clicked.connect(self._toggle_active_pause)
        controls.addWidget(self.pause_button)

        self.clear_button = QPushButton("清空页面")
        self.clear_button.setObjectName("liveFileClearButton")
        self.clear_button.setToolTip("清空当前窗口已显示的内容")
        self.clear_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clear_button.clicked.connect(self._clear_active_file)
        controls.addWidget(self.clear_button)

        self.open_button = QPushButton("选择文件")
        self.open_button.setObjectName("liveFileOpenButton")
        self.open_button.setToolTip("为当前窗口选择文件")
        self.open_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.open_button.clicked.connect(self._open_active_file)

        self.remove_button = QPushButton("移除文件")
        self.remove_button.setObjectName("liveFileRemoveButton")
        self.remove_button.setToolTip(
            "停止跟随并从当前窗口移除文件；不会删除原文件")
        self.remove_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.remove_button.clicked.connect(self._remove_active_file)

        self.reveal_button = QPushButton("打开文件位置")
        self.reveal_button.setObjectName("liveFileRevealButton")
        self.reveal_button.setToolTip("在资源管理器中定位当前窗口的文件")
        self.reveal_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.reveal_button.clicked.connect(self._reveal_active_file)

        self._header_actions = QWidget()
        self._header_actions.setObjectName("liveFileHeaderActions")
        header_actions = QHBoxLayout(self._header_actions)
        header_actions.setContentsMargins(0, 0, 0, 0)
        header_actions.setSpacing(SPACE_SM)
        header_actions.addWidget(self.open_button)
        header_actions.addWidget(self.remove_button)
        header_actions.addWidget(self.reveal_button)

        self.active_header_host = QWidget()
        self.active_header_layout = QHBoxLayout(self.active_header_host)
        self.active_header_layout.setContentsMargins(0, 0, 0, 0)
        self.active_header_layout.setSpacing(SPACE_SM)
        self._active_header = None
        self.active_header_layout.addWidget(
            self._header_actions, 0, Qt.AlignmentFlag.AlignVCenter)
        toolbar_lo.addWidget(self.active_header_host)
        body.addWidget(toolbar)

        grid_frame = QFrame()
        grid_frame.setObjectName("liveFileGrid")
        self.grid = QGridLayout(grid_frame)
        self.grid.setContentsMargins(2, 2, 2, 2)
        self.grid.setHorizontalSpacing(6)
        self.grid.setVerticalSpacing(6)
        self.panes = [LiveFilePane(index) for index in range(4)]
        for pane in self.panes:
            pane.activated.connect(self.set_active)
            pane.state_changed.connect(self._on_pane_state_changed)
            pane.content_updated.connect(self._on_pane_content_updated)
        body.addWidget(grid_frame, 1)

        self.find_popup = LiveFileFindPopup(self)
        self.find_popup.query_changed.connect(self._on_find_query_changed)
        self.find_popup.next_requested.connect(
            lambda: self._find_next(1))
        self.find_popup.previous_requested.connect(
            lambda: self._find_next(-1))
        self.find_popup.hide()
        self.find_popup.dismissed.connect(self._close_find)
        self._find_refresh_timer = QTimer(self)
        self._find_refresh_timer.setSingleShot(True)
        self._find_refresh_timer.setInterval(LIVE_FILE_FIND_DELAY_MS)
        self._find_refresh_timer.timeout.connect(self._refresh_find_after_delay)
        self._find_preserve_current = False
        self._find_scroll_to_current = True
        self._search_term = ""
        self._search_matches = []
        self._search_index = -1
        self._search_truncated = False
        self._search_editor = None

        self._find_shortcut = QShortcut(QKeySequence("Ctrl+F"), self)
        self._find_shortcut.setContext(
            Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._find_shortcut.activated.connect(self.open_find)
        self._find_next_shortcut = QShortcut(QKeySequence("F3"), self)
        self._find_next_shortcut.setContext(
            Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._find_next_shortcut.activated.connect(lambda: self._find_next(1))
        self._find_previous_shortcut = QShortcut(
            QKeySequence("Shift+F3"), self)
        self._find_previous_shortcut.setContext(
            Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._find_previous_shortcut.activated.connect(
            lambda: self._find_next(-1))
        self._close_find_shortcut = QShortcut(QKeySequence("Escape"), self)
        self._close_find_shortcut.setContext(
            Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._close_find_shortcut.activated.connect(self._hide_find)

        self._layout_mode = "single"
        self._active_index = 0
        self.set_layout("single", active=0)

    def _on_layout_changed(self, _index):
        self.set_layout(self.layout_combo.currentData())

    def visible_indices(self):
        return list(range(_LAYOUT_COUNTS[self._layout_mode]))

    def set_layout(self, layout_mode, active=None):
        mode = str(layout_mode or "single").lower()
        if mode not in _LAYOUT_COUNTS:
            mode = "single"
        self._layout_mode = mode
        combo_index = self.layout_combo.findData(mode)
        if combo_index >= 0 and self.layout_combo.currentIndex() != combo_index:
            self.layout_combo.blockSignals(True)
            self.layout_combo.setCurrentIndex(combo_index)
            self.layout_combo.blockSignals(False)
        for pane in self.panes:
            self.grid.removeWidget(pane)
            pane.hide()
        for row in range(2):
            self.grid.setRowStretch(row, 0)
        for column in range(2):
            self.grid.setColumnStretch(column, 0)

        if mode == "single":
            self.grid.addWidget(self.panes[0], 0, 0, 2, 2)
            self.grid.setRowStretch(0, 1)
            self.grid.setColumnStretch(0, 1)
        elif mode == "dual":
            self.grid.addWidget(self.panes[0], 0, 0)
            self.grid.addWidget(self.panes[1], 0, 1)
            self.grid.setRowStretch(0, 1)
            self.grid.setColumnStretch(0, 1)
            self.grid.setColumnStretch(1, 1)
        else:
            for index, pane in enumerate(self.panes):
                self.grid.addWidget(pane, index // 2, index % 2)
            for row in range(2):
                self.grid.setRowStretch(row, 1)
            for column in range(2):
                self.grid.setColumnStretch(column, 1)
        for index in self.visible_indices():
            self.panes[index].show()
        if active is None or int(active) not in self.visible_indices():
            active = self._active_index
        if int(active) not in self.visible_indices():
            active = 0
        self.set_active(int(active))

    def set_active(self, index):
        index = max(0, min(3, int(index)))
        if index not in self.visible_indices():
            index = 0
        self._active_index = index
        show_active_window = self._layout_mode != "single"
        for pane_index, pane in enumerate(self.panes):
            pane.setProperty(
                "active",
                show_active_window and pane_index == index,
            )
            pane.style().unpolish(pane)
            pane.style().polish(pane)
            pane.update()
        self.active_label.setText("当前：窗口 {}".format(index + 1))
        self.active_label.setVisible(show_active_window)
        self._bind_active_header(index)
        self._sync_active_controls()
        if self.find_popup.isVisible():
            editor = self.panes[index]._editor
            if self._search_editor is not None and self._search_editor is not editor:
                self._clear_search_highlights()
            self.find_popup.scope_label.setText("窗口 {}".format(index + 1))
            self.find_popup.set_available(self.panes[index].has_file)
            self._schedule_find_refresh(preserve_current=False)
            QTimer.singleShot(0, self._position_find_popup)

    def _bind_active_header(self, index):
        if self._active_header is not None:
            self.active_header_layout.removeWidget(self._active_header)
            self._active_header.hide()
        self._active_header = self.panes[index].header
        self.active_header_layout.insertWidget(0, self._active_header, 1)
        self._active_header.show()

    def _on_pane_state_changed(self, index):
        if int(index) == self._active_index:
            self._sync_active_controls()
            if self.find_popup.isVisible():
                self.find_popup.set_available(
                    self.panes[self._active_index].has_file)
                self._schedule_find_refresh(preserve_current=True)

    def _on_pane_content_updated(self, index):
        if (int(index) == self._active_index
                and self.find_popup.isVisible()):
            self._schedule_find_refresh(
                preserve_current=True, scroll_to_current=False)

    def _sync_active_controls(self):
        pane = self.panes[self._active_index]
        self.find_button.setEnabled(pane.has_file)
        self.pause_button.setEnabled(pane.has_file and pane.can_pause)
        self.pause_button.setText(
            "恢复页面刷新" if pane.paused else "暂停页面刷新")
        self.clear_button.setEnabled(pane.has_file and bool(pane.text()))
        self.remove_button.setEnabled(pane.has_file)
        self.reveal_button.setEnabled(
            bool(pane.path and os.path.exists(pane.path)))

    def _open_active_file(self):
        self.panes[self._active_index].load_file_dialog()

    def _toggle_active_pause(self):
        self.panes[self._active_index].toggle_pause()

    def _clear_active_file(self):
        self.panes[self._active_index].clear_display()
        self._sync_active_controls()
        if self.find_popup.isVisible():
            self._schedule_find_refresh(
                preserve_current=False, scroll_to_current=False)

    def _remove_active_file(self):
        self.panes[self._active_index].remove_file()
        self._sync_active_controls()

    def _reveal_active_file(self):
        self.panes[self._active_index].reveal_file()

    def open_find(self):
        pane = self.panes[self._active_index]
        editor = pane._editor
        selected = editor.textCursor().selectedText()
        self.find_popup.show_for(
            "窗口 {}".format(self._active_index + 1), selected)
        self.find_popup.set_available(pane.has_file)
        self.find_popup.adjustSize()
        self._position_find_popup()
        self._refresh_find(preserve_current=False, scroll_to_current=True)

    def _hide_find(self):
        if self.find_popup.isVisible():
            self.find_popup.hide()

    def _close_find(self):
        self._find_refresh_timer.stop()
        self._clear_search_highlights()
        self._search_term = ""
        self._search_matches = []
        self._search_index = -1
        self._search_truncated = False
        self.find_popup.set_status("")
        self.find_popup.clear_boundary_message()

    def _on_find_query_changed(self, _text):
        if self.find_popup.isVisible():
            self._schedule_find_refresh(
                preserve_current=False, scroll_to_current=True)

    def _schedule_find_refresh(self, preserve_current=False,
                               scroll_to_current=True):
        self._find_preserve_current = bool(preserve_current)
        self._find_scroll_to_current = bool(scroll_to_current)
        self._find_refresh_timer.start()

    def _refresh_find_after_delay(self):
        self._refresh_find(
            preserve_current=self._find_preserve_current,
            scroll_to_current=self._find_scroll_to_current,
        )

    def _refresh_find(self, preserve_current=False,
                      scroll_to_current=True):
        if not self.find_popup.isVisible():
            return
        self.find_popup.clear_boundary_message()
        pane = self.panes[self._active_index]
        editor = pane._editor
        if not pane.has_file:
            self._clear_search_highlights()
            self._search_term = ""
            self._search_matches = []
            self._search_index = -1
            self._search_truncated = False
            self.find_popup.set_status("未打开文件")
            return

        term = self.find_popup.query_edit.text()
        if not term:
            self._clear_search_highlights()
            self._search_term = ""
            self._search_matches = []
            self._search_index = -1
            self._search_truncated = False
            self.find_popup.set_status("")
            return

        if self._search_editor is not None and self._search_editor is not editor:
            self._clear_search_highlights()
        previous_start = -1
        if 0 <= self._search_index < len(self._search_matches):
            previous_start = self._search_matches[self._search_index][0]
        anchor = editor.textCursor().position()
        term_changed = term != self._search_term
        matches, truncated = self._collect_find_matches(editor.document(), term)
        self._search_editor = editor
        self._search_term = term
        self._search_matches = matches
        self._search_truncated = truncated

        if not matches:
            self._search_index = -1
            editor.setExtraSelections([])
            self.find_popup.set_status("未找到")
            return

        if preserve_current and not term_changed:
            current = next(
                (index for index, (start, _end) in enumerate(matches)
                 if start >= max(0, previous_start)),
                -1,
            )
        else:
            current = next(
                (index for index, (start, _end) in enumerate(matches)
                 if start >= anchor),
                0,
            )
        self._search_index = max(0, current)
        self._show_current_match(scroll_to_current)

    @staticmethod
    def _collect_find_matches(document, term):
        matches = []
        cursor = QTextCursor(document)
        cursor.movePosition(QTextCursor.MoveOperation.Start)
        while len(matches) <= LIVE_FILE_FIND_MAX_MATCHES:
            result = document.find(term, cursor)
            if result.isNull():
                break
            start = result.selectionStart()
            end = result.selectionEnd()
            if end <= start:
                break
            matches.append((start, end))
            cursor.setPosition(end)
        truncated = len(matches) > LIVE_FILE_FIND_MAX_MATCHES
        if truncated:
            matches = matches[:LIVE_FILE_FIND_MAX_MATCHES]
        return matches, truncated

    def _show_current_match(self, scroll_to_current=True):
        editor = self._search_editor
        if editor is None or not self._search_matches:
            return
        self._search_index %= len(self._search_matches)
        self._apply_search_highlights()
        if scroll_to_current:
            start, _end = self._search_matches[self._search_index]
            cursor = QTextCursor(editor.document())
            cursor.setPosition(start)
            editor.setTextCursor(cursor)
            editor.centerCursor()
        suffix = "+" if self._search_truncated else ""
        self.find_popup.set_status(
            "{}/{}".format(self._search_index + 1, len(self._search_matches))
            + suffix)

    def _apply_search_highlights(self):
        editor = self._search_editor
        if editor is None:
            return
        selections = []
        for index, (start, end) in enumerate(self._search_matches):
            cursor = QTextCursor(editor.document())
            cursor.setPosition(start)
            cursor.setPosition(
                end, QTextCursor.MoveMode.KeepAnchor)
            selection = QTextEdit.ExtraSelection()
            selection.cursor = cursor
            char_format = QTextCharFormat()
            if index == self._search_index:
                char_format.setBackground(QColor("#8FD9A0"))
                char_format.setForeground(QColor("#123D20"))
            else:
                char_format.setBackground(QColor("#DDF5E3"))
                char_format.setForeground(QColor("#275A35"))
            selection.format = char_format
            selections.append(selection)
        editor.setExtraSelections(selections)

    def _clear_search_highlights(self):
        editor = self._search_editor
        self._search_editor = None
        if editor is None:
            return
        try:
            editor.setExtraSelections([])
        except RuntimeError:
            pass

    def _find_next(self, direction):
        if not self.find_popup.isVisible():
            self.open_find()
            return
        term = self.find_popup.query_edit.text()
        if (not self._search_matches
                or term != self._search_term
                or self._search_editor is not self.panes[self._active_index]._editor):
            self._refresh_find(
                preserve_current=False, scroll_to_current=True)
            return
        if not self._search_matches:
            return
        if self._search_index < 0:
            self._search_index = 0
        else:
            step = 1 if direction > 0 else -1
            next_index = self._search_index + step
            if self.find_popup.loop_checkbox.isChecked():
                self.find_popup.clear_boundary_message()
                next_index %= len(self._search_matches)
            elif step > 0:
                last_index = len(self._search_matches) - 1
                if self._search_index >= last_index:
                    self.find_popup.show_boundary_message("到底啦")
                    return
                self.find_popup.clear_boundary_message()
            else:
                if self._search_index <= 0:
                    self.find_popup.show_boundary_message("到顶啦")
                    return
                self.find_popup.clear_boundary_message()
            self._search_index = next_index
        self._show_current_match(True)

    def _position_find_popup(self):
        if not self.find_popup.isVisible():
            return
        pane = self.panes[self._active_index]
        editor = pane._editor
        if editor.isHidden():
            return
        self.find_popup.setFixedWidth(
            min(470, max(320, self.width() - 16)))
        self.find_popup.adjustSize()
        top_right = editor.mapToGlobal(editor.rect().topRight())
        x = top_right.x() - self.find_popup.width() - 14
        y = top_right.y() + 10
        screen = editor.screen()
        if screen is not None:
            bounds = screen.availableGeometry()
            x = max(
                bounds.left() + 8,
                min(x, bounds.right() - self.find_popup.width() - 8),
            )
            y = max(
                bounds.top() + 8,
                min(y, bounds.bottom() - self.find_popup.height() - 8),
            )
        self.find_popup.move(x, y)
        self.find_popup.raise_()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.find_popup.isVisible():
            QTimer.singleShot(0, self._position_find_popup)

    def hideEvent(self, event):
        if self.find_popup.isVisible():
            self._hide_find()
        super().hideEvent(event)

    def set_file(self, index, path, start_worker=True):
        pane = self.panes[int(index)]
        if int(index) not in self.visible_indices():
            self.set_active(int(index))
            self.set_layout(self._layout_mode, active=int(index))
        return pane.set_file(path, start_worker=start_worker)

    def cleanup(self):
        timer = getattr(self, "_find_refresh_timer", None)
        if timer is not None:
            timer.stop()
        self._hide_find()
        self._clear_search_highlights()
        for pane in self.panes:
            pane.cleanup()


_LIVE_FILE_STYLE = f"""
QFrame#liveFileToolbar {{
    background-color: {COLOR_SURFACE};
    border: 1px solid {COLOR_BORDER};
    border-radius: 8px;
}}
QLabel#liveFileToolbarLabel {{
    color: {COLOR_TEXT};
    font-weight: 600;
}}
QLabel#liveFileToolbarHint,
QLabel#liveFileActive,
QLabel#liveFilePath {{
    color: {COLOR_TEXT_MUTED};
    font-size: 12px;
}}
QWidget#liveFileActiveHeader {{
    background-color: {COLOR_SURFACE_SUBTLE};
    border: 1px solid {COLOR_DIVIDER};
    border-radius: 6px;
}}
QWidget#liveFileHeaderActions {{
    background: transparent;
}}
QDialog#liveFileFindPopup {{
    background-color: {COLOR_SURFACE};
    border: 1px solid {COLOR_BORDER};
}}
QWidget#liveFileFindBody {{
    background: transparent;
}}
QWidget#liveFileFindTitleBar {{
    background-color: {COLOR_SURFACE_HEADER};
    border: none;
    border-bottom: 1px solid {COLOR_BORDER};
}}
QLabel#liveFileFindWindowTitle {{
    color: {COLOR_TEXT_SECONDARY};
    font-family: "{FONT_UI}";
    font-size: 12px;
}}
QToolButton#liveFileFindClose {{
    background: transparent;
    border: none;
    border-radius: 4px;
    padding: 0px;
}}
QToolButton#liveFileFindClose:hover {{
    background-color: {COLOR_SURFACE_HOVER};
}}
QToolButton#liveFileFindClose:pressed {{
    background-color: {COLOR_PRIMARY_SOFT};
}}
QLabel#liveFileFindBoundary {{
    color: {COLOR_DANGER};
    font-family: "{FONT_UI}";
    font-size: 12px;
}}
QLabel#liveFileFindTitle {{
    color: {COLOR_TEXT};
    font-family: "{FONT_UI}";
    font-size: 13px;
    font-weight: 600;
}}
QLabel#liveFileFindScope {{
    background-color: {COLOR_SURFACE_SUBTLE};
    color: {COLOR_TEXT_MUTED};
    border: 1px solid {COLOR_DIVIDER};
    border-radius: 9px;
    padding: 1px 7px;
    font-family: "{FONT_UI}";
    font-size: 12px;
}}
QDialog#liveFileFindPopup QLineEdit {{
    background-color: {COLOR_SURFACE};
    color: {COLOR_TEXT};
    border: 1px solid {COLOR_BORDER};
    border-radius: {RADIUS_SMALL}px;
    padding: 6px 8px;
    min-height: 22px;
    font-family: "{FONT_UI}";
    font-size: 13px;
}}
QDialog#liveFileFindPopup QLineEdit:focus {{
    border-color: {COLOR_PRIMARY};
}}
QLabel#liveFileFindStatus {{
    color: {COLOR_TEXT_MUTED};
    background: transparent;
    border: none;
    font-size: 11px;
}}
QDialog#liveFileFindPopup QPushButton {{
    min-width: 72px;
    min-height: 24px;
    padding: 4px 12px;
    border: 1px solid {COLOR_BORDER};
    border-radius: {RADIUS_SMALL}px;
    background-color: {COLOR_SURFACE};
    color: {COLOR_TEXT};
    font-family: "{FONT_UI}";
    font-size: 13px;
    font-weight: 500;
}}
QDialog#liveFileFindPopup QPushButton:hover {{
    background-color: {COLOR_SURFACE_HOVER};
    border-color: {COLOR_PRIMARY_BORDER};
    color: {COLOR_PRIMARY};
}}
QDialog#liveFileFindPopup QPushButton:pressed {{
    background-color: {COLOR_PRIMARY_SOFT};
}}
QDialog#liveFileFindPopup QPushButton#liveFileFindNext {{
    background-color: {COLOR_PRIMARY};
    border-color: {COLOR_PRIMARY};
    color: #FFFFFF;
    font-weight: 600;
}}
QDialog#liveFileFindPopup QPushButton#liveFileFindNext:hover {{
    background-color: {COLOR_PRIMARY_HOVER};
    border-color: {COLOR_PRIMARY_HOVER};
    color: #FFFFFF;
}}
QFrame#liveFileGrid {{
    background: transparent;
    border: none;
}}
QFrame#liveFilePane {{
    background-color: {COLOR_SURFACE};
    border: 1px solid {COLOR_BORDER};
    border-radius: 8px;
}}
QFrame#liveFilePane[active="true"] {{
    border: 2px solid {COLOR_PRIMARY};
}}
QLabel#liveFileWindow {{
    background-color: {COLOR_SURFACE_SUBTLE};
    color: {COLOR_TEXT_SECONDARY};
    border: 1px solid {COLOR_DIVIDER};
    border-radius: 9px;
    padding: 1px 7px;
    font-size: 11px;
    font-weight: 600;
}}
QLabel#liveFileName {{
    color: {COLOR_TEXT};
    font-weight: 600;
}}
QFrame#liveFilePane QPlainTextEdit {{
    border-color: {COLOR_DIVIDER};
    background-color: #FBFCFD;
}}
QFrame#liveFilePane QPlainTextEdit:focus {{
    border-color: {COLOR_DIVIDER};
}}
QFrame#liveFilePane[active="true"] QPlainTextEdit {{
    border-color: {COLOR_BORDER_STRONG};
}}
QFrame#liveFilePane[active="true"] QPlainTextEdit:focus {{
    border-color: {COLOR_BORDER_STRONG};
}}
"""
